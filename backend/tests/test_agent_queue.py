"""Queue explanations mirror routing without claiming work or exposing other jobs."""
from types import SimpleNamespace
from pathlib import Path
from datetime import timedelta

import pytest
from sqlalchemy import event, select

from portal import agent_queue as queue, auth, jobs
from portal.config import ProjectConfig, StandConfig
from portal.models import ApiToken, DataOperation, Job, StandInstance
from portal.stand_contract import DATA_CAPABILITY, INPUTS_CAPABILITY, LIVENESS_CAPABILITY
from portal.stand_power_state import LEGACY_POWER_CAPABILITY, PAUSE_CAPABILITY, POWER_CAPABILITY
from test_jobs import agent, installation, session, user, web


def task(ident=1, *, kind="run", target="dev", status="queued", spec=None, **changes):
    return Job(id=ident, project="ACME", kind=kind, target=target, status=status, title="Hidden private title",
               created_by="hidden-owner", created=auth.now(), cancel_requested=False,
               spec={} if spec is None else spec, **changes)


def executor(name="worker", capabilities=None, state="idle", host=None):
    return {"id": name, "name": "Private agent title", "token_name": name,
            "capabilities": ["newman"] if capabilities is None else capabilities,
            "bound_host": host, "state": state, "running_jobs": [], "waiting_jobs": [999]}


@pytest.fixture
def catalog(monkeypatch):
    project = ProjectConfig(code="ACME", title="Private project", results=None, tests=Path("tests"),
        environments=["dev", "alias", "main"],
        stands=[StandConfig(name="dev", title="Private stand", environments=["dev", "alias"])])
    monkeypatch.setattr(queue, "load_registry", lambda _: SimpleNamespace(projects={"ACME": project}))
    monkeypatch.setattr(queue, "maintenance_active", lambda: False)
    return project


def managed_instance(session, **changes):
    instance = StandInstance(id="managed", project="ACME", name="Hidden managed", template_key="test",
        template_version="1", owner_login="hidden-owner", target_host="host", profile="small", status="ready",
        deployed_build_id="build-one")
    for key, value in changes.items():
        setattr(instance, key, value)
    session.add(instance)
    session.commit()
    return instance


def managed_task(**changes):
    return task(kind="stand-build", target="managed", spec={"target_host": "host", "template": {}}, **changes)


def test_stopped_executor_is_red_only_when_its_queue_needs_it(session, catalog, monkeypatch, tmp_path):
    from portal import agent_presence
    import json

    monkeypatch.setenv("PORTAL_UPDATE_DIR", str(tmp_path))
    (tmp_path / "agent-monitors.json").write_text(json.dumps([
        dict(host="local", id="control", name="Control", token_name="agent-stand",
             optional=True, capabilities=["stand-host"])]))
    assert agent_presence.views(session, {}, details=True)["local"][0]["state"] == "disabled"
    session.add(task(410, kind="stand", spec={"action": "start", "lock": True}))
    session.commit()
    admin = agent_presence.views(session, {}, details=True)["local"][0]
    guest = agent_presence.views(session, {}, details=False)["local"][0]
    assert admin["state"] == "offline" and admin["waiting_jobs"] == [410]
    assert guest["waiting_count"] == 1 and guest["waiting_jobs"] == []
    assert agent_presence.wait_reasons(session)[410] == queue.DISABLED
    secret = auth.create_token(session, "agent-stand", "agent")
    token = session.get(ApiToken, auth.token_hash(secret))
    agent_presence.record_claim(session, token, ["stand-host"], None, "0.5.0")
    session.commit()
    assert agent_presence.views(session, {}, details=True)["local"][0]["state"] == "idle"
    assert agent_presence.wait_reasons(session)[410] == queue.POLL
    assert session.get(Job, 410).status == "queued"


def test_legacy_stand_host_is_distinct_from_managed_worker(session, catalog):
    job = task(kind="stand", spec={"action": "start", "lock": True})
    worker = executor(capabilities=["stand-template-v1", "newman"], host="host")
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.NO_AGENT
    assert worker["waiting_jobs"] == []
    worker["capabilities"] = ["stand-host"]
    worker["state"] = "offline"
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.OFFLINE
    assert worker["waiting_jobs"] == [1]


@pytest.mark.parametrize("state, reason", [("idle", queue.POLL), ("busy", queue.BUSY),
    ("offline", queue.OFFLINE), ("disabled", queue.DISABLED), ("stale", queue.STALE)])
def test_matching_agent_state_and_waiting_ids(session, catalog, state, reason):
    worker = executor(state=state)
    assert queue.evaluate_queue(session, [worker], [], [task()]) == {1: reason}
    assert worker["waiting_jobs"] == [1]


@pytest.mark.parametrize("healthy_state", ["idle", "busy"])
def test_offline_duplicate_is_not_needed_when_a_live_worker_can_run(session, catalog, healthy_state):
    live, offline, disabled = executor(state=healthy_state), executor("old", state="offline"), executor("optional", state="disabled")
    queue.evaluate_queue(session, [live, offline, disabled], [], [task()])
    assert live["waiting_jobs"] == [1]
    assert offline["waiting_jobs"] == disabled["waiting_jobs"] == []


def test_running_lock_maps_environments_and_does_not_mark_disabled_agent_needed(session, catalog):
    worker = executor(state="disabled")
    running = task(10, target="alias", status="running")
    job = task(11)
    assert queue.evaluate_queue(session, [worker], [running], [job])[11] == queue.RUNNING_LOCK
    assert worker["waiting_jobs"] == []
    assert queue.evaluate_queue(session, [worker], [running], [task(12, target="main")])[12] == queue.DISABLED


def test_read_only_legacy_diagnostics_do_not_wait_for_a_running_lock(session, catalog):
    worker = executor(capabilities=["stand-host"])
    status = task(2, kind="stand", spec={"action": "status", "lock": False})
    assert queue.evaluate_queue(session, [worker], [task(1, status="running")], [status])[2] == queue.POLL


def test_queue_order_is_per_compatible_agent(session, catalog):
    earlier = task(1, kind="stand", spec={"action": "deploy", "lock": True})
    later = task(2)
    hybrid = executor(capabilities=["stand-host", "newman"])
    assert queue.evaluate_queue(session, [hybrid], [], [later, earlier])[2] == queue.QUEUE_ORDER
    newman = executor(capabilities=["newman"])
    assert queue.evaluate_queue(session, [newman], [], [earlier, later])[2] == queue.POLL
    assert newman["waiting_jobs"] == [2]


def test_disabled_agent_is_needed_when_live_agent_is_blocked_by_queue(session, catalog):
    earlier = task(1, kind="stand", spec={"action": "deploy", "lock": True})
    hybrid = executor(capabilities=["stand-host", "newman"])
    offline = executor("specific", state="disabled")
    reasons = queue.evaluate_queue(session, [hybrid, offline], [], [earlier, task(2)])
    assert reasons[2] == queue.DISABLED
    assert offline["waiting_jobs"] == [2] and hybrid["waiting_jobs"] == [1]


def test_maintenance_suppresses_waiting_alerts(session, catalog, monkeypatch):
    monkeypatch.setattr(queue, "maintenance_active", lambda: True)
    worker = executor(state="offline")
    assert queue.evaluate_queue(session, [worker], [], [task()])[1] == queue.MAINTENANCE
    assert worker["waiting_jobs"] == []


def test_managed_host_binding_and_extra_build_capabilities(session, catalog):
    managed_instance(session)
    job = managed_task()
    worker = executor(capabilities=["stand-template-v1"], host="wrong-host")
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.NO_HOST_AGENT
    worker["bound_host"] = "host"
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.POLL
    job.spec = {**job.spec, "template": {"components": [{"source_path": "app"}]}, "test_data": {"entries": [1]}}
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.NO_HOST_AGENT
    worker["capabilities"].extend([INPUTS_CAPABILITY, DATA_CAPABILITY])
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.POLL


def test_liveness_build_uses_actual_primary_capability(session, catalog):
    managed_instance(session)
    job = managed_task()
    job.spec = {**job.spec, "template": {"liveness": {}}}
    worker = executor(capabilities=["stand-template-v1"], host="host")
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.NO_HOST_AGENT
    worker["capabilities"] = [LIVENESS_CAPABILITY]
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.POLL


def test_power_upgrade_and_pause_capabilities(session, catalog):
    instance = managed_instance(session)
    job = task(kind="stand-control", target="managed", spec={"target_host": "host", "stand": "managed",
        "project": "ACME", "action": "stop", "expected_status": "ready", "expected_build_id": "build-one"})
    worker = executor(capabilities=[LEGACY_POWER_CAPABILITY], host="host")
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.UPGRADE
    worker["capabilities"] = [POWER_CAPABILITY]
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.POLL
    job.spec = {**job.spec, "action": "pause"}
    worker["capabilities"] = [PAUSE_CAPABILITY]
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.POLL
    instance.paused = True
    assert "Состояние стенда изменилось" in queue.evaluate_queue(session, [worker], [], [job])[1]


def test_managed_run_needs_both_runner_and_managed_capability(session, catalog):
    catalog.stands.append(StandConfig(name="managed", title="Hidden", source="database", state="ready",
        target_host="host", build_info={"build_id": "build-one"}, output_bindings={"baseUrl": "http://unused.invalid"}))
    job = task(target="managed", spec={"runner": "newman", "stand_target": {"host_id": "host", "binding": "baseUrl"}})
    worker = executor(capabilities=["managed-newman-v1"], host="host")
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.NO_HOST_AGENT
    worker["capabilities"].append("newman")
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.POLL


def test_parent_child_can_bypass_maintenance_and_parent_lock(session, catalog, monkeypatch):
    monkeypatch.setattr(queue, "maintenance_active", lambda: True)
    parent = task(1, status="running", agent="worker")
    child = task(2, kind="stand", parent_job_id=1, spec={"data_operation": True, "lock": True})
    worker = executor(capabilities=["stand-host"], state="busy")
    assert queue.evaluate_queue(session, [worker], [parent], [child])[2] == queue.POLL
    assert worker["waiting_jobs"] == [2]
    parent.cancel_requested = True
    assert "Родительский прогон" in queue.evaluate_queue(session, [worker], [parent], [child])[2]
    assert worker["waiting_jobs"] == []


def test_missing_configuration_does_not_leak_details_or_raise_inactive_alert(session, catalog):
    job = task()
    job.project = "Hidden project title"
    job.message = "Private configuration and password"
    worker = executor(state="offline")
    assert queue.evaluate_queue(session, [worker], [], [job])[1] == queue.CONFIGURATION
    assert worker["waiting_jobs"] == []
    assert all(secret not in queue.CONFIGURATION for secret in (job.project, job.title, job.created_by, job.message))


def test_evaluation_never_writes_or_expires_jobs(session, catalog):
    stale = task(1, status="running", heartbeat=auth.now() - timedelta(minutes=10))
    session.add(stale)
    session.commit()
    statements = []
    def inspect(_, __, sql, *___):
        statements.append(sql.lstrip().split()[0].upper())
    event.listen(session.get_bind(), "before_cursor_execute", inspect)
    try:
        queue.evaluate_queue(session, [executor()], [stale], [task(2)])
    finally:
        event.remove(session.get_bind(), "before_cursor_execute", inspect)
    assert not {"INSERT", "UPDATE", "DELETE"} & set(statements)
    assert stale.status == "running" and stale.finished is None and not session.dirty


def test_wait_reason_is_serialized_in_every_job_get(web, session, monkeypatch):
    from portal import agent_presence

    client = user(web, session, "reader", "admin")
    queued = task(1, kind="stand", batch_id="batch", spec={"action": "status", "data_operation": True})
    done = task(2, kind="stand", status="done", batch_id="batch")
    session.add_all([queued, done])
    session.commit()
    session.add(DataOperation(job_id=queued.id, position=0, request={}, adapter={}))
    session.commit()
    calls = []
    def reasons(_):
        calls.append(True)
        return {queued.id: "Ожидает подключения агента.", done.id: "must not be visible"}
    monkeypatch.setattr(agent_presence, "wait_reasons", reasons)
    for url in ("/api/jobs", "/api/jobs?project=ACME", "/api/job-batches/batch"):
        result = client.get(url)
        assert result.status_code == 200, result.text
        rows = result.json().get("items", result.json().get("jobs"))
        assert next(r for r in rows if r["id"] == queued.id)["wait_reason"] == "Ожидает подключения агента."
        assert next(r for r in rows if r["id"] == done.id)["wait_reason"] is None
    assert client.get("/api/jobs/1").json()["wait_reason"] == "Ожидает подключения агента."
    assert client.get("/api/jobs/2").json()["wait_reason"] is None
    before = len(calls)
    cards = client.get("/api/projects/ACME/stands")
    assert cards.status_code == 200, cards.text
    assert cards.json()[0]["jobs"][1]["wait_reason"] == "Ожидает подключения агента."
    assert len(calls) == before + 1
    assert client.get("/api/projects/ACME/test-data/jobs/1").json()["wait_reason"] == "Ожидает подключения агента."


def test_claim_poll_records_version_even_when_no_job_is_issued(web, session):
    worker = agent(web, session)
    response = worker.post("/api/agent/claim", json={"capabilities": ["newman"], "version": "0.4.2"})
    assert response.status_code == 204
    session.expire_all()
    token = session.scalar(select(ApiToken).where(ApiToken.name == "agent-1"))
    assert token.last_claim is not None and token.claim_capabilities == ["newman"] and token.agent_version == "0.4.2"


def test_spoofed_host_is_not_recorded_as_a_verified_binding(web, session):
    worker = agent(web, session)
    token = session.scalar(select(ApiToken).where(ApiToken.name == "agent-1"))
    token.stand_host = "actual-host"
    session.commit()
    assert worker.post("/api/agent/claim", json={"capabilities": ["newman"], "host_id": "spoofed"}).status_code == 204
    session.expire_all()
    assert token.claim_host is None


@pytest.mark.parametrize("version", ["v0.1.0", "01.2.3", "0.1.0-dev", "0.1.0\n", "x" * 33, "0.1.<script>"])
def test_claim_rejects_unsafe_or_nonstandard_version(web, session, version):
    worker = agent(web, session)
    assert worker.post("/api/agent/claim", json={"capabilities": ["newman"], "version": version}).status_code == 422


def test_child_claim_does_not_overwrite_main_agent_capabilities(web, session, monkeypatch):
    from portal import agent_presence

    worker = agent(web, session)
    parent = task(1, status="running", agent="agent-1")
    session.add(parent)
    session.commit()
    def cannot_record(*_):
        pytest.fail("A child poll cannot replace main loop capabilities")
    monkeypatch.setattr(agent_presence, "record_claim", cannot_record)
    assert worker.post("/api/agent/jobs/1/data-claim", json={"capabilities": ["stand-host"]}).status_code == 204
