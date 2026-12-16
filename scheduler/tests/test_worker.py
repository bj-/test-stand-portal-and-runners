import ctypes
import datetime as dt
import json
import os
import socket
from pathlib import Path
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scheduler.worker import State, Worker, load_config, main, now, stamp, request_sync
from scheduler.process import Process


@pytest.fixture
def config(tmp_path):
    token = tmp_path / "token"
    token.write_text("synthetic-token")
    return {"portal_url": "http://127.0.0.2:18080", "token_file": str(token),
        "state_dir": str(tmp_path / "state"), "poll_seconds": .2, "network_timeout_seconds": .2,
        "max_spool_runs": 10, "max_parallel": 2,
        "actions": {"safe": {"argv": [sys.executable, "-c", "pass"], "cwd": str(tmp_path), "env": {}}}}


@pytest.fixture
def worker(config):
    state = State(config["state_dir"])
    worker = Worker(config, state)
    yield worker
    worker.stop()
    state.close()


def task(**changes):
    result = dict(id="task-a", revision=1, name="Synthetic", action="safe", cron="0 0 1 1 *", timezone="UTC", enabled=True, timeout_seconds=1, retries=0, depends_on=None)
    result.update(changes)
    return result


def sync(worker, tasks=None, requests=None, cancel=None):
    worker.apply_sync(dict(tasks=tasks or [task()], requests=requests or [], cancel=cancel or []))


@pytest.fixture
def monitored(config, tmp_path, monkeypatch):
    from scheduler import host_monitor
    profile = tmp_path / "profile.json"
    token = tmp_path / "stand-token"
    token.write_text("synthetic-stand-token")
    token.chmod(0o600)
    profile.write_text(json.dumps(dict(schema_version=1, host_id="host", catalogs={},
        work_root=str(tmp_path), token_file=str(token), portal_url=config["portal_url"])))
    config["monitor_profile"] = str(profile)
    monkeypatch.setattr(host_monitor, "docker_available", lambda: True)
    state = State(config["state_dir"])
    worker = Worker(config, state)
    yield worker
    worker.stop()
    state.close()


def reply(worker, status=200):
    worker.thread = threading.Thread(target=lambda: None)
    worker.thread.start()
    worker.thread.join()
    worker.sync_started = time.monotonic()
    worker.reply.put(([], (status, dict(tasks=[], requests=[], cancel=[]))))
    worker.network_tick()


def test_monitor_only_after_sync_reuses_cache_and_skips_offline(monitored, monkeypatch):
    from scheduler import host_monitor
    from stands import monitoring
    calls = []
    def publish(config, api, cache, stop):
        calls.append((config["host_id"], api.token, cache.get("cached")))
        cache["cached"] = True
        return True
    monkeypatch.setattr(monitoring, "publish", publish)
    monitor = monitored.monitor
    reply(monitored, 503)
    assert monitor.thread is None
    reply(monitored)
    monitor.thread.join(3)
    assert calls == [("host", "synthetic-stand-token", None)]
    assert 55 < monitor.due - time.monotonic() <= 60
    reply(monitored)
    assert len(calls) == 1
    monitor.due = 0
    reply(monitored)
    monitor.thread.join(3)
    assert calls[-1][-1] is True
    monitor.due = 0
    reply(monitored, 401)
    assert not monitor.cache and monitor.stop.is_set()
    monkeypatch.setattr(host_monitor, "docker_available", lambda: False)
    reply(monitored)
    monitor.thread.join(3)
    assert len(calls) == 2 and not monitored.state.runs()


def test_monitor_only_rechecks_known_git_roots_hourly(monitored, monkeypatch, tmp_path):
    from stands import monitoring, stand, worker
    monitor = monitored.monitor
    profile = Path(monitor.profile)
    data = json.loads(profile.read_text())
    data["work_root"] = str(tmp_path / "private")
    repo = dict(id="source", components=["api"])
    data["catalogs"]["demo"] = dict(schema_version=1, repositories=[repo])
    probes, samples = [], []

    def git(path, *args):
        probes.append((path, args))
        return str(path)

    def sample():
        monitor._sample(monitor.stop, monitor.cache)

    monkeypatch.setattr(stand, "git", git)
    monkeypatch.setattr(monitoring, "publish", lambda *args: samples.append(1) or True)
    for name in ("first", "second"):
        path = tmp_path / name
        path.mkdir()
        repo["path"] = str(path)
        profile.write_text(json.dumps(data))
        sample()
        sample()
        assert probes[-1] == (path.resolve(), ("rev-parse", "--show-toplevel"))
    assert len(probes) == 2 and len(samples) == 4
    assert 3590 < monitor.cache["roots_expire"] - time.monotonic() <= 3600
    monitor.cache["roots_expire"] = 0
    sample()
    assert len(probes) == 3 and len(samples) == 5
    worker.validate_config(data)
    assert len(probes) == 4  # Stand jobs always validate independently.


def test_monitor_no_overlap_and_disconnect_cancels_post(monitored, monkeypatch):
    from stands import monitoring, worker
    started, release = threading.Event(), threading.Event()
    def collect(*args):
        started.set()
        release.wait(4)
        return {"complete": True}
    sent = []
    monkeypatch.setattr(monitoring, "collect", collect)
    monkeypatch.setattr(worker.API, "request", lambda *args: sent.append(args))
    reply(monitored)
    try:
        assert started.wait(2)
        thread = monitored.monitor.thread
        monitored.monitor.due = 0
        reply(monitored)
        assert monitored.monitor.thread is thread
        reply(monitored, 503)
    finally:
        release.set()
    thread.join(3)
    assert not sent and not thread.is_alive()


@pytest.mark.parametrize("changes", [{"portal_url": "http://localhost:8001"}, {"monitoring": True}])
def test_monitor_rejects_other_origin_or_second_collector(monitored, monkeypatch, changes):
    from stands import worker
    calls = []
    monkeypatch.setattr(worker, "API", lambda *args: calls.append(args))
    profile = Path(monitored.monitor.profile)
    profile.write_text(json.dumps({**json.loads(profile.read_text()), **changes}))
    reply(monitored)
    monitored.monitor.thread.join(3)
    assert not calls and monitored.failures == 0


def complete(worker, limit=5):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        worker.tick()
        if worker.state.runs() and all(r["status"] not in {"queued", "running"} for r in worker.state.runs()):
            return worker.state.runs()[-1]
        time.sleep(.02)
    pytest.fail("synthetic process did not complete")


def test_success_and_manual_idempotence(worker):
    sync(worker, requests=[dict(id="run-a", task_id="task-a", revision=1)])
    assert complete(worker)["status"] == "succeeded"
    sync(worker, requests=[dict(id="run-a", task_id="task-a", revision=1)])
    assert len(worker.state.runs()) == 1
    assert worker.state.runs()[0]["attempt"] == 1


def test_offline_is_skipped_then_reconnect_and_real_failure(worker, tmp_path):
    marker = tmp_path / "ran"
    action = worker.config["actions"]["safe"]
    action["argv"] = [sys.executable, "-c", f"open({str(marker)!r},'w').close()"]
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        action["requires_tcp"] = {"host": "127.0.0.1", "port": server.getsockname()[1]}
        sync(worker)
        worker.enqueue(task(), "schedule")
        run = complete(worker, limit=8)
        assert run["status"] == "skipped" and run["exit_code"] is None
        assert run["started_at"] is None and not marker.exists()
        assert run["message"] == "Required network service unavailable"
        server.listen(4)
        worker.enqueue(task(), "schedule")
        assert complete(worker)["status"] == "succeeded" and marker.exists()
        action["argv"] = [sys.executable, "-c", "raise SystemExit(2)"]
        worker.enqueue(task(), "schedule")
        run = complete(worker)
        assert run["status"] == "failed" and run["exit_code"] == 2


def test_cancel_during_prerequisite_check(worker):
    worker.config["actions"]["safe"]["requires_tcp"] = {"host": "127.0.0.1", "port": 1}
    sync(worker)
    worker.enqueue(task(), "schedule")
    worker.tick()
    assert worker.checks and not worker.running
    sync(worker, cancel=list(worker.checks))
    assert not worker.checks and worker.state.runs()[0]["status"] == "cancelled"


@pytest.mark.parametrize("target", [None, {}, {"host":"localhost", "port":True}, {"host":"", "port":443}])
def test_invalid_prerequisite(config, tmp_path, target):
    config["actions"]["safe"]["requires_tcp"] = target
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="network prerequisite"):
        load_config(str(path))


def test_cancel_before_first_tick(worker, tmp_path):
    marker = tmp_path / "must-not-exist"
    worker.config["actions"]["safe"]["argv"] = [sys.executable, "-c", f"open({str(marker)!r},'w').close()"]
    sync(worker, requests=[dict(id="run-a", task_id="task-a", revision=1)], cancel=["run-a"])
    worker.tick()
    assert worker.state.runs()[0]["status"] == "cancelled"
    assert worker.state.runs()[0]["attempt"] == 1
    assert not marker.exists()


def test_retries_stay_running_without_exit_code(worker):
    worker.config["actions"]["safe"]["argv"] = [sys.executable, "-c", "raise SystemExit(7)"]
    sync(worker, tasks=[task(retries=2)], requests=[dict(id="run-a", task_id="task-a", revision=1)])
    result = complete(worker)
    assert (result["status"], result["attempt"], result["exit_code"]) == ("failed", 3, 7)


def test_timeout_kills_tree(worker, tmp_path):
    marker = tmp_path / "grandchild-finished"
    code = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(f"import time;time.sleep(2);open({str(marker)!r},'w').close()") + "]);time.sleep(10)"
    worker.config["actions"]["safe"]["argv"] = [sys.executable, "-c", code]
    sync(worker, requests=[dict(id="run-a", task_id="task-a", revision=1)])
    assert complete(worker)["status"] == "timed_out"
    time.sleep(1.3)
    assert not marker.exists()


def test_timeout_retries_without_new_id(worker):
    worker.config["actions"]["safe"]["argv"] = [sys.executable, "-c", "import time;time.sleep(20)"]
    sync(worker, tasks=[task(retries=1)], requests=[dict(id="run-timeout", task_id="task-a", revision=1)])
    result = complete(worker)
    assert (result["status"], result["attempt"], result["id"]) == ("timed_out", 2, "run-timeout")


def test_reports_match_api_contract(worker):
    from uuid import uuid4
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    api = pytest.importorskip("portal.scheduler")
    sync(worker, requests=[dict(id=str(uuid4()), task_id="task-a", revision=1)])
    for report in worker.state.reports():
        api.Report.model_validate(report)
    worker.tick()
    for report in worker.state.reports():
        api.Report.model_validate(report)
    complete(worker)
    for report in worker.state.reports():
        api.Report.model_validate(report)


def test_dependency_latest_result_and_overlap(worker):
    sync(worker, tasks=[task(), task(id="dep", depends_on="task-a")])
    worker.enqueue(task(id="dep", depends_on="task-a"), "manual", "dep-run")
    worker.tick()
    assert worker.state.runs()[0]["status"] == "skipped"
    worker.enqueue(task(), "manual", "first")
    worker.enqueue(task(), "manual", "second")
    assert worker.state.runs()[-1]["status"] == "skipped"


def test_disabled_manual_and_no_catchup(worker):
    sync(worker, tasks=[task(enabled=False)], requests=[dict(id="run-a", task_id="task-a", revision=1)])
    assert complete(worker)["status"] == "succeeded"
    sync(worker)
    worker.state.db.execute("UPDATE tasks SET due=?", (stamp(now() - dt.timedelta(days=7)),))
    worker.state.db.commit()
    worker.tick()
    assert len(worker.state.runs()) == 2
    worker.tick()
    assert len(worker.state.runs()) == 2


def test_restart_no_automatic_replay(worker):
    sync(worker)
    worker.enqueue(task(), "manual", "crash")
    run = worker.state.runs()[0]
    run.update(status="running", started_at=stamp())
    worker.state.save(run)
    worker.state.close()
    state = State(worker.config["state_dir"])
    worker.state = state
    assert state.runs()[0]["status"] == "failed"


def test_spool_retains_dirty_and_prunes_acknowledged(worker):
    sync(worker)
    for i in range(35):
        worker.enqueue(task(), "manual", str(i))
        run = worker.state.runs()[-1]
        worker.finish(run, "succeeded", "Synthetic", 0)
        worker.state.ack(worker.state.reports())
    assert len(worker.state.runs()) <= 10
    worker.enqueue(task(), "manual", "0")
    assert not any(r["id"] == "0" for r in worker.state.runs())
    for i in range(20):
        worker.enqueue(task(id=str(i)), "manual", "dirty-" + str(i))
    assert len(worker.state.runs()) <= 10
    assert worker.state.reports()


def test_spool_cleanup_retains_dependency_success(worker):
    sync(worker, tasks=[task(), task(id="dependent", depends_on="task-a")])
    worker.enqueue(task(), "manual", "dependency-success")
    worker.finish(worker.state.runs()[-1], "succeeded", "Synthetic", 0)
    worker.state.ack(worker.state.reports())
    for i in range(25):
        worker.enqueue(task(id="other"), "manual", "other-" + str(i))
        worker.finish(worker.state.runs()[-1], "succeeded", "Synthetic", 0)
        worker.state.ack(worker.state.reports())
    worker.enqueue(task(id="dependent", depends_on="task-a"), "manual", "dependent-run")
    worker.tick()
    assert worker.state.runs()[-1]["status"] == "running"


def test_full_latest_results_allow_replacing_own_result(worker):
    for i in range(10):
        worker.enqueue(task(id=str(i)), "manual", "first-" + str(i))
        worker.finish(worker.state.runs()[-1], "succeeded", "Synthetic", 0)
        worker.state.ack(worker.state.reports())
    worker.enqueue(task(id="0"), "manual", "replacement")
    assert len(worker.state.runs()) == 10
    assert worker.state.runs()[-1]["id"] == "replacement"


def test_redirect_not_followed_and_revocation_persisted(worker):
    received = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/must-not-follow")
            self.send_header("Content-Length", "0")
            self.end_headers()
        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        worker.config["portal_url"] = f"http://127.0.0.1:{server.server_port}"
        assert request_sync(worker.config, [])[0] == 302
        assert received == ["/api/scheduler/sync"]
        worker.thread = threading.Thread(target=lambda: None)
        worker.thread.start()
        worker.thread.join()
        worker.sync_started = time.monotonic()
        worker.reply.put(([], (401, None)))
        worker.network_tick()
        assert worker.auth_blocked
        assert worker.state.db.execute("SELECT value FROM meta WHERE key='auth_blocked'").fetchone()[0] == "1"
    finally:
        server.shutdown()
        server.server_close()


def test_config_blocks_remote_http_shell_and_relative_paths(config, tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    assert load_config(str(path))["portal_url"] == config["portal_url"]
    for change in (dict(portal_url="http://192.0.2.1"), dict(state_dir="relative")):
        path.write_text(json.dumps(config | change))
        with pytest.raises(ValueError):
            load_config(str(path))
    config["actions"]["safe"]["argv"][0] = os.environ.get("COMSPEC", "/bin/sh")
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        load_config(str(path))


def test_stop_event_from_service_thread(config, tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    event = threading.Event()
    event.set()
    results = []
    thread = threading.Thread(target=lambda: results.append(main(["--config", str(path)], event)))
    thread.start()
    thread.join(3)
    assert results == [0]


def test_lock_excludes_duplicate_worker(worker):
    with pytest.raises(RuntimeError):
        State(worker.config["state_dir"])


def test_offline_network_does_not_block_timeout(worker, monkeypatch):
    from scheduler import worker as module
    gate = threading.Event()
    def blocked(*_):
        gate.wait(5)
        return 503, None
    monkeypatch.setattr(module, "request_sync", blocked)
    worker.config["actions"]["safe"]["argv"] = [sys.executable, "-c", "import time;time.sleep(20)"]
    sync(worker, requests=[dict(id="run-a", task_id="task-a", revision=1)])
    worker.network_tick()
    start = time.monotonic()
    assert complete(worker)["status"] == "timed_out"
    assert time.monotonic() - start < 2
    gate.set()


@pytest.mark.skipif(os.name != "nt", reason="Windows console semantics")
def test_windows_child_and_default_grandchild_console(worker, tmp_path):
    marker = tmp_path / "console.json"
    child_code = f"import ctypes,json;open({str(marker)!r},'w').write(json.dumps(int(ctypes.windll.kernel32.GetConsoleWindow())))"
    code = "import subprocess,sys;subprocess.run([sys.executable,'-c'," + repr(child_code) + "])"
    worker.config["actions"]["safe"]["argv"] = [sys.executable, "-c", code]
    sync(worker, requests=[dict(id="run-a", task_id="task-a", revision=1)])
    assert complete(worker)["status"] == "succeeded"
    assert json.loads(marker.read_text()) == 0
