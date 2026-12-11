from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
import pytest

from portal import auth
from portal.db import get_session
from portal.main import app
from portal.models import Base, Project, RegistrationRequest, User
from portal.permissions import DATA_APPLY, DATA_READ, GUEST, PROJECT_READ, RESULT_SYNC, RUN_CREATE, RUN_DESTRUCTIVE, defaults


PASSWORD = "a-local-test-password"


@pytest.fixture
def installation(tmp_path, monkeypatch):
    projects = tmp_path / "projects.yaml"
    projects.write_text("projects: {}", encoding="utf-8")
    monkeypatch.setenv("PORTAL_PROJECTS", str(projects))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    def session():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_session] = session
    try:
        with Session(engine) as db:
            for role in auth.USER_ROLES:
                auth.create_user(db, f"local-{role}", role, PASSWORD)
        with TestClient(app) as ui:
            yield ui, engine
    finally:
        app.dependency_overrides.pop(get_session, None)
        engine.dispose()


def request(ui, login="new.person", role="developer", **fields):
    return ui.post("/api/auth/register", json={"login": login, "requested_role": role, "password": PASSWORD, **fields})


def login(ui, name):
    return ui.post("/api/auth/login", json={"login": name, "password": PASSWORD})


def decide(ui, login, decision):
    return ui.post(f"/api/registrations/{login}/decision", json={"decision": decision})


def test_requested_role_only_activates_after_tester_approval(installation):
    ui, engine = installation
    result = request(ui, " New.Person ", "tester", name="Новый пользователь")
    assert result.status_code == 202 and "set-cookie" not in result.headers
    pending = result.json()
    assert pending["requested_role"] == "tester" and pending["status"] == "pending"
    assert pending["login"] == "new.person" and "password" not in pending and "password_hash" not in pending
    assert login(ui, "new.person").status_code == 401
    assert request(ui, "NEW.PERSON").status_code == 409
    with Session(engine) as db:
        assert db.get(User, "new.person") is None
        assert auth.verify_password(PASSWORD, db.get(RegistrationRequest, "new.person").password_hash)
    assert ui.get("/api/registrations").status_code == 401
    assert login(ui, "local-developer").status_code == 200
    assert decide(ui, "new.person", "approved").status_code == 403
    assert login(ui, "local-tester").status_code == 200
    assert ui.get("/api/registrations").json() == [pending]
    approved = decide(ui, "new.person", "approved")
    assert approved.status_code == 200 and approved.json()["reviewed_by"] == "local-tester"
    assert decide(ui, "new.person", "rejected").status_code == 409
    result = login(ui, "new.person")
    assert result.status_code == 200 and result.json()["role"] == "tester"
    with Session(engine) as db:
        assert db.get(RegistrationRequest, "new.person").password_hash is None


@pytest.mark.parametrize("role", ["admin", "agent", "llm", "updater", GUEST])
def test_privileged_and_service_roles_cannot_be_requested(installation, role):
    ui, engine = installation
    assert request(ui, role=role).status_code == 422
    assert request(ui, "ADMIN", "viewer").status_code == 409
    assert request(ui, "Local-Admin", "viewer").status_code == 409
    with Session(engine) as db:
        assert db.get(RegistrationRequest, "new.person") is None


def test_reject_removes_stored_hash_and_reviewer_must_use_own_browser_session(installation):
    ui, engine = installation
    assert request(ui).status_code == 202
    with Session(engine) as db:
        token = auth.create_token(db, "local-admin", auth.ADMIN)
    assert login(ui, "local-admin").status_code == 200
    assert ui.get("/api/registrations", headers={"Authorization": f"Bearer {token}"}).status_code == 403
    assert ui.post("/api/users", json={"login": "new.person", "role": "admin"}).status_code == 409
    assert decide(ui, "new.person", "rejected").status_code == 200
    assert ui.get("/api/registrations?status=rejected").json()[0]["reviewed_by"] == "local-admin"
    assert login(ui, "new.person").status_code == 401
    with Session(engine) as db:
        assert db.get(RegistrationRequest, "new.person").password_hash is None
        assert db.get(User, "new.person") is None


def test_changes_apply_to_existing_sessions_and_default_is_recoverable(installation):
    ui, _ = installation
    base = "/api/admin/role-permissions"
    with TestClient(app) as viewer:
        assert login(viewer, "local-viewer").json()["permissions"] == []
        assert viewer.get(base).status_code == 403
        assert viewer.post("/api/sync").status_code == 403
        assert login(ui, "local-admin").status_code == 200
        matrix = ui.get(base).json()
        assert matrix["roles"][0]["editable"] is False
        for role in (auth.ADMIN, auth.AGENT, auth.UPDATER):
            assert ui.put(f"{base}/{role}", json={"permissions": []}).status_code == 422
        for invalid in (["unknown"], [DATA_APPLY], [RUN_DESTRUCTIVE], [DATA_READ, DATA_READ]):
            assert ui.put(f"{base}/viewer", json={"permissions": invalid}).status_code == 422
        assert ui.put(f"{base}/viewer", json={"permissions": [RESULT_SYNC]}).status_code == 200
        assert viewer.get("/api/auth/me").json()["permissions"] == [RESULT_SYNC]
        assert viewer.post("/api/sync").status_code == 200
        assert ui.put(f"{base}/viewer", json={"permissions": None}).status_code == 200
        assert viewer.post("/api/sync").status_code == 403
        assert ui.get("/api/auth/me").json()["permissions"] == sorted(defaults(auth.ADMIN))
    assert ui.put(f"{base}/tester", json={"permissions": []}).status_code == 200
    assert login(ui, "local-tester").json()["permissions"] == []
    assert ui.get("/api/registrations").status_code == 200  # fixed reviewer authority


def test_guest_projects_policy_affects_workspace_only_and_is_not_a_user_role(installation):
    ui, engine = installation
    base = "/api/admin/role-permissions"
    project = "/api/projects/ONE"
    with Session(engine) as db:
        db.add(Project(code="ONE", title="Workspace", configuration={}))
        db.commit()
        with pytest.raises(ValueError):
            auth.create_token(db, "No guest token", GUEST)
    assert login(ui, "local-admin").status_code == 200
    assert ui.post("/api/users", json={"login": "guest.user", "role": GUEST, "password": PASSWORD}).status_code == 422
    matrix = {row["role"]: row for row in ui.get(base).json()["roles"]}
    assert matrix[GUEST]["available"] == matrix[GUEST]["defaults"] == matrix[GUEST]["permissions"] == [PROJECT_READ]
    assert PROJECT_READ not in matrix["viewer"]["available"]
    assert ui.put(base + "/guest", json={"permissions": [RUN_CREATE]}).status_code == 422
    assert ui.put(base + "/viewer", json={"permissions": [PROJECT_READ]}).status_code == 422
    with TestClient(app) as anonymous, TestClient(app) as reader:
        assert login(reader, "local-viewer").status_code == 200
        for suffix in ("", "/documents", "/stages", "/scripts"):
            assert anonymous.get(project + suffix).status_code == 200
        assert anonymous.get("/api/auth/me").json()["permissions"] == [PROJECT_READ]
        assert ui.put(base + "/guest", json={"permissions": []}).status_code == 200
        assert anonymous.get("/api/auth/me").json()["permissions"] == []
        for suffix in ("", "/documents", "/stages", "/scripts"):
            assert anonymous.get(project + suffix).status_code == 403
            assert reader.get(project + suffix).status_code == 200
        assert anonymous.get("/api/projects").status_code == 200  # filters on other pages still need project titles
        assert ui.put(base + "/guest", json={"permissions": None}).status_code == 200
        assert anonymous.get(project).status_code == 200
