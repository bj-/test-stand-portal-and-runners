"""Scheduler contract, authorization boundaries, replay and conflicting operations."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from portal import auth, scheduler
from portal.db import get_session
from portal.main import app
from portal.models import Base, LoginSession, User, SchedulerAgent, SchedulerTask, SchedulerRun, SchedulerAudit


@pytest.fixture
def session():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        for role in ("admin", "tester", "viewer"):
            session.add(User(login=role, role=role, password_hash="unused"))
        session.commit()
        for role in ("admin", "tester", "viewer"):
            session.add(LoginSession(token_hash=auth.token_hash(role), login=role, expires=auth.now()+timedelta(days=1)))
        session.commit()
        yield session
    engine.dispose()


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    client = TestClient(app)
    client.cookies.set(auth.COOKIE, "admin")
    yield client
    client.close()
    app.dependency_overrides.clear()


def agent(client, name="worker"):
    result = client.post("/api/scheduler/agents", json={"name": name})
    assert result.status_code == 201, result.text
    record = result.json()
    assert sync(client, record).status_code == 200
    return record


def sync(client, agent, runs=None, **changes):
    return client.post("/api/scheduler/sync", headers={"Authorization": "Bearer " + agent["token"]},
                       json={"version": "0.16.0", "actions": ["backup"], "runs": runs or [], **changes})


def body(agent, **changes):
    return {"name": "Backup", "agent_id": agent["id"], "action": "backup", "cron": "*/5 * * * *", "timezone": "UTC",
            "enabled": True, "timeout_seconds": 60, "retries": 1, "depends_on": None, **changes}


def task(client, agent, **changes):
    result = client.post("/api/scheduler/tasks", json=body(agent, **changes))
    assert result.status_code == 201, result.text
    return result.json()


def report(task, **changes):
    return {"id": str(uuid4()), "task_id": task["id"], "revision": task["revision"], "status": "succeeded", "trigger": "schedule",
            "started_at": "2026-12-14T08:00:00Z", "finished_at": "2026-12-14T08:00:01Z", "exit_code": 0,
            "attempt": 1, "message": "password=do-not-expose", **changes}


def test_unreachable_service_is_not_a_failed_task(client, session):
    record = agent(client)
    scheduled = task(client, record)
    skipped = report(scheduled, status="skipped", exit_code=None, started_at=None,
                     message="Required network service unavailable")
    assert sync(client, record, [skipped]).status_code == 200
    run = client.get("/api/scheduler?task_id="+scheduled["id"]).json()["runs"][0]
    assert run["status"] == "skipped" and "Нет соединения" in run["message"]
    assert scheduler.scheduler_stats(session)["failed"] == 0


def test_admin_only_and_dedicated_credentials(client, session):
    worker = agent(client)
    assert session.get(SchedulerAgent, worker["id"]).token_hash == auth.token_hash(worker["token"])
    client.cookies.clear()
    assert client.get("/api/scheduler").status_code == 401
    for role in ("tester", "viewer"):
        client.cookies.set(auth.COOKIE, role)
        assert client.get("/api/scheduler").status_code == 403
        assert client.post("/api/scheduler/agents", json={"name": "x"}).status_code == 403
    client.cookies.clear()
    client.headers["Authorization"] = "Bearer " + worker["token"]
    assert client.get("/api/scheduler").status_code == 401
    assert client.get("/api/projects").status_code == 401
    client.headers.pop("Authorization")
    client.cookies.set(auth.COOKIE, "admin")
    assert client.post("/api/scheduler/sync", json={"version": "1", "actions": [], "runs": []}).status_code == 401
    general = auth.create_token(session, "generic", "agent")
    assert sync(client, {"token": general}).status_code == 401
    assert worker["token"] not in client.get("/api/scheduler").text
    assert client.delete("/api/scheduler/agents/"+worker["id"]).status_code == 204
    assert sync(client, worker).status_code == 401


@pytest.mark.parametrize("changes", [{"cron": "61 * * * *"}, {"timezone": "Mars/Base"}, {"timeout_seconds": 0},
    {"timeout_seconds": 86401}, {"retries": 6}, {"retries": True}, {"enabled": "false"}, {"action": "shell command"},
    {"action": "missing"}, {"name": " "}, {"name": "x"*121}, {"command": "secret"}, {"depends_on": "missing"}])
def test_invalid_tasks_rejected(client, changes):
    worker = agent(client)
    assert client.post("/api/scheduler/tasks", json=body(worker, **changes)).status_code == 422


def test_revisions_dependency_cycles_and_agent_revocation(client):
    worker, other = agent(client), agent(client, "other")
    one = task(client, worker)
    two = task(client, worker, depends_on=one["id"])
    assert client.put("/api/scheduler/tasks/"+one["id"], json={**body(worker, depends_on=two["id"]), "revision": 1}).status_code == 422
    assert client.put("/api/scheduler/tasks/"+one["id"], json={**body(other), "revision": 1}).status_code == 422
    assert client.post("/api/scheduler/tasks", json=body(other, depends_on=one["id"])).status_code == 422
    assert client.delete("/api/scheduler/tasks/"+one["id"]+"?revision=1").status_code == 409
    assert client.delete("/api/scheduler/agents/"+worker["id"]).status_code == 409
    result = client.put("/api/scheduler/tasks/"+one["id"], json={**body(worker, enabled=False), "revision": 1})
    assert result.status_code == 200 and result.json()["revision"] == 2
    assert result.json()["next_run_at"] is None
    assert client.put("/api/scheduler/tasks/"+one["id"], json={**body(worker), "revision": 1}).status_code == 409
    assert client.delete("/api/scheduler/tasks/"+one["id"]+"?revision=1").status_code == 409


def test_manual_queue_replay_cancel_and_retained_history(client, session):
    worker = agent(client)
    scheduled = task(client, worker, enabled=False)
    path = "/api/scheduler/tasks/"+scheduled["id"]
    result = client.post(path+"/run", json={})
    assert result.status_code == 201
    run = result.json()
    for _ in range(2):
        assert sync(client, worker).json()["requests"] == [{"id": run["id"], "task_id": scheduled["id"], "revision": 1}]
    assert client.post(path+"/run", json={}).status_code == 409
    assert client.put(path, json={**body(worker), "revision": 1}).status_code == 409
    assert client.delete(path+"?revision=1").status_code == 409
    running = report(scheduled, id=run["id"], trigger="manual", status="running", finished_at=None, exit_code=None)
    assert sync(client, worker, [running]).json()["requests"] == []
    assert client.post(path+"/stop", json={}).status_code == 200
    assert sync(client, worker).json()["cancel"] == [run["id"]]
    done = report(scheduled, id=run["id"], trigger="manual", status="cancelled", exit_code=None)
    assert sync(client, worker, [done]).status_code == 200
    assert sync(client, worker, [done]).status_code == 200
    assert session.scalar(select(func.count()).select_from(SchedulerRun)) == 1
    assert "do-not-expose" not in client.get("/api/scheduler").text
    assert client.delete(path+"?revision=1").status_code == 204
    assert client.get("/api/scheduler").json()["tasks"] == []
    assert len(client.get("/api/scheduler?task_id="+scheduled["id"]).json()["runs"]) == 1
    assert session.scalar(select(func.count()).select_from(SchedulerAudit)) >= 5


def test_isolation_atomicity_and_idempotent_offline_replay(client, session):
    worker, other = agent(client), agent(client, "other")
    one, two = task(client, worker), task(client, other)
    done = report(one)
    assert sync(client, worker, [done, report(two)]).status_code == 403
    assert session.scalar(select(func.count()).select_from(SchedulerRun)) == 0
    assert sync(client, worker, [done]).status_code == 200
    assert sync(client, worker, [done]).status_code == 200
    assert sync(client, other, [report(two, id=done["id"])]).status_code == 409
    assert sync(client, worker, [report(one, id=done["id"], status="failed", exit_code=1)]).status_code == 409
    assert sync(client, worker, [report(one, trigger="manual")]).status_code == 409
    assert sync(client, worker, [report(one, revision=100)]).status_code == 409
    assert sync(client, worker, [report(one, attempt=7)]).status_code == 422
    assert scheduler.scheduler_stats(session)["total"] == 2


def test_overlap_and_transition_regression(client):
    worker = agent(client)
    one = task(client, worker)
    running = report(one, status="running", finished_at=None, exit_code=None)
    assert sync(client, worker, [running]).status_code == 200
    assert sync(client, worker, [report(one, status="running", finished_at=None, exit_code=None)]).status_code == 409
    assert sync(client, worker, [{**running, "status": "queued", "started_at": None}]).status_code == 409
    assert client.post("/api/scheduler/tasks/"+one["id"]+"/run", json={}).status_code == 409


@pytest.mark.parametrize("changes", [{"started_at": "2026-12-14T08:00:00"}, {"finished_at": None}, {"message": "x"*1001},
    {"id": "not-uuid"}, {"exit_code": 12}, {"status": "running"}, {"attempt": 0}, {"output": "secret"}])
def test_invalid_reports_rejected(client, changes):
    worker = agent(client)
    one = task(client, worker)
    assert sync(client, worker, [report(one, **changes)]).status_code == 422


def test_cancel_before_first_poll_is_delivered_as_request_and_cancel(client):
    worker = agent(client)
    one = task(client, worker)
    path = "/api/scheduler/tasks/"+one["id"]
    run = client.post(path+"/run", json={}).json()
    assert client.post(path+"/stop", json={}).status_code == 200
    result = sync(client, worker).json()
    assert result["requests"] == [{"id": run["id"], "task_id": one["id"], "revision": 1}]
    assert result["cancel"] == [run["id"]]
    assert sync(client, worker, [report(one, id=run["id"], trigger="manual", status="cancelled", exit_code=None)]).status_code == 200
    assert sync(client, worker).json()["cancel"] == []


def test_offline_running_then_pending_manual_and_deleted_task_replay(client):
    worker = agent(client)
    one = task(client, worker)
    path = "/api/scheduler/tasks/"+one["id"]
    # Configuration changed while offline; old execution is still acknowledged.
    changed = client.put(path, json={**body(worker, retries=0, enabled=False), "revision": 1})
    assert changed.status_code == 200
    manual = client.post(path+"/run", json={}).json()
    running = report(one, status="running", finished_at=None, exit_code=None, attempt=2)
    result = sync(client, worker, [running])
    assert result.status_code == 200, result.text
    assert result.json()["requests"] == []
    done = {**running, "status": "succeeded", "finished_at": "2026-12-14T08:00:05Z", "exit_code": 0}
    result = sync(client, worker, [done])
    assert result.status_code == 200
    assert result.json()["requests"] == [{"id": manual["id"], "task_id": one["id"], "revision": 2}]
    # Delayed intermediate report does not resurrect or block a completed run.
    assert sync(client, worker, [running]).status_code == 200
    assert sync(client, worker, [report({**one, "revision": 2}, id=manual["id"], trigger="manual")]).status_code == 200
    assert client.delete(path+"?revision=2").status_code == 204
    assert sync(client, worker, [report(one)]).status_code == 200
    assert sync(client, worker).json()["tasks"] == []


def test_metrics_count_agents_and_have_constant_query_count(client, session):
    worker = agent(client)
    for index in range(8):
        task(client, worker, name=str(index))
    registered = session.get(SchedulerAgent, worker["id"])
    registered.last_seen_at = None
    session.commit()
    queries = []
    def observe(connection, cursor, statement, parameters, context, many):
        queries.append(statement)
    event.listen(session.get_bind(), "before_cursor_execute", observe)
    try:
        values = scheduler.scheduler_stats(session)
    finally:
        event.remove(session.get_bind(), "before_cursor_execute", observe)
    assert values == dict(total=8, enabled=8, running=0, failed=0, offline=1, oldest_success_age_seconds=None)
    assert len(queries) == 6


def test_auth_precedes_body_validation(client):
    client.cookies.clear()
    assert client.post("/api/scheduler/sync", json={}).status_code == 401
    assert client.post("/api/scheduler/tasks", json={}).status_code == 401
    assert client.post("/api/scheduler/agents", json={}).status_code == 401
    assert client.post("/api/scheduler/tasks/missing/run", json={"command": "x"}).status_code == 401


def test_concurrent_manual_runs_and_revision_updates_serialize(tmp_path):
    """Independent connections model separate FastAPI workers, without sharing a Session."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException
    engine = create_engine("sqlite:///" + (tmp_path/"race.db").as_posix(), connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    principal = auth.Principal("admin", "admin")
    with Session(engine) as session:
        session.add(SchedulerAgent(id="agent", name="agent", token_hash="hash", actions=["backup"]))
        session.commit()
        session.add(SchedulerTask(id="task", **body({"id": "agent"})))
        session.commit()
    barrier = Barrier(2)
    def attempt(operation):
        with Session(engine, expire_on_commit=False) as session:
            barrier.wait(timeout=5)
            transaction = scheduler.mutation(session)
            try:
                next(transaction)
                operation(session)
                return 200
            except HTTPException as error:
                return error.status_code
            finally:
                transaction.close()
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            result = list(workers.map(attempt, [lambda db: scheduler.update_task("task", scheduler.TaskUpdate(**body({"id": "agent"}), revision=1), principal, db)]*2))
        assert sorted(result) == [200, 409]
        with ThreadPoolExecutor(max_workers=2) as workers:
            result = list(workers.map(attempt, [lambda db: scheduler.run_task("task", scheduler.Empty(), principal, db)]*2))
        assert sorted(result) == [200, 409]
        with Session(engine) as session:
            assert session.scalar(select(func.count()).select_from(SchedulerRun)) == 1
            assert session.get(SchedulerTask, "task").revision == 2
    finally:
        engine.dispose()
