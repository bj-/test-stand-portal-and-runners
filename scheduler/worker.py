"""Run with: python scheduler/worker.py --config /absolute/worker.json."""
from __future__ import annotations

import argparse
import datetime as dt
import http.client
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import re
import signal
import socket
import sqlite3
import ssl
import sys
import threading
import time
from urllib.parse import urlsplit
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "portal"))
from schedule_clock import next_run, validate_schedule
try:
    from .process import Process
except ImportError:
    from process import Process

VERSION = "0.3.1"
ACTIVE = {"queued", "running"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
LOG = logging.getLogger("scheduler")


def now():
    return dt.datetime.now(dt.timezone.utc)


def stamp(value=None):
    return (value or now()).isoformat()


def absolute(value, directory=False):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("absolute path required")
    path = Path(value)
    if directory and not path.is_dir():
        raise ValueError("directory does not exist")
    return path


def load_config(path):
    data = json.loads(absolute(path).read_text(encoding="utf-8-sig"))
    url = urlsplit(data["portal_url"])
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("invalid portal URL")
    if url.scheme == "http":
        try:
            loopback = ipaddress.ip_address(url.hostname).is_loopback
        except ValueError:
            loopback = url.hostname.lower() == "localhost"
        if not loopback:
            raise ValueError("HTTP requires loopback")
    data["token_file"] = str(absolute(data["token_file"]))
    data["state_dir"] = str(absolute(data["state_dir"]))
    if "monitor_profile" in data:
        data["monitor_profile"] = str(absolute(data["monitor_profile"]))
    if data.get("ca_file"):
        data["ca_file"] = str(absolute(data["ca_file"]))
    for key, default, low, high in (("poll_seconds", 5, .2, 3600),
            ("network_timeout_seconds", 5, .2, 30), ("max_spool_runs", 10000, 10, 100000),
            ("max_parallel", 4, 1, 64)):
        value = data.setdefault(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError("invalid numeric setting")
    data["max_parallel"] = int(data["max_parallel"])
    data["max_spool_runs"] = int(data["max_spool_runs"])
    if not isinstance(data["actions"], dict) or len(data["actions"]) > 200:
        raise ValueError("invalid action map")
    for name, action in data["actions"].items():
        if not NAME.fullmatch(name):
            raise ValueError("invalid action name")
        argv = action["argv"]
        if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) and "\0" not in arg for arg in argv):
            raise ValueError("invalid argv")
        exe = absolute(argv[0])
        if not exe.is_file() or exe.suffix.lower() in {".bat", ".cmd", ".ps1", ".sh"} or exe.stem.lower() in {"cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish", "csh", "wscript", "cscript"}:
            raise ValueError("executable is not allowed")
        action["cwd"] = str(absolute(action["cwd"], directory=True))
        if "requires_tcp" in action:
            target = action["requires_tcp"]
            if (not isinstance(target, dict) or set(target) != {"host", "port"}
                    or not isinstance(target["host"], str) or not target["host"]
                    or any(c in target["host"] for c in " /@\0")
                    or type(target["port"]) is not int or not 1 <= target["port"] <= 65535):
                raise ValueError("invalid network prerequisite")
        env = action.setdefault("env", {})
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) and k and "=" not in k and "\0" not in k + v for k, v in env.items()):
            raise ValueError("invalid environment")
    return data


class State:
    def __init__(self, directory):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = (path / "worker.lock").open("a+b")
        self.lock.seek(0)
        self.lock.write(b"0")
        self.lock.flush()
        self.lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise RuntimeError("state directory is already in use") from None
        self.db = sqlite3.connect(path / "worker.sqlite3")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,body TEXT NOT NULL,due TEXT NOT NULL);"
            "CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,task_id TEXT NOT NULL,body TEXT NOT NULL,dirty INTEGER NOT NULL);"
            "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);"
            "CREATE TABLE IF NOT EXISTS seen(id TEXT PRIMARY KEY);")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO seen SELECT id FROM runs")
        for body in self.runs():
            if body["status"] == "running":
                body.update(status="failed", finished_at=stamp(), message="Worker interrupted; automatic replay suppressed")
                self.save(body)

    def runs(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT body FROM runs ORDER BY rowid")]

    def save(self, run):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO seen VALUES(?)", (run["id"],))
            self.db.execute("INSERT INTO runs VALUES(?,?,?,1) ON CONFLICT(id) DO UPDATE SET body=excluded.body,dirty=1",
                (run["id"], run["task_id"], json.dumps(run)))

    def reports(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT body FROM runs WHERE dirty=1 AND NOT (json_extract(body,'$.status')='queued' AND json_extract(body,'$.trigger')='schedule') ORDER BY rowid LIMIT 500")]

    def ack(self, reports):
        with self.db:
            for report in reports:
                self.db.execute("UPDATE runs SET dirty=0 WHERE id=? AND body=?", (report["id"], json.dumps(report)))
            self.db.execute("DELETE FROM runs WHERE dirty=0 AND rowid NOT IN (SELECT MAX(rowid) FROM runs GROUP BY task_id) AND rowid NOT IN (SELECT rowid FROM runs ORDER BY rowid DESC LIMIT 128) AND json_extract(body,'$.status') NOT IN ('queued','running')")

    def close(self):
        self.db.close()
        self.lock.close()


def request_sync(config, reports):
    """One request, no proxy, no redirects, no response/error text in diagnostics."""
    url = urlsplit(config["portal_url"])
    token = Path(config["token_file"]).read_text(encoding="utf-8").strip()
    if not token or "\n" in token or "\r" in token:
        raise ValueError("invalid credential")
    timeout = config["network_timeout_seconds"]
    if url.scheme == "https":
        connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=timeout,
            context=ssl.create_default_context(cafile=config.get("ca_file")))
    else:
        connection = http.client.HTTPConnection(url.hostname, url.port, timeout=timeout)
    response = None
    def expire():
        sockets = [connection.sock]
        if response is not None and response.fp is not None:
            sockets.append(getattr(getattr(response.fp, "raw", None), "_sock", None))
        for sock in sockets:
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        connection.close()
    timer = threading.Timer(timeout, expire)
    timer.daemon = True
    timer.start()
    try:
        payload = json.dumps({"version": VERSION, "actions": sorted(config["actions"]), "runs": reports}).encode()
        connection.request("POST", url.path.rstrip("/") + "/api/scheduler/sync", payload,
            {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return response.status, None
        body = response.read(2 * 1024 * 1024 + 1)
        if len(body) > 2 * 1024 * 1024:
            raise ValueError("response too large")
        return 200, json.loads(body)
    finally:
        timer.cancel()
        connection.close()


class Worker:
    def __init__(self, config, state):
        self.config, self.state = config, state
        self.running = {}
        self.checks = {}
        self.retry_pending = set()
        self.auth_blocked = False
        self.thread = None
        self.reply = queue.Queue(maxsize=1)
        self.sync_at = 0.0
        self.sync_started = 0.0
        self.failures = 0
        self.monitor = None
        if config.get("monitor_profile"):
            # Standalone installations without monitoring need no stands package.
            if not __package__:
                sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from scheduler.host_monitor import HostMonitor
            self.monitor = HostMonitor(config["monitor_profile"], config["portal_url"])

    def tasks(self):
        return {row[0]: (json.loads(row[1]), row[2]) for row in self.state.db.execute("SELECT id,body,due FROM tasks")}

    def apply_sync(self, data):
        if not isinstance(data, dict) or not isinstance(data.get("tasks"), list) or not isinstance(data.get("requests"), list) or not isinstance(data.get("cancel"), list):
            raise ValueError("invalid sync")
        if len(data["tasks"]) > 10000 or len(data["requests"]) > 10000:
            raise ValueError("sync too large")
        previous = self.tasks()
        tasks = {}
        for task in data["tasks"]:
            if not isinstance(task, dict) or not isinstance(task.get("id"), str) or not isinstance(task.get("revision"), int) or task["revision"] < 1:
                raise ValueError("invalid task")
            if not isinstance(task.get("action"), str) or not NAME.fullmatch(task["action"]):
                raise ValueError("invalid action")
            validate_schedule(task["cron"], task["timezone"])
            if type(task.get("enabled")) is not bool or type(task.get("timeout_seconds")) is not int or not 1 <= task["timeout_seconds"] <= 86400 or type(task.get("retries")) is not int or not 0 <= task["retries"] <= 5:
                raise ValueError("invalid limits")
            if task.get("depends_on") is not None and not isinstance(task["depends_on"], str):
                raise ValueError("invalid dependency")
            tasks[task["id"]] = task
        with self.state.db:
            self.state.db.execute("DELETE FROM tasks")
            for key, task in tasks.items():
                old = previous.get(key)
                due = old[1] if old and old[0] == task else stamp(next_run(task["cron"], task["timezone"], now()))
                self.state.db.execute("INSERT INTO tasks VALUES(?,?,?)", (key, json.dumps(task), due))
            self.state.db.execute("INSERT OR REPLACE INTO meta VALUES('auth_blocked','0')")
        self.auth_blocked = False
        for request in data["requests"]:
            task = tasks.get(request.get("task_id"))
            if task and request.get("revision") == task["revision"] and isinstance(request.get("id"), str):
                self.enqueue(task, "manual", request["id"])
        for run_id in data["cancel"]:
            for run in self.state.runs():
                if run["id"] == run_id and run["status"] in ACTIVE:
                    self.finish(run, "cancelled", "Stopped by administrator")

    def enqueue(self, task, trigger, run_id=None):
        runs = self.state.runs()
        if run_id and self.state.db.execute("SELECT 1 FROM seen WHERE id=?", (run_id,)).fetchone():
            return
        if len(runs) >= self.config["max_spool_runs"]:
            # Retain latest dependency result and every unacknowledged report.
            with self.state.db:
                self.state.db.execute("DELETE FROM runs WHERE dirty=0 AND rowid NOT IN (SELECT MAX(rowid) FROM runs GROUP BY task_id) AND json_extract(body,'$.status') NOT IN ('queued','running')")
            runs = self.state.runs()
            if len(runs) >= self.config["max_spool_runs"]:
                # The new queued record supersedes this task's previous result.
                # Reclaim its acknowledged terminal row even when all rows are latest.
                with self.state.db:
                    self.state.db.execute("DELETE FROM runs WHERE rowid=(SELECT rowid FROM runs WHERE task_id=? AND dirty=0 AND json_extract(body,'$.status') NOT IN ('queued','running') ORDER BY rowid LIMIT 1)", (task["id"],))
                if len(self.state.runs()) >= self.config["max_spool_runs"]:
                    return
        run = {"id": run_id or str(uuid.uuid4()), "task_id": task["id"], "revision": task["revision"],
            "status": "queued", "trigger": trigger, "started_at": None, "finished_at": None,
            "exit_code": None, "attempt": 1, "message": "Queued"}
        if any(r["task_id"] == task["id"] and r["status"] in ACTIVE for r in runs):
            run.update(status="skipped", finished_at=stamp(), message="Previous execution is active")
        self.state.save(run)

    def finish(self, run, status, message, code=None):
        self.retry_pending.discard(run["id"])
        check = self.checks.pop(run["id"], None)
        if check:
            check[0].close()
        active = self.running.pop(run["id"], None)
        if active:
            active[0].close()
        run.update(status=status, message=message, exit_code=code, finished_at=stamp())
        self.state.save(run)
        LOG.info("Execution completed: %s", status)

    def tick(self):
        tasks = self.tasks()
        runs = self.state.runs()
        for run in runs:
            active = self.running.get(run["id"])
            if active:
                process, deadline, task = active
                code = process.poll()
                if code is None and time.monotonic() >= deadline:
                    if run["attempt"] <= task["retries"]:
                        process.close()
                        self.running.pop(run["id"], None)
                        run.update(message="Retry after execution timeout", exit_code=None)
                        self.retry_pending.add(run["id"])
                        self.state.save(run)
                    else:
                        self.finish(run, "timed_out", "Execution timeout")
                elif code is not None:
                    process.close()
                    self.running.pop(run["id"], None)
                    if code != 0 and run["attempt"] <= task["retries"]:
                        run.update(status="running", message="Retry pending", exit_code=None)
                        self.retry_pending.add(run["id"])
                        self.state.save(run)
                    else:
                        self.finish(run, "succeeded" if code == 0 else "failed", "Execution completed", code)
        if self.auth_blocked:
            for process, _ in self.checks.values():
                process.close()
            self.checks.clear()
            return
        for task, due in tasks.values():
            if task["enabled"] and dt.datetime.fromisoformat(due) <= now():
                # Advance from wall clock, never generate a catch-up backlog.
                with self.state.db:
                    self.state.db.execute("UPDATE tasks SET due=? WHERE id=?", (stamp(next_run(task["cron"], task["timezone"], now())), task["id"]))
                    self.enqueue(task, "schedule")
        for run in self.state.runs():
            if len(self.running) >= self.config["max_parallel"]:
                break
            if run["id"] not in self.checks and len(self.running) + len(self.checks) >= self.config["max_parallel"]:
                continue
            retry = run["id"] in self.retry_pending
            if run["status"] != "queued" and not retry:
                continue
            item = tasks.get(run["task_id"])
            if not item or item[0]["revision"] != run["revision"]:
                self.finish(run, "skipped", "Configuration is no longer current")
                continue
            task = item[0]
            action = self.config["actions"].get(task["action"])
            if action is None:
                self.finish(run, "failed", "Action is not locally allowlisted")
                continue
            dependency = task.get("depends_on")
            if dependency:
                history = [r for r in self.state.runs() if r["task_id"] == dependency]
                if not history or history[-1]["status"] != "succeeded":
                    self.finish(run, "skipped", "Latest dependency result is not successful")
                    continue
            if "requires_tcp" in action:
                # A separate process bounds DNS time and keeps other timers responsive.
                check = self.checks.get(run["id"])
                if check is None:
                    target = action["requires_tcp"]
                    argv = [sys.executable, "-I", "-B", str(Path(__file__).with_name("check_connection.py")),
                            target["host"], str(target["port"])]
                    try:
                        process = Process(argv, action["cwd"], {k: v for k, v in os.environ.items()
                            if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP"}})
                        self.checks[run["id"]] = (process, time.monotonic() + 5)
                    except Exception:
                        self.finish(run, "failed", "Local process could not be started")
                    continue
                process, deadline = check
                code = process.poll()
                if code is None and time.monotonic() < deadline:
                    continue
                if code in (None, 75):
                    self.finish(run, "skipped", "Required network service unavailable")
                    continue
                if code != 0:
                    self.finish(run, "failed", "Network prerequisite check failed")
                    continue
                self.checks.pop(run["id"])[0].close()
            self.retry_pending.discard(run["id"])
            run.update(status="running", started_at=run["started_at"] or stamp(), attempt=run["attempt"] + int(retry), message="Execution started")
            self.state.save(run)  # Durable intent precedes process creation.
            env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "LANG", "LC_ALL"}}
            env.update(action["env"])
            try:
                process = Process(action["argv"], action["cwd"], env)
                self.running[run["id"]] = (process, time.monotonic() + task["timeout_seconds"], task)
            except Exception:
                self.finish(run, "failed", "Local process could not be started")

    def network_tick(self):
        if self.thread and not self.thread.is_alive():
            reports, result = self.reply.get_nowait()
            self.thread = None
            try:
                if isinstance(result, Exception):
                    raise ValueError("network unavailable")
                if time.monotonic() - self.sync_started > self.config["network_timeout_seconds"]:
                    raise ValueError("network deadline exceeded")
                status, data = result
                if status in {401, 403}:
                    self.auth_blocked = True
                    with self.state.db:
                        self.state.db.execute("INSERT OR REPLACE INTO meta VALUES('auth_blocked','1')")
                if status != 200:
                    raise ValueError("sync rejected")
                self.apply_sync(data)
                self.state.ack(reports)
                self.failures = 0
                LOG.info("Synchronization succeeded")
            except Exception:
                self.failures = min(6, self.failures + 1)
                LOG.warning("Synchronization unavailable; diagnostic details suppressed")
            if self.monitor:
                if self.failures:
                    self.monitor.cancel()
                else:
                    self.monitor.on_sync()
            self.sync_at = time.monotonic() + min(60, self.config["poll_seconds"] * 2 ** self.failures)
        if self.thread is None and time.monotonic() >= self.sync_at:
            reports = self.state.reports()
            def send():
                try:
                    result = request_sync(self.config, reports)
                except Exception as exc:
                    result = exc
                self.reply.put((reports, result))
            # A single daemon isolates DNS/system resolver stalls from execution and shutdown.
            # Never spawn replacement requests while it remains alive.
            self.thread = threading.Thread(target=send, daemon=True, name="scheduler-sync")
            self.sync_started = time.monotonic()
            self.thread.start()

    def stop(self):
        if self.monitor:
            self.monitor.cancel()
        for run in self.state.runs():
            if run["status"] in ACTIVE:
                self.finish(run, "cancelled", "Worker stopped")


def main(argv=None, stop_event=None):
    parser = argparse.ArgumentParser(description="Test Portal scheduler")
    parser.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except Exception:
        print("Invalid scheduler configuration", file=sys.stderr)
        return 2
    stop_event = stop_event or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop_event.set())
    state = None
    worker = None
    handler = None
    try:
        state = State(config["state_dir"])
        handler = RotatingFileHandler(Path(config["state_dir"]) / "worker.log", maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOG.addHandler(handler)
        LOG.setLevel(logging.INFO)
        worker = Worker(config, state)
        row = state.db.execute("SELECT value FROM meta WHERE key='auth_blocked'").fetchone()
        worker.auth_blocked = bool(row and row[0] == "1")
        LOG.info("Worker started: %s", VERSION)
        while not stop_event.is_set():
            worker.network_tick()
            worker.tick()
            stop_event.wait(.1)
        return 0
    except Exception:
        LOG.error("Worker stopped due to a local state error")
        return 3
    finally:
        if worker:
            worker.stop()
        if state:
            state.close()
        if handler:
            LOG.removeHandler(handler)
            handler.close()


if __name__ == "__main__":
    raise SystemExit(main())
