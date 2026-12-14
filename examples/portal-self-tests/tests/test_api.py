"""HTTP-контракты кандидата Test Portal на синтетическом проекте."""

import re
from io import BytesIO
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zipfile import ZipFile

import allure

PROJECT = "release-fixture"
RUN = "portal-release-fixture-run"
ADMIN = "portal-release-test-only-admin-token-2026"
VIEWER = "portal-release-test-only-viewer-token-2026"
PROJECT_API = f"/api/projects/{PROJECT}"


def check(title):
    def decorate(test):
        return allure.suite("API")(allure.title(title)(test))
    return decorate


@check("Сводка мониторинга общая, ресурсы Docker видит только администратор")
def test_api_infrastructure_access(get, base_url):
    public = get("/api/infrastructure/summary")
    viewer = get("/api/infrastructure/summary", token=VIEWER)
    assert all("resources" not in host for host in public["hosts"] + viewer["hosts"])
    assert get("/api/infrastructure", status=401)["detail"]
    assert get("/api/infrastructure", status=403, token=VIEWER)["detail"]
    details = get("/api/infrastructure", token=ADMIN)
    assert all(isinstance(host["resources"], list) for host in details["hosts"])
    assert get("/api/infrastructure/metrics", status=403)["detail"]


@check("API отвечает на проверку готовности")
def test_api_health(get):
    assert get("/api/health") == {"status": "ok"}


@check("Манифест содержит версии выпуска, API, Web и мониторинга")
def test_api_version(get):
    result = get("/api/version")
    assert re.fullmatch(r"\d+\.\d+\.\d+", result["release"])
    for key in ("portal-api", "portal-ui", "monitoring"):
        assert re.fullmatch(r"\d+\.\d+\.\d+", result["modules"][key]), key


@check("Синтетический проект виден и использует документы из Git")
def test_api_project(get, base_url):
    item = get(PROJECT_API, token=VIEWER)
    assert (item["code"], item["title"], item["documents_origin"]) == (PROJECT, "Portal release fixture", "repository")


@check("Список прогонов фильтруется по проекту и набору")
def test_api_runs(get):
    result = get(f"/api/runs?project={PROJECT}&suite=release-fixture")
    assert result["total"] == 1 and [item["id"] for item in result["items"]] == [RUN]
    assert get(f"/api/runs?project={PROJECT}&suite=not-in-fixture")["total"] == 0


@check("Карточка прогона содержит вердикт и ответ теста")
def test_api_run_detail(get):
    result = get(f"/api/runs/{RUN}")
    assert (result["id"], result["project"], result["tests"], result["passed"]) == (RUN, PROJECT, 1, 1)
    assert len(result["results"]) == 1
    item = result["results"][0]
    assert (item["path"], item["method"], item["code"], item["verdict"]) == ("fixture/health", "GET", 200, "passed")


@check("Список багов фильтруется по проекту и серьезности")
def test_api_bugs(get):
    rows = get(f"/api/bugs?project={PROJECT}&severity=minor")
    assert [(row["id"], row["severity"], row["status"]) for row in rows] == [("BUG-RELEASE-0001", "minor", "closed")]
    assert get(f"/api/bugs?project={PROJECT}&severity=critical") == []


@check("Статистика агрегирует только выбранный проект")
def test_api_stats(get):
    item = get(f"/api/stats?project={PROJECT}")
    assert (item["runs"], item["tests_executed"], item["pass_rate"]) == (1, 1, 1.0)


@check("API возвращает роль наблюдателя для тестовой учетной записи")
def test_api_viewer_identity(get):
    item = get("/api/auth/me", token=VIEWER)
    assert (item["role"], item["is_guest"]) == ("viewer", False)


@check("Список учетных записей доступен только администратору")
def test_api_users_roles(get):
    rows = get("/api/users", token=ADMIN)
    roles = {"admin", "tester", "developer", "viewer"}
    assert {(item["login"], item["role"]) for item in rows} == {("release-" + role, role) for role in roles}
    assert get("/api/users", status=403, token=VIEWER)["detail"]
    assert get("/api/users", status=401)["detail"]


@check("Git-каталог отдает метаданные документов без текста Markdown")
def test_api_document_catalog(get):
    docs = {item["source_id"]: item for item in get(PROJECT_API + "/documents", token=VIEWER)}
    assert set(docs) == {"ftt", "ftt-old", "chtz", "pmi"}
    for source, version in {"ftt": "v1.0", "ftt-old": "v0.9", "chtz": "v1.1", "pmi": "v1.2"}.items():
        item = docs[source]
        assert item["origin"] == "repository" and item["available"] is True and "markdown" not in item
        assert item["version"] == version and item["source_url"] == f"https://example.invalid/portal-release/{source}"
        assert re.fullmatch(r"[a-f0-9]{40}", item["commit"])


@check("Локальный Markdown и ссылка из этапа относятся к одному Git-документу")
def test_api_stage_document(get):
    docs = get(PROJECT_API + "/documents", token=VIEWER)
    ftt = next(item for item in docs if item["source_id"] == "ftt")
    stage = next(item for item in get(PROJECT_API + "/stages", token=VIEWER) if item["title"] == "Приемка релиза")
    detail = get(f"{PROJECT_API}/stages/{stage['id']}", token=VIEWER)
    assert detail["document_ids"] == [ftt["id"]]
    document = get(f"{PROJECT_API}/documents/{ftt['id']}", token=VIEWER)
    assert document["commit"] == ftt["commit"] and document["source_url"] == ftt["source_url"]
    assert document["markdown"].startswith("# Синтетический Markdown ФТТ\n")


SCRIPT_API = PROJECT_API + "/scripts/demo-script"
SCRIPT_TITLE = "Синтетический скрипт QA"


def script_http(base_url, suffix, *, token=None, method="GET", status=200):
    """Только проверенный base_url фикстуры; без прокси и переадресаций."""
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    headers = {"Authorization": "Bearer " + token} if token else {}
    data = b"{}" if method == "POST" else None
    if data is not None:
        headers["Content-Type"] = "application/json"
        headers["Origin"] = base_url
    request = Request(base_url + SCRIPT_API + suffix, data=data, headers=headers, method=method)
    try:
        response = build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        assert response.status == status, f"{method} script{suffix}: HTTP {response.status}, ожидался {status}"
        body = response.read(8 * 1024 * 1024 + 1)
        assert len(body) <= 8 * 1024 * 1024, "Ответ скрипта превысил лимит приемки"
        return response.headers, body


@check("Каталог скриптов разделяет просмотр, запуск и ZIP для гостя, наблюдателя и администратора")
def test_api_script_catalog_roles(get, base_url):
    for token, can_run in ((None, False), (VIEWER, False), (ADMIN, True)):
        rows = get(PROJECT_API + "/scripts", token=token)
        item = next(row for row in rows if row["id"] == "demo-script")
        assert item["title"] == SCRIPT_TITLE
        for key in ("has_launch", "has_preview", "has_archive", "can_download"):
            assert item[key] is True, key
        assert item["can_run"] is can_run
    matrix = get("/api/admin/role-permissions", token=ADMIN)
    assert {row["role"] for row in matrix["roles"]} == {"admin", "tester", "developer", "viewer", "guest"}


@check("Статический preview доступен читателям, а launch и sessions требуют права запуска")
def test_api_script_preview_and_launch_access(base_url):
    previews = []
    for token, denied in ((None, 401), (VIEWER, 403)):
        headers, body = script_http(base_url, "/preview", token=token)
        assert headers.get_content_type() == "text/html"
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
        directives = {part.strip().split()[0]: part.strip().split()[1:]
                      for part in headers["Content-Security-Policy"].split(";") if part.strip()}
        assert directives["sandbox"] == []
        assert directives["script-src"] == ["'none'"]
        html = body.decode("utf-8")
        assert f"<h1>{SCRIPT_TITLE}</h1>" in html
        assert "<summary>Шаг проверки</summary>" in html
        assert "<p>Синтетический ожидаемый результат</p>" in html
        assert re.search(r'<button\b[^>]*\bid=[\'"]run-check[\'"][^>]*\bdisabled(?:[\s=>])', html)
        assert not re.search(r"<script\b", html, re.IGNORECASE)
        previews.append(body)
        script_http(base_url, "/launch", token=token, status=denied)
        script_http(base_url, "/sessions", token=token, method="POST", status=denied)
    assert previews[0] == previews[1]
    headers, body = script_http(base_url, "/launch", token=ADMIN)
    assert headers.get_content_type() == "text/html"
    assert f"<h1>{SCRIPT_TITLE}</h1>" in body.decode("utf-8")
    assert body != previews[0], "Preview должен быть отдельным статическим документом"


@check("ZIP гостя и вошедшего пользователя одинаков и содержит самостоятельный скрипт")
def test_api_script_zip_public_standalone(base_url):
    archives = []
    for token in (None, VIEWER, ADMIN):
        headers, body = script_http(base_url, "/download", token=token)
        assert headers.get_content_type() == "application/zip"
        assert "attachment" in headers["Content-Disposition"]
        assert "demo-script.zip" in headers["Content-Disposition"]
        archives.append(body)
    assert archives[0] == archives[1] == archives[2]
    with ZipFile(BytesIO(archives[0])) as archive:
        assert archive.getinfo("index.html").file_size <= 1024 * 1024
        assert "standalone QA script" in archive.read("index.html").decode("utf-8")
