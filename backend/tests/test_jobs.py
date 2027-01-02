import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from portal import auth, jobs
from portal import help as help_module
from portal.db import get_session
from portal.main import app
from portal.models import Base, Job, Project, Run, StandInstance

PASSWORD = "длинный-пароль-1"
SUITE = "suites/Orders/smoke.yaml"
DANGEROUS = "suites/Orders/destructive.yaml"


@pytest.fixture
def session():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add(Project(code="ACME", title="Acme"))
        db.commit()
        yield db


@pytest.fixture(autouse=True)
def installation(tmp_path: Path, monkeypatch):
    suites = tmp_path / "tests" / "suites" / "Orders"
    suites.mkdir(parents=True)
    (suites / "smoke.yaml").write_text("description: смоук\ncollection: Orders\n", encoding="utf-8")
    (suites / "destructive.yaml").write_text("only: destructive\ncollection: Orders\n", encoding="utf-8")
    (tmp_path / "results").mkdir()
    mobile = tmp_path / "mobile" / "suites"
    mobile.mkdir(parents=True)
    (mobile / "android.yaml").write_text("description: UI на телефоне\npaths: [tests/app]\n", encoding="utf-8")
    file = tmp_path / "projects.yaml"
    file.write_text(yaml.safe_dump({"projects": {"ACME": {
        "title": "Acme", "results": "results", "tests": "tests", "environments": ["dev", "main"],
        "tests_url": "https://git/tests.git", "results_url": "https://git/results.git",
        "stands": {"dev": {
            "title": "Стенд dev", "environments": ["dev"], "workdir": "/opt/stands",
            "links": [{"title": "API", "url": "http://stand:3000"}],
            "params": [{"name": "APP_REF", "title": "Ветка приложения", "default": "dev"}],
            "commands": {"deploy": "./build.sh dev && ./stand.sh dev deploy", "restart": "./stand.sh dev up",
                         "reset": "./stand.sh dev reset", "status": "./stand.sh dev ps", "logs": "./stand.sh dev logs",
                         "seed": "./seed.sh dev"},
            "access": [{"title": "База", "value": "postgresql://app:${DB_PASSWORD}@stand:5432/${DB_NAME}", "secret": True}],
            "secrets_files": [str(tmp_path / "stand.env")],
            "info_file": str(tmp_path / "info.json"),
            "smoke": {"suite": SUITE, "env": "dev"},
        }},
    }, "MOB": {
        "title": "Мобилка", "results": "results", "tests": "mobile", "environments": ["dev"],
        "tests_url": "https://git/mobile.git", "results_url": "https://git/results.git",
        "runner": "pytest", "capability": "appium-android",
    }}, "help": {
        "sections": [{"title": "Полезное", "items": [
            {"title": "Сертификат", "url": "http://stand/ca.crt", "note": "один раз"},
            {"title": "Как установить", "page": "https"},
            {"title": "Нет такой страницы", "page": "missing"},
        ]}],
        "pages": {"https": {"title": "HTTPS", "file": str(tmp_path / "https.md")}, "../etc": {"file": "/etc/passwd"}},
    }}), encoding="utf-8")
    (tmp_path / "https.md").write_text("# HTTPS\n\nПоставьте сертификат.", encoding="utf-8")
    (tmp_path / "stand.env").write_text("# секреты стенда\nDB_PASSWORD='s3cret'\nDB_NAME=app\n", encoding="utf-8")
    monkeypatch.setenv("PORTAL_PROJECTS", str(file))
    monkeypatch.setenv("PORTAL_ARTIFACTS", str(tmp_path / "artifacts"))
    return tmp_path


@pytest.fixture
def web(session):
    app.dependency_overrides[get_session] = lambda: session
    yield lambda: TestClient(app)
    app.dependency_overrides.clear()


def test_legacy_card_uses_configured_environment_commit_sources_and_power(web, session, installation):
    file = installation / "projects.yaml"
    config = yaml.safe_load(file.read_text(encoding="utf-8"))
    legacy = config["projects"]["ACME"]["stands"]["dev"]
    legacy["environments"].append("not-whitelisted")
    legacy["commands"].update(start="./stand.sh dev start", stop="./stand.sh dev stop")
    legacy["component_repositories"] = {"api": {"provider": "gitlab", "git_url": "https://git.example/team/api.git"}}
    file.write_text(yaml.safe_dump(config), encoding="utf-8")
    date = "2026-11-30T15:00:00+03:00"
    (installation / "info.json").write_text(json.dumps({"components": [
        {"name": "api", "commit": "1abcdef", "commit_date": date},
        {"name": "unknown", "commit": "2345678", "commit_url": "https://untrusted.example/unmapped"},
    ]}), encoding="utf-8")
    tester = user(web, session, "legacy-tester", "tester")
    prefix = "/api/projects/ACME"
    (card,) = tester.get(prefix + "/stands").json()
    assert card["source"] == "yaml" and card["can_run"]
    api, unknown = card["info"]["components"]
    assert api["commit_url"] == "https://git.example/team/api/-/commit/1abcdef" and api["commit_date"] == date
    assert "commit_url" not in unknown
    assert tester.get(prefix + "/catalog").json()["legacy_stands"] == {"dev": ["dev"]}
    assert tester.post(prefix + "/stands/dev/stop", json={}).status_code == 422
    assert tester.post(prefix + "/stands/dev/stop", json={"confirm": True}).status_code == 201
    developer = user(web, session, "legacy-developer", "developer")
    assert developer.post(prefix + "/stands/dev/start", json={}).status_code == 403
    assert web().get(prefix + "/stands").json()[0]["can_run"] is False


def test_legacy_actions_are_visible_only_for_a_fresh_observed_state(web, session, installation):
    file = installation / "projects.yaml"
    config = yaml.safe_load(file.read_text(encoding="utf-8"))
    legacy = config["projects"]["ACME"]["stands"]["dev"]
    observation = installation / "power.json"
    legacy["power_state_file"] = str(observation)
    legacy["commands"].update({action: f"./stand.sh dev {action}" for action in ("start", "stop", "pause", "resume")})
    file.write_text(yaml.safe_dump(config), encoding="utf-8")
    tester = user(web, session, "legacy-tester", "tester")
    prefix = "/api/projects/ACME/stands"

    def actions(state, age=0):
        observation.write_text(json.dumps({"state": state, "observed_at": (datetime.now(UTC) - timedelta(seconds=age)).isoformat()}))
        (card,) = tester.get(prefix).json()
        return card, {a["name"] for a in card["actions"] if a["allowed"] and a["name"] in ("start", "stop", "pause", "resume")}

    assert actions("ready", age=65)[1] == set()
    assert tester.post(prefix + "/dev/pause", json={}).status_code == 409
    assert actions("stopped")[1] == {"start"}
    paused, allowed = actions("paused")
    assert paused["state"] == "paused" and not paused["can_run"] and allowed == {"resume"}
    assert tester.post(prefix + "/dev/stop", json={"confirm": True}).status_code == 409
    assert actions("ready")[1] == {"pause", "stop"}
    job = tester.post(prefix + "/dev/pause", json={})
    assert job.status_code == 201
    card, allowed = actions("ready")
    assert card["power_job_id"] == job.json()["id"] and card["power_status"] == "queued" and not allowed


def user(web, session, login: str, role: str) -> TestClient:
    auth.create_user(session, login, role, PASSWORD)
    client = web()
    assert client.post("/api/auth/login", json={"login": login, "password": PASSWORD}).status_code == 200
    return client


def agent(web, session, name: str = "agent-1") -> TestClient:
    client = web()
    client.headers["Authorization"] = f"Bearer {auth.create_token(session, name, 'agent')}"
    return client


def run_request(**extra) -> dict:
    return {"project": "ACME", "suite": SUITE, "env": "dev", **extra}


def claim(client: TestClient) -> dict | None:
    response = client.post("/api/agent/claim", json={"capabilities": ["newman"]})
    return response.json() if response.status_code == 200 else None


def test_job_times_are_marked_as_utc(web, session):
    created = user(web, session, "ann", "tester").post("/api/jobs", json=run_request()).json()["created"]
    assert created.endswith("Z")


def history_job(session, project, kind, target, *, stand=None):
    row = Job(project=project, kind=kind, target=target, title="Историческая задача", created_by="ann",
              created=auth.now(), status="done", spec={"stand": stand, "internal": True})
    session.add(row)
    session.flush()
    return row.id


def test_job_filters_use_saved_stand_before_paging(web, session):
    client = user(web, session, "ann", "viewer")
    session.add(Project(code="MOB", title="Мобилка"))
    old = history_job(session, "ACME", "run", "old-env", stand="dev")
    managed = history_job(session, "ACME", "run", "stand-abc", stand="stand-abc")
    control = history_job(session, "ACME", "stand-control", "dev")
    other_project = history_job(session, "MOB", "run", "old-env", stand="dev")
    no_stand = history_job(session, "ACME", "run", "dev")
    session.commit()

    def listing(**params):
        response = client.get("/api/jobs", params=params)
        assert response.status_code == 200
        payload = response.json()
        assert all("spec" not in row for row in payload["items"])
        return payload["total"], [(row["id"], row["stand"]) for row in payload["items"]]

    assert listing() == (5, [(no_stand, None), (other_project, "dev"), (control, "dev"),
                             (managed, "stand-abc"), (old, "dev")])
    assert listing(project="ACME") == (4, [(no_stand, None), (control, "dev"), (managed, "stand-abc"), (old, "dev")])
    assert listing(stand="dev") == (3, [(other_project, "dev"), (control, "dev"), (old, "dev")])
    assert listing(project="ACME", stand="dev", limit=1) == (2, [(control, "dev")])
    assert listing(project="ACME", stand="dev", limit=1, offset=1) == (2, [(old, "dev")])
    assert listing(project="ACME", stand="dev", limit=1, offset=2) == (2, [])
    assert listing(project="ACME", stand="dev", kind="run") == (1, [(old, "dev")])
    assert listing(stand="stand-abc") == (1, [(managed, "stand-abc")])
    assert listing(stand="old-env") == (0, [])
    session.get(Job, old).status = "failed"
    session.commit()
    assert listing(project="ACME", stand="dev", status="failed", limit=1) == (1, [(old, "dev")])
    assert listing(project="MOB", status="failed") == (0, [])


def test_job_filter_choices_include_empty_and_deleted_stands(web, session, monkeypatch, installation):
    client = user(web, session, "ann", "viewer")
    session.add(StandInstance(id="stand-abc", project="ACME", name="Удаленный стенд",
                              template_key="demo", template_version="1", owner_login="ann",
                              target_host="host", profile="laptop", deleted_at=auth.now()))
    deleted = history_job(session, "ACME", "stand-delete", "stand-abc")
    history_job(session, "ACME", "run", "old-env", stand="old-stand")
    history_job(session, "ACME", "run", "main")
    session.commit()

    def choices():
        response = client.get("/api/jobs/filters")
        assert response.status_code == 200
        return {row["code"]: row for row in response.json()}

    assert choices() == {
        "ACME": {"code": "ACME", "title": "Acme", "stands": [
            {"id": "dev", "title": "Стенд dev", "historical": False},
            {"id": "old-stand", "title": "old-stand", "historical": True},
            {"id": "stand-abc", "title": "Удаленный стенд", "historical": True},
        ]},
        "MOB": {"code": "MOB", "title": "Мобилка", "stands": []},
    }
    assert client.get("/api/jobs", params={"project": "ACME", "stand": "dev"}).json() == {"total": 0, "items": []}
    assert client.get("/api/jobs", params={"project": "ACME", "stand": "stand-abc"}).json()["items"][0]["id"] == deleted
    monkeypatch.setenv("PORTAL_PROJECTS", str(installation / "missing.yaml"))
    assert [item["id"] for item in choices()["ACME"]["stands"]] == ["old-stand", "stand-abc"]


def test_catalog_lists_suites_and_allowed_environments(web, session):
    catalog = user(web, session, "ann", "viewer").get("/api/projects/ACME/catalog").json()
    assert catalog["environments"] == ["dev", "main"]
    assert {s["path"]: s["destructive"] for s in catalog["suites"]} == {SUITE: False, DANGEROUS: True}


def test_catalog_includes_optional_portal_display_without_changing_suite_identity(web, session, installation):
    for path in (SUITE, DANGEROUS):
        file = installation / "tests" / path
        data = yaml.safe_load(file.read_text(encoding="utf-8"))
        data["portal"] = {"title": "  Заказы: основной набор  ", "order": 0}
        file.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    response = user(web, session, "ann", "viewer").get("/api/projects/ACME/catalog")
    assert response.status_code == 200
    suites = {suite["path"]: suite for suite in response.json()["suites"]}
    assert suites[SUITE] == {"path": SUITE, "description": "смоук", "destructive": False,
                             "title": "Заказы: основной набор", "order": 0, "hidden_from_picker": False}
    assert suites[DANGEROUS]["destructive"] is True
    assert suites[DANGEROUS]["title"] == "Заказы: основной набор"


@pytest.mark.parametrize("display,title,order", [
    (None, None, None), ([], None, None), ("основной", None, None), (True, None, None),
    ({}, None, None), ({"title": " \t ", "order": -1}, None, None),
    ({"title": 42, "order": "1"}, None, None),
    ({"title": ["имя"], "order": 1.5}, None, None),
    ({"title": False, "order": True}, None, None),
    ({"title": "Основной", "order": False}, "Основной", None),
    ({"title": "Основной"}, "Основной", None),
    ({"order": 3}, None, 3),
])
def test_catalog_ignores_malformed_display_metadata(web, session, installation, display, title, order):
    file = installation / "tests" / SUITE
    file.write_text(yaml.safe_dump({"description": "смоук", "portal": display}, allow_unicode=True), encoding="utf-8")
    response = user(web, session, "ann", "viewer").get("/api/projects/ACME/catalog")
    assert response.status_code == 200
    suites = {suite["path"]: suite for suite in response.json()["suites"]}
    assert suites[SUITE] == {"path": SUITE, "description": "смоук", "destructive": False,
                             "title": title, "order": order, "hidden_from_picker": False}
    assert suites[DANGEROUS]["title"] is None and suites[DANGEROUS]["order"] is None


@pytest.mark.parametrize("display,hidden", [(False, True), (True, False), (None, False), (0, False), ("false", False)])
def test_hidden_picker_suite_remains_in_catalog_and_can_be_queued(web, session, installation, display, hidden):
    file = installation / "tests" / SUITE
    data = yaml.safe_load(file.read_text(encoding="utf-8"))
    data["portal"] = display
    file.write_text(yaml.safe_dump(data), encoding="utf-8")
    client = user(web, session, "ann", "tester")
    catalog = client.get("/api/projects/ACME/catalog")
    assert catalog.status_code == 200
    suite = next(suite for suite in catalog.json()["suites"] if suite["path"] == SUITE)
    assert suite["hidden_from_picker"] is hidden
    assert suite["description"] == "смоук" and suite["destructive"] is False
    response = client.post("/api/jobs", json=run_request())
    assert response.status_code == 201
    assert session.get(Job, response.json()["id"]).spec["suite"] == SUITE


@pytest.mark.parametrize(("role", "status"), [("admin", 201), ("tester", 201), ("developer", 201), ("viewer", 403)])
def test_who_can_start_a_run(web, session, role, status):
    assert user(web, session, "ann", role).post("/api/jobs", json=run_request()).status_code == status


def test_llm_token_cannot_start_or_read_jobs(web, session):
    client = web()
    client.headers["Authorization"] = f"Bearer {auth.create_token(session, 'llm-1', 'llm')}"
    assert client.post("/api/jobs", json=run_request()).status_code == 403
    assert client.get("/api/jobs").status_code == 403
    assert client.get("/api/jobs/filters").status_code == 403


@pytest.mark.parametrize("body", [
    {"suite": "suites/../../etc/passwd.yaml"},
    {"suite": "suites/Orders/none.yaml"},
    {"env": "PROD"},
    {"ref": "--upload-pack=x"},
    {"ref": "main..dev"},
    {"tags": ["a b"]},
    {"groups": ["--destructive"]},
])
def test_invalid_run_is_rejected(web, session, body):
    assert user(web, session, "ann", "tester").post("/api/jobs", json=run_request(**body)).status_code == 422


def test_destructive_rules(web, session):
    tester = user(web, session, "ann", "tester")
    developer = user(web, session, "bob", "developer")
    assert developer.post("/api/jobs", json=run_request(destructive=True)).status_code == 403
    assert developer.post("/api/jobs", json=run_request(suite=DANGEROUS, destructive=True)).status_code == 403
    assert tester.post("/api/jobs", json=run_request(suite=DANGEROUS)).status_code == 422
    created = tester.post("/api/jobs", json=run_request(suite=DANGEROUS, destructive=True))
    assert created.status_code == 201
    assert session.get(Job, created.json()["id"]).spec["destructive"] is True


@pytest.mark.parametrize("own,number", [(True, int), (True, str), (False, int), (False, str)])
def test_local_result_on_finish(web, session, installation, own, number):
    tester = user(web, session, "ann", "tester")
    worker = agent(web, session)
    job_id = tester.post("/api/jobs", json=run_request()).json()["id"]
    assert claim(worker)["id"] == job_id
    run_id = "ACME-20261217-100000-smoke"
    root = installation / "results" / "runs" / "2026" / "12" / run_id
    root.mkdir(parents=True)
    (root / "run.yaml").write_text(json.dumps({"id": run_id, "project": "ACME",
        "trigger": {"job": number(job_id if own else job_id + 1)}, "summary": {"tests": 1, "failed": 1}}))
    (root / "report.md").write_text("fixture")
    (root / "results.json").write_text(json.dumps({"executions": [{"path": "api/example", "verdict": "failed"}]}))
    done = worker.post(f"/api/agent/jobs/{job_id}/finish", json={"status": "done", "run_id": run_id})
    assert done.status_code == 200
    assert bool(session.get(Run, run_id)) == own
    assert done.json()["status"] == ("failed" if own else "done")
    assert done.json()["run_id"] == run_id
    if own:
        assert "1" in done.json()["message"]
        assert tester.get(f"/api/jobs/{job_id}").json()["status"] == "failed"


@pytest.mark.parametrize("summary,gate,expected", [
    ({"tests": 14, "passed": 13, "failed": 1}, False, "failed"),
    ({"tests": 1, "error": 1}, False, "failed"),
    ({"tests": 1, "checks_failed": 1}, False, "failed"),
    ({"tests": 1}, True, "failed"),
    ({"tests": 0}, False, "failed"),
    ({"tests": 1, "failed": "bad"}, False, "failed"),
    (None, False, "failed"),
    ({"tests": 2, "passed": 1, "skipped": 1}, False, "done"),
])
def test_run_summary(summary, gate, expected):
    reason = jobs._run_failure({"summary": summary, "gate_failed": gate})
    assert ("failed" if reason else "done") == expected


@pytest.mark.parametrize("reported,cancel,expected", [
    ("done", False, "done"), ("failed", False, "failed"), ("failed", True, "cancelled"),
])
def test_local_report_does_not_override_failure_or_cancellation(web, session, installation, reported, cancel, expected):
    tester = user(web, session, "ann", "tester")
    worker = agent(web, session)
    job_id = tester.post("/api/jobs", json=run_request()).json()["id"]
    assert claim(worker)["id"] == job_id
    run_id = "ACME-20261217-100000-smoke"
    root = installation / "results" / "runs" / "2026" / "12" / run_id
    root.mkdir(parents=True)
    (root / "run.yaml").write_text(json.dumps({"id": run_id, "project": "ACME",
        "trigger": {"job": job_id}, "summary": {"tests": 1, "passed": 1}}))
    (root / "report.md").write_text("fixture")
    (root / "results.json").write_text(json.dumps({"executions": [{"verdict": "passed"}]}))
    worker.post(f"/api/agent/jobs/{job_id}/log", json={"text": "FAILURES in example text"})
    if cancel:
        tester.post(f"/api/jobs/{job_id}/cancel")
    result = worker.post(f"/api/agent/jobs/{job_id}/finish", json={"status": reported, "run_id": run_id}).json()
    assert result["status"] == expected
    assert result["run_id"] == run_id
    assert bool(session.get(Run, run_id)) == (not cancel)


def test_job_lifecycle(web, session):
    tester = user(web, session, "ann", "tester")
    worker = agent(web, session)
    job_id = tester.post("/api/jobs", json=run_request(ref="main", tags=["sg-a"])).json()["id"]

    claimed = claim(worker)
    assert claimed["id"] == job_id
    assert claimed["spec"]["ref"] == "main" and claimed["spec"]["requested_by"] == "ann"
    assert claimed["spec"]["tests_url"] == "https://git/tests.git"
    assert claim(worker) is None

    assert worker.post(f"/api/agent/jobs/{job_id}/log", json={"text": "строка 1\n"}).json() == {"cancel": False}
    worker.post(f"/api/agent/jobs/{job_id}/log", json={"text": "строка 2\n"})
    assert tester.get(f"/api/jobs/{job_id}").json()["log"] == "строка 1\nстрока 2\n"

    finished = worker.post(f"/api/agent/jobs/{job_id}/finish", json={"status": "done", "run_id": "ACME-20260101-100000-x"}).json()
    assert finished["status"] == "done" and finished["run_id"] == "ACME-20260101-100000-x"
    assert worker.post(f"/api/agent/jobs/{job_id}/log", json={"text": "поздно"}).status_code == 409


def test_stand_runs_one_job_at_a_time_but_others_continue(web, session):
    tester = user(web, session, "ann", "tester")
    worker = agent(web, session)
    first = tester.post("/api/jobs", json=run_request()).json()["id"]
    second = tester.post("/api/jobs", json=run_request()).json()["id"]
    other = tester.post("/api/jobs", json=run_request(env="main")).json()["id"]

    assert claim(worker)["id"] == first
    assert claim(worker)["id"] == other
    assert claim(worker) is None
    worker.post(f"/api/agent/jobs/{first}/finish", json={"status": "done"})
    assert claim(worker)["id"] == second


def test_agent_without_capability_gets_nothing(web, session):
    user(web, session, "ann", "tester").post("/api/jobs", json=run_request())
    assert agent(web, session).post("/api/agent/claim", json={"capabilities": ["appium"]}).status_code == 204


def test_run_goes_to_agent_with_capability_of_project_runner(web, session):
    tester = user(web, session, "ann", "tester")
    newman_job = tester.post("/api/jobs", json=run_request()).json()["id"]
    mobile_job = tester.post("/api/jobs", json={"project": "MOB", "suite": "suites/android.yaml", "env": "dev"}).json()["id"]

    phone = agent(web, session, "phone").post("/api/agent/claim", json={"capabilities": ["appium-android"]}).json()
    assert phone["id"] == mobile_job
    assert phone["spec"]["runner"] == "pytest"
    assert phone["spec"]["tests_url"] == "https://git/mobile.git"
    assert claim(agent(web, session, "api"))["id"] == newman_job


def test_foreign_agent_cannot_touch_job(web, session):
    tester = user(web, session, "ann", "tester")
    job_id = tester.post("/api/jobs", json=run_request()).json()["id"]
    claim(agent(web, session, "agent-1"))
    stranger = agent(web, session, "agent-2")
    assert stranger.post(f"/api/agent/jobs/{job_id}/finish", json={"status": "done"}).status_code == 409


def test_cancel_queued_and_running(web, session):
    tester = user(web, session, "ann", "tester")
    worker = agent(web, session)
    running = tester.post("/api/jobs", json=run_request()).json()["id"]
    queued = tester.post("/api/jobs", json=run_request()).json()["id"]
    claim(worker)

    assert tester.post(f"/api/jobs/{queued}/cancel").json()["status"] == "cancelled"
    assert tester.post(f"/api/jobs/{running}/cancel").json()["cancel_requested"] is True
    assert worker.post(f"/api/agent/jobs/{running}/log", json={"text": ""}).json() == {"cancel": True}


def test_developer_cancels_only_own_jobs(web, session):
    tester = user(web, session, "ann", "tester")
    developer = user(web, session, "bob", "developer")
    job_id = tester.post("/api/jobs", json=run_request()).json()["id"]
    assert developer.post(f"/api/jobs/{job_id}/cancel").status_code == 403


def test_lost_agent_releases_stand(web, session):
    tester = user(web, session, "ann", "tester")
    worker = agent(web, session)
    first = tester.post("/api/jobs", json=run_request()).json()["id"]
    second = tester.post("/api/jobs", json=run_request()).json()["id"]
    claim(worker)
    session.get(Job, first).heartbeat = auth.now() - jobs.LOST_AFTER - timedelta(seconds=1)
    session.commit()

    assert claim(worker)["id"] == second
    lost = tester.get(f"/api/jobs/{first}").json()
    assert lost["status"] == "failed" and "агент" in lost["message"]


def test_artifact_upload_and_download(web, session, installation):
    tester = user(web, session, "ann", "tester")
    worker = agent(web, session)
    run_id = "ACME-20260101-100000-x"
    session.add(Run(id=run_id, project="ACME", suite="x", path="runs/none", source_hash="0", started=auth.now()))
    session.commit()
    job_id = tester.post("/api/jobs", json=run_request()).json()["id"]
    claim(worker)

    url = f"/api/agent/jobs/{job_id}/artifact"
    assert worker.put(f"{url}/{run_id}/allure-report.html", content=b"<html>").status_code == 204
    assert worker.put(f"{url}/TEST-LIBRARY-20260101-100000-x/allure-report.html", content=b"<html>").status_code == 204
    assert worker.put(f"{url}/{run_id}/evil.sh", content=b"x").status_code == 422
    assert worker.put(f"{url}/bad..id/allure-report.html", content=b"x").status_code == 422
    assert (installation / "artifacts" / run_id / "allure-report.html").read_bytes() == b"<html>"
    assert tester.get(f"/api/runs/{run_id}").json()["has_allure"] is True
    assert tester.get(f"/api/runs/{run_id}/allure").content == b"<html>"


# --- Стенды ---------------------------------------------------------------------------------------------------------

def stand_claim(client: TestClient) -> dict | None:
    response = client.post("/api/agent/claim", json={"capabilities": ["newman", "stand-host"]})
    return response.json() if response.status_code == 200 else None


def test_stands_list_from_manifest(web, session):
    stands = user(web, session, "vic", "viewer").get("/api/projects/ACME/stands").json()
    assert [s["name"] for s in stands] == ["dev"]
    dev = stands[0]
    assert dev["links"] == [{"title": "API", "url": "http://stand:3000"}]
    assert [a["name"] for a in dev["actions"]] == ["deploy", "restart", "seed", "reset", "status", "logs"]
    assert not any(a["allowed"] for a in dev["actions"])  # просмотр без действий
    assert "command" not in str(dev)  # команды установки наружу не отдаются


@pytest.mark.parametrize("role, action, status", [
    ("viewer", "status", 403), ("developer", "status", 201), ("developer", "deploy", 403),
    ("tester", "deploy", 201), ("admin", "restart", 201), ("tester", "seed", 201), ("developer", "seed", 403),
])
def test_who_can_act_on_stand(web, session, role, action, status):
    client = user(web, session, "u1", role)
    assert client.post(f"/api/projects/ACME/stands/dev/{action}", json={}).status_code == status


def test_reset_needs_confirmation(web, session):
    client = user(web, session, "ann", "tester")
    assert client.post("/api/projects/ACME/stands/dev/reset", json={}).status_code == 422
    assert client.post("/api/projects/ACME/stands/dev/reset", json={"confirm": True}).status_code == 201


@pytest.mark.parametrize("params", [{"APP_REF": "dev; rm -rf /"}, {"APP_REF": "../x"}, {"OTHER": "x"}, {"APP_REF": "-x"}])
def test_deploy_params_are_checked(web, session, params):
    client = user(web, session, "ann", "tester")
    assert client.post("/api/projects/ACME/stands/dev/deploy", json={"params": params}).status_code == 422


def test_deploy_job_spec_carries_command_and_params(web, session):
    client = user(web, session, "ann", "tester")
    client.post("/api/projects/ACME/stands/dev/deploy", json={"params": {"APP_REF": "BA-15"}})
    job = stand_claim(agent(web, session))
    assert job["kind"] == "stand"
    assert job["spec"]["command"] == "./build.sh dev && ./stand.sh dev deploy"
    assert job["spec"]["workdir"] == "/opt/stands"
    assert job["spec"]["env"] == {"APP_REF": "BA-15"}
    # default подставляется, если значение не передано
    client.post("/api/projects/ACME/stands/dev/deploy", json={})
    assert session.scalars(select(Job).order_by(Job.id.desc())).first().spec["env"] == {"APP_REF": "dev"}


def test_stand_actions_need_stand_host(web, session):
    user(web, session, "ann", "tester").post("/api/projects/ACME/stands/dev/restart", json={})
    assert claim(agent(web, session)) is None  # только newman


def test_run_and_deploy_share_stand_lock(web, session):
    tester = user(web, session, "ann", "tester")
    tester.post("/api/jobs", json=run_request())  # прогон на окружении dev = стенд dev
    tester.post("/api/projects/ACME/stands/dev/deploy", json={})
    tester.post("/api/projects/ACME/stands/dev/status", json={})
    worker = agent(web, session)
    assert stand_claim(worker)["kind"] == "run"
    # пересборка ждёт прогон, состояние - нет
    assert stand_claim(worker)["spec"]["action"] == "status"
    assert stand_claim(worker) is None
    stands = tester.get("/api/projects/ACME/stands").json()
    assert stands[0]["busy"] is True


def test_deploy_blocks_later_run_on_same_stand(web, session):
    tester = user(web, session, "ann", "tester")
    tester.post("/api/projects/ACME/stands/dev/deploy", json={})
    tester.post("/api/jobs", json=run_request())
    tester.post("/api/jobs", json=run_request(env="main"))
    worker = agent(web, session)
    assert stand_claim(worker)["spec"]["action"] == "deploy"
    assert stand_claim(worker)["spec"]["env"] == "main"  # другое окружение не ждёт
    assert stand_claim(worker) is None


def finish(client: TestClient, job: dict, status: str = "done") -> None:
    assert client.post(f"/api/agent/jobs/{job['id']}/finish", json={"status": status}).status_code == 200


def dev_stand(client: TestClient) -> dict:
    return client.get("/api/projects/ACME/stands").json()[0]


@pytest.mark.parametrize("role, visible", [("tester", True), ("developer", True), ("admin", True), ("viewer", False)])
def test_access_only_for_allowed_roles(web, session, role, visible):
    access = dev_stand(user(web, session, "u1", role))["access"]
    if visible:
        assert access == [{"title": "База", "value": "postgresql://app:s3cret@stand:5432/app", "secret": True}]
    else:
        assert access is None


def test_health_unknown_without_info_and_runs(web, session):
    health = dev_stand(user(web, session, "ann", "tester"))["health"]
    assert health["state"] == "unknown" and health["reasons"] == []


def write_info(installation, checks_ok: bool = True, deployed: str = "2026-11-05T10:00:00+03:00") -> None:
    (installation / "info.json").write_text(json.dumps({
        "built": "2026-11-05T09:55:00+03:00", "deployed": deployed, "checked": "2026-11-05T10:01:00+03:00",
        "components": [{"name": "app", "commit": "abc1234", "version": "1.2.3", "api_version": "1.2.3"}],
        "health": [{"name": "API отвечает", "ok": checks_ok, "detail": "" if checks_ok else "connection refused"}],
    }), encoding="utf-8")


def add_run(session, run_id: str, started: datetime, **extra) -> None:
    session.add(Run(id=run_id, project="ACME", suite=extra.pop("suite", "smoke"), kind=extra.pop("kind", "smoke"),
                    started=started, stand_name="dev", path=run_id, source_hash="x", tests=4, **extra))
    session.commit()


def test_failed_check_marks_stand_broken(web, session, installation):
    write_info(installation, checks_ok=False)
    stand = dev_stand(user(web, session, "ann", "tester"))
    assert stand["info"]["components"][0]["version"] == "1.2.3"
    assert stand["health"]["state"] == "broken"
    assert "API отвечает: connection refused" in stand["health"]["reasons"]


def test_run_verdict_cannot_override_stand_checks(web, session, installation):
    write_info(installation)
    tester = user(web, session, "ann", "tester")
    add_run(session, "ACME-20261105-090000-smoke", datetime(2026, 11, 5, 9, 0), failed=4)  # до развёртывания - не в счёт
    assert dev_stand(tester)["health"]["state"] == "ok"
    add_run(session, "ACME-20261105-100500-smoke", datetime(2026, 11, 5, 10, 5), passed=4)
    assert dev_stand(tester)["health"]["state"] == "ok"
    add_run(session, "ACME-20261105-110000-full", datetime(2026, 11, 5, 11, 0), suite="full", kind="full",
            passed=0, gate_failed=True)
    stand = dev_stand(tester)
    assert stand["health"]["state"] == "ok"
    assert stand["runs"][0]["gate_failed"]
    assert stand["runs"][0]["id"] == "ACME-20261105-110000-full"
    add_run(session, "ACME-20261105-120000-smoke", datetime(2026, 11, 5, 12, 0), failed=4)
    assert dev_stand(tester)["health"]["state"] == "ok"
    write_info(installation, checks_ok=False)
    add_run(session, "ACME-20261105-130000-smoke", datetime(2026, 11, 5, 13, 0), passed=4)
    assert dev_stand(tester)["health"]["state"] == "broken"


def test_known_problem_marks_stand_broken(web, session, installation):
    file = installation / "projects.yaml"
    data = yaml.safe_load(file.read_text(encoding="utf-8"))
    data["projects"]["ACME"]["stands"]["dev"]["problem"] = "Мобильное API падает: **нет таблицы**"
    file.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    write_info(installation)
    stand = dev_stand(user(web, session, "ann", "tester"))
    assert stand["health"]["state"] == "broken"
    assert stand["problem"].startswith("Мобильное API")


def test_smoke_is_queued_after_deploy_but_not_after_status(web, session):
    tester = user(web, session, "ann", "tester")
    tester.post("/api/projects/ACME/stands/dev/status", json={})
    tester.post("/api/projects/ACME/stands/dev/deploy", json={})
    worker = agent(web, session)
    finish(worker, stand_claim(worker))  # состояние
    assert session.scalar(select(func.count()).select_from(Job).where(Job.kind == "run")) == 0
    deploy = stand_claim(worker)
    finish(worker, deploy)
    smoke = session.scalars(select(Job).where(Job.kind == "run")).one()
    assert smoke.target == "dev" and smoke.spec["suite"] == SUITE and smoke.created_by == "ann"
    assert f"после задачи {deploy['id']}" in smoke.title


def test_no_smoke_after_failed_deploy(web, session):
    user(web, session, "ann", "tester").post("/api/projects/ACME/stands/dev/deploy", json={})
    worker = agent(web, session)
    finish(worker, stand_claim(worker), status="failed")
    assert session.scalar(select(func.count()).select_from(Job).where(Job.kind == "run")) == 0


def test_help_sections_and_pages(web, session):
    client = user(web, session, "vic", "viewer")
    sections = client.get("/api/help").json()
    assert sections == [{"title": "Полезное", "items": [
        {"title": "Сертификат", "url": "http://stand/ca.crt", "note": "один раз"},
        {"title": "Как установить", "url": "/help/https", "note": ""},
    ]}]
    page = client.get("/api/help/pages/https").json()
    assert page["title"] == "HTTPS" and "Поставьте сертификат" in page["markdown"]
    # Выход из каталога: путь нормализуется мимо API, файл не отдаётся; имя страницы вне шаблона отбрасывается.
    escaped = client.get("/api/help/pages/..%2Fetc")
    assert "markdown" not in escaped.text and "root:" not in escaped.text
    assert "../etc" not in help_module._pages()
    assert client.get("/api/help/pages/missing").status_code == 404


def test_help_needs_login(web, session):
    assert web().get("/api/help").status_code == 200  # ТЗ: просмотр справки доступен гостю.


def test_run_gets_stand_product_at_start(web, session, installation):
    tester = user(web, session, "ann", "tester")
    tester.post("/api/jobs", json=run_request())
    write_info(installation)  # стенд пересобран после постановки в очередь - важно, что на нём при старте
    job = claim(agent(web, session))
    assert job["spec"]["product"] == {"build": "Стенд dev: app 1.2.3", "commits": {"app": "abc1234"}}


def test_run_without_stand_info_has_no_product(web, session):
    user(web, session, "ann", "tester").post("/api/jobs", json=run_request(env="main"))
    assert "product" not in claim(agent(web, session))["spec"]


def test_run_with_selected_tests(web, session):
    tester = user(web, session, "ann", "tester")
    created = tester.post("/api/jobs", json=run_request(tests=["P01", "onStart - P02", "  "])).json()
    assert "тесты: P01, onStart - P02" in created["title"]
    assert claim(agent(web, session))["spec"]["tests"] == ["P01", "onStart - P02"]


@pytest.mark.parametrize("tests", [["bad\nline"], ["x" * 121], [f"T{i}" for i in range(31)]])
def test_selected_tests_are_checked(web, session, tests):
    assert user(web, session, "ann", "tester").post("/api/jobs", json=run_request(tests=tests)).status_code == 422


def test_catalog_tests_from_suite_collection(web, session, installation):
    folder = installation / "tests" / "postman" / "collections" / "Orders" / "api"
    folder.mkdir(parents=True)
    (folder / "orders - P01 200 список.request.yaml").write_text("x", encoding="utf-8")
    (folder / "orders - N01 401.request.yaml").write_text("x", encoding="utf-8")
    client = user(web, session, "dev1", "developer")
    assert client.get("/api/projects/ACME/catalog/tests", params={"suite": SUITE}).json() == [
        "orders - N01 401", "orders - P01 200 список"]
    assert client.get("/api/projects/ACME/catalog/tests", params={"suite": "suites/../x.yaml"}).status_code == 404


def test_exact_catalog_and_queue(web, session, installation):
    folder = installation / "tests" / "postman" / "collections" / "Orders" / "api"
    folder.mkdir(parents=True)
    for name in ("P01", "P010"):
        (folder / f"{name}.request.yaml").write_text("method: GET\n", encoding="utf-8")
    client = user(web, session, "ann", "tester")
    catalog = client.get("/api/projects/ACME/catalog/test-ids", params={"suite": SUITE, "ref": "main"}).json()
    assert catalog["runner"] == "newman" and catalog["ref"] == "main"
    assert [item["id"] for item in catalog["items"]] == ["api/P01", "api/P010"]
    response = client.post("/api/jobs", json=run_request(test_ids=["api/P01"]))
    assert response.status_code == 201
    assert claim(agent(web, session))["spec"]["test_ids"] == ["api/P01"]
    for extra in ({"test_ids": []}, {"test_ids": ["P01"]}, {"test_ids": ["api/P01"], "tests": ["P01"]},
                  {"test_ids": ["api/P01", "api/P01"]}, {"test_ids": ["../api/P01"]}):
        assert client.post("/api/jobs", json=run_request(**extra)).status_code == 422
    assert client.get("/api/projects/ACME/catalog/test-ids", params={"suite": SUITE, "ref": "missing"}).status_code == 422
    assert client.get("/api/projects/ACME/catalog/test-ids", params={"suite": "../outside", "ref": "main"}).status_code == 422


def test_exact_catalog_permissions(web, session):
    client = web()
    client.headers["Authorization"] = f"Bearer {auth.create_token(session, 'llm-exact', 'llm')}"
    assert client.get("/api/projects/ACME/catalog/test-ids", params={"suite": SUITE}).status_code == 403
    assert client.post("/api/jobs", json=run_request(test_ids=["x"])).status_code == 403


def test_exact_uses_suite_safety_from_requested_ref(web, session, monkeypatch):
    monkeypatch.setattr(jobs, "_exact_catalog", lambda project, suite, ref: {
        "destructive": True, "items": [{"id": "exact"}]})
    developer = user(web, session, "dev", "developer")
    tester = user(web, session, "tester", "tester")
    assert developer.post("/api/jobs", json=run_request(ref="feature", test_ids=["exact"])).status_code == 403
    assert tester.post("/api/jobs", json=run_request(ref="feature", test_ids=["exact"])).status_code == 422
    # Набор может существовать только в выбранной ветке.
    assert tester.post("/api/jobs", json=run_request(suite="suites/branch-only.yaml", ref="feature", test_ids=["exact"], destructive=True)).status_code == 201


def test_pytest_static_catalog_does_not_execute_code(web, session, installation):
    folder = installation / "mobile" / "tests" / "app"
    folder.mkdir(parents=True)
    (folder / "test_app.py").write_text(
        'raise RuntimeError("must not import")\n'
        'def test_one(): pass\nclass TestApp:\n    def test_two(self): pass\n', encoding="utf-8")
    client = user(web, session, "ann", "viewer")
    result = client.get("/api/projects/MOB/catalog/test-ids", params={"suite": "suites/android.yaml"})
    assert result.status_code == 200
    assert [i["id"] for i in result.json()["items"]] == ["tests/app/test_app.py::TestApp::test_two", "tests/app/test_app.py::test_one"]


def test_llm_sees_stands_without_access_but_not_jobs(web, session):
    client = web()
    client.headers["Authorization"] = f"Bearer {auth.create_token(session, 'assistant', 'llm')}"
    stands = client.get("/api/projects/ACME/stands").json()
    assert stands[0]["access"] is None and not any(a["allowed"] for a in stands[0]["actions"])
    assert client.get("/api/jobs").status_code == 403
    assert client.post("/api/projects/ACME/stands/dev/status", json={}).status_code == 403


def test_case_inventory_git_and_queue(web, session, installation):
    import subprocess
    folder = installation / "mobile"
    (folder / "tests/app").mkdir(parents=True)
    script = folder / "tests/app/test_view.py"
    script.write_text('raise RuntimeError("must not import")\ndef test_view(): pass\n', encoding="utf-8")
    (folder / "catalog").mkdir()
    suite = "suites/android.yaml"
    identifier = "tests/app/test_view.py::test_view"
    card = dict(title="Новая история", kind="Mobile", version="2", id="ST.01", steps=[["Открыть", "Видна"]],
                requirements=["ПМИ-42"], variants={suite: ["a", "b"]})
    (folder / "catalog/tests.json").write_text(json.dumps({"schema": 1, "tests": {identifier: card}}))

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=QA", "-c", "user.email=qa@example.invalid",
                                        *args], cwd=folder, text=True).strip()
    git("init", "-b", "main")
    git("add", ".")
    git("commit", "-m", "first")
    client = user(web, session, "ann", "tester")
    url = "/api/projects/MOB/cases"
    listing = client.get(url, params={"kind": "Mobile", "q": "пми-42 исто"}).json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == "ST.01"
    assert client.get(url, params={"kind": "API"}).json()["total"] == 0
    args = dict(ref="main", snapshot=listing["snapshot"], identity="ST.01")
    assert client.get(url + "/detail", params=args).json()["item"]["steps"] == card["steps"]
    body = dict(**args, suite=suite, env="dev", variant="b")
    assert client.post(url + "/launch", json={**body, "variant": "unknown"}).status_code == 422
    assert user(web, session, "observer", "viewer").post(url + "/launch", json=body).status_code == 403
    launched = client.post(url + "/launch", json=body)
    assert launched.status_code == 201, launched.text
    spec = session.get(Job, launched.json()["id"]).spec
    assert spec["test_ids"] == [identifier + "[b]"] and spec["tests_commit"] == git("rev-parse", "HEAD")
    script.write_text("def test_view(): return 2\n")
    git("commit", "-am", "next")
    assert client.post(url + "/launch", json=body).status_code == 409
    assert client.get(url).json()["snapshot"] != args["snapshot"]


def test_case_inventory_collections(web, session, installation):
    folder = installation / "tests/postman/collections/Orders/api"
    folder.mkdir(parents=True)
    (folder / "P01.request.yaml").write_text("method: GET\n", encoding="utf-8")
    (folder / "draft.request.yaml").write_text("description: '[DRAFT]'\n", encoding="utf-8")
    (installation / "tests/suites/again.yaml").write_text("collection: Orders\n")
    client = user(web, session, "vvv", "viewer")
    url = "/api/projects/ACME/cases"
    data = client.get(url, params={"q": "get"}).json()
    assert data["size"] == 1 and data["total"] == 1
    card = client.get(url + "/detail", params={"snapshot": data["snapshot"], "ref": "main",
                                               "identity": data["items"][0]["id"]}).json()["item"]
    assert len(card["suites"]) == 2 and card["kind"] == "API"

def test_mobile_branch_selection_without_checkout(web, session, installation):
    import subprocess
    folder = installation / "mobile"
    (folder / "suites/android.yaml").rename(folder / "suites/checks.yaml")
    (folder / "tests/app").mkdir(parents=True)
    (folder / "tests/app/test_form.py").write_text("def test_open(): pass\n")

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=QA", "-c", "user.email=qa@example.invalid",
                                        *args], cwd=folder, text=True).strip()
    git("init", "-b", "main")
    git("commit", "--allow-empty", "-m", "main")
    git("checkout", "-b", "checks")
    git("add", ".")
    git("commit", "-m", "cases")
    git("checkout", "main")
    client = user(web, session, "mobile", "viewer")
    url = "/api/projects/MOB/cases"
    branches = client.get(url + "/branches").json()
    assert branches["current"] == "checks" and branches["empty_ref"] == "main"
    assert client.get(url + "?ref=checks&kind=Mobile").json()["total"] == 1
    assert client.get(url + "?ref=main").json()["total"] == 0
    assert git("branch", "--show-current") == "main"


def test_tree_group_filter_and_activity(web, session, installation):
    folder = installation / "tests/postman/collections/Orders/api/orders/POST"
    for group in ("Pos", "Neg", "Data"):
        (folder / group).mkdir(parents=True)
        (folder / group / "test.request.yaml").write_text("method: POST\n")
    (installation / "tests/suites/again.yaml").write_text("collection: Orders\n")
    client = user(web, session, "tree", "tester")
    url = "/api/projects/ACME/cases"
    tree = client.get(url+"/tree").json()
    path = ["API", "Orders", "orders", "/api/orders", "POST"]
    assert sorted(i["tree"] for i in tree["items"]) == [path+[g] for g in ("Data", "Neg", "Pos")]
    body = dict(ref="main", snapshot=tree["snapshot"], path=path, q="neg")
    plan = client.post(url+"/plan", json=body).json()
    assert len(plan["tasks"]) == len(plan["tasks"][0]["items"]) == 1
    assert len(plan["common"]) == 2
    body.update(env="dev", suite=SUITE)
    assert client.post(url+"/launch-group", json={**body, "path": ["oops"]}).status_code == 422
    assert client.post(url+"/launch-group", json={**body, "env": "prod"}).status_code == 422
    assert session.scalar(select(func.count()).select_from(Job)) == 0
    result = client.post(url+"/launch-group", json=body)
    assert result.status_code == 201, result.text
    jobs = result.json()["jobs"]
    assert session.get(Job, jobs[0]["id"]).spec["test_ids"] == ["api/orders/POST/Neg/test"]
    assert client.get(url+"/activity", params=dict(ref="main", snapshot=body["snapshot"])).json() == jobs
    (folder/"Pos"/"next.request.yaml").write_text("method: POST\n")
    assert client.post(url+"/launch-group", json=body).status_code == 409


def test_tree_special_and_frames(web, session, installation):
    folder = installation / "mobile"
    (folder / "tests/app").mkdir(parents=True)
    (folder / "tests/app/test_view.py").write_text("def test_view(): pass\n")
    (folder / "tests/other").mkdir()
    (folder / "tests/other/test_view.py").write_text("def test_extra(): pass\n")
    (folder / "suites/hidden.yaml").write_text("paths: [tests/other]\nportal: false\n")
    url = "/api/projects/MOB/cases"
    client = user(web, session, "tree", "tester")
    tree = client.get(url+"/tree").json()
    assert all(i["tree"][0] == "Mobile" for i in tree["items"])
    body = dict(ref="main", snapshot=tree["snapshot"], path=[], env="dev")
    assert client.post(url+"/launch-group", json=body).status_code == 422
    result = client.post(url+"/launch-group", json={**body, "allow_partial": True}).json()
    assert len(result["skipped"]) == 1
    phone = agent(web, session, "phone")
    j = phone.post("/api/agent/claim", json={"capabilities": ["appium-android"]}).json()
    target = f'/api/agent/jobs/{j["id"]}/frame/1'
    view = f'/api/jobs/{j["id"]}/frame'
    frame = b"\x89PNG\r\n\x1a\nIEND\xaeB\x60\x82"
    assert agent(web, session, "other").put(target, content=frame).status_code == 409
    assert phone.put(target, content=b"bad").status_code == 422
    assert phone.put(target, content=frame).status_code == 204
    assert client.get(view).json()["number"] == 1
    assert client.get(view+"?after=1").json()["number"] is None


def test_tree_large_group():
    from portal.case_tree import plan
    suite = dict(order=1, destructive=False, gate=True, path=SUITE, name="test", hidden=False)
    tasks, skipped, _ = plan([dict(selector=str(i), id=str(i), suites=[suite]) for i in range(501)])
    assert [len(task["items"]) for task in tasks] == [500, 1] and not skipped


def test_routes_by_environment_and_mobile_menu(web, session, installation):
    settings = installation / "projects.yaml"
    data = yaml.safe_load(settings.read_text(encoding="utf8"))
    project = data["projects"]["MOB"]
    project.update(environments=["dev", "dev2"], stands={"sandbox": {"environments":["dev","dev2"]}},
                   case_targets={"sandbox":{"suites/android": "dev", "suites/ios": "dev2"}},
                   case_sections={"Начало": ["login"]})
    settings.write_text(yaml.safe_dump(data))
    mobile = installation / "mobile"
    (mobile / "suites/ios.yaml").write_text("paths: [tests/ios]\n")
    for folder in ("ios","app"):
        (mobile / "tests" / folder).mkdir(parents=True)
        (mobile / "tests" / folder / "test_auth.py").write_text("def test_login(): pass\n")
    client = user(web, session, "tree", "tester")
    url = "/api/projects/MOB/cases"
    r = client.get(url+"/tree").json()
    assert len(r["items"]) == 2 and all(x["tree"] == ["Mobile","Начало"] for x in r["items"])
    assert [m["name"] for m in r["modules"]] == ["android", "ios"]
    args = dict(ref="main",path=[],snapshot=r["snapshot"],env="dev")
    wrong = {"suites/android": "dev2", "suites/ios": "dev"}
    assert client.post(url+"/launch-group", json=dict(**args, module_envs=wrong)).status_code == 422
    exact = {"suites/android": "dev", "suites/ios": "dev2"}
    jobs = client.post(url+"/launch-group", json=dict(**args, module_envs=exact)).json()
    rows = client.get(url+"/activity", params=dict(ref="main",snapshot=r["snapshot"],env="dev2")).json()
    assert len(rows) == 1 and rows[0]["env"] == "dev2"
    assert {j["target"] for j in jobs["jobs"]} == {"dev","dev2"}


def test_common_suite_beats_individual_priority_and_records_selected_gate(web, session, installation):
    from portal.models import TestResult
    root = installation / "tests"
    folder = root / "postman/collections/Orders/api/orders/Pos"
    folder.mkdir(parents=True)
    for name in ("A", "B"):
        (folder / f"{name}.request.yaml").write_text("method: POST\n")
    (root / "suites/tiny.yaml").write_text("collection: Orders\nitems: [api/orders/Pos/A]\nportal: {order: 1}\n")
    (root / SUITE).write_text("collection: Orders\ngate: tiny.yaml\nportal: {order: 10}\n")
    client = user(web, session, "tree", "tester")
    url = "/api/projects/ACME/cases"
    tree = client.get(url+"/tree").json()
    data = dict(ref="main", snapshot=tree["snapshot"], path=tree["items"][0]["tree"])
    plan = client.post(url+"/plan", json=data).json()
    assert len(plan["tasks"]) == 1 and plan["tasks"][0]["suite"] == SUITE
    result = client.post(url+"/launch-group", json=dict(**data, env="dev")).json()
    assert len(result["jobs"]) == 1 and not result["batch"]
    job = session.get(Job, result["jobs"][0]["id"])
    assert set(job.spec["test_ids"]) == {"api/orders/Pos/A","api/orders/Pos/B"}
    job.run_id = "ACME-20261217-010000-smoke"
    session.add(Run(id=job.run_id, project="ACME", suite="smoke", path="runs/1", source_hash="a"*64,
                    passed=1, tests=2, failed=1, stand_name="dev"))
    session.flush()
    for pos, name in enumerate(("A","B")):
        session.add(TestResult(run_id=job.run_id, position=pos, name=name, path="api/orders/Pos/"+name,
                               gate=name!="B", verdict="failed" if name=="B" else "passed"))
    session.commit()
    for i in tree["items"]:
        args = dict(ref="main",snapshot=tree["snapshot"],identity=i["id"])
        row, = client.get(url+"/detail",params=args).json()["history"]
        assert row["gate"] == (i["title"]=="A")
        assert row["matched_by"]=="id" and row["verdict"]==("passed" if i["title"]=="A" else "failed")
        assert row["summary"] == dict(tests=2,passed=1,failed=1,errors=0,no_checks=0,skipped=0,gate_failed=False)
        assert not client.get(url+"/detail",params=dict(**args,env="main")).json()["history"]

    from portal.models import Bug
    body = "# BUG-ACME-0001\n## Где воспроизводится\n| Тест | Операция | Прогон |\n"
    body += "| --- | --- | --- |\n| `api/orders/Pos/B` | POST | тест |\n"
    for n, source in enumerate([body,body,body+"\n## Еще\n| `api/orders/Pos/A` | текст |", "api/orders/Pos/A"],1):
        session.add(Bug(id=f"BUG-ACME-{n:04}",project="ACME",number=n,title="Дефект",source_hash="x",
                        restricted=n==2,body=source))
    session.commit()
    params = dict(ref="main",snapshot=tree["snapshot"])
    out = client.get(url+"/outcomes",params=params).json()
    ids = {i["title"]:i["id"] for i in tree["items"]}
    assert out["latest"][ids["A"]]["verdict"]=="passed"
    assert out["latest"][ids["B"]]["verdict"]=="failed"
    assert ids["A"] not in out["bugs"]
    assert [b["id"] for b in out["bugs"][ids["B"]]] == ["BUG-ACME-0003","BUG-ACME-0001"]
    assert not client.get(url+"/outcomes",params=dict(params,targets='{"":"main"}')).json()["latest"]
    assert client.get(url+"/outcomes",params=dict(params,targets='{"":"bad"}')).status_code==422


def test_outcomes_variants_newest_run_and_external_bug(web, session, installation):
    from portal.models import TestResult, Bug
    from portal.importer import parse_bug
    root = installation / "mobile"
    (root/"tests/app").mkdir(parents=True)
    (root/"tests/app/test_demo.py").write_text("def test_form(): pass\ndef test_other(): pass\n")
    (root/"catalog").mkdir()
    cards = {"tests/app/test_demo.py::test_form":dict(id="W12", kind="Web", version="2", title="Вход")}
    (root/"catalog/tests.json").write_text(json.dumps(dict(schema=1, tests=cards)))
    client = user(web, session, "tree", "tester")
    url = "/api/projects/MOB/cases"
    tree = client.get(url+"/tree").json()
    assert parse_bug("# BUG-ACME-0001. Demo\n| Найден | [run](/api/runs/BFF-WEB-20261211-123456-check/allure) |")["run_id"] == "BFF-WEB-20261211-123456-check"
    session.add(Project(code="MOB",title="MOB"))
    session.flush()
    for i, verdicts in enumerate([["failed","passed"],["passed"],["passed","failed"]]):
        rid=f"MOB-20261217-12345{i}-demo"
        session.add(Run(id=rid,project="MOB",suite="android",started=datetime(2026,12,17,12,34,i),
                        path=f"runs/{i}",source_hash="h",stand_name="dev"))
        session.flush()
        for n,v in enumerate(verdicts):
            session.add(TestResult(run_id=rid,position=n,path=f"tests/app/test_demo::test_form[{n}]",
                                   name="form",verdict=v,gate=False))
        if i==0:
            source = f"# BUG-ACME-0001\n| Найден | 17.12.2026, W12, [Allure](/api/runs/{rid}/allure) |"
            session.add(Bug(id="BUG-ACME-0001",project="ACME",number=1,title="Ошибка",source_hash="x",body=source))
            session.add(Bug(id="BUG-ACME-0002",project="ACME",number=2,title="Чужой",source_hash="x",
                            body=source.replace(rid,"ACME-20261217-123450-demo")))
        session.commit()
        data=client.get(url+"/outcomes",params=dict(ref="main",snapshot=tree["snapshot"])).json()
        assert list(data["latest"])==["W12"]
        assert data["latest"]["W12"]["verdict"]==("passed" if i==1 else "failed")
        assert data["latest"]["W12"]["variants"]==len(verdicts)
        assert [b["id"] for b in data["bugs"]["W12"]]==["BUG-ACME-0001"]


def test_catalog_execution_and_filtered_group(web, session, installation):
    from portal.models import TestResult

    folder = installation / "tests/postman/collections/Orders/api"
    folder.mkdir(parents=True)
    for name in ("first", "second"):
        (folder / f"{name}.request.yaml").write_text(yaml.safe_dump(dict(
            method="POST", url="{{baseUrl}}/order", description="**Проверяет:** Создание заказа",
            body={"content": '{"password":"private-field","id":"{{id}}"}'})))
    client = user(web, session, "catalog", "tester")
    url = "/api/projects/ACME/cases"
    tree = client.get(url+"/tree").json()
    ids = {i["title"]: i["id"] for i in tree["items"]}
    args = dict(snapshot=tree["snapshot"], ref="main")
    group = dict(**args, path=[], identities=[ids["first"]])
    planned = client.post(url+"/plan", json=group).json()
    assert planned["tasks"][0]["items"] == [ids["first"]]
    for extra in ({"identities":[]}, {"identities":["missing"]}, {"q":"second"},
                  {"identities":[ids["first"]]*2}):
        assert client.post(url+"/launch-group", json={**group, "env":"dev", **extra}).status_code in (409,422)
    launch = client.post(url+"/launch-group", json=dict(group,env="dev")).json()
    job = session.get(Job, launch["jobs"][0]["id"])
    assert job.spec["test_ids"] == ["api/first"]
    job.run_id = "ACME-20261217-010000-smoke"
    record = Run(id=job.run_id, project="ACME", suite="smoke", path="runs/one", source_hash="abc",
                 passed=1, tests=1, stand_name="dev")
    record.results = [TestResult(position=0, name="first", path="api/first", verdict="passed", code=201)]
    session.add(record)
    session.commit()
    directory = installation / "results/runs/one"
    directory.mkdir(parents=True)
    row = dict(path="api/first", verdict="passed", code=201, method="POST",
               url="https://user:private-auth@example.org/orders?key=private-query",
               request_headers="Authorization: private-auth\nContent-Type: application/json",
               request_body='{"id":2,"nested":[{"access_token":"private-field"}]}',
               response_body='{"order":"new"}', response_headers="Set-Cookie: private-cookie",
               assertions=[dict(name="Created",ok=True),dict(name="Skipped",skipped=True)])
    (directory/"results.json").write_text(json.dumps(dict(executions=[row])))
    details = client.get(url+"/detail",params=dict(**args,identity=ids["first"])).json()
    assert "private-" not in str(details)
    assert details["item"]["outline"]["notes"] == ["Создание заказа"]
    assert details["history"][0]["position"] == 0
    params = dict(**args, identity=ids["first"], position=0, run=record.id)
    data = client.get(url+"/execution",params=params).json()
    assert "private-" not in str(data)
    assert json.loads(data["http"]["request"])["id"] == 2
    assert data["http"]["code"] == 201 and json.loads(data["http"]["response"])["order"] == "new"
    assert [c["status"] for c in data["checks"]] == ["passed", "skipped"]
    from base64 import b64encode, b64decode

    image = "a" * 32
    other = "b" * 32
    png = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    path = directory / "allure-report.html"

    def embed(key, data):
        return f'd("data/{key}","{b64encode(data).decode()}")'

    def step(key):
        return dict(type="attachment", link=dict(id=key, name="Created", ext=".png", contentType="image/png"))

    result = dict(fullName="Orders/api/first", steps=[dict(name="Create", steps=[step(image)])])
    report = embed("test-results/order.json", json.dumps(result).encode())
    attachment = "attachments/" + image + ".png"
    good = report + embed(attachment, png) + embed("attachments/" + other + ".png", png)
    path.write_text(good)
    endpoint = url + "/execution/screenshot"
    shot = dict(params, image=image)
    steps = client.get(url+"/execution", params=params).json()["steps"]
    assert steps[-1]["screenshot"] == image and steps[-1]["depth"] == 1
    response = client.get(endpoint, params=shot)
    assert response.content == png and response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get(endpoint, params=dict(shot, image=other)).status_code == 404
    assert client.get(endpoint, params=dict(shot, image="../other")).status_code == 422
    for extra in (dict(identity=ids["second"]), dict(position=1), dict(env="main"), dict(run="other")):
        assert client.get(url+"/execution",params={**params,**extra}).status_code == 404
        assert client.get(endpoint, params={**shot, **extra}).status_code == 404
    for invalid in (report, report + embed(attachment, b"HTML"), good + embed(attachment, png), good + report):
        path.write_text(invalid)
        assert client.get(endpoint, params=shot).status_code == 404
    path.write_text(good)
    row["groups"] = ["sg-restricted"]
    (directory/"results.json").write_text(json.dumps(dict(executions=[row])))
    assert client.get(endpoint, params=shot).status_code == 404
    record.results[0].groups = ["sg-restricted"]
    session.commit()
    assert client.get(url+"/execution",params=params).status_code == 404
    assert client.get(endpoint, params=shot).status_code == 404


def multi_profile(folder):
    file = folder / "projects.yaml"
    config = yaml.safe_load(file.read_text(encoding="utf8"))
    root = config["projects"]["ACME"]
    stand = root["stands"]["dev"]
    stand["power_state_file"] = str(folder / "power.json")
    stand["commands"].update(stop="./stand.sh stop", pause="./stand.sh pause")
    root.update(profile_title="API", directions=["API"], test_profiles={"ACME-WEB": dict(
        title="Web", tests="mobile", results="results-web", runner="pytest", capability="ui-test",
        tests_url="https://git/web.git", results_url="https://git/results-web.git",
        directions=["Web","E2E"], stand_environments={"dev":["browser"]})})
    file.write_text(yaml.safe_dump(config), encoding="utf8")
    return config


def test_profiles_share_one_stand_and_keep_old_jobs(web, session, installation):
    from portal.registry import load_registry
    from portal.stands import lock_key
    multi_profile(installation)
    session.add(Project(code="ACME-WEB",title="Previously separate"))
    session.flush()
    session.add(Run(id="ACME-WEB-20260101-114500-demo",project="ACME-WEB",suite="android",path="runs/old",
                    source_hash="abc",stand_name="browser",started=datetime(2026,1,1,11,45)))
    session.commit()
    client = user(web, session, "qa", "tester")
    def power(state):
        (installation/"power.json").write_text(json.dumps(dict(state=state,observed_at=datetime.now(UTC).isoformat())))
    def browser_claim():
        return worker.post("/api/agent/claim",json={"capabilities":["ui-test"]})
    setup = {x["code"]:x for x in client.get("/api/projects").json()}
    assert set(setup)=={"ACME","MOB"}
    assert [v["runner"] for v in setup["ACME"]["profiles"]] == ["newman","pytest"]
    assert client.get("/api/projects/ACME-WEB/stands").json()==[]
    power("stopped")
    payload=run_request(profile="ACME-WEB",env="browser",suite="suites/android.yaml")
    assert client.post("/api/jobs",json=payload).status_code==409
    power("ready")
    for bad in [dict(profile="MOB"),dict(env="dev"),dict(profile="ACME")]:
        assert client.post("/api/jobs",json=dict(payload,**bad)).status_code==422
    run=client.post("/api/jobs",json=payload)
    assert run.status_code==201, run.text
    profile_job=session.get(Job,run.json()["id"])
    assert profile_job.spec["project"]=="ACME-WEB" and profile_job.spec["stand"]=="dev"
    assert profile_job.spec["runner"]=="pytest" and profile_job.spec["tests_url"]=="https://git/web.git"
    api=agent(web,session,"api-agent")
    worker=agent(web,session,"web-agent")
    assert claim(api) is None
    write_info(installation)
    picked = browser_claim().json()
    assert picked["id"] == profile_job.id
    assert picked["spec"]["product"]["commits"] == {"app": "abc1234"}
    assert client.post("/api/projects/ACME/stands/dev/stop",json={"confirm":True}).status_code==409
    card=dev_stand(client)
    assert card["busy"] and card["environments"]==["dev","browser"] and card["runs"][0]["env"]=="browser"
    assert client.get("/api/runs?project=ACME").json()["total"]==1
    other=client.post("/api/jobs",json=run_request()).json()
    assert claim(api) is None
    assert client.get("/api/jobs?project=ACME&stand=dev").json()["total"]==2
    assert "ACME-WEB" not in {p["code"] for p in client.get("/api/jobs/filters").json()}
    finish(worker,run.json())
    assert claim(api)["id"]==other["id"]
    finish(api,other)
    assert not dev_stand(client)["busy"]
    registry=load_registry(session)
    assert lock_key(registry.get("ACME-WEB"),profile_job)=="ACME:stand:dev"
    assert client.post("/api/projects/ACME/stands/dev/pause",json={}).status_code==201
    assert client.post("/api/jobs",json=payload).status_code==409
    assert client.post("/api/jobs",json={k:v for k,v in dict(payload,project="ACME-WEB").items() if k!="profile"}).status_code==409


@pytest.mark.parametrize("case", ["collision","missing","ambiguous","override","unknown"])
def test_invalid_profile_cannot_replace_another_project(session, installation, case):
    from portal.registry import load_registry
    config=multi_profile(installation)
    profiles=config["projects"]["ACME"]["test_profiles"]
    data=profiles["ACME-WEB"]
    if case=="collision":
        profiles["MOB"]=profiles.pop("ACME-WEB")
    elif case=="missing":
        data["stand_environments"]={"other":["browser"]}
    elif case=="ambiguous":
        data["stand_environments"]["dev"]=["browser","browser"]
    elif case=="override":
        data["stands"]={"dev":{}}
    else:
        data["runner"]="missing"
    (installation/"projects.yaml").write_text(yaml.safe_dump(config))
    registry=load_registry(session)
    assert "ACME" in registry.errors and set(registry.projects)=={"MOB"}


def test_picker_and_bug_lookup(web, session, installation):
    index = installation / "tests" / "suites" / "portal.json"
    client = user(web, session, "ann", "tester")
    url = "/api/projects/ACME/catalog"
    lookup = url + "/bug-suites"
    assert client.get(lookup, params={"bug": "225"}).json()["suites"] == []
    data = {"groups": {"Заказы": [SUITE, DANGEROUS]}, "bugs": {"BUG-ACME-0225": [DANGEROUS]}}
    index.write_text(json.dumps(data))
    catalog = client.get(url + "?picker=true").json()
    assert catalog["suite_groups"] == {SUITE: "Заказы"}
    assert [s["path"] for s in catalog["suites"]] == [SUITE]
    assert len(client.get(url).json()["suites"]) == 2
    for key in ("225", "0225", "bug-acme-0225"):
        result = client.get(lookup, params={"bug": key}).json()
        assert result["bug"] == "BUG-ACME-0225"
        assert result["suites"][0]["path"] == DANGEROUS
        assert result["suites"][0]["destructive"]
    assert client.get(lookup, params={"bug": "22"}).json()["suites"] == []
    assert client.get(lookup, params={"bug": "225", "ref": "../main"}).status_code == 422
    data["bugs"]["OTHER-225"] = [SUITE]
    index.write_text(json.dumps(data))
    assert client.get(lookup, params={"bug": "225"}).status_code == 409
    data["bugs"]["OTHER-225"] = ["suites/../secrets.yaml"]
    index.write_text(json.dumps(data))
    assert client.get(lookup, params={"bug": "OTHER-225"}).status_code == 422


def test_only_linked_public_bug_screens(web, session, installation):
    from portal.models import Bug
    key = "BUG-ACME-0225"
    base = f"/api/bugs/{key}/screens/"
    folder = installation / "results" / "bugs" / "attachments" / key / "screens"
    folder.mkdir(parents=True)
    image = b"\x89PNG\r\n\x1a\n"
    (folder / "step-02.png").write_bytes(image)
    (folder / "extra.png").write_bytes(image)
    (folder / "text.png").write_text("not png")
    bug = Bug(id=key, number=225, project="ACME", title="Тест", source_hash="1",
              body=f"[Вход]({base}step-02.png) [Текст]({base}text.png)")
    session.add(bug)
    session.commit()
    client = user(web, session, "ann", "viewer")
    result = client.get(base + "step-02.png")
    assert result.content == image and result.headers["content-type"] == "image/png"
    for name in ("extra.png", "text.png", "step-02.html"):
        assert client.get(base + name).status_code == 404
    bug.restricted = True
    session.commit()
    assert client.get(base + "step-02.png").status_code == 404


def test_bug_screen_from_separate_results_mirror(web, session, installation):
    from portal.models import Bug
    key = "BUG-ACME-0051"
    base = f"/api/bugs/{key}/screens/"
    mirror = installation / "separate-results" / "bugs"
    folder = mirror / "attachments" / key / "screens"
    folder.mkdir(parents=True)
    image = b"\x89PNG\r\n\x1a\n"
    (folder / "screen.png").write_bytes(image)
    # Windows позволяет создать точку соединения каталогов без прав на символьную ссылку.
    def link_dir(link, target):
        import os
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)

    link_dir(installation / "results" / "bugs", mirror)
    link_dir(mirror / "attachments" / "BUG-ACME-0052", folder.parent)
    other = "BUG-ACME-0052"
    alias = f"/api/bugs/{other}/screens/screen.png"
    session.add(Bug(id=other, number=52, project="ACME", title="Ссылка", source_hash="2",
                    body=f"[Экран]({alias})"))
    session.add(Bug(id=key, number=51, project="ACME", title="Снимок", source_hash="1",
                    body=f"[Экран]({base}screen.png)"))
    session.commit()
    client = user(web, session, "ann", "viewer")
    assert client.get(base + "screen.png").content == image
    assert client.get(alias).status_code == 404
