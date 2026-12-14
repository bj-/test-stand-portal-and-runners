"""Приемка ролей из зафиксированного исходного снимка без Docker daemon."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import allure
import pytest

from conftest import read_json

MIRROR = Path("/stand-mirrors/stand-platform")
PIN = Path(__file__).resolve().parents[1] / "candidate-sha.txt"
SHA = re.compile(r"[0-9a-fA-F]{40}")
SOURCE_PATHS = (
    "agents/events", "agents/stand-worker", "contracts", "examples/config-repo",
    "examples/http-smoke", "examples/quickstart", "local", "observability", "portal", "runners", "stands", "versions.json",
)
UNITTEST = """\
import sys, unittest
suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:])
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(not result.wasSuccessful() or not result.testsRun or bool(result.skipped))
"""


def check(title):
    def decorate(test):
        return allure.suite("Roles")(allure.title(title)(test))
    return decorate


def pinned_sha():
    env_sha = os.environ.get("PORTAL_QA_CANDIDATE_SHA")
    file_sha = None
    if PIN.is_symlink():
        pytest.fail("candidate-sha.txt должен быть обычным файлом в ветке тестов.", pytrace=False)
    if PIN.exists():
        lines = PIN.read_text(encoding="utf-8-sig").splitlines()
        if len(lines) != 1:
            pytest.fail("В candidate-sha.txt нужна одна строка с полным SHA.", pytrace=False)
        file_sha = lines[0]
    pins = [value for value in (env_sha, file_sha) if value is not None]
    if not pins or any(not SHA.fullmatch(value) for value in pins) or len({value.lower() for value in pins}) != 1:
        pytest.fail("Укажите один полный SHA кандидата в PORTAL_QA_CANDIDATE_SHA или candidate-sha.txt. "
                    "Если есть оба, они должны совпадать.", pytrace=False)
    return pins[0].lower()


def command(args, *, cwd, env):
    return subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=30)


@pytest.fixture(scope="session")
def candidate(base_url, tmp_path_factory):
    job = os.environ.get("AUTOTEST_PORTAL_JOB", "")
    assert job.isdecimal() and os.environ.get("TEST_DATA_PROJECT") in {"TEST-PORTAL-QA", "TEST-LIBRARY"}, (
        "Запустите Roles через очередь выделенного кандидата Test Portal в TEST-PORTAL-QA или TEST-LIBRARY."
    )
    sha = pinned_sha()
    assert MIRROR.is_dir(), "Исполнителю QA недоступно локальное зеркало /stand-mirrors/stand-platform."
    git_executable = shutil.which("git")
    assert git_executable, "В образе исполнителя QA нужен Git."

    temporary = tmp_path_factory.mktemp("portal-role-source")
    source, tools, scratch = (temporary / name for name in ("source", "tools", "tmp"))
    for directory in (source, tools, scratch):
        directory.mkdir()
    # Только Git в PATH, без Docker, движков нагрузки и конфигурации агента.
    (tools / "git").symlink_to(Path(git_executable).resolve())
    env = {
        "PATH": str(tools), "TMPDIR": str(scratch), "PYTHONPATH": str(source / "local"),
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "file",
    }
    git = ["git", "-c", f"safe.directory={MIRROR}", "-C", str(MIRROR)]
    resolved = command([*git, "rev-parse", "--verify", "--end-of-options", sha + "^{commit}"], cwd=source, env=env)
    assert resolved.returncode == 0 and resolved.stdout.strip() == sha, f"Commit {sha} не найден в локальном зеркале."
    archive = temporary / "candidate.tar"
    archived = command([*git, "archive", "--format=tar", f"--output={archive}", sha, "--", *SOURCE_PATHS],
                       cwd=source, env=env)
    assert archived.returncode == 0, f"Не удалось прочитать исходники ролей из {sha}: {archived.stderr.strip()}"
    with tarfile.open(archive) as snapshot:
        snapshot.extractall(source, filter="data")

    manifest = json.loads((source / "versions.json").read_text(encoding="utf-8"))
    live = read_json(base_url, "/api/version")
    assert live == {key: manifest[key] for key in ("release", "modules")}, (
        "Версии на выделенном стенде не совпадают с манифестом проверяемых исходников."
    )
    return SimpleNamespace(source=source, env=env, sha=sha, version=live, job=job)


def python(candidate, *args, status=0):
    result = command([sys.executable, *args], cwd=candidate.source, env=candidate.env)
    output = (result.stdout + result.stderr).strip()
    if output:
        label = args[1] if args[0] == "-m" else "unittest" if args[0] == "-c" else args[0]
        allure.attach(output[-12000:], "Вывод " + label, allure.attachment_type.TEXT)
    assert result.returncode == status, f"Код {result.returncode}, ожидался {status}\n{output[-4000:]}"
    return result


def unit_checks(candidate, *names):
    with allure.step("Проверки из " + candidate.sha):
        allure.attach("\n".join(names), "Сценарии из исходного снимка", allure.attachment_type.TEXT)
        python(candidate, "-c", UNITTEST, *names)


@check("Исходники ролей закреплены за полным SHA, API сообщает тот же состав версий")
def test_candidate_pin(candidate):
    evidence = {"source_sha": candidate.sha, "portal_job": candidate.job, "api_version": candidate.version}
    allure.attach(json.dumps(evidence, ensure_ascii=False, indent=2), "Исходники и версия кандидата",
                  allure.attachment_type.JSON)


@check("Портал устанавливается без worker и сохраняет идентичность и режим при повторе")
def test_portal_role(candidate):
    unit_checks(candidate,
                "local.test_roles.RoleTests.test_portal_install_is_independent_and_preserves_identity",
                "local.test_roles.RoleTests.test_ordinary_init_preserves_mode_and_rejects_explicit_role_changes",
                "local.test_roles.RoleTests.test_portal_install_uses_bundle_when_no_source_was_given")


@check("Worker регистрируется отдельно и сохраняет SHA, этапы и артефакты задания")
def test_worker_role(candidate):
    unit_checks(candidate,
                "local.test_roles.RoleTests.test_remote_registration_and_worker_require_no_shared_workspace",
                "stands.test_worker.WorkerTests.test_full_protocol_snapshot_before_docker_artifacts_before_finish_and_sources_unchanged")


@check("Docker-роль проверяет и повторно готовит автономный стенд test по SHA без запуска контейнеров")
def test_docker_role(candidate, tmp_path):
    workspace = tmp_path / "demo"
    python(candidate, "examples/quickstart/demo.py", "--workspace", str(workspace), "configure")
    cfg = workspace / "stand-test.json"
    state = workspace / "stand-test"
    cli = ("-m", "stands.docker", "--config", str(cfg))
    request_path = workspace / "request-test.json"
    pinned = request_path.read_text(encoding="utf-8")
    request = json.loads(pinned)
    sha = request["components"]["app"]["ref"]
    assert SHA.fullmatch(sha)

    request["components"]["app"]["ref"] = "dev"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    refused = python(candidate, *cli, "check", status=2)
    assert "test/stage require a full SHA" in refused.stderr
    request_path.write_text(pinned, encoding="utf-8")
    assert json.loads(python(candidate, *cli, "check").stdout)["status"] == "valid"
    assert not state.exists(), "check не должен создавать рабочий каталог стенда"

    receipt = json.loads(python(candidate, *cli, "install").stdout)
    assert receipt["status"] == "prepared" and receipt["sources"][0]["sha"] == sha
    assert json.loads(python(candidate, *cli, "install").stdout) == receipt
    assert json.loads(python(candidate, *cli, "status").stdout) == receipt
    assert (state / "builds/initial/contexts/app/compose.yaml").is_file()
    assert not (state / "builds/initial/execution.json").exists()


@check("Docker runtime сохраняет адрес при повторе и использует точный digest для stage без сборки")
def test_docker_runtime_profiles(candidate):
    unit_checks(candidate,
                "stands.test_runtime.RuntimeTests.test_server_exposure_is_operator_selected_and_frozen_across_retry",
                "stands.test_runtime.RuntimeTests.test_image_only_uses_exact_digests_and_never_invokes_build")


@check("Независимые API и Web передают вердикты и сохраняют материалы падения")
def test_api_and_web_runners(candidate):
    unit_checks(candidate,
                "runners.api.test_adapter.ApiAdapterTests.test_module_reuse_success_and_wrong_expectation",
                "runners.web.test_adapter.WebAdapterTests.test_assertions_failure_evidence_and_navigation_infrastructure",
                "runners.test_runner.RunnerContract.test_result_schema_generated_for_failed_check")


@check("Конфиги ролей валидны, Mobile отличает доступный Appium от проверенного устройства")
def test_mobile_runner(candidate):
    unit_checks(candidate,
                "runners.test_runner.RunnerContract.test_inventory_and_role_examples_are_valid_without_deploying",
                "runners.mobile.test_adapter.MobileAdapterTests.test_connectivity_never_implies_device_acceptance",
                "runners.mobile.test_adapter.MobileAdapterTests.test_explicit_session_created_and_closed_without_secrets_in_result")


@check("Нагрузка требует отдельного подтверждения, а receipt не обходит список целей")
def test_load_guard(candidate):
    unit_checks(candidate,
                "runners.test_runner.RunnerContract.test_load_requires_explicit_confirmation_without_any_docker_or_http",
                "runners.test_runner.RunnerContract.test_deployed_url_does_not_bypass_load_allowlist")


@check("Агент событий объединяет CI и Git по SHA и поддерживает явный повтор")
def test_events_role(candidate):
    unit_checks(candidate,
                "agents.events.tests.test_events.EventTests.test_local_git_all_selected_filters_and_cross_source_dedup",
                "agents.events.tests.test_events.EventTests.test_chain_env_and_explicit_retry",
                "agents.events.tests.test_events.EventTests.test_http_auth_accept_status_and_health")


@check("Наблюдаемость сохраняет настройки и связывает метрики и логи по идентификатору прогона")
def test_observability_role(candidate):
    unit_checks(candidate,
                "observability.test_role.RoleTests.test_repeat_install_preserves_credentials_and_target",
                "observability.test_role.RoleTests.test_check_stop_and_update_do_not_remove_data",
                "observability.test_role.RoleTests.test_dashboard_correlates_without_run_id_loki_label")
