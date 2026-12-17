import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from sqlalchemy import select

from portal.auth import now
from portal.models import Job, StandEnergy
from test_jobs import agent, claim, dev_stand, installation, multi_profile, run_request, session, user, web

URL = "/api/projects/ACME/stands/dev/energy"
KEY = "q" * 40


def observation(folder, state):
    (folder / "power.json").write_text(json.dumps(dict(state=state, observed_at=datetime.now(UTC).isoformat())))


@pytest.fixture
def clients(web, session, installation):
    config = multi_profile(installation)
    stand = config["projects"]["ACME"]["stands"]["dev"]
    stand["sleep_key_sha256"] = hashlib.sha256(KEY.encode()).hexdigest()
    stand["commands"]["start"] = "./stand.sh start"
    (installation / "projects.yaml").write_text(yaml.safe_dump(config), encoding="utf8")
    observation(installation, "ready")
    ui = user(web, session, "qa", "tester")
    worker = agent(web, session)
    def pulse(**data):
        result = web().post(URL + "/pulse", headers={"X-Stand-Key": KEY}, json=data)
        assert result.status_code == 200, result.text
        return result.json()["phase"]
    assert pulse() == "ready"
    assert ui.put(URL, json={"enabled": True}).status_code == 200
    return ui, worker, pulse


def complete(worker, folder, action, state):
    r = worker.post("/api/agent/claim", json={"capabilities":["stand-host"]})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["spec"]["action"] == action
    observation(folder, state)
    assert worker.post(f"/api/agent/jobs/{job['id']}/finish", json={"status":"done"}).status_code == 200


def test_idle_guard_and_wake_once(clients, session, installation):
    ui, worker, pulse = clients
    row = session.get(StandEnergy, ("ACME","dev"))
    def expire():
        row.activity = now() - timedelta(hours=2)
        session.commit()
    expire()
    assert pulse(active=True) == "ready"
    assert ui.put(URL, json={"action":"sleep"}).status_code == 409
    assert pulse() == "ready"
    assert ui.put(URL, json={"action":"hold"}).status_code == 200
    expire()
    assert pulse() == "ready"
    assert ui.put(URL, json={"action":"release"}).status_code == 200
    assert pulse() == "sleeping"
    complete(worker, installation, "stop", "stopped")
    assert pulse() == "asleep"
    assert dev_stand(ui)["energy"]["phase"] == "asleep"
    assert pulse(wake=True) == pulse(wake=True) == "waking"
    assert len(session.scalars(select(Job)).all()) == 2
    complete(worker, installation, "start", "ready")
    assert pulse() == "ready"


@pytest.mark.parametrize("during", [True, False])
def test_profile_waits_for_start(clients, installation, during):
    ui, worker, pulse = clients
    assert ui.put(URL, json={"action":"sleep"}).status_code == 200
    assert pulse() == "sleeping"
    if not during:
        complete(worker, installation, "stop", "stopped")
    def browser():
        return worker.post("/api/agent/claim", json={"capabilities":["ui-test"]})
    result = ui.post("/api/jobs", json=run_request(profile="ACME-WEB", env="browser", suite="suites/android.yaml"))
    assert result.status_code == 201, result.text
    assert browser().status_code == 204
    if during:
        complete(worker, installation, "stop", "stopped")
    assert browser().status_code == 204
    complete(worker, installation, "start", "ready")
    assert ui.put(URL, json={"action":"sleep"}).status_code == 409
    assert browser().json()["id"] == result.json()["id"]
    assert ui.put(URL, json={"action":"sleep"}).status_code == 409


def test_manual_stop_and_access(clients, session, web, installation):
    ui, worker, pulse = clients
    assert web().post(URL+"/pulse", headers={"X-Stand-Key":"a"*40},json={"wake":True}).status_code == 403
    viewer = user(web, session, "reader", "viewer")
    assert viewer.put(URL, json={"enabled":True}).status_code == 403
    assert ui.put(URL,json={"minutes":0}).status_code == 422
    assert ui.post(URL.removesuffix("energy")+"stop",json={"confirm":True}).status_code == 201
    complete(worker, installation, "stop", "stopped")
    assert pulse(wake=True) == "stopped"
    assert ui.post("/api/jobs",json=run_request()).status_code == 409
    assert len(session.scalars(select(Job)).all()) == 1


def test_wake_disabled(clients, installation):
    ui, worker, pulse = clients
    ui.put(URL, json={"wake_http":False, "wake_run":False})
    ui.put(URL, json={"action":"sleep"})
    assert pulse() == "sleeping"
    complete(worker, installation, "stop", "stopped")
    assert pulse(wake=True) == "asleep"
    assert ui.post("/api/jobs",json=run_request()).status_code == 409
