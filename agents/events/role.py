"""Independent stdlib event receiver, ref observer and serial trusted-hook worker."""
from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
SHA = re.compile(r"[0-9a-fA-F]{40}\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def valid_ref(ref):
    return (isinstance(ref, str) and ref.isascii()
            and ref.startswith(("refs/heads/", "refs/tags/"))
            and all(ord(c) > 32 for c in ref)
            and not any(c in ref for c in ("..", "@{", "\\", "~", "^", ":", "?", "*", "[", "//"))
            and not ref.endswith(("/", "."))
            and all(p and not p.startswith(".") and not p.endswith(".lock") for p in ref.split("/")))


def load_config(path):
    path = Path(path).resolve()
    config = json.loads(path.read_text(encoding="utf-8"))
    require(type(config.get("schema_version")) is int and config["schema_version"] == 1, "config schema_version must be 1")
    for key in ("state_dir", "secret_file"):
        require(isinstance(config.get(key), str) and config[key], f"missing {key}")
        config[key] = str((path.parent / config[key]).resolve())
    repos = config.get("repositories")
    require(isinstance(repos, dict) and repos, "repositories must be a nonempty mapping")
    for name, rule in repos.items():
        require(IDENT.fullmatch(name), "invalid repository identifier")
        require(isinstance(rule, dict), "repository rule must be an object")
        require(isinstance(rule.get("source"), str) and rule["source"] and not rule["source"].startswith("-"), "source required")
        require(rule.get("action") in ("build", "test", "build-and-test"), "unsupported action (load is never automatic)")
        for key in ("target", "profile"):
            require(isinstance(rule.get(key, "default"), str) and IDENT.fullmatch(rule.get(key, "default")), f"invalid {key}")
        require("target" in rule, "target required")
        for kind in ("branches", "tags"):
            require(isinstance(rule.get(kind, []), list) and all(isinstance(x, str) and x.isascii() for x in rule.get(kind, [])), f"invalid {kind}")
    watch = config.setdefault("watch", {"mode": "all"})
    require(watch.get("mode") in ("all", "selected"), "watch.mode must be all or selected")
    require(isinstance(watch.get("repositories", []), list) and all(x in repos for x in watch.get("repositories", [])), "unknown selected repository")
    hooks = config.get("hooks", {})
    for rule in repos.values():
        stages = (["build"] if rule["action"] == "build" else ["ready", "test"] if rule["action"] == "test" else ["build", "ready", "test"])
        for stage in stages:
            argv = hooks.get(stage)
            require(isinstance(argv, list) and argv and all(isinstance(x, str) and x and "\x00" not in x for x in argv), f"trusted {stage} argv required")
            require(Path(argv[0]).is_absolute(), "hook executable must be an absolute path")
    require(isinstance(config.get("environment", {}), dict) and all(isinstance(k, str) and isinstance(v, str) and "=" not in k and "\x00" not in k + v for k, v in config.get("environment", {}).items()), "invalid environment")
    for key, default in (("hook_timeout", 300), ("git_timeout", 30), ("poll_interval", 0)):
        config.setdefault(key, default)
        require(type(config[key]) in (int, float) and config[key] >= (0 if key == "poll_interval" else 1), f"invalid {key}")
    config.setdefault("listen", {"host": "127.0.0.1", "port": 8789})
    require(isinstance(config["listen"].get("host"), str) and type(config["listen"].get("port")) is int and 0 <= config["listen"]["port"] <= 65535, "invalid listen")
    return config


def read_secret(config):
    secret = Path(config["secret_file"]).read_text(encoding="utf-8").strip()
    require(len(secret) >= 16 and secret.isascii() and not any(c.isspace() for c in secret), "secret must contain at least 16 non-whitespace ASCII characters")
    return secret


class Agent:
    def __init__(self, config):
        self.config = config
        self.state = Path(config["state_dir"])
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "logs").mkdir(exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY, canonical TEXT, event TEXT NOT NULL,
                    source TEXT NOT NULL, status TEXT NOT NULL, retry_of TEXT,
                    created REAL NOT NULL, started REAL, finished REAL, error TEXT);
                CREATE TABLE IF NOT EXISTS canonical (key TEXT PRIMARY KEY, job_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS deliveries (
                    delivery_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, job_id TEXT NOT NULL);
            """)

    @contextlib.contextmanager
    def db(self):
        db = sqlite3.connect(self.state / "events.sqlite3", timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def secret(self):
        return read_secret(self.config)

    def normalize(self, payload):
        require(isinstance(payload, dict) and set(payload) == {"schema_version", "delivery_id", "repository", "ref", "sha"}, "invalid event fields")
        require(type(payload["schema_version"]) is int and payload["schema_version"] == 1, "schema_version must be 1")
        for key in ("delivery_id", "repository"):
            require(isinstance(payload[key], str) and IDENT.fullmatch(payload[key]), f"invalid {key}")
        require(valid_ref(payload["ref"]), "invalid fully qualified ref")
        require(isinstance(payload["sha"], str) and SHA.fullmatch(payload["sha"]), "invalid SHA")
        rule = self.config["repositories"].get(payload["repository"])
        require(rule is not None, "unregistered repository")
        kind = "branches" if payload["ref"].startswith("refs/heads/") else "tags"
        short = payload["ref"].split("/", 2)[2]
        require(any(fnmatch.fnmatchcase(short, p) for p in rule.get(kind, [])), "ref excluded by configured filters")
        return dict(payload, sha=payload["sha"].lower(), action=rule["action"], target=rule["target"], profile=rule.get("profile", "default"))

    def enqueue(self, payload, source="http"):
        event = self.normalize(payload)
        key = json.dumps([event[k] for k in ("repository", "sha", "action", "target", "profile")], separators=(",", ":"))
        fingerprint = json.dumps(event, sort_keys=True)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            delivery = db.execute("SELECT * FROM deliveries WHERE delivery_id=?", (event["delivery_id"],)).fetchone()
            if delivery:
                require(delivery["fingerprint"] == fingerprint, "delivery_id already used with different event")
                return {"job_id": delivery["job_id"], "duplicate": True}
            previous = db.execute("SELECT job_id FROM canonical WHERE key=?", (key,)).fetchone()
            job_id = previous["job_id"] if previous else uuid.uuid4().hex
            if not previous:
                db.execute("INSERT INTO jobs(job_id,canonical,event,source,status,created) VALUES(?,?,?,?,?,?)", (job_id, key, fingerprint, source, "queued", time.time()))
                db.execute("INSERT INTO canonical VALUES(?,?)", (key, job_id))
            db.execute("INSERT INTO deliveries VALUES(?,?,?)", (event["delivery_id"], fingerprint, job_id))
            return {"job_id": job_id, "duplicate": bool(previous)}

    def status(self, job_id=None):
        with self.db() as db:
            if job_id:
                row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
                require(row is not None, "unknown job_id")
                result = dict(row)
                result["event"] = json.loads(result["event"])
                return result
            return [dict(x) for x in db.execute("SELECT job_id,status,source,retry_of,created,error FROM jobs ORDER BY created")]

    def retry(self, job_id):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            require(row is not None and row["status"] in ("succeeded", "failed", "interrupted"), "retry requires a finished job")
            new_id = uuid.uuid4().hex
            db.execute("INSERT INTO jobs(job_id,canonical,event,source,status,retry_of,created) VALUES(?,?,?,?,?,?,?)", (new_id, row["canonical"], row["event"], "retry", "queued", job_id, time.time()))
        return {"job_id": new_id, "retry_of": job_id}

    @contextlib.contextmanager
    def worker(self):
        lock = open(self.state / "worker.lock", "a+b")
        try:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                if not lock.read(1):
                    lock.write(b"0")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise ValueError("another worker is active") from None
        try:
            with self.db() as db:
                db.execute("UPDATE jobs SET status='interrupted',finished=?,error='worker interrupted; explicit retry required' WHERE status='running'", (time.time(),))
            yield
        finally:
            lock.close()

    def run_one(self, job_id=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone() if job_id else db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if row is None and job_id is None:
                return None
            require(row is not None and row["status"] == "queued", "run requires a queued job")
            job_id = row["job_id"]
            db.execute("UPDATE jobs SET status='running',started=? WHERE job_id=?", (time.time(), job_id))
        event = json.loads(row["event"])
        env = dict(self.config.get("environment", {}))
        # Windows process startup needs its system directory. No ambient credentials/PATH.
        if os.name == "nt" and "SystemRoot" in os.environ:
            env["SystemRoot"] = os.environ["SystemRoot"]
        env.update({"STAND_EVENT_" + k.upper(): str(event[k]) for k in ("sha", "ref", "target", "repository", "profile", "action")})
        env["STAND_EVENT_JOB_ID"] = job_id
        if row["retry_of"] is not None:
            # Follow the immutable chain to the first attempt's build ID.
            origin = row["retry_of"]
            with self.db() as db:
                while predecessor := db.execute("SELECT retry_of FROM jobs WHERE job_id = ?", (origin,)).fetchone()[0]:
                    origin = predecessor
            env["STAND_EVENT_ORIGINAL_JOB_ID"] = origin
        stages = ["build"] if event["action"] == "build" else ["ready", "test"] if event["action"] == "test" else ["build", "ready", "test"]
        error = None
        for stage in stages:
            try:
                with open(self.state / "logs" / f"{job_id}-{stage}.log", "wb") as log:
                    result = subprocess.run(self.config["hooks"][stage], shell=False, env=env, cwd=self.state, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=self.config["hook_timeout"])
                if result.returncode:
                    error = f"{stage} exited {result.returncode}"
                    break
            except (OSError, subprocess.TimeoutExpired) as exc:
                error = f"{stage}: {type(exc).__name__}"
                break
        with self.db() as db:
            db.execute("UPDATE jobs SET status=?,finished=?,error=? WHERE job_id=?", ("failed" if error else "succeeded", time.time(), error, job_id))
        return self.status(job_id)

    def poll(self):
        results = []
        watch = self.config["watch"]
        names = self.config["repositories"] if watch["mode"] == "all" else watch.get("repositories", [])
        for name in names:
            rule = self.config["repositories"][name]
            git_env = {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
            for k in ("SystemRoot", "PATH"):
                if k in os.environ:
                    git_env[k] = os.environ[k]
            result = subprocess.run([shutil.which("git") or "git", "ls-remote", rule["source"], "refs/heads/*", "refs/tags/*"], capture_output=True, text=True, encoding="utf-8", timeout=self.config["git_timeout"], env=git_env, shell=False)
            require(result.returncode == 0, f"git ls-remote failed for {name}")
            refs = {}
            for line in result.stdout.splitlines():
                sha, ref = line.split("\t", 1)
                if ref.endswith("^{}"):
                    refs[ref[:-3]] = sha
                else:
                    refs.setdefault(ref, sha)
            for ref, sha in refs.items():
                if not valid_ref(ref) or not SHA.fullmatch(sha):
                    continue
                delivery = "git-" + hashlib.sha256(f"{name}\n{ref}\n{sha}".encode()).hexdigest()
                payload = dict(schema_version=1, delivery_id=delivery, repository=name, ref=ref, sha=sha)
                kind = "branches" if ref.startswith("refs/heads/") else "tags"
                if any(fnmatch.fnmatchcase(ref.split("/", 2)[2], p) for p in rule.get(kind, [])):
                    results.append(self.enqueue(payload, "git"))
        return results


def handler_for(agent):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, value):
            data = json.dumps(value).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            return hmac.compare_digest(self.headers.get("Authorization", "").encode(), ("Bearer " + agent.secret()).encode())

        def do_GET(self):
            if self.path == "/healthz":
                return self.reply(200, {"status": "ok"})
            if not self.authorized():
                return self.reply(401, {"error": "unauthorized"})
            if self.path.startswith("/v1/jobs/"):
                try:
                    return self.reply(200, agent.status(self.path.removeprefix("/v1/jobs/")))
                except ValueError as exc:
                    return self.reply(404, {"error": str(exc)})
            self.reply(404, {"error": "not found"})

        def do_POST(self):
            if not self.authorized():
                return self.reply(401, {"error": "unauthorized"})
            if self.path != "/v1/events":
                return self.reply(404, {"error": "not found"})
            try:
                require(not self.headers.get("Transfer-Encoding"), "Transfer-Encoding unsupported")
                length = int(self.headers.get("Content-Length", "0"))
                require(0 < length <= 16384, "body must be 1..16384 bytes")
                self.connection.settimeout(5)
                payload = json.loads(self.rfile.read(length))
                result = agent.enqueue(payload)
            except (ValueError, UnicodeError, TimeoutError) as exc:
                return self.reply(400, {"error": str(exc)})
            self.reply(202, result)
    return Handler


def serve(agent):
    agent.secret()
    with agent.worker():
        stop = agent.state / "stop.request"
        stop.unlink(missing_ok=True)
        server = HTTPServer((agent.config["listen"]["host"], agent.config["listen"]["port"]), handler_for(agent))
        server.timeout = 1
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        last_poll = 0
        try:
            while not stop.exists():
                interval = agent.config["poll_interval"]
                if interval and time.monotonic() - last_poll >= interval:
                    try:
                        agent.poll()
                    except (ValueError, OSError, subprocess.TimeoutExpired):
                        print(json.dumps({"error": "Git polling failed"}), file=sys.stderr, flush=True)
                    last_poll = time.monotonic()
                if agent.run_one() is None:
                    time.sleep(0.2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("command", choices=("install", "check", "serve", "poll", "run", "status", "retry", "stop", "update"))
    parser.add_argument("job_id", nargs="?")
    args = parser.parse_args()
    try:
        require(sys.version_info >= (3, 12), "Python 3.12 or newer required")
        config = load_config(args.config)
        if args.command in ("install", "check", "update"):
            read_secret(config)
            require(shutil.which("git") is not None, "Git required")
            if args.command != "check":
                Agent(config)
            print(json.dumps({"status": "ok", "state_dir": config["state_dir"], "command": args.command}, ensure_ascii=True))
            return 0
        agent = Agent(config)
        if args.command == "serve":
            serve(agent)
            result = {"status": "stopped"}
        elif args.command == "stop":
            (agent.state / "stop.request").touch()
            result = {"status": "stop requested"}
        elif args.command == "poll":
            result = agent.poll()
        elif args.command == "run":
            with agent.worker():
                result = agent.run_one(args.job_id)
        elif args.command == "retry":
            require(args.job_id, "job_id required")
            result = agent.retry(args.job_id)
        else:
            result = agent.status(args.job_id)
        print(json.dumps(result, ensure_ascii=True))
        return 1 if isinstance(result, dict) and result.get("status") in ("failed", "interrupted") else 0
    except (ValueError, OSError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
