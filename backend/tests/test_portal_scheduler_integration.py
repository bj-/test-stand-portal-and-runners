"""The same wire format must work in both directions, even after a lost reply."""
import sys
import time
from pathlib import Path

import pytest
from test_scheduler_api import agent, client, session, sync, task


@pytest.fixture
def runner(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    if not (root / "scheduler/worker.py").exists():
        pytest.skip("standalone scheduler sources required")
    monkeypatch.syspath_prepend(str(root))
    from scheduler.worker import State, Worker
    state = State(str(tmp_path))
    script = tmp_path / "probe.py"
    script.write_text("with open('calls', 'a') as f: f.write('1')\n", encoding="utf-8")
    action = {"argv": [sys.executable, "-B", str(script)], "cwd": str(tmp_path), "env": {}}
    worker = Worker({"actions": {"backup": action}, "max_parallel": 1, "max_spool_runs": 20}, state)
    try:
        yield worker
    finally:
        worker.stop()
        state.close()


def exchange(client, record, worker, lose_response=False):
    sent = worker.state.reports()
    reply = sync(client, record, sent)
    assert reply.status_code == 200, reply.text
    if not lose_response:
        worker.apply_sync(reply.json())
        worker.state.ack(sent)


def drain(worker):
    worker.tick()
    deadline = time.monotonic() + 10
    while worker.running and time.monotonic() < deadline:
        time.sleep(0.05)
        worker.tick()
    assert not worker.running


def test_real_process_manual_and_offline_replay(client, runner, tmp_path, monkeypatch):
    record = agent(client)
    t = task(client, record, cron="0 0 1 1 *")
    path = "/api/scheduler/tasks/" + t["id"]
    assert client.post(path + "/run", json={}).status_code == 201
    exchange(client, record, runner)
    exchange(client, record, runner)
    drain(runner)
    exchange(client, record, runner, lose_response=True)
    exchange(client, record, runner)
    with runner.state.db:
        runner.state.db.execute("UPDATE tasks SET due='2000-01-01T00:00:00+00:00'")
    drain(runner)
    drain(runner)
    assert (tmp_path / "calls").read_text() == "11"
    exchange(client, record, runner, lose_response=True)
    exchange(client, record, runner)
    runs = client.get("/api/scheduler").json()["runs"]
    assert len(runs) == 2
    assert {r["trigger"] for r in runs} == {"manual", "schedule"}
    assert all(r["status"] == "succeeded" and r["exit_code"] == 0 for r in runs)
    monkeypatch.setenv("PORTAL_METRICS_TOKEN", "for-test")
    metrics = client.get("/api/infrastructure/metrics", headers={"Authorization": "Bearer for-test"})
    assert metrics.status_code == 200
    assert 'portal_scheduler_enabled{host="portal"} 1' in metrics.text
    assert t["id"] not in metrics.text and t["name"] not in metrics.text


def test_stop_before_pickup_never_executes(client, runner, tmp_path):
    record = agent(client)
    t = task(client, record, enabled=False)
    path = "/api/scheduler/tasks/" + t["id"]
    assert client.post(path + "/run", json={}).status_code == 201
    assert client.post(path + "/stop", json={}).status_code == 200
    exchange(client, record, runner)
    drain(runner)
    exchange(client, record, runner)
    assert not (tmp_path / "calls").exists()
    assert client.get("/api/scheduler").json()["runs"][0]["status"] == "cancelled"


def test_missing_local_action_reports_safe_reason(client, runner, tmp_path):
    record = agent(client)
    t = task(client, record, enabled=False)
    runner.config["actions"].clear()
    assert client.post(f"/api/scheduler/tasks/{t['id']}/run", json={}).status_code == 201
    exchange(client, record, runner)
    drain(runner)
    exchange(client, record, runner)
    result = client.get("/api/scheduler").json()["runs"][0]
    assert result["status"] == "failed"
    assert "разрешенных" in result["message"]
    assert not (tmp_path / "calls").exists()
