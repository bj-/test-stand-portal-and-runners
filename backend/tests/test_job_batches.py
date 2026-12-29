"""Пакеты проверяются только на искусственных репозиториях и локальной SQLite."""
import subprocess
from uuid import UUID

import pytest
from sqlalchemy import func, select

from portal import auth, jobs
from portal.models import Job
from test_jobs import (DANGEROUS, SUITE, agent, claim, installation, run_request, session, user, web)

SECOND = "suites/Orders/second.yaml"


@pytest.fixture
def two_suites(installation):
    root = installation / "tests"
    (root / SECOND).write_text("collection: Orders\ngate: suites/gate.yaml\n", encoding="utf-8")
    collection = root / "postman/collections/Orders/api"
    collection.mkdir(parents=True)
    (collection / "P01.request.yaml").write_text("method: GET\n", encoding="utf-8")
    return root


def batch_request(**extra):
    return {"project": "ACME", "env": "dev", "suites": [{"suite": SUITE}, {"suite": SECOND}], **extra}


def test_batch_preserves_suite_order_and_duplicate_test_runs(web, session, two_suites):
    client = user(web, session, "ann", "tester")
    response = client.post("/api/job-batches", json=batch_request(
        tags=["sg-a"], suites=[{"suite": SECOND, "test_ids": ["api/P01"]},
                              {"suite": SUITE, "test_ids": ["api/P01"]}]))
    assert response.status_code == 201, response.text
    batch = response.json()
    assert str(UUID(batch["id"])) == batch["id"]
    assert (batch["total"], batch["finished"], batch["status"]) == (2, 0, "queued")
    assert batch["created"].endswith("Z")
    assert batch["counts"] == {"queued": 2, "running": 0, "done": 0, "failed": 0, "cancelled": 0}
    members = session.scalars(select(Job).order_by(Job.id)).all()
    assert [job.spec["suite"] for job in members] == [SECOND, SUITE]
    assert all(job.batch_id == batch["id"] and job.spec["test_ids"] == ["api/P01"] and
               job.spec["tags"] == ["sg-a"] for job in members)
    assert client.get(f"/api/job-batches/{batch['id']}").json() == batch
    assert all(job["batch_id"] == batch["id"] for job in client.get("/api/jobs").json()["items"])
    single = client.post("/api/jobs", json=run_request()).json()
    assert single["batch_id"] is None


@pytest.mark.parametrize("invalid", [
    {"suite": "suites/missing.yaml"}, {"suite": DANGEROUS}, {"suite": SECOND, "test_ids": []},
    {"suite": SECOND, "test_ids": ["missing"]}, {"suite": SECOND, "tests": ["bad\nfilter"]},
    {"suite": SECOND, "test_ids": ["api/P01"], "tests": ["P01"]},
])
def test_invalid_last_member_never_queues_first(web, session, two_suites, monkeypatch, invalid):
    client = user(web, session, "ann", "tester")
    def cannot_queue(*args, **kwargs):
        pytest.fail("валидация пакета должна завершиться до queue_run")
    monkeypatch.setattr(jobs, "queue_run", cannot_queue)
    response = client.post("/api/job-batches", json=batch_request(suites=[{"suite": SUITE}, invalid]))
    assert response.status_code == 422, response.text
    assert session.scalar(select(func.count()).select_from(Job)) == 0


@pytest.mark.parametrize("suites", [[], [{"suite": SUITE}] * 2,
                                    [{"suite": f"suites/{i}.yaml"} for i in range(21)]])
def test_batch_size_and_unique_suites(web, session, suites):
    assert user(web, session, "ann", "tester").post(
        "/api/job-batches", json=batch_request(suites=suites)).status_code == 422
    assert session.scalar(select(func.count()).select_from(Job)) == 0


@pytest.mark.parametrize("role,status", [("admin", 201), ("tester", 201), ("developer", 201), ("viewer", 403)])
def test_batch_create_roles(web, session, two_suites, role, status):
    client = user(web, session, "ann", role)
    assert client.post("/api/job-batches", json=batch_request()).status_code == status


def test_batch_read_permissions_and_missing(web, session, two_suites):
    batch = user(web, session, "ann", "tester").post("/api/job-batches", json=batch_request()).json()
    url = f"/api/job-batches/{batch['id']}"
    assert web().get(url).status_code == 200  # тот же гостевой просмотр, что у jobs
    assert user(web, session, "vic", "viewer").get(url).status_code == 200
    for role in ("llm", "agent"):
        client = web()
        client.headers["Authorization"] = f"Bearer {auth.create_token(session, role, role)}"
        assert client.get(url).status_code == 403
        assert client.post("/api/job-batches", json=batch_request()).status_code == 403
    assert web().post("/api/job-batches", json=batch_request()).status_code == 401
    assert web().get("/api/job-batches/no-such-batch").status_code == 404


def test_progress_logs_runs_and_sequential_claims(web, session, two_suites):
    client = user(web, session, "ann", "tester")
    batch = client.post("/api/job-batches", json=batch_request()).json()
    url = f"/api/job-batches/{batch['id']}"
    first, second = [job["id"] for job in batch["jobs"]]
    worker = agent(web, session)
    assert claim(worker)["id"] == first
    assert claim(worker) is None
    progress = client.get(url).json()
    assert (progress["status"], progress["finished"]) == ("running", 0)
    assert progress["counts"]["running"] == 1
    for job_id, outcome in ((first, "done"), (second, "failed")):
        if job_id == second:
            assert client.get(url).json()["status"] == "running"  # между двумя выдачами
            assert claim(worker)["id"] == second
        assert worker.post(f"/api/agent/jobs/{job_id}/log", json={"text": f"log {job_id}"}).status_code == 200
        assert worker.post(f"/api/agent/jobs/{job_id}/finish", json={
            "status": outcome, "run_id": f"ACME-20260101-100000-{job_id}"}).status_code == 200
        assert client.get(f"/api/jobs/{job_id}").json()["log"] == f"log {job_id}"
    final = client.get(url).json()
    assert (final["status"], final["finished"], final["counts"]["done"], final["counts"]["failed"]) == ("mixed", 2, 1, 1)
    assert len({job["run_id"] for job in final["jobs"]}) == 2


@pytest.mark.parametrize("outcome", ["done", "failed", "cancelled"])
def test_uniform_terminal_batch_status(web, session, two_suites, outcome):
    client = user(web, session, "ann", "tester")
    batch = client.post("/api/job-batches", json=batch_request()).json()
    worker = agent(web, session)
    for item in batch["jobs"]:
        if outcome == "cancelled":
            assert client.post(f"/api/jobs/{item['id']}/cancel").status_code == 200
        else:
            assert claim(worker)["id"] == item["id"]
            worker.post(f"/api/agent/jobs/{item['id']}/finish", json={"status": outcome})
    final = client.get(f"/api/job-batches/{batch['id']}").json()
    assert (final["status"], final["finished"], final["counts"][outcome]) == (outcome, 2, 2)


def git(root, *args):
    subprocess.run(["git", "-c", f"safe.directory={root}", "-C", str(root), *args],
                   check=True, capture_output=True, timeout=20)


@pytest.mark.parametrize("exact", [False, True])
def test_full_and_exact_batch_use_ref_safety(web, session, two_suites, exact):
    root = two_suites
    if exact:
        (root / "postman/collections/Orders/api/P01.request.yaml").write_text(
            'method: GET\nscripts:\n  - type: beforeRequest\n    code: needFlag("allowDestructive")\n', encoding="utf-8")
    git(root, "init", "-b", "main")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "safe")
    git(root, "checkout", "-b", "feature")
    # В main набор безопасный; в feature — разрушающий. Рабочее дерево снова main.
    (root / SECOND).write_text("only: destructive\ncollection: Orders\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "dangerous")
    git(root, "checkout", "main")
    selection = {"suite": SECOND, **({"test_ids": ["api/P01"]} if exact else {})}
    developer = user(web, session, "dev", "developer")
    tester = user(web, session, "tester", "tester")
    assert developer.post("/api/job-batches", json=batch_request(ref="feature", suites=[{"suite": SUITE}, selection])).status_code == 403
    assert tester.post("/api/job-batches", json=batch_request(ref="feature", suites=[{"suite": SUITE}, selection])).status_code == 422
    assert session.scalar(select(func.count()).select_from(Job)) == 0
    assert tester.post("/api/job-batches", json=batch_request(ref="feature", destructive=True, suites=[selection])).status_code == 201
    assert tester.post("/api/jobs", json=run_request(suite=SECOND, ref="feature")).status_code == 422
    assert tester.post("/api/jobs", json=run_request(suite=SECOND, ref="missing")).status_code == 422


@pytest.mark.parametrize("extra", [{"ref": "main\n"}, {"ref": "missing"}, {"tags": ["ok\n"]},
                                  {"groups": ["ok\n"]}, {"env": "PROD"}])
def test_shared_options_rejected_atomically(web, session, two_suites, extra):
    client = user(web, session, "ann", "tester")
    assert client.post("/api/job-batches", json=batch_request(**extra)).status_code == 422
    assert session.scalar(select(func.count()).select_from(Job)) == 0


@pytest.mark.parametrize("tests", [[], ["legacy"]])
def test_full_and_legacy_do_not_require_static_discovery(web, session, installation, tests):
    root = installation / "mobile"
    (root / "suites/android.yaml").write_text("paths: [tests/test_app.py::dynamic]\n", encoding="utf-8")
    # Ни корректность Python, ни поддержка nodeid в static discovery не нужны для полного запуска.
    (root / "broken.py").write_text("this is not valid python !", encoding="utf-8")
    client = user(web, session, "ann", "tester")
    options = {"project": "MOB", "env": "dev"}
    selection = {"suite": "suites/android.yaml", "tests": tests}
    assert client.post("/api/jobs", json={**options, **selection}).status_code == 201
    assert client.post("/api/job-batches", json={**options, "suites": [selection]}).status_code == 201
    assert client.post("/api/jobs", json={**options, **selection, "tests": [], "test_ids": ["unknown"]}).status_code == 422


@pytest.fixture
def mixed_suite(two_suites):
    collection = two_suites / "postman/collections/Orders/api"
    (collection / "P01.request.yaml").write_text(
        'method: GET\ndescription: "**Метаданные теста:** метки `smoke`"\n', encoding="utf-8")
    (collection / "unsafe.request.yaml").write_text(
        'method: POST\ndescription: "**Метаданные теста:** метки `sg-fixture`"\n'
        'scripts:\n  - type: beforeRequest\n    code: needFlag("allowDestructive")\n', encoding="utf-8")
    return two_suites


@pytest.mark.parametrize("options,selection,counts", [
    ({}, {}, (1, 1)),
    ({"tags": ["smoke"]}, {}, (0, 1)),
    ({"groups": ["sg-fixture"]}, {}, (1, 0)),
    ({}, {"tests": ["p01"]}, (0, 1)),
    ({}, {"test_ids": ["api/unsafe"]}, (1, 0)),
    ({}, {"test_ids": ["api/unsafe", "api/P01"]}, (1, 1)),
])
def test_preview_counts_selection_without_queue(web, session, mixed_suite, monkeypatch, options, selection, counts):
    def cannot_mutate(*args, **kwargs):
        pytest.fail("предпросмотр не должен создавать задачи или изменять стенд")
    monkeypatch.setattr(jobs, "queue_run", cannot_mutate)
    monkeypatch.setattr(jobs, "_run_target", cannot_mutate)
    client = user(web, session, "preview", "developer")
    result = client.post("/api/job-batches/preview", json=batch_request(
        **options, suites=[{"suite": SUITE, **selection}]))
    assert result.status_code == 200, result.text
    assert result.json() == {"suites": [{"suite": SUITE, "commit": None,
                                         "destructive_count": counts[0], "safe_count": counts[1]}]}
    assert session.scalar(select(func.count()).select_from(Job)) == 0


@pytest.mark.parametrize("only,counts", [("destructive", (1, 0)), ("functional", (0, 1)), ("security", (0, 0))])
def test_preview_honors_suite_only_and_allows_decision_before_consent(web, session, mixed_suite, only, counts):
    (mixed_suite / SECOND).write_text(f"collection: Orders\nonly: {only}\n", encoding="utf-8")
    client = user(web, session, "preview", "developer")
    request = batch_request(suites=[{"suite": SECOND}])
    response = client.post("/api/job-batches/preview", json=request)
    assert response.status_code == 200, response.text
    item = response.json()["suites"][0]
    assert (item["destructive_count"], item["safe_count"]) == counts
    if only == "destructive":
        assert client.post("/api/job-batches", json=request).status_code == 403
        assert client.post("/api/job-batches/preview", json={**request, "destructive": True}).status_code == 403


@pytest.mark.parametrize("selection,options", [
    ({"test_ids": ["missing"]}, {}), ({"test_ids": []}, {}),
    ({"test_ids": ["api/P01", "api/P01"]}, {}),
    ({"test_ids": ["api/P01"], "tests": ["P01"]}, {}),
    ({"test_ids": ["api/unsafe"]}, {"tags": ["smoke"]}),
    ({}, {"ref": "missing"}), ({}, {"tags": ["bad\n"]}), ({}, {"env": "PROD"}),
])
def test_preview_preserves_selection_validation(web, session, mixed_suite, selection, options):
    client = user(web, session, "preview", "tester")
    response = client.post("/api/job-batches/preview", json=batch_request(
        **options, suites=[{"suite": SUITE, **selection}]))
    assert response.status_code == 422, response.text
    assert session.scalar(select(func.count()).select_from(Job)) == 0


def test_preview_checks_ref_commit_and_supports_suites_from_branch(web, session, mixed_suite):
    root = mixed_suite
    git(root, "init", "-b", "main")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "mixed")
    git(root, "checkout", "-b", "feature")
    (root / SECOND).write_text("collection: Orders\nonly: destructive\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "only unsafe")
    git(root, "checkout", "main")
    client = user(web, session, "preview", "tester")
    request = batch_request(ref="feature", suites=[{"suite": SECOND}])
    response = client.post("/api/job-batches/preview", json=request)
    assert response.status_code == 200, response.text
    (item,) = response.json()["suites"]
    assert (item["destructive_count"], item["safe_count"]) == (1, 0)
    assert len(item["commit"]) == 40
    request["suites"][0]["tests_commit"] = "0" * 40
    assert client.post("/api/job-batches/preview", json=request).status_code == 409
    request["suites"][0]["tests_commit"] = item["commit"]
    assert client.post("/api/job-batches/preview", json=request).status_code == 200


@pytest.mark.parametrize("only,counts", [(None, (0, None)), ("destructive", (None, 0))])
def test_pytest_preview_reports_unknown_runtime_count(web, session, installation, only, counts):
    root = installation / "mobile"
    (root / "suites/android.yaml").write_text(
        "paths: [tests/test_app.py::dynamic]\n" + (f"only: {only}\n" if only else ""), encoding="utf-8")
    (root / "test_broken.py").write_text("invalid python !", encoding="utf-8")
    client = user(web, session, "preview", "tester")
    response = client.post("/api/job-batches/preview", json={"project": "MOB", "env": "dev",
                                                            "suites": [{"suite": "suites/android.yaml"}]})
    assert response.status_code == 200, response.text
    item = response.json()["suites"][0]
    assert (item["destructive_count"], item["safe_count"]) == counts


def test_preview_requires_run_permission_and_mixed_run_needs_no_destructive_right(web, session, mixed_suite):
    request = batch_request(suites=[{"suite": SUITE, "test_ids": ["api/P01", "api/unsafe"]}])
    assert web().post("/api/job-batches/preview", json=request).status_code == 401
    assert user(web, session, "viewer", "viewer").post("/api/job-batches/preview", json=request).status_code == 403
    developer = user(web, session, "developer", "developer")
    assert developer.post("/api/job-batches/preview", json=request).status_code == 200
    created = developer.post("/api/job-batches", json=request)
    assert created.status_code == 201, created.text
    job = session.get(Job, created.json()["jobs"][0]["id"])
    assert job.spec["destructive"] is False and job.spec["test_ids"] == ["api/P01", "api/unsafe"]
    assert developer.post("/api/job-batches", json={**request, "destructive": True}).status_code == 403


def test_preview_destructive_only_with_missing_flags_still_needs_decision(web, session, two_suites):
    # only:destructive может не совпасть со статическими флагами запросов.
    client = user(web, session, "preview", "developer")
    response = client.post("/api/job-batches/preview", json=batch_request(suites=[{"suite": DANGEROUS}]))
    assert response.status_code == 200, response.text
    assert response.json()["suites"] == [{"suite": DANGEROUS, "commit": None,
                                         "destructive_count": None, "safe_count": 0}]
    assert client.post("/api/job-batches", json=batch_request(suites=[{"suite": DANGEROUS}])).status_code == 403


@pytest.mark.parametrize("exact", [False, True])
def test_preview_discovery_fallback_does_not_weaken_exact_or_sha(web, session, mixed_suite, monkeypatch, exact):
    def dynamic_discovery(*args, **kwargs):
        raise ValueError("synthetic unsupported discovery")
    monkeypatch.setattr(jobs, "selection_preview", dynamic_discovery)
    selection = {"suite": SUITE, **({"test_ids": ["api/P01"]} if exact else {"tests": ["P01"]})}
    client = user(web, session, "preview", "tester")
    request = batch_request(suites=[selection])
    response = client.post("/api/job-batches/preview", json=request)
    if exact:
        assert response.status_code == 422
    else:
        assert response.status_code == 200, response.text
        assert response.json()["suites"] == [{"suite": SUITE, "commit": None,
                                             "destructive_count": None, "safe_count": None}]
    request["suites"][0]["tests_commit"] = "0" * 40
    assert client.post("/api/job-batches/preview", json=request).status_code == 409


def test_preview_package_reuses_repository_and_request_cache(web, session, mixed_suite, monkeypatch):
    from portal import test_catalog

    repositories, requests = [], []
    repository = jobs.Repository
    request_info = test_catalog.request_info
    def track_repository(*args, **kwargs):
        result = repository(*args, **kwargs)
        repositories.append(result)
        return result
    def track_request(*args, **kwargs):
        requests.append(args)
        return request_info(*args, **kwargs)
    monkeypatch.setattr(jobs, "Repository", track_repository)
    monkeypatch.setattr(test_catalog, "request_info", track_request)
    suites = []
    for index in range(20):
        suite = f"suites/Orders/preview-{index}.yaml"
        (mixed_suite / suite).write_text("collection: Orders\n", encoding="utf-8")
        suites.append({"suite": suite})
    client = user(web, session, "preview", "tester")
    response = client.post("/api/job-batches/preview", json=batch_request(suites=suites))
    assert response.status_code == 200, response.text
    assert len(response.json()["suites"]) == 20
    assert len(repositories) == 1 and len(requests) == 2
    assert all((item["destructive_count"], item["safe_count"]) == (1, 1)
               for item in response.json()["suites"])
