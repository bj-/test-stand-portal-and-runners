"""Host identity, lifecycle reconciliation, bounded snapshots and restricted metrics."""
from datetime import UTC, datetime, timedelta
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from portal import auth, infrastructure
from portal.models import Job
from portal.db import get_session
from portal.main import app
from portal.models import (ApiToken, Base, InfrastructureBinding, InfrastructureResourceOwner,
                           InfrastructureSnapshot, LoginSession, Project, StandBuild, StandInstance,
                           StandTemplate, User)


@pytest.fixture
def session(monkeypatch):
    monkeypatch.delenv("PORTAL_STAND_HOSTS", raising=False)
    monkeypatch.delenv("PORTAL_METRICS_TOKEN", raising=False)
    monkeypatch.delenv("PORTAL_GRAFANA_URL", raising=False)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def fk(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add(Project(code="ONE", title="ONE"))
        for role in ("admin", "tester", "viewer"):
            db.add(User(login=role, role=role, password_hash="unused"))
        db.commit()
        db.add(StandTemplate(project="ONE", key="http", version="1", title="HTTP", spec={}))
        for role in ("admin", "tester", "viewer"):
            db.add(LoginSession(token_hash=auth.token_hash(role), login=role, expires=auth.now() + timedelta(days=1)))
        db.commit()
        db.add(StandInstance(id="stand-one", project="ONE", name="Stand", template_key="http", template_version="1",
            owner_login="admin", target_host="local", profile="small", status="ready"))
        db.commit()
        db.add(StandBuild(id="build-one", project="ONE", stand_id="stand-one", template_key="http", template_version="1",
            snapshot={}, status="done"))
        secret = auth.create_token(db, "agent", "agent")
        db.get(ApiToken, auth.token_hash(secret)).stand_host = "local"
        db.commit()
        db.info["secret"] = secret
        yield db
    engine.dispose()


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    # No lifespan: these unit tests must not run expiry workers against the installation.
    client = TestClient(app, raise_server_exceptions=True)
    try:
        yield client
    finally:
        client.close()
        app.dependency_overrides.clear()


def payload(**changes):
    return {"host_id": "local", "observed_at": auth.now().replace(tzinfo=UTC).isoformat(), "complete": True,
        "cpu_percent": 20.0, "memory_used_bytes": 100, "memory_total_bytes": 200,
        "disk_free_bytes": 300, "disk_total_bytes": 400, "resources": [resource()],
        "bindings": [{"stand_id": "stand-one", "compose_project": "demo", "build_id": "build-one"}], **changes}


def resource(**changes):
    return {"kind": "container", "id": "container-one", "name": "api", "compose_project": "demo",
        "state": "running", "size_bytes": 42, "in_use": False, "cpu_percent": 150.0,
        "memory_used_bytes": 12, **changes}


def ingest(client, session, data=None):
    client.cookies.clear()
    client.headers["Authorization"] = "Bearer " + session.info["secret"]
    return client.post("/api/agent/infrastructure", json=data or payload())


def view(client, role="admin", *, summary=False):
    client.headers.pop("Authorization", None)
    client.cookies.set(auth.COOKIE, role)
    return client.get("/api/infrastructure" + ("/summary" if summary else ""))


def test_claim_and_monitor_are_distinct_even_with_one_credential(client, session, monkeypatch, tmp_path):
    monkeypatch.setenv("PORTAL_UPDATE_DIR", str(tmp_path))
    (tmp_path / "agent-monitors.json").write_text(json.dumps([
        dict(host="local", id="stands", name="Worker", token_name="agent"),
        dict(host="local", id="docker", name="Docker", source="docker"),
        dict(host="local", id="updater", name="Updater", source="updater"),
        dict(host="local", id="qa", name="QA", token_name="not-started", optional=True),
    ]))
    (tmp_path / "updater-heartbeat.json").write_text(json.dumps(
        dict(at=datetime.now(UTC).isoformat(), version="0.6.0")))
    assert ingest(client, session, payload(version="0.2.0")).status_code == 204
    assert session.get(ApiToken, auth.token_hash(session.info["secret"])).last_seen is None
    rows = view(client, summary=True).json()["hosts"][0]["agents"]
    assert [a["state"] for a in rows] == ["offline", "idle", "idle", "disabled"]
    assert [a["version"] for a in rows] == [None, "0.2.0", "0.6.0", None]
    client.cookies.clear()
    client.headers["Authorization"] = "Bearer " + session.info["secret"]
    claim = {"capabilities": ["stand-host"], "host_id": "spoofed", "version": "0.5.0"}
    assert client.post("/api/agent/claim", json=claim).status_code == 204
    token = session.get(ApiToken, auth.token_hash(session.info["secret"]))
    assert token.last_claim and token.claim_host is None
    assert view(client).json()["hosts"][0]["agents"][0]["state"] == "idle"
    token.last_claim = auth.now() - timedelta(seconds=60)
    session.commit()
    assert view(client).json()["hosts"][0]["agents"][0]["state"] == "stale"
    token.last_claim = auth.now() - timedelta(minutes=3)
    session.commit()
    assert ingest(client, session).status_code == 204
    assert view(client).json()["hosts"][0]["agents"][0]["state"] == "offline"
    text = metrics_text(client, monkeypatch)
    assert 'portal_agent_up{host="local",agent="stands"} 0' in text
    assert 'portal_agent_up{host="local",agent="docker"} 1' in text
    assert 'agent="qa"' not in text and "not-started" not in text


def test_busy_job_heartbeat_and_guest_projection(client, session, monkeypatch, tmp_path):
    monkeypatch.setenv("PORTAL_UPDATE_DIR", str(tmp_path))
    token = session.get(ApiToken, auth.token_hash(session.info["secret"]))
    token.name = "private-agent-identity"
    token.last_claim = auth.now() - timedelta(hours=1)
    token.claim_capabilities = ["newman"]
    job = Job(project="ONE", target="dev", title="private-task", created_by="admin", created=auth.now(),
              kind="run", status="running", agent=token.name, started=auth.now(), heartbeat=auth.now(), spec={})
    session.add(job)
    session.commit()
    response = view(client, summary=True)
    guest = response.json()["hosts"][0]["agents"][0]
    assert guest["state"] == "busy" and guest["running_count"] == 1
    assert guest["running_jobs"] == [] and guest["started_at"] is None
    assert token.name not in response.text and job.title not in response.text
    admin = view(client).json()["hosts"][0]["agents"][0]
    assert admin["running_jobs"] == [job.id] and admin["started_at"] is not None
    job.heartbeat = auth.now() - timedelta(seconds=100)
    session.commit()
    assert view(client).json()["hosts"][0]["agents"][0]["state"] == "offline"
    assert job.status == "running"


def test_roles_summary_and_no_observation(client, session, monkeypatch):
    assert view(client, "viewer").status_code == 403
    assert view(client, "tester").status_code == 403
    assert view(client, "viewer", summary=True).json()["hosts"] == []
    assert view(client).json()["hosts"][0]["host_id"] == "local"
    monkeypatch.setenv("PORTAL_GRAFANA_URL", "https://grafana.example.test")
    for role in ("admin", "viewer", "tester"):
        host = view(client, role, summary=True).json()["hosts"][0]
        assert host["host_id"] == "local" and host["stale"] and not host["complete"]
        assert host["candidate_count"] is None and "resources" not in host
    client.cookies.clear()
    assert client.get("/api/infrastructure/summary").status_code == 200
    assert client.get("/api/infrastructure").status_code == 401


def test_ingestion_is_host_bound_and_private(client, session):
    assert ingest(client, session, payload(host_id="other")).status_code == 403
    token = session.get(ApiToken, auth.token_hash(session.info["secret"]))
    token.stand_host = None
    session.commit()
    assert ingest(client, session).status_code == 403
    token.stand_host, token.active = "local", False
    session.commit()
    assert ingest(client, session).status_code == 401
    client.headers.clear()
    client.cookies.set(auth.COOKIE, "admin")
    assert client.post("/api/agent/infrastructure", json=payload()).status_code == 403
    assert session.scalar(select(func.count()).select_from(InfrastructureSnapshot)) == 0


def test_normal_stopped_paused_deleted_and_unknown_resources(client, session):
    stand = session.get(StandInstance, "stand-one")
    stand.status = "stopped"
    session.commit()
    resources = [resource(), resource(id="stopped", state="exited"), resource(id="data", kind="volume"),
                 resource(id="outside", compose_project="external")]
    assert ingest(client, session, payload(resources=resources)).status_code == 204
    host = view(client).json()["hosts"][0]
    assert [r["classification"] for r in host["resources"]] == ["mismatch", "normal", "normal", "unknown"]
    assert host["candidate_count"] == 1 and host["reclaimable_bytes"] == 42
    stand.status, stand.paused = "ready", True
    session.commit()
    assert ingest(client, session, payload(resources=[resource(state="paused")])).status_code == 204
    assert view(client).json()["hosts"][0]["resources"][0]["classification"] == "normal"
    stand.deleted_at = auth.now()
    session.commit()
    assert ingest(client, session, payload(resources=resources[:3])).status_code == 204
    host = view(client).json()["hosts"][0]
    assert host["candidate_count"] == 3 and host["reclaimable_bytes"] == 126
    assert all(r["stand_id"] == stand.id for r in host["resources"])


def test_lifecycle_newer_than_snapshot_is_not_a_residual(client, session):
    stand = session.get(StandInstance, "stand-one")
    observed = auth.now() - timedelta(seconds=10)
    assert ingest(client, session, payload(observed_at=observed.replace(tzinfo=UTC).isoformat())).status_code == 204
    stand.deleted_at = auth.now()
    session.commit()
    host = view(client).json()["hosts"][0]
    assert host["candidate_count"] == 0


def test_partial_preserves_success_and_storage_is_bounded(client, session):
    good = payload()
    assert ingest(client, session, good).status_code == 204
    for _ in range(4):
        assert ingest(client, session, payload(complete=False, resources=[], cpu_percent=None)).status_code == 204
    host = view(client).json()["hosts"][0]
    assert host["stale"] and not host["complete"]
    assert host["observed_at"] == good["observed_at"] and host["cpu_percent"] == 20
    assert len(host["resources"]) == 1
    assert session.scalar(select(func.count()).select_from(InfrastructureSnapshot)) == 1
    assert session.scalar(select(func.count()).select_from(InfrastructureBinding)) == 1
    assert session.scalar(select(func.count()).select_from(InfrastructureResourceOwner)) == 1


def test_first_partial_never_claims_no_residuals(client, session):
    assert ingest(client, session, payload(complete=False, resources=[])).status_code == 204
    host = view(client).json()["hosts"][0]
    assert host["stale"] and host["candidate_count"] is None and host["reclaimable_bytes"] is None


def test_binding_validation_and_older_installation_metadata(client, session):
    data = payload(bindings=[{"stand_id": "old-installation", "compose_project": "legacy"}])
    assert ingest(client, session, data).status_code == 204
    assert view(client).json()["hosts"][0]["resources"][0]["classification"] == "unknown"
    stand = session.get(StandInstance, "stand-one")
    stand.target_host = "other"
    session.commit()
    assert ingest(client, session).status_code == 403
    stand.target_host = "local"
    session.commit()
    assert ingest(client, session, payload(bindings=[{"stand_id": stand.id, "compose_project": "demo", "build_id": "bad"}])).status_code == 422


def test_compose_name_reuse_keeps_original_resource_owner(client, session):
    assert ingest(client, session).status_code == 204
    first = session.get(StandInstance, "stand-one")
    first.deleted_at = auth.now()
    session.commit()
    session.add(StandInstance(id="stand-two", project="ONE", name="Stand", template_key="http", template_version="1",
        owner_login="admin", target_host="local", profile="small", status="ready"))
    session.commit()
    data = payload(bindings=[{"stand_id": "stand-two", "compose_project": "demo"}],
                   resources=[resource(), resource(id="new-container")])
    assert ingest(client, session, data).status_code == 204
    host = view(client).json()["hosts"][0]
    assert [(r["stand_id"], r["classification"]) for r in host["resources"]] == [
        ("stand-one", "candidate"), ("stand-two", "normal")]
    history = session.scalars(select(InfrastructureBinding).order_by(InfrastructureBinding.id)).all()
    assert len(history) == 2 and history[0].valid_until == history[1].valid_from


@pytest.mark.parametrize("compose_project, expected", [("replacement", "normal"), ("demo", "unknown")])
def test_volume_name_reuse_checks_immutable_compose_labels(client, session, compose_project, expected):
    assert ingest(client, session, payload(resources=[resource(kind="volume", id="shared-name")])).status_code == 204
    first = session.get(StandInstance, "stand-one")
    first.deleted_at = auth.now()
    session.commit()
    session.add(StandInstance(id="stand-two", project="ONE", name="Stand", template_key="http", template_version="1",
        owner_login="admin", target_host="local", profile="small", status="ready"))
    session.commit()
    data = payload(bindings=[{"stand_id": "stand-two", "compose_project": compose_project}],
                   resources=[resource(kind="volume", id="shared-name", compose_project=compose_project)])
    assert ingest(client, session, data).status_code == 204
    result = view(client).json()["hosts"][0]["resources"][0]
    assert result["classification"] == expected
    assert result["stand_id"] == ("stand-two" if expected == "normal" else None)


def test_binding_without_build_id_preserves_deployed_build(client, session):
    session.get(StandInstance, "stand-one").deployed_build_id = "build-one"
    session.commit()
    assert ingest(client, session, payload(bindings=[{"stand_id": "stand-one", "compose_project": "demo"}])).status_code == 204
    assert session.scalar(select(InfrastructureBinding)).build_id == "build-one"


def test_complete_absence_expires_resource_identity_but_preserves_binding_history(client, session):
    assert ingest(client, session, payload(resources=[resource(kind="volume", id="volume")])).status_code == 204
    assert ingest(client, session, payload(complete=False, resources=[])).status_code == 204
    assert session.scalar(select(func.count()).select_from(InfrastructureResourceOwner)) == 1
    assert ingest(client, session, payload(resources=[])).status_code == 204
    assert session.scalar(select(func.count()).select_from(InfrastructureResourceOwner)) == 0
    assert session.scalar(select(func.count()).select_from(InfrastructureBinding)) == 1


@pytest.mark.parametrize("extra", [{"kind": "image"}, {"in_use": True}, {"in_use": None}, {"size_bytes": None}])
def test_reclaim_estimate_is_unknown_for_shared_or_unmeasured_resources(client, session, extra):
    session.get(StandInstance, "stand-one").deleted_at = auth.now()
    session.commit()
    assert ingest(client, session, payload(resources=[resource(**extra)])).status_code == 204
    host = view(client).json()["hosts"][0]
    assert host["candidate_count"] == 1 and host["reclaimable_bytes"] is None


@pytest.mark.parametrize("changes", [
    {"cpu_percent": -1}, {"cpu_percent": 101}, {"memory_used_bytes": -1}, {"disk_free_bytes": True},
    {"memory_used_bytes": 201}, {"observed_at": "2026-12-14T10:00:00"},
    {"observed_at": "2026-12-14T10:00:00+03:00"}, {"unexpected": 1},
    {"resources": [resource(), resource()]}, {"resources": [resource(name="x" * 513)]},
])
def test_invalid_payload(client, session, changes):
    assert ingest(client, session, payload(**changes)).status_code == 422


def test_future_old_duplicate_and_oversized_snapshots(client, session):
    data = payload()
    assert ingest(client, session, data).status_code == 204
    assert ingest(client, session, data).status_code == 204
    assert ingest(client, session, payload(observed_at=(auth.now() - timedelta(minutes=2)).replace(tzinfo=UTC).isoformat())).status_code == 409
    assert ingest(client, session, payload(observed_at=(auth.now() + timedelta(minutes=2)).replace(tzinfo=UTC).isoformat())).status_code == 422
    result = client.post("/api/agent/infrastructure", content=b" " * (infrastructure.MAX_PAYLOAD + 1),
                         headers={"Content-Type": "application/json"})
    assert result.status_code == 413


def test_metrics_require_separate_token_and_omit_stale_values(client, session, monkeypatch):
    assert ingest(client, session).status_code == 204
    endpoint = "/api/infrastructure/metrics"
    assert client.get(endpoint).status_code == 403
    monkeypatch.setenv("PORTAL_METRICS_TOKEN", "metrics-test-secret")
    assert client.get(endpoint).status_code == 403
    client.headers["Authorization"] = "Bearer metrics-test-secret"
    response = client.get(endpoint)
    assert response.status_code == 200
    assert 'portal_host_cpu_percent{host="local"} 20.0' in response.text
    assert 'portal_host_snapshot_complete{host="local"} 1' in response.text
    assert 'portal_container_cpu_percent{host="local",container="container-one",compose_project="demo",stand_id="stand-one"} 150.0' in response.text
    assert "stand_name" not in response.text and 'project="ONE"' not in response.text
    snapshot = session.get(InfrastructureSnapshot, "local")
    snapshot.last_success = {**snapshot.last_success, "observed_at": (auth.now() - timedelta(minutes=2)).replace(tzinfo=UTC).isoformat()}
    session.commit()
    response = client.get(endpoint)
    assert 'portal_host_snapshot_complete{host="local"} 0' in response.text
    assert 'portal_host_snapshot_timestamp_seconds{host="local"}' in response.text
    assert 'portal_host_cpu_percent{' not in response.text and 'portal_container_cpu_percent{' not in response.text


def test_metrics_labels_escape_and_graph_url_validation(client, session, monkeypatch):
    assert infrastructure._labels(host='x"\\\ny') == '{host="x\\"\\\\\\ny"}'
    assert ingest(client, session).status_code == 204
    for value, expected in [("https://grafana.example.test/", "https://grafana.example.test"),
                            ("https://grafana.example.test/monitor/grafana/", "https://grafana.example.test/monitor/grafana"),
                            ("https://u:password@example.test", None), ("javascript:alert(1)", None),
                            ("https://grafana.example.test/a/../private", None),
                            ("https://grafana.example.test/a/%2e%2e/private", None),
                            ("https://grafana.example.test/a//private", None),
                            ("https://grafana.example.test/private?token=x", None)]:
        monkeypatch.setenv("PORTAL_GRAFANA_URL", value)
        assert view(client, summary=True).json()["grafana_url"] == expected


def cache_payload(**changes):
    return payload(build_cache_bytes=1000, build_cache_reclaimable_bytes=600,
                   build_cache_observed_at=auth.now().replace(tzinfo=UTC).isoformat(), **changes)


def metrics_text(client, monkeypatch):
    monkeypatch.setenv("PORTAL_METRICS_TOKEN", "metrics-test-secret")
    client.headers["Authorization"] = "Bearer metrics-test-secret"
    response = client.get("/api/infrastructure/metrics")
    assert response.status_code == 200, response.text
    return response.text


def test_build_cache_roundtrip_both_views_metrics_and_no_residual_total(client, session, monkeypatch):
    data = cache_payload(resources=[])
    assert ingest(client, session, data).status_code == 204
    for summary in (False, True):
        host = view(client, summary=summary).json()["hosts"][0]
        assert host["build_cache_bytes"] == 1000 and host["build_cache_reclaimable_bytes"] == 600
        assert host["build_cache_observed_at"] == data["build_cache_observed_at"]
        assert host["candidate_count"] == 0 and host["reclaimable_bytes"] == 0
    text = metrics_text(client, monkeypatch)
    assert 'portal_docker_build_cache_bytes{host="local"} 1000' in text
    assert 'portal_docker_build_cache_reclaimable_bytes{host="local"} 600' in text
    assert 'portal_docker_candidates{host="local"} 0' in text
    assert 'portal_docker_reclaimable_bytes{host="local"} 0' in text


def test_build_cache_expiration_keeps_observation_and_omits_numeric_samples(client, session, monkeypatch):
    data = cache_payload()
    assert ingest(client, session, data).status_code == 204
    measured = datetime.fromisoformat(data["build_cache_observed_at"]).replace(tzinfo=None)
    monkeypatch.setattr(infrastructure, "now", lambda: measured + timedelta(minutes=10))
    assert view(client, summary=True).json()["hosts"][0]["build_cache_bytes"] == 1000
    monkeypatch.setattr(infrastructure, "now", lambda: measured + timedelta(minutes=10, microseconds=1))
    for summary in (False, True):
        host = view(client, summary=summary).json()["hosts"][0]
        assert host["build_cache_bytes"] is None and host["build_cache_reclaimable_bytes"] is None
        assert host["build_cache_observed_at"] == data["build_cache_observed_at"]
    text = metrics_text(client, monkeypatch)
    assert "# TYPE portal_docker_build_cache_bytes gauge" in text
    assert "portal_docker_build_cache_bytes{" not in text
    assert "portal_docker_build_cache_reclaimable_bytes{" not in text


def test_cache_freshness_is_independent_of_docker_snapshot(client, session, monkeypatch):
    data = cache_payload(observed_at=(auth.now() - timedelta(minutes=2)).replace(tzinfo=UTC).isoformat())
    assert ingest(client, session, data).status_code == 204
    host = view(client, summary=True).json()["hosts"][0]
    assert host["stale"] and host["build_cache_bytes"] == 1000
    text = metrics_text(client, monkeypatch)
    assert 'portal_docker_build_cache_bytes{host="local"} 1000' in text
    assert 'portal_host_cpu_percent{' not in text


def test_cache_update_on_partial_snapshot_does_not_replace_complete_docker_data(client, session, monkeypatch):
    assert ingest(client, session).status_code == 204
    data = cache_payload(complete=False, resources=[])
    assert ingest(client, session, data).status_code == 204
    host = view(client, summary=True).json()["hosts"][0]
    assert host["stale"] and not host["complete"]
    assert host["candidate_count"] == 0 and host["build_cache_bytes"] == 1000
    text = metrics_text(client, monkeypatch)
    assert 'portal_docker_build_cache_reclaimable_bytes{host="local"} 600' in text
    assert "portal_docker_candidates{" not in text


def test_missing_cache_measurement_preserves_last_cache_until_expiration(client, session):
    data = cache_payload()
    assert ingest(client, session, data).status_code == 204
    assert ingest(client, session, payload(complete=False, resources=[])).status_code == 204
    assert ingest(client, session, payload()).status_code == 204
    host = view(client, summary=True).json()["hosts"][0]
    assert host["build_cache_bytes"] == 1000 and host["build_cache_observed_at"] == data["build_cache_observed_at"]


def test_older_cache_measurement_does_not_overwrite_newer_cache(client, session):
    data = cache_payload()
    assert ingest(client, session, data).status_code == 204
    older_cache = (auth.now() - timedelta(minutes=1)).replace(tzinfo=UTC).isoformat()
    assert ingest(client, session, payload(build_cache_bytes=2000, build_cache_reclaimable_bytes=1000,
                                         build_cache_observed_at=older_cache)).status_code == 204
    host = view(client, summary=True).json()["hosts"][0]
    assert host["build_cache_bytes"] == 1000 and host["build_cache_observed_at"] == data["build_cache_observed_at"]


def test_zero_cache_is_measured_and_not_missing(client, session, monkeypatch):
    data = payload(build_cache_bytes=0, build_cache_reclaimable_bytes=0,
                   build_cache_observed_at=auth.now().replace(tzinfo=UTC).isoformat())
    assert ingest(client, session, data).status_code == 204
    host = view(client, summary=True).json()["hosts"][0]
    assert host["build_cache_bytes"] == 0 and host["build_cache_reclaimable_bytes"] == 0
    assert 'portal_docker_build_cache_bytes{host="local"} 0' in metrics_text(client, monkeypatch)


@pytest.mark.parametrize("changes", [
    {"build_cache_bytes": -1}, {"build_cache_bytes": True}, {"build_cache_reclaimable_bytes": 1001},
    {"build_cache_observed_at": None}, {"build_cache_observed_at": "2026-12-14T10:00:00"},
    {"build_cache_observed_at": "2026-12-14T10:00:00+03:00"},
])
def test_invalid_build_cache_measurement(client, session, changes):
    data = cache_payload()
    data.update(changes)
    assert ingest(client, session, data).status_code == 422


def test_future_cache_measurement_rejected(client, session):
    data = cache_payload()
    data["build_cache_observed_at"] = (auth.now() + timedelta(minutes=1)).replace(tzinfo=UTC).isoformat()
    assert ingest(client, session, data).status_code == 422
