"""Neutral HTTP app with a reversible local data lifecycle."""
import json
import os
from pathlib import Path
import re
import resource
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


DB = Path(os.environ.get("DEMO_DB", "/data/demo.sqlite3"))
VERSION = "1.0.0"
PAGE = b'<!doctype html><html lang="en"><title>Stand Demo</title><h1>Stand Demo</h1><p data-testid="ready">ready</p></html>'
COUNT = 0
LOCK = threading.Lock()


def database(mode):
    with sqlite3.connect(DB, timeout=3) as db:
        if mode == "migrate":
            db.execute("CREATE TABLE IF NOT EXISTS demo (id INT PRIMARY KEY, value TEXT NOT NULL)")
        elif mode == "seed":
            db.execute("INSERT OR IGNORE INTO demo VALUES (1, 'example')")
        elif mode == "ready":
            return db.execute("SELECT 1 FROM demo WHERE id=1").fetchone() is not None


def is_ready():
    if not DB.is_file():
        return False
    try:
        return database("ready")
    except sqlite3.Error:
        return False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        return

    def do_GET(self):
        global COUNT
        path = self.path.partition("?")[0]
        if path != "/metrics":
            with LOCK:
                COUNT += 1
        status, kind = 200, "application/json"
        if path == "/health":
            status, value = (200, {"status": "ok"}) if is_ready() else (503, {"status": "starting"})
        elif path == "/version":
            value = {"version": VERSION}
        elif path == "/":
            kind, value = "text/html; charset=utf-8", PAGE
        elif path == "/metrics":
            cpu = resource.getrusage(resource.RUSAGE_SELF)
            rss = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
            kind, value = "text/plain; version=0.0.4", (f"# TYPE stand_ready gauge\nstand_ready {int(is_ready())}\n"
                f"# TYPE stand_http_requests_total counter\nstand_http_requests_total {COUNT}\n"
                f"# TYPE process_cpu_seconds_total counter\nprocess_cpu_seconds_total {cpu.ru_utime + cpu.ru_stime}\n"
                f"# TYPE process_resident_memory_bytes gauge\nprocess_resident_memory_bytes {rss}\n").encode()
        else:
            status, value = 404, {"status": "missing"}
        payload = json.dumps(value).encode() if isinstance(value, dict) else value
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        if path != "/metrics":
            run_id = self.headers.get("X-Run-ID", "")
            print(json.dumps({"run_id": run_id if re.fullmatch(r"[a-z0-9_-]{1,64}", run_id) else None,
                              "service": "stand", "path": path[:100], "status": status}), flush=True)


def main():
    if len(sys.argv) == 1:
        ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
    elif sys.argv[1] in ("migrate", "seed"):
        database(sys.argv[1])
    else:
        raise SystemExit("expected migrate or seed")


if __name__ == "__main__":
    main()
