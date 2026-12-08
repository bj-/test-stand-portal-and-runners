"""Один реестр проектов и ссылки на документы без копирования Markdown."""
import json
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from portal import auth, managed_stands, project_workspace
from portal.db import get_session
from portal.main import api
from portal.models import Base, LoginSession, Project, ProjectDocument, ProjectStageDocument, User
from portal.registry import load_registry


@pytest.fixture
def session(tmp_path, monkeypatch):
    projects = tmp_path / "projects.yaml"
    projects.write_text("projects:\n  YAML:\n    title: YAML title\n    results: results\n    environments: [old]\n"
                        "    stands:\n      legacy:\n        environments: [old]\n        commands: {start: echo legacy}\n",
                        encoding="utf-8")
    monkeypatch.setenv("PORTAL_PROJECTS", str(projects))
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add_all([Project(code="ONE", title="One", configuration={}),
                    Project(code="TWO", title="Two", configuration={}),
                    Project(code="YAML", title="Indexed old title")])
        for role in auth.USER_ROLES:
            db.add(User(login=role, name=role, role=role, password_hash="unused"))
        db.flush()
        for role in auth.USER_ROLES:
            db.add(LoginSession(token_hash=auth.token_hash(role), login=role,
                                expires=auth.now() + timedelta(days=1)))
        db.commit()
        yield db
    engine.dispose()


@pytest.fixture
def client(session):
    # Отдельное приложение не зависит от момента подключения router в main.py.
    app = FastAPI()
    app.include_router(api)
    app.include_router(managed_stands.router)
    app.include_router(project_workspace.router)
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as client:
        client.cookies.set(auth.COOKIE, "admin")
        yield client


def document(client, code="ONE", **extra):
    response = client.post(f"/api/projects/{code}/documents", json={
        "title": "Document", "source_url": "https://example.invalid/spec", "markdown": "# Исходный документ", **extra})
    assert response.status_code == 201, response.text
    return response.json()


def stage_body(ids=(), **extra):
    return {"title": "Stage", "description": "Scope", "position": 0, "document_ids": list(ids), **extra}


def test_existing_post_and_list_keep_contract_and_store_description(client, session):
    for code, extra, description in [("NEW", {}, ""), ("DESCRIBED", {"description": "Описание"}, "Описание")]:
        response = client.post("/api/projects", json={"code": code, "title": code, "configuration": {}, **extra})
        assert response.status_code == 201, response.text
        assert response.json() == {"code": code, "title": code, "source": "database"}
        assert session.get(Project, code).description == description
        assert client.get(f"/api/projects/{code}").json() == {
            "code": code, "title": code, "description": description}
    assert client.post("/api/projects", json={"code": "YAML", "title": "Duplicate", "configuration": {}}).status_code == 409
    client.cookies.clear()
    response = client.get("/api/projects")
    assert response.status_code == 200
    assert all(set(item) == {"code", "title"} for item in response.json())


def test_yaml_override_changes_only_metadata_and_survives_index_title_refresh(client, session):
    before = load_registry(session).get("YAML")
    assert client.get("/api/projects/YAML").json() == {"code": "YAML", "title": "YAML title", "description": ""}
    response = client.patch("/api/projects/YAML", json={"title": "Custom title", "description": "Markdown **scope**"})
    assert response.status_code == 200, response.text
    assert response.json() == {"code": "YAML", "title": "Custom title", "description": "Markdown **scope**"}
    session.get(Project, "YAML").title = "Importer refreshed title"
    session.commit()
    after = load_registry(session).get("YAML")
    assert after.title == "Custom title"
    assert after.results == before.results and after.stands == before.stands
    assert after.environments == before.environments and after.source == "yaml"
    assert session.get(Project, "YAML").configuration is None
    assert {item["code"]: item["title"] for item in client.get("/api/projects").json()}["YAML"] == "Custom title"
    assert client.patch("/api/projects/YAML", json={"title": "New", "description": "", "code": "RENAMED"}).status_code == 422
    assert client.patch("/api/projects/YAML", json={"title": "New", "description": "", "configuration": {}}).status_code == 422


def test_yaml_read_does_not_create_database_row_and_write_keeps_configuration_empty(client, session):
    session.execute(text("DELETE FROM projects WHERE code='YAML'"))
    session.commit()
    for suffix in ("", "/documents", "/stages"):
        assert client.get("/api/projects/YAML" + suffix).status_code == 200
        assert session.get(Project, "YAML") is None
    document(client, "YAML")
    assert session.get(Project, "YAML").configuration is None
    assert client.get("/api/projects/YAML").json()["title"] == "YAML title"


def test_document_edit_stage_links_and_atomic_replacement(client, session):
    first, second = document(client), document(client, title="Second")
    response = client.post("/api/projects/ONE/stages", json=stage_body([second["id"], first["id"]]))
    assert response.status_code == 201, response.text
    stage = response.json()
    assert isinstance(stage["id"], str)
    assert stage == {"id": stage["id"], **stage_body([second["id"], first["id"]])}
    assert client.get("/api/projects/ONE/stages").json() == [stage]
    assert client.get(f"/api/projects/ONE/stages/{stage['id']}").json() == stage
    assert all(set(item) == {"id", "title", "source_url"} for item in client.get("/api/projects/ONE/documents").json())
    changed = {"title": "Updated", "source_url": "https://example.invalid/new", "markdown": "# New body"}
    assert client.put(f"/api/projects/ONE/documents/{first['id']}", json=changed).json() == {"id": first["id"], **changed}
    assert client.get(f"/api/projects/ONE/documents/{first['id']}").json()["markdown"] == "# New body"
    other = document(client, "TWO")
    endpoint = f"/api/projects/ONE/stages/{stage['id']}"
    assert client.put(endpoint, json=stage_body([first["id"], other["id"]], title="Rejected")).status_code == 422
    assert client.get(endpoint).json() == stage
    assert client.put(endpoint, json=stage_body([first["id"]])).json()["document_ids"] == [first["id"]]
    links = session.scalars(select(ProjectStageDocument).where(ProjectStageDocument.stage_id == stage["id"])).all()
    assert len(links) == 1 and links[0].document_id == first["id"]
    assert client.put(endpoint, json=stage_body()).json()["document_ids"] == []
    assert session.get(ProjectDocument, first["id"]).markdown == "# New body"
    assert client.get(f"/api/projects/TWO/documents/{first['id']}").status_code == 404
    assert client.get(f"/api/projects/TWO/stages/{stage['id']}").status_code == 404
    assert client.post("/api/projects/ONE/stages", json=stage_body([first["id"], first["id"]])).status_code == 422


def test_database_foreign_keys_reject_cross_project_links(client, session):
    first, other = document(client), document(client, "TWO")
    stage = client.post("/api/projects/ONE/stages", json=stage_body([first["id"]])).json()
    session.add(ProjectStageDocument(project="ONE", stage_id=stage["id"], document_id=other["id"], position=1))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
    assert client.get(f"/api/projects/ONE/stages/{stage['id']}").json()["document_ids"] == [first["id"]]


def test_stage_replacement_rolls_back_all_changes_after_database_conflict(client, session):
    first, second = document(client), document(client, title="Second")
    original = client.post("/api/projects/ONE/stages", json=stage_body([first["id"]])).json()

    def invalidate_pending_link(db, _context, _instances):
        for row in db.new:
            if isinstance(row, ProjectStageDocument):
                row.document_id = "missing-document"

    event.listen(session, "before_flush", invalidate_pending_link)
    try:
        response = client.put(f"/api/projects/ONE/stages/{original['id']}",
                              json=stage_body([second["id"]], title="Must roll back"))
        assert response.status_code == 409, response.text
    finally:
        event.remove(session, "before_flush", invalidate_pending_link)
    assert client.get(f"/api/projects/ONE/stages/{original['id']}").json() == original


def test_stages_sort_by_position_and_reuse_document_associations(client):
    doc = document(client)
    later = client.post("/api/projects/ONE/stages", json=stage_body([doc["id"]], position=2)).json()
    first = client.post("/api/projects/ONE/stages", json=stage_body([doc["id"]], position=0)).json()
    assert client.get("/api/projects/ONE/stages").json() == [first, later]


@pytest.mark.parametrize("role", [*auth.USER_ROLES, "guest", "agent", "llm", "updater"])
def test_role_boundaries_all_routes(client, session, role):
    doc = document(client)
    stage = client.post("/api/projects/ONE/stages", json=stage_body()).json()
    client.cookies.clear()
    headers = {}
    if role in auth.USER_ROLES:
        client.cookies.set(auth.COOKIE, role)
    elif role != "guest":
        token = auth.create_token(session, f"Token {role}", role)
        headers = {"Authorization": f"Bearer {token}"}
    expected_read = 200 if role in auth.USER_ROLES else 401 if role == "guest" else 403
    expected_write = 200 if role == "admin" else 401 if role == "guest" else 403
    for suffix in ("", "/documents", "/stages", f"/documents/{doc['id']}", f"/stages/{stage['id']}"):
        assert client.get("/api/projects/ONE" + suffix, headers=headers).status_code == expected_read
    mutations = [("patch", "", {"title": "Changed", "description": ""}),
                 ("post", "/documents", {key: doc[key] for key in ("title", "source_url", "markdown")}),
                 ("put", f"/documents/{doc['id']}", {key: doc[key] for key in ("title", "source_url", "markdown")}),
                 ("post", "/stages", stage_body()), ("put", f"/stages/{stage['id']}", stage_body())]
    for method, suffix, body in mutations:
        expected = 201 if role == "admin" and method == "post" else expected_write
        assert getattr(client, method)("/api/projects/ONE" + suffix, json=body, headers=headers).status_code == expected


@pytest.mark.parametrize("source_url", ["file:///private", "javascript:alert(1)", "ftp://example.invalid/a",
    "https://user:password@example.invalid/spec", "https://user@example.invalid", "https:///spec",
    "https://example.invalid:invalid/spec", "https://example.invalid/\ntext", "https://example.invalid\\path"])
def test_source_url_is_only_http_link_without_credentials(client, source_url):
    assert client.post("/api/projects/ONE/documents", json={
        "title": "Doc", "source_url": source_url, "markdown": "Body"}).status_code == 422


@pytest.mark.parametrize("extra", [{"title": " "}, {"title": "NUL\x00title"}, {"markdown": "NUL\x00body"},
                                  {"markdown": "\ud800"}, {"source_url": "https://example.invalid/\ud800"}])
def test_invalid_text_is_rejected_without_echoing_input(client, extra):
    body = {"title": "Doc", "source_url": "https://example.invalid/a", "markdown": "Body", **extra}
    response = client.post("/api/projects/ONE/documents", content=json.dumps(body), headers={"content-type": "application/json"})
    assert response.status_code == 422, response.text
    assert "input" not in response.json()["detail"][0]


def test_document_body_limits_and_unknown_project(client):
    assert client.post("/api/projects/ONE/documents", json={
        "title": "Doc", "source_url": "https://example.invalid/a", "markdown": "я" * (600 * 1024)}).status_code == 422
    assert client.patch("/api/projects/ONE", content=b" " * (project_workspace.MAX_BODY + 1),
                        headers={"content-type": "application/json"}).status_code == 413
    assert client.get("/api/projects/UNKNOWN/documents").status_code == 404
