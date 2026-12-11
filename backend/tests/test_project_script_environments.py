"""HTTP-контракт личных окружений: синтетическая SQLite и транспорт без сети."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from portal import project_scripts as scripts
from portal.auth import Principal, now, visitor
from portal.db import get_session
from portal.models import Base, Project, StandBuild, StandInstance, StandTemplate, User
from portal.permissions import RUN_CREATE, RUN_DESTRUCTIVE


BASE = "/api/projects/ACME/scripts/checks"
STATIC = "https://api.example.test/v1"
MANAGED = "https://stand.example.test/v1"
DENIED = (401, 403, 404, 409, 422)


@pytest.fixture
def env(tmp_path, monkeypatch):
    config = tmp_path / "projects.yaml"
    config.write_text(yaml.safe_dump({"projects": {code: {"title": code, "results": code.lower()}
                                                  for code in ("ACME", "OTHER")}}))
    root = tmp_path / "packages"
    monkeypatch.setenv("PORTAL_PROJECTS", str(config))
    monkeypatch.setenv("PORTAL_PROJECT_SCRIPTS", str(root))
    monkeypatch.setenv("PORTAL_ARTIFACTS", str(tmp_path / "artifacts"))
    app = FastAPI()
    app.include_router(scripts.router)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    calls = []

    def transport(method, url, headers, body, jar):
        calls.append((method, url, headers, body, jar))
        return {"status": 200, "ms": 1, "size": 2, "headers": [], "sentHeaders": [], "text": "ok"}

    monkeypatch.setattr(scripts, "_transport", transport)
    scripts._sessions.clear()
    with Session(engine, expire_on_commit=False) as db:
        db.add_all([Project(code=code, title=code) for code in ("ACME", "OTHER")])
        db.add_all([User(login=name, role=role, password_hash="synthetic-not-a-password")
                    for name, role in (("alice", "tester"), ("bob", "developer"), ("admin", "admin"))])
        db.commit()
        app.dependency_overrides[get_session] = lambda: db

        def identity(name="alice", role="tester", **kwargs):
            principal = Principal(name, role, is_browser=kwargs.pop("is_browser", True), **kwargs)
            app.dependency_overrides[visitor] = lambda: principal

        identity()
        with TestClient(app) as client:
            yield SimpleNamespace(client=client, root=root, db=db, identity=identity, calls=calls)
    scripts._sessions.clear()
    engine.dispose()


def package(env, *, targets=None, **extra):
    folder = env.root / "checks"
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"project": "ACME", "title": "Checks", "targets": targets if targets is not None else [
        {"base_url": STATIC, "allow_destructive": True, "routes": [
            {"method": "GET", "path": "/v1/items/{id}"},
            {"method": "POST", "path": "/v1/reset", "destructive": True},
            {"method": "DELETE", "path": "/v1/items/{id}"},
            {"method": "DELETE", "path": "/v1/fixtures/{id}", "destructive": False}]}], **extra}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "index.html").write_text("<!doctype html><title>Checks</title>", encoding="utf-8")


def managed_package(env, **extra):
    package(env, targets=[{"managed": {"template": "http", "binding": "baseUrl"},
                          "allow_destructive": True, "routes": [
                              {"method": "GET", "path": "/v1/items/{id}"},
                              {"method": "DELETE", "path": "/v1/items/{id}"}]}], **extra)


def stand(env, identifier="stand-one", *, project="ACME", owner="bob", url=MANAGED, **extra):
    if env.db.get(StandTemplate, (project, "http", "1")) is None:
        env.db.add(StandTemplate(project=project, key="http", version="1", title="HTTP", spec={}))
        env.db.commit()
    values = dict(id=identifier, project=project, name=identifier, template_key="http",
                  template_version="1", owner_login=owner, target_host="synthetic-host", profile="test",
                  status="ready", deployed_build_id=identifier + "-build")
    row = StandInstance(**(values | extra))
    env.db.add(row)
    env.db.commit()
    env.db.add(StandBuild(id=row.deployed_build_id, project=project, stand_id=identifier, template_key="http",
                          template_version="1", snapshot={}, status="done", result={"output_bindings": {"baseUrl": url}}))
    env.db.commit()
    return row


def body(*, title="Personal", urls=None, stand_id=None, data=None):
    return {"title": title, "target_urls": [STATIC] if urls is None else urls,
            "stand_id": stand_id, "data": {} if data is None else data}


def profile(env, **kwargs):
    response = env.client.post(BASE + "/environments", json=body(**kwargs))
    assert response.status_code == 201, response.text
    return response.json()


def session(env, **kwargs):
    response = env.client.post(BASE + "/sessions", json=kwargs)
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["schema_version"] == 1
    return BASE + "/sessions/" + value["id"], value


def send(env, endpoint, method="GET", url=STATIC + "/items/1", **extra):
    return env.client.post(endpoint + "/send", json={"method": method, "url": url, **extra})


def test_profile_crud_nested_data_and_catalog_contract(env):
    package(env)
    data = {"account": {"login": "synthetic", "flags": [True, None, {"n": 7}]}, "labels": ["a", "b"]}
    saved = profile(env, data=data)
    catalog = env.client.get(BASE + "/environments").json()
    assert catalog["destructive"] == "mixed" and catalog["can_manage"] is True
    assert catalog["targets"] == [{"url": STATIC}]
    assert catalog["destructive_targets"] == [STATIC]
    assert catalog["stands"] == []
    item = next(i for i in catalog["environments"] if i["id"] == saved["id"])
    assert item == {"id": saved["id"], **body(data=data), "available": True, "can_destructive": True, "reason": None}
    updated = env.client.put(BASE + "/environments/" + saved["id"], json=body(title="Edited", data={"nested": data}))
    assert updated.status_code == 200, updated.text
    endpoint, launched = session(env, environment_id=saved["id"], destructive=False)
    assert launched["environment"] == {"id": saved["id"], **body(title="Edited", data={"nested": data})}
    assert launched["destructive"] is False
    assert send(env, endpoint).status_code == 200
    deleted = env.client.delete(BASE + "/environments/" + saved["id"])
    assert deleted.status_code == 204 and deleted.content == b""
    assert env.client.get(BASE + "/environments").json()["environments"] == []


def test_profiles_are_private_to_browser_identity_and_scope(env):
    package(env)
    saved = profile(env, data={"private": "alice-only"})
    path = BASE + "/environments/" + saved["id"]
    env.identity("bob", "developer")
    assert env.client.get(BASE + "/environments").json()["environments"] == []
    assert env.client.put(path, json=body()).status_code == 404
    assert env.client.delete(path).status_code == 404
    assert env.client.post(BASE + "/sessions", json={"environment_id": saved["id"]}).status_code == 404
    env.identity("alice", "tester", is_browser=False)
    metadata = env.client.get(BASE + "/environments")
    assert metadata.status_code == 200
    assert metadata.json()["environments"] == [] and metadata.json()["stands"] == []
    assert metadata.json()["can_manage"] is False
    for response in (env.client.post(BASE + "/environments", json=body()),
                     env.client.put(path, json=body()), env.client.delete(path),
                     env.client.post(BASE + "/sessions", json={"environment_id": saved["id"]})):
        assert response.status_code in (401, 403), response.text
    env.identity()
    assert env.client.put(path.replace("ACME", "OTHER"), json=body()).status_code == 404
    assert env.calls == []


def test_viewer_and_guest_cannot_run_even_with_custom_permission(env):
    package(env)
    for guest in (False, True):
        env.identity("reader", "viewer", is_guest=guest, permissions=frozenset({RUN_CREATE, RUN_DESTRUCTIVE}))
        for response in (env.client.get(BASE + "/environments"), env.client.post(BASE + "/environments", json=body()),
                         env.client.post(BASE + "/sessions", json={})):
            assert response.status_code in (401, 403), response.text
    assert env.calls == []


def test_offline_profile_and_legacy_safe_session(env):
    package(env, targets=[])
    saved = profile(env, urls=[], data={"local": {"sample": [1, 2]}})
    _, selected = session(env, environment_id=saved["id"])
    assert selected["environment"]["target_urls"] == []
    endpoint, legacy = session(env)
    assert legacy["environment"] is None and legacy["destructive"] is False
    assert send(env, endpoint).status_code in DENIED
    assert env.calls == []


def test_arbitrary_urls_and_cross_project_stands_cannot_be_registered(env):
    managed_package(env)
    own = stand(env)
    foreign = stand(env, "foreign", project="OTHER", url="https://other.example.test/v1")
    for payload in (body(urls=["https://unregistered.example.test/v1"]),
                    body(urls=[MANAGED], stand_id=foreign.id),
                    body(urls=["https://unregistered.example.test/v1"], stand_id=own.id),
                    body(urls=[MANAGED, "https://unregistered.example.test/v1"], stand_id=own.id),
                    body(urls=[MANAGED])):
        response = env.client.post(BASE + "/environments", json=payload)
        assert response.status_code in DENIED, response.text
    assert env.calls == []


def test_managed_binding_catalog_and_owner_permission(env):
    managed_package(env)
    row = stand(env, status="limited")
    env.identity("alice", "developer", permissions=frozenset({RUN_CREATE, RUN_DESTRUCTIVE}))
    assert env.client.get(BASE + "/environments").json()["stands"][0]["destructive_targets"] == []
    nonowner = profile(env, urls=[MANAGED], stand_id=row.id)
    assert env.client.post(BASE + "/sessions", json={"environment_id": nonowner["id"], "destructive": True}).status_code in DENIED
    env.identity("bob", "developer")
    saved = profile(env, urls=[MANAGED], stand_id=row.id)
    catalog = env.client.get(BASE + "/environments").json()
    assert {"id": row.id, "title": row.name, "target_urls": [MANAGED],
            "destructive_targets": [MANAGED]} in catalog["stands"]
    assert catalog["environments"][0]["can_destructive"] is True
    endpoint, launched = session(env, environment_id=saved["id"], destructive=True)
    assert launched["environment"]["stand_id"] == row.id and launched["destructive"] is True
    assert send(env, endpoint, "DELETE", MANAGED + "/items/1").status_code == 200
    assert [(call[0], call[1]) for call in env.calls] == [("DELETE", MANAGED + "/items/1")]


def test_static_destructive_requires_profile_permission_and_target_opt_in(env):
    package(env)
    assert env.client.post(BASE + "/sessions", json={"destructive": True}).status_code in DENIED
    saved = profile(env)
    endpoint, _ = session(env, environment_id=saved["id"], destructive=True)
    assert send(env, endpoint, "POST", STATIC + "/reset").status_code == 200
    env.identity("alice", "tester", permissions=frozenset({RUN_CREATE}))
    assert env.client.post(BASE + "/sessions", json={"environment_id": saved["id"], "destructive": True}).status_code in DENIED
    env.identity("bob", "developer", permissions=frozenset({RUN_CREATE, RUN_DESTRUCTIVE}))
    assert env.client.get(BASE + "/environments").json()["destructive_targets"] == []
    other = profile(env)
    assert env.client.post(BASE + "/sessions", json={"environment_id": other["id"], "destructive": True}).status_code in DENIED
    env.identity()
    package(env, targets=[{"base_url": STATIC, "routes": [{"method": "DELETE", "path": "/v1/items/{id}"}]}])
    assert env.client.post(BASE + "/sessions", json={"environment_id": saved["id"], "destructive": True}).status_code in DENIED
    assert len(env.calls) == 1


def test_mixed_safe_mode_blocks_destructive_routes_and_send_cannot_opt_in(env):
    package(env)
    endpoint, _ = session(env)
    assert send(env, endpoint).status_code == 200
    assert send(env, endpoint, "DELETE", STATIC + "/fixtures/1").status_code == 200
    before = len(env.calls)
    for method, path in (("POST", "/reset"), ("DELETE", "/items/1")):
        assert send(env, endpoint, method, STATIC + path).status_code in DENIED
        assert send(env, endpoint, method, STATIC + path, destructive=True).status_code in DENIED
    assert len(env.calls) == before == 2


def test_only_destructive_package_requires_explicit_opt_in(env):
    package(env, destructive=True, targets=[{"base_url": STATIC, "allow_destructive": True,
                                            "routes": [{"method": "GET", "path": "/v1/items/{id}"}]}])
    assert env.client.get(BASE + "/environments").json()["destructive"] == "only"
    assert env.client.post(BASE + "/sessions", json={}).status_code in DENIED
    saved = profile(env)
    assert env.client.post(BASE + "/sessions", json={"environment_id": saved["id"], "destructive": False}).status_code in DENIED
    endpoint, _ = session(env, environment_id=saved["id"], destructive=True)
    assert send(env, endpoint).status_code == 200
    package(env, targets=[{"base_url": STATIC, "allow_destructive": True,
                           "routes": [{"method": "POST", "path": "/v1/reset", "destructive": True}]}])
    assert send(env, endpoint).status_code in DENIED
    assert env.client.get(BASE + "/environments").json()["destructive"] == "mixed"
    safe_endpoint, _ = session(env)
    assert send(env, safe_endpoint, "POST", STATIC + "/reset").status_code in DENIED


def test_open_session_revalidates_profile_revision_deletion_and_user_permission(env):
    package(env)
    saved = profile(env)
    endpoint, _ = session(env, environment_id=saved["id"], destructive=True)
    env.identity("alice", "tester", permissions=frozenset({RUN_CREATE}))
    assert send(env, endpoint, "POST", STATIC + "/reset").status_code in DENIED
    env.identity()
    endpoint, _ = session(env, environment_id=saved["id"])
    response = env.client.put(BASE + "/environments/" + saved["id"], json=body(data={"revision": 2}))
    assert response.status_code == 200
    assert send(env, endpoint).status_code in DENIED
    endpoint, _ = session(env, environment_id=saved["id"])
    assert env.client.delete(BASE + "/environments/" + saved["id"]).status_code == 204
    assert send(env, endpoint).status_code in DENIED
    assert env.calls == []


def test_stand_state_build_and_binding_are_rechecked_before_transport(env):
    managed_package(env)
    row = stand(env)
    saved = profile(env, urls=[MANAGED], stand_id=row.id)
    original_build = row.deployed_build_id
    for field, value in (("paused", True), ("status", "stopped"), ("deleted_at", now()),
                         ("deployed_build_id", "replacement-build")):
        endpoint, _ = session(env, environment_id=saved["id"])
        previous = getattr(row, field)
        setattr(row, field, value)
        env.db.commit()
        assert send(env, endpoint, url=MANAGED + "/items/1").status_code in DENIED
        assert env.client.post(BASE + "/sessions", json={"environment_id": saved["id"]}).status_code in DENIED
        setattr(row, field, previous)
        env.db.commit()
    endpoint, _ = session(env, environment_id=saved["id"])
    build = env.db.get(StandBuild, original_build)
    build.result = {"output_bindings": {"baseUrl": "https://changed.example.test/v1"}}
    env.db.commit()
    assert send(env, endpoint, url=MANAGED + "/items/1").status_code in DENIED
    build.result = {"output_bindings": {"baseUrl": MANAGED}}
    env.db.commit()
    row.mode, row.created, row.expires = "ephemeral", now() - timedelta(days=2), now() - timedelta(days=1)
    env.db.commit()
    assert env.client.post(BASE + "/sessions", json={"environment_id": saved["id"]}).status_code in DENIED
    assert env.calls == []
