"""Git catalog API, metadata references and compatibility with manual documents."""
import threading
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from portal import auth, project_workspace
from portal.config import ProjectConfig
from portal.db import get_session
from portal.models import Base, Project, ProjectDocument, ProjectStageDocument, User
from portal.registry import load_registry
from portal.repository_documents import RepositoryDocumentsError
from test_project_workspace import client, document, session, stage_body  # noqa: F401 - pytest fixtures


@dataclass
class CatalogDocument:
    id: str
    title: str = "Repository spec"
    source_url: str = "https://example.invalid/spec"
    available: bool = True
    body: str = "# Current Git spec"

    def public(self):
        return {"id": self.id, "title": self.title, "source_url": self.source_url,
                "origin": "repository", "source_id": "source-1", "kind": "requirements",
                "version": "1", "status": "active", "path": "docs/spec.md", "commit": "a" * 40,
                "available": self.available}

    def markdown(self):
        return self.body if self.available else ""


@pytest.fixture
def catalog(session, tmp_path, monkeypatch):
    for code in ("ONE", "TWO"):
        session.get(Project, code).configuration = {
            "tests": str(tmp_path / code), "documents_index": "docs/sources/sources.yaml"}
    session.commit()
    documents = {"ONE": {"git-" + "1" * 32: CatalogDocument("git-" + "1" * 32)},
                 "TWO": {"git-" + "2" * 32: CatalogDocument("git-" + "2" * 32)}}
    monkeypatch.setattr(project_workspace, "repository_documents", lambda project: documents[project.code])
    return documents


def test_git_documents_are_opt_in_read_only_and_reads_never_insert_refs(client, session, catalog):
    doc = next(iter(catalog["ONE"].values()))
    assert client.get("/api/projects/ONE").json()["documents_origin"] == "repository"
    assert "documents_origin" not in client.get("/api/projects/YAML").json()
    assert client.get("/api/projects/ONE/documents").json() == [doc.public()]
    assert client.get(f"/api/projects/ONE/documents/{doc.id}").json() == {**doc.public(), "markdown": doc.body}
    assert session.scalar(select(func.count()).select_from(ProjectDocument)) == 0
    payload = {"title": "Manual", "source_url": "https://example.invalid/a", "markdown": "Manual body"}
    assert client.post("/api/projects/ONE/documents", json=payload).status_code == 409
    assert client.put(f"/api/projects/ONE/documents/{doc.id}", json=payload).status_code == 409
    assert client.get(f"/api/projects/TWO/documents/{doc.id}").status_code == 404
    assert session.scalar(select(func.count()).select_from(ProjectDocument)) == 0


def test_existing_manual_documents_survive_opt_in_as_read_only(client, session, catalog):
    row = ProjectDocument(id="old-manual", project="ONE", title="Manual", source_url="https://example.invalid/manual",
                          markdown="Kept manual content")
    session.add(row)
    session.commit()
    manual = next(item for item in client.get("/api/projects/ONE/documents").json() if item["id"] == row.id)
    assert manual == {"id": row.id, "title": row.title, "source_url": row.source_url, "origin": "manual"}
    assert client.get(f"/api/projects/ONE/documents/{row.id}").json()["markdown"] == row.markdown
    response = client.put(f"/api/projects/ONE/documents/{row.id}", json={
        "title": "Edited", "source_url": row.source_url, "markdown": "Updated manual"})
    assert response.status_code == 409, response.text
    assert session.get(ProjectDocument, row.id).markdown == "Kept manual content"


def test_git_stage_references_store_no_markdown_and_follow_catalog_updates(client, session, catalog):
    doc = next(iter(catalog["ONE"].values()))
    response = client.post("/api/projects/ONE/stages", json=stage_body([doc.id]))
    assert response.status_code == 201, response.text
    stage = response.json()
    reference = session.get(ProjectDocument, doc.id)
    assert reference.markdown == "" and reference.title == doc.title and reference.source_url == doc.source_url
    doc.body, doc.title = "# Changed in Git", "New title"
    detail = client.get(f"/api/projects/ONE/documents/{doc.id}").json()
    assert detail["markdown"] == doc.body and detail["title"] == doc.title
    assert session.get(ProjectDocument, doc.id).markdown == ""
    assert client.get(f"/api/projects/ONE/stages/{stage['id']}").json()["document_ids"] == [doc.id]
    other = next(iter(catalog["TWO"].values()))
    assert client.put(f"/api/projects/ONE/stages/{stage['id']}", json=stage_body([other.id])).status_code == 422
    assert client.get(f"/api/projects/ONE/stages/{stage['id']}").json() == stage


def test_removed_repository_document_keeps_unavailable_reference_without_new_bindings(client, session, catalog):
    doc = next(iter(catalog["ONE"].values()))
    stage = client.post("/api/projects/ONE/stages", json=stage_body([doc.id])).json()
    catalog["ONE"].clear()
    listed = client.get("/api/projects/ONE/documents").json()
    assert len(listed) == 1 and listed[0]["id"] == doc.id and listed[0]["available"] is False
    assert listed[0]["origin"] == "repository" and listed[0]["title"] == doc.title
    assert client.get(f"/api/projects/ONE/documents/{doc.id}").json()["markdown"] == ""
    assert client.put(f"/api/projects/ONE/stages/{stage['id']}", json=stage_body([doc.id], title="Updated")).status_code == 200
    assert client.post("/api/projects/ONE/stages", json=stage_body([doc.id])).status_code == 422
    assert session.get(ProjectDocument, doc.id).markdown == ""
    assert client.put(f"/api/projects/ONE/stages/{stage['id']}", json=stage_body()).status_code == 200
    assert client.put(f"/api/projects/ONE/stages/{stage['id']}", json=stage_body([doc.id])).status_code == 422


def test_existing_reference_can_be_retained_while_repository_is_offline(client, catalog, monkeypatch):
    doc = next(iter(catalog["ONE"].values()))
    stage = client.post("/api/projects/ONE/stages", json=stage_body([doc.id])).json()

    def unavailable(_project):
        raise RepositoryDocumentsError()

    monkeypatch.setattr(project_workspace, "repository_documents", unavailable)
    assert client.put(f"/api/projects/ONE/stages/{stage['id']}", json=stage_body([doc.id], title="Edited")).status_code == 200


def test_failed_stage_creation_rolls_back_new_repository_reference(client, session, catalog):
    doc = next(iter(catalog["ONE"].values()))

    def invalidate_pending_link(db, _context, _instances):
        for row in db.new:
            if isinstance(row, ProjectStageDocument):
                row.document_id = "missing-document"

    event.listen(session, "before_flush", invalidate_pending_link)
    try:
        response = client.post("/api/projects/ONE/stages", json=stage_body([doc.id]))
        assert response.status_code == 409, response.text
    finally:
        event.remove(session, "before_flush", invalidate_pending_link)
    assert session.get(ProjectDocument, doc.id) is None
    assert client.get("/api/projects/ONE/stages").json() == []


def test_unavailable_catalog_entry_is_listed_but_not_newly_linked(client, session, catalog):
    doc = next(iter(catalog["ONE"].values()))
    doc.available = False
    assert client.get("/api/projects/ONE/documents").json()[0]["available"] is False
    assert client.get(f"/api/projects/ONE/documents/{doc.id}").json()["markdown"] == ""
    assert client.post("/api/projects/ONE/stages", json=stage_body([doc.id])).status_code == 422
    assert session.get(ProjectDocument, doc.id) is None


def test_repository_failure_is_safe_503_and_does_not_break_other_project_consumers(client, catalog, monkeypatch):
    def unavailable(_project):
        raise RepositoryDocumentsError()

    monkeypatch.setattr(project_workspace, "repository_documents", unavailable)
    for suffix in ("/documents", "/documents/git-" + "1" * 32):
        response = client.get("/api/projects/ONE" + suffix)
        assert response.status_code == 503
        assert "private-path" not in response.text
    assert client.get("/api/projects/ONE").status_code == 200
    assert client.get("/api/projects/ONE/stages").status_code == 200
    assert client.get("/api/projects").status_code == 200


def test_one_lazy_markdown_failure_does_not_hide_other_documents(client, catalog, monkeypatch):
    doc = next(iter(catalog["ONE"].values()))
    another = CatalogDocument("git-" + "4" * 32)
    catalog["ONE"][another.id] = another

    def unavailable():
        raise RepositoryDocumentsError()

    monkeypatch.setattr(doc, "markdown", unavailable)
    assert client.get("/api/projects/ONE/documents").status_code == 200
    assert client.get(f"/api/projects/ONE/documents/{doc.id}").status_code == 503
    assert client.get(f"/api/projects/ONE/documents/{another.id}").json()["markdown"] == another.body


def test_reference_fallbacks_fit_postgresql_string_limits(client, session, catalog):
    doc = next(iter(catalog["ONE"].values()))
    doc.title = "Long title " * 30
    doc.source_url = "https://example.invalid/" + "a" * 2500
    assert client.post("/api/projects/ONE/stages", json=stage_body([doc.id])).status_code == 201
    reference = session.get(ProjectDocument, doc.id)
    assert reference.title == doc.title[:200]
    assert reference.source_url == "" and reference.markdown == ""
    # Активный документ по-прежнему имеет полные metadata из Git.
    assert client.get("/api/projects/ONE/documents").json()[0]["title"] == doc.title


@pytest.mark.parametrize("role", ["guest", "guest-disabled", "viewer", "tester", "developer", "llm", "agent", "updater"])
def test_git_api_preserves_roles_and_does_not_read_catalog_before_authorization(client, session, catalog, monkeypatch, role):
    from portal.models import RolePolicy

    client.cookies.clear()
    headers = {}
    if role in auth.USER_ROLES:
        client.cookies.set(auth.COOKIE, role)
    elif role == "guest-disabled":
        session.add(RolePolicy(role="guest", permissions=[]))
        session.commit()
    elif role != "guest":
        headers = {"Authorization": f"Bearer {auth.create_token(session, role, role)}"}
    expected_read = 200 if role in (*auth.USER_ROLES, "guest") else 403
    calls = []
    documents = catalog["ONE"]
    monkeypatch.setattr(project_workspace, "repository_documents", lambda project: calls.append(project.code) or documents)
    assert client.get("/api/projects/ONE/documents", headers=headers).status_code == expected_read
    assert bool(calls) == (expected_read == 200)
    assert client.post("/api/projects/ONE/stages", headers=headers,
                       json=stage_body(list(documents))).status_code == (401 if role.startswith("guest") else 403)


def test_yaml_and_db_documents_index_configuration_is_explicit_without_checking_disk(session, tmp_path, monkeypatch):
    file = tmp_path / "documents-projects.yaml"
    file.write_text(yaml.safe_dump({"projects": {"GIT": {
        "results": "results", "tests": "missing-tests", "documents_index": "docs/sources/sources.yaml"}}}), encoding="utf-8")
    session.get(Project, "ONE").configuration = {
        "tests": str(tmp_path / "missing-tests"), "documents_index": "docs/sources/sources.yaml"}
    session.commit()
    registry = load_registry(session, file)
    assert registry.get("GIT").documents_index == "docs/sources/sources.yaml"
    assert registry.get("ONE").documents_index == "docs/sources/sources.yaml"
    assert registry.get("TWO").documents_index == ""
    assert ProjectConfig("LEGACY", "Legacy", None).documents_index == ""


@pytest.mark.parametrize("index", [None, 1, [], "../secret.yaml", "/secret.yaml", "C:/secret.yaml", "a\\b.yaml",
    "docs//sources.yaml", "./sources.yaml", "docs/./sources.yaml", "docs/../sources.yaml", "docs/\x00.yaml", "\ud800"])
def test_documents_index_rejects_unsafe_paths_for_yaml_and_db(session, tmp_path, index):
    session.get(Project, "ONE").configuration = {"tests": str(tmp_path), "documents_index": index}
    session.commit()
    file = tmp_path / "invalid-projects.yaml"
    file.write_text(yaml.safe_dump({"projects": {"BAD": {
        "results": "results", "tests": "tests", "documents_index": index}}}), encoding="utf-8")
    registry = load_registry(session, file)
    assert "ONE" in registry.errors and "BAD" in registry.errors
    assert "secret" not in registry.errors["ONE"]


def test_documents_index_requires_configured_tests_path(session):
    session.get(Project, "ONE").configuration = {"documents_index": "docs/sources/sources.yaml"}
    session.commit()
    assert "ONE" in load_registry(session).errors


def test_api_reads_actual_git_catalog_and_keeps_only_link_references(client, session, tmp_path):
    repo = tmp_path / "git-documents"
    repo.mkdir()

    def git(*args):
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    git("init", "--initial-branch=main")
    sources = repo / "docs" / "sources"
    sources.mkdir(parents=True)
    index = sources / "sources.yaml"
    index.write_text(yaml.safe_dump({"documents": [{"id": "specification", "title": "Git specification",
        "source_url": "https://example.invalid/original", "output": "specification.md", "kind": "requirements"}]}), encoding="utf-8")
    markdown = sources / "specification.md"
    markdown.write_text("# Committed specification", encoding="utf-8")

    def commit():
        git("add", "docs")
        git("-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-m", "fixture")

    commit()
    session.get(Project, "ONE").configuration = {"tests": str(repo), "documents_index": "docs/sources/sources.yaml"}
    session.commit()
    response = client.get("/api/projects/ONE/documents")
    assert response.status_code == 200, response.text
    doc = response.json()[0]
    assert doc["source_id"] == "specification" and doc["origin"] == "repository"
    assert doc["commit"] == git("rev-parse", "HEAD") and doc["available"] is True
    assert session.scalar(select(func.count()).select_from(ProjectDocument)) == 0
    assert client.get(f"/api/projects/ONE/documents/{doc['id']}").json()["markdown"] == "# Committed specification"
    stage = client.post("/api/projects/ONE/stages", json=stage_body([doc["id"]])).json()
    assert session.get(ProjectDocument, doc["id"]).markdown == ""
    markdown.write_text("# Next committed specification", encoding="utf-8")
    commit()
    updated = client.get(f"/api/projects/ONE/documents/{doc['id']}").json()
    assert updated["markdown"] == "# Next committed specification" and updated["id"] == doc["id"]
    assert client.get(f"/api/projects/ONE/stages/{stage['id']}").json()["document_ids"] == [doc["id"]]
    index.write_text("documents: []", encoding="utf-8")
    commit()
    missing = client.get(f"/api/projects/ONE/documents/{doc['id']}").json()
    assert missing["available"] is False and missing["markdown"] == ""


def test_parallel_stage_creation_upserts_one_reference_without_markdown(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'parallel.db').as_posix()}", connect_args={"timeout": 15})

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Project(code="ONE", title="One", configuration={
            "tests": str(tmp_path / "tests"), "documents_index": "docs/sources/sources.yaml"}))
        db.add(User(login="admin", name="Admin", role="admin", password_hash="unused"))
        db.commit()
        token = auth.create_token(db, "admin token", "admin")
    monkeypatch.setenv("PORTAL_PROJECTS", str(tmp_path / "empty.yaml"))
    (tmp_path / "empty.yaml").write_text("projects: {}", encoding="utf-8")
    doc = CatalogDocument("git-" + "3" * 32)
    barrier = threading.Barrier(2)

    def repository(_project):
        barrier.wait(timeout=10)
        return {doc.id: doc}

    monkeypatch.setattr(project_workspace, "repository_documents", repository)
    app = FastAPI()
    app.include_router(project_workspace.router)

    def database():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_session] = database

    def create(_):
        with TestClient(app) as client:
            return client.post("/api/projects/ONE/stages", json=stage_body([doc.id]),
                               headers={"Authorization": f"Bearer {token}"})

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, range(2)))
        assert all(response.status_code == 201 for response in results), [response.text for response in results]
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(ProjectDocument)) == 1
            assert db.scalar(select(func.count()).select_from(ProjectStageDocument)) == 2
            assert db.get(ProjectDocument, doc.id).markdown == ""
    finally:
        engine.dispose()
