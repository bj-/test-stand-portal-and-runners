import json
from types import SimpleNamespace

import pytest

from index_runs import PROJECT, ready_result


@pytest.fixture
def output(tmp_path, request):
    suite = getattr(request, "param", "Web")
    job = SimpleNamespace(id=42, run_id=f"{PROJECT}-20261209-012345-{suite}")
    results, artifacts = tmp_path / "results", tmp_path / "artifacts"
    run = results / "runs" / "2026" / "12" / job.run_id
    run.mkdir(parents=True)
    report = artifacts / job.run_id / "allure-report.html"
    report.parent.mkdir(parents=True)
    report.write_text("<html/>", encoding="utf-8")
    (run / "report.md").write_text("# Fixture", encoding="utf-8")
    (run / "results.json").write_text("{}", encoding="utf-8")
    (run / "run.yaml").write_text(json.dumps({"id": job.run_id, "project": PROJECT, "trigger": {"job": 42}}), encoding="utf-8")
    return results, artifacts, job, run, report


@pytest.mark.parametrize("output", ["API", "Web", "Roles"], indirect=True)
def test_result_is_ready_after_upload(output):
    results, artifacts, job, run, _ = output
    assert ready_result(results, artifacts, job) == run


@pytest.mark.parametrize("missing", ["allure-report.html", "results.json", "run.yaml", "report.md"])
def test_partial_results_are_not_indexed(output, missing):
    results, artifacts, job, run, report = output
    (report if missing == report.name else run / missing).unlink()
    assert ready_result(results, artifacts, job) is None


def test_result_from_another_job_is_not_indexed(output):
    results, artifacts, job, _, _ = output
    job.id = 43
    assert ready_result(results, artifacts, job) is None


@pytest.mark.parametrize("run_id", ["OTHER-20261209-012345-Web", f"{PROJECT}-20261209-012345-legacy", "../Web"])
def test_only_release_qa_run_ids_are_considered(output, run_id):
    results, artifacts, job, _, _ = output
    job.run_id = run_id
    assert ready_result(results, artifacts, job) is None
