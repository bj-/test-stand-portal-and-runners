"""Power uses browser ownership, host capabilities and confirmed physical results."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from portal import auth
from portal.models import Job, StandBuild, StandInstance, StandPortReservation
from portal.stand_control import POWER_CAPABILITY
from portal.stand_power_state import LEGACY_POWER_CAPABILITY, PAUSE_CAPABILITY, POWER_ACTIONS
from test_managed_stands import installation, session, client
from test_stand_controls import deployed, action_url, control_claim
from test_stand_execution import as_user, claim, completion, snapshot


def queue(client, instance, action="stop", **payload):
    return client.post(action_url(instance, action), json={"confirm": True, **payload})


def finish(client, secret, job_id, status="done"):
    claimed = control_claim(client, secret, capabilities=[POWER_CAPABILITY])
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["id"] == job_id
    return client.post(f"/api/agent/jobs/{job_id}/finish", json={"status": status})


@pytest.mark.parametrize("original", ["ready", "limited"])
def test_stop_start_preserves_build_ports_history_and_limited(client, session, installation, original):
    instance, _, build_id, _, _, secret = deployed(client, session, installation)
    row = session.get(StandInstance, instance["id"])
    row.status = original
    session.commit()
    detail_url = f"/api/projects/ONE/stand-instances/{row.id}"
    before = client.get(detail_url).json()
    reservations = [(r.port, r.stand_id) for r in session.scalars(select(StandPortReservation))]
    assert client.post(action_url(instance, "stop"), json={}).status_code == 422
    assert queue(client, instance, "start").status_code == 409
    stop = queue(client, instance)
    assert stop.status_code == 201, stop.text
    job_id = stop.json()["id"]
    assert row.status == original
    detail = client.get(detail_url).json()
    assert detail["power_job_id"] == job_id and detail["power_status"] == "queued"
    assert detail["job_id"] == before["job_id"]
    assert queue(client, instance).status_code == 409
    assert client.post(action_url(instance, "deploy"), json={}).status_code == 409
    assert client.post(action_url(instance, "restart"), json={}).status_code == 409
    assert client.delete(detail_url).status_code == 409
    actions = client.get("/api/projects/ONE/stands").json()[0]["actions"]
    assert all(not action["allowed"] for action in actions if action["name"] in ("start", "stop", "deploy", "restart"))
    assert control_claim(client, secret).status_code == 204
    assert control_claim(client, secret, host="foreign", capabilities=[POWER_CAPABILITY]).status_code == 204
    assert finish(client, secret, job_id).status_code == 200
    assert row.status == "stopped"
    as_user(client)
    assert queue(client, instance).status_code == 409
    actions = client.get("/api/projects/ONE/stands").json()[0]["actions"]
    assert next(action for action in actions if action["name"] == "start")["allowed"]
    assert not next(action for action in actions if action["name"] == "restart")["allowed"]
    start = queue(client, instance, "start")
    assert start.status_code == 201, start.text
    assert row.status == "stopped"
    assert finish(client, secret, start.json()["id"]).status_code == 200
    assert row.status == original and row.deployed_build_id == build_id
    as_user(client)
    after = client.get(detail_url).json()
    assert after["ports"] == before["ports"]
    assert after["deployed_build_id"] == before["deployed_build_id"]
    assert len(session.scalars(select(StandBuild)).all()) == 1
    assert [(r.port, r.stand_id) for r in session.scalars(select(StandPortReservation))] == reservations


@pytest.mark.parametrize("cancel", [False, True])
def test_start_after_volatile_data_loss_uses_the_same_frozen_build(client, session, installation, cancel):
    instance, _, build_id, _, _, secret = deployed(client, session, installation)
    row = session.get(StandInstance, instance["id"])
    build = session.get(StandBuild, build_id)
    original = session.get(Job, build.job_id)
    stop_id = queue(client, instance).json()["id"]
    assert finish(client, secret, stop_id).status_code == 200
    as_user(client)
    start_id = queue(client, instance, "start").json()["id"]
    assert control_claim(client, secret, capabilities=[POWER_CAPABILITY]).json()["id"] == start_id
    session.get(Job, start_id).cancel_requested = cancel
    session.commit()
    result = client.post(f"/api/agent/jobs/{start_id}/finish", json={"status": "needs_rebuild"})
    assert result.status_code == 200, result.text
    assert row.deployed_build_id == build_id
    retries = session.scalars(select(Job).where(Job.kind == "stand-build", Job.id != build.job_id)).all()
    if cancel:
        assert result.json()["status"] == "cancelled" and result.json()["recovery_job_id"] is None
        assert row.status == "stopped" and not retries
    else:
        assert result.json()["status"] == "done" and row.status == "waiting"
        rebuild, = retries
        assert result.json()["recovery_job_id"] == rebuild.id
        as_user(client)
        assert client.get(f"/api/jobs/{start_id}").json()["recovery_job_id"] == rebuild.id
        assert rebuild.status == "queued" and rebuild.target == instance["id"]
        assert rebuild.spec == dict(original.spec, snapshot=build.snapshot)


def test_only_a_start_job_may_request_cold_recovery(client, session, installation):
    instance, _, _, _, _, secret = deployed(client, session, installation)
    job_id = queue(client, instance).json()["id"]
    assert finish(client, secret, job_id, "needs_rebuild").status_code == 422
    assert session.get(StandInstance, instance["id"]).status == "ready"


def test_older_worker_waits_for_upgrade_instead_of_reporting_partial_stop(client, session, installation):
    instance, _, _, _, _, secret = deployed(client, session, installation)
    job_id = queue(client, instance).json()["id"]
    assert control_claim(client, secret, capabilities=[LEGACY_POWER_CAPABILITY]).status_code == 204
    assert session.get(StandInstance, instance["id"]).status == "ready"
    as_user(client)
    card = client.get("/api/projects/ONE/stands").json()[0]
    assert card["power_status"] == "queued" and "обновленного исполнителя" in card["power_message"]
    assert finish(client, secret, job_id).status_code == 200
    assert session.get(Job, job_id).message is None
    assert session.get(StandInstance, instance["id"]).status == "stopped"


@pytest.mark.parametrize("result, message", [
    ("done", None),
    ("failed", "Тестовая ошибка восстановления"),
    ("cancelled", "Восстановление стенда отменено."),
])
def test_card_follows_the_recovery_job_and_clears_handoff_on_completion(client, session, installation, result, message):
    instance, _, build_id, _, _, secret = deployed(client, session, installation)
    route = f"/api/projects/ONE/stand-instances/{instance['id']}"
    stop_id = queue(client, instance).json()["id"]
    assert finish(client, secret, stop_id).status_code == 200
    as_user(client)
    start_id = queue(client, instance, "start").json()["id"]
    accepted = finish(client, secret, start_id, "needs_rebuild")
    assert accepted.status_code == 200, accepted.text
    recovery_id = accepted.json()["recovery_job_id"]
    recovery = session.get(Job, recovery_id)

    def check_card(job_id, status, power_message):
        as_user(client)
        detail = client.get(route).json()
        card = client.get("/api/projects/ONE/stands").json()[0]
        for view in (detail, card):
            assert view["power_job_id"] == job_id
            assert view["power_action"] == "start"
            assert view["power_status"] == status
            assert view["power_message"] == power_message
        return detail, card

    working_message = "Восстановление из исходной сборки."
    detail, card = check_card(recovery_id, "queued", working_message)
    assert detail["status"] == "waiting" and card["can_run"] is False
    assert not any(a["allowed"] for a in card["actions"] if a["name"] in ("start", "stop", "deploy", "restart"))
    assert client.post(action_url(instance, "restart"), json={}).status_code == 409

    client.cookies.clear()
    client.headers["Authorization"] = secret
    assert claim(client).json()["id"] == recovery_id
    next_build, _ = snapshot(client, recovery, installation)
    check_card(recovery_id, "running", working_message)
    client.cookies.clear()
    client.headers["Authorization"] = secret
    agent = f"/api/agent/jobs/{recovery_id}/stand"
    if result == "done":
        assert client.put(f"{agent}/artifacts/allure-report.html", content=b"recovery report").status_code == 204
        payload = completion(recovery)
    else:
        payload = {"status": result, "stages": [], "message": message if result == "failed" else None}
    finished = client.post(f"{agent}/finish", json=payload)
    assert finished.status_code == 200, finished.text

    detail, card = check_card(recovery_id, result, message)
    assert detail["status"] == card["state"] == ("ready" if result == "done" else "failed")
    assert detail["deployed_build_id"] == (next_build if result == "done" else build_id)
    history = client.get(f"/api/jobs/{start_id}").json()
    assert history["recovery_job_id"] == recovery_id
    assert f"№{recovery_id}" in history["message"]

    if result == "failed":
        superseding = client.post(f"{route}/retry", json={"build_id": build_id},
                                  headers={"Idempotency-Key": "retry-after-cold-start"})
        assert superseding.status_code == 201, superseding.text
        detail, _ = check_card(start_id, "done", None)
        assert detail["job_id"] == superseding.json()["id"]


@pytest.mark.parametrize("role,owned,expected", [("admin", False, 201), ("tester", False, 201),
    ("developer", False, 403), ("developer", True, 201), ("viewer", False, 403), ("viewer", True, 201)])
def test_power_fixed_right_accepts_only_privileged_roles_or_browser_author(client, session, installation, role, owned, expected):
    instance, _, _, _, _, _ = deployed(client, session, installation)
    if owned:
        session.get(StandInstance, instance["id"]).owner_login = role
        session.commit()
    as_user(client, role)
    actions = client.get("/api/projects/ONE/stands").json()[0]["actions"]
    assert next(action for action in actions if action["name"] == "stop")["allowed"] == (expected == 201)
    assert queue(client, instance).status_code == expected


def test_guest_and_same_named_bearer_cannot_impersonate_author(client, session, installation):
    instance, _, _, _, _, _ = deployed(client, session, installation)
    session.get(StandInstance, instance["id"]).owner_login = "developer"
    token = auth.create_token(session, "developer", "developer")
    client.cookies.clear()
    assert queue(client, instance).status_code == 401
    assert not any(action["allowed"] for action in client.get("/api/projects/ONE/stands").json()[0]["actions"])
    client.headers["Authorization"] = "Bearer " + token
    assert queue(client, instance).status_code == 403
    as_user(client, "developer")
    assert queue(client, instance).status_code == 201


@pytest.mark.parametrize("kind,locking", [("stand-build", True), ("stand-control", True),
    ("stand-control", False), ("run", True)])
@pytest.mark.parametrize("status", ["queued", "running"])
def test_power_refuses_all_pending_workspace_or_stand_locks(client, session, installation, kind, locking, status):
    instance, _, _, _, _, _ = deployed(client, session, installation)
    spec = {"lock": locking, "action": "status", "stand_target": {"host_id": "local"}} if kind == "run" else {"lock": locking, "action": "status"}
    session.add(Job(project="ONE", kind=kind, target=instance["id"], title="blocker", status=status,
                    created_by="admin", created=auth.now(), heartbeat=auth.now(), spec=spec))
    session.commit()
    assert queue(client, instance).status_code == 409


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_failed_and_cancelled_physical_operations_leave_confirmed_state(client, session, installation, status):
    instance, _, _, _, _, secret = deployed(client, session, installation)
    job_id = queue(client, instance).json()["id"]
    assert finish(client, secret, job_id, status).status_code == 200
    assert session.get(StandInstance, instance["id"]).status == "ready"
    as_user(client)
    assert queue(client, instance).status_code == 201


def test_lost_lease_never_changes_state_and_late_confirmed_done_is_authoritative(client, session, installation):
    instance, _, _, _, _, secret = deployed(client, session, installation)
    row = session.get(StandInstance, instance["id"])
    job_id = queue(client, instance).json()["id"]
    assert control_claim(client, secret, capabilities=[POWER_CAPABILITY]).status_code == 200
    job = session.get(Job, job_id)
    job.heartbeat = auth.now() - timedelta(hours=1)
    session.commit()
    assert control_claim(client, secret, capabilities=[POWER_CAPABILITY]).status_code == 204
    assert job.status == "failed" and row.status == "ready"
    assert client.post(f"/api/agent/jobs/{job_id}/finish", json={"status": "done"}).status_code == 409
    as_user(client)
    next_id = queue(client, instance).json()["id"]
    assert control_claim(client, secret, capabilities=[POWER_CAPABILITY]).status_code == 200
    session.get(Job, next_id).cancel_requested = True
    session.commit()
    assert client.post(f"/api/agent/jobs/{next_id}/finish", json={"status": "done"}).json()["status"] == "done"
    assert row.status == "stopped"


def test_power_revalidates_deployment_at_claim_and_host_at_finish(client, session, installation):
    instance, _, _, _, token, secret = deployed(client, session, installation)
    job_id = queue(client, instance).json()["id"]
    row = session.get(StandInstance, instance["id"])
    row.status = "failed"
    session.commit()
    assert control_claim(client, secret, capabilities=[POWER_CAPABILITY]).status_code == 204
    assert session.get(Job, job_id).status == "failed"
    row.status = "ready"
    session.commit()
    as_user(client)
    job_id = queue(client, instance).json()["id"]
    assert control_claim(client, secret, capabilities=[POWER_CAPABILITY]).status_code == 200
    token.stand_host = "foreign"
    session.commit()
    assert client.post(f"/api/agent/jobs/{job_id}/finish", json={"status": "done"}).status_code == 403
    assert row.status == "ready"


@pytest.mark.parametrize("status", ["created", "waiting", "building", "deploying", "checking", "failed", "stopped"])
def test_stop_rejects_invalid_instance_states(client, session, installation, status):
    instance, _, _, _, _, _ = deployed(client, session, installation)
    row = session.get(StandInstance, instance["id"])
    row.status = status
    session.commit()
    assert queue(client, instance).status_code == 409
    assert not next(action for action in client.get("/api/projects/ONE/stands").json()[0]["actions"]
                    if action["name"] == "stop")["allowed"]


def test_power_is_unavailable_during_deletion_and_after_removal(client, session, installation):
    instance, _, _, _, _, _ = deployed(client, session, installation)
    assert client.delete(f"/api/projects/ONE/stand-instances/{instance['id']}").status_code == 202
    assert queue(client, instance).status_code == 409
    assert queue(client, instance, "start").status_code == 409
    assert all(not action["allowed"] for action in client.get("/api/projects/ONE/stands").json()[0]["actions"])
    row = session.get(StandInstance, instance["id"])
    row.deleted_at = auth.now()
    session.commit()
    assert queue(client, instance).status_code == 404


def test_state_change_after_claim_rejects_finish_without_mutating_job(client, session, installation):
    instance, _, _, _, _, secret = deployed(client, session, installation)
    job_id = queue(client, instance).json()["id"]
    assert control_claim(client, secret, capabilities=[POWER_CAPABILITY]).status_code == 200
    row = session.get(StandInstance, instance["id"])
    row.status = "failed"
    session.commit()
    assert client.post(f"/api/agent/jobs/{job_id}/finish", json={"status": "done"}).status_code == 409
    assert session.get(Job, job_id).status == "running"
    assert row.status == "failed"


@pytest.mark.parametrize("original", ["ready", "limited"])
def test_pause_resume_preserves_deployment_and_only_offers_valid_actions(client, session, installation, original):
    instance, _, build_id, _, _, secret = deployed(client, session, installation)
    row = session.get(StandInstance, instance["id"])
    row.status = original
    session.commit()
    detail_url = f"/api/projects/ONE/stand-instances/{row.id}"

    def card():
        return client.get("/api/projects/ONE/stands").json()[0]

    def available():
        return {item["name"] for item in card()["actions"] if item["allowed"] and item["name"] in POWER_ACTIONS}

    def complete(job_id, action, status="done"):
        claimed = control_claim(client, secret, capabilities=[PAUSE_CAPABILITY])
        assert claimed.status_code == 200 and claimed.json()["id"] == job_id
        spec = claimed.json()["spec"]
        assert spec["action"] == action and spec["restore_status"] == original and spec["expected_build_id"] == build_id
        assert client.post(f"/api/agent/jobs/{job_id}/finish", json={"status": status}).status_code == 200
        as_user(client)

    assert available() == {"pause", "stop"}
    assert queue(client, instance, "resume").status_code == 409
    ports = client.get(detail_url).json()["ports"]
    job = queue(client, instance, "pause")
    assert job.status_code == 201
    job_id = job.json()["id"]
    assert card()["power_job_id"] == job_id and card()["state"] == original and not available()
    assert control_claim(client, secret, capabilities=[POWER_CAPABILITY]).status_code == 204
    complete(job_id, "pause")
    assert row.paused and row.status == original and card()["state"] == "paused"
    assert not card()["can_run"] and available() == {"resume"}
    assert queue(client, instance).status_code == 409
    assert client.get(detail_url).json()["status"] == "paused"
    assert client.post(action_url(instance, "restart"), json={}).status_code == 409
    assert client.post(action_url(instance, "deploy"), json={}).status_code == 409
    resume_id = queue(client, instance, "resume").json()["id"]
    complete(resume_id, "resume", "failed")
    assert row.paused and available() == {"resume"}
    complete(queue(client, instance, "resume").json()["id"], "resume")
    detail = client.get(detail_url).json()
    assert detail["status"] == original and not row.paused and available() == {"pause", "stop"}
    assert detail["deployed_build_id"] == build_id and detail["ports"] == ports
