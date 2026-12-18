"""Браузерная приемка только выделенного стенда с синтетическим release recipe."""

from contextlib import contextmanager
from datetime import datetime, timezone
import os
import re
from urllib.parse import urlsplit

import allure
import pytest
from playwright.sync_api import Browser, Page, expect, sync_playwright


PROJECT = "release-fixture"
DOCUMENTS = (
    ("ФТТ", "Синтетические ФТТ", "v1.0", "Согласован", "approved", "ftt"),
    ("ЧТЗ", "Синтетическое ЧТЗ", "v1.1", "Не согласован", "pending", "chtz"),
    ("ПМИ", "Синтетическая ПМИ", "v1.2", "Черновик", "draft", "pmi"),
    ("ФТТ", "Устаревшие ФТТ", "v0.9", "Неактуален", "outdated", "ftt-old"),
)


@pytest.fixture(scope="session")
def web_browser():
    """Путь Chromium можно задать в runner; иначе используется bundled Chromium."""
    with sync_playwright() as playwright:
        options = {"headless": True, "args": ["--disable-dev-shm-usage"]}
        if executable := os.environ.get("PORTAL_QA_CHROMIUM"):
            options["executable_path"] = executable
        browser = playwright.chromium.launch(**options)
        yield browser
        browser.close()


@contextmanager
def portal_page(browser: Browser, base_url: str):
    """Отдельные cookies/storage; при ошибке только screenshot с масками полей."""
    context = browser.new_context(base_url=base_url.rstrip("/") + "/",
                                  viewport={"width": 1440, "height": 1000}, service_workers="block")
    origin = urlsplit(base_url)

    def stay_on_stand(route):
        target = urlsplit(route.request.url)
        if (target.scheme, target.netloc) == (origin.scheme, origin.netloc):
            route.continue_()
        else:
            route.abort()

    context.route("**/*", stay_on_stand)
    page = context.new_page()
    page.set_default_timeout(15_000)
    try:
        yield page
    except Exception:
        # Не пишем trace/HAR: они могут содержать введенный пароль и cookies.
        try:
            allure.attach(page.screenshot(mask=[page.locator("input, textarea")]),
                          name="Страница при ошибке (поля скрыты)",
                          attachment_type=allure.attachment_type.PNG)
        except Exception:
            pass  # Недоступный браузер не должен скрывать исходное падение.
        raise
    finally:
        context.close()


def login(page: Page, username="release-admin"):
    page.goto("/login")
    expect(page).to_have_url(re.compile(r"/login$"))
    page.get_by_label("Логин", exact=True).fill(username)
    page.get_by_label("Пароль", exact=True).fill("Portal-release-test-only-2026")
    page.get_by_role("button", name="Войти", exact=True).click()
    expect(page.get_by_role("button", name="Выйти", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=username, exact=True)).to_be_visible()


def open_documents(page: Page):
    page.get_by_role("navigation", name="Основные разделы").get_by_role(
        "link", name="Проекты", exact=True).click()
    page.get_by_role("link", name="Portal release fixture", exact=True).click()
    page.get_by_role("navigation", name="Разделы проекта").get_by_role(
        "link", name="Документация", exact=True).click()
    expect(page.get_by_role("heading", name="Документация", exact=True)).to_be_visible()
    expect(page.locator(".project-doc-card")).to_have_count(4)


def card_for(page: Page, title: str):
    return page.locator(".project-doc-card").filter(
        has=page.get_by_role("link", name=title, exact=True))


def check_catalog(page: Page):
    for kind in ("ФТТ", "ЧТЗ", "ПМИ"):
        group = page.get_by_role("region", name=kind, exact=True)
        expect(group.get_by_role("heading", name=kind, exact=True)).to_be_visible()
        expect(group.locator(".project-doc-card")).to_have_count(2 if kind == "ФТТ" else 1)
    for kind, title, version, status, tone, source in DOCUMENTS:
        card = card_for(page, title)
        expect(page.get_by_role("region", name=kind, exact=True).get_by_role(
            "link", name=title, exact=True)).to_be_visible()
        expect(card).to_have_attribute("data-doc-tone", tone)
        expect(card.locator(".project-doc-version")).to_have_text(version)
        expect(card.locator(".project-doc-badge")).to_have_text(status)
        expect(card.get_by_role("link", name=title, exact=True)).to_have_attribute(
            "href", re.compile(rf"^/projects/{PROJECT}/documents/[^/]+$"))
        source_link = card.get_by_role("link", name="Источник", exact=True)
        expect(source_link).to_have_attribute("href", f"https://example.invalid/portal-release/{source}")
        expect(source_link).to_have_attribute("target", "_blank")
    expect(card_for(page, "Синтетическое ЧТЗ").locator(".project-doc-note")).to_have_text(
        "Синтетическое примечание к ЧТЗ")
    for title in ("Синтетические ФТТ", "Синтетическая ПМИ", "Устаревшие ФТТ"):
        expect(card_for(page, title).locator(".project-doc-note")).to_have_count(0)


def check_borders(page: Page):
    styles = page.locator(".project-doc-card").evaluate_all("""cards => cards.map(card => {
        const s = getComputedStyle(card);
        const probe = document.createElement('span');
        probe.style.color = 'var(--line)'; card.appendChild(probe);
        const neutral = getComputedStyle(probe).color; probe.remove();
        return {top: s.borderTopColor, right: s.borderRightColor,
                bottom: s.borderBottomColor, left: s.borderLeftColor,
                width: s.borderLeftWidth, neutral};
    })""")
    assert len(styles) == 4
    for style in styles:
        assert style["top"] == style["right"] == style["bottom"] == style["neutral"], style
        assert style["width"] == "3px", style
        assert style["left"] != style["top"], style
    assert len({style["left"] for style in styles}) == 4, styles


@allure.suite("Web")
@allure.title("Обзор и переход администратора к инфраструктуре")
def test_web_infrastructure(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        page.goto("/")
        nav = page.get_by_role("navigation", name="Основные разделы")
        link = nav.get_by_role("link", name="Инфраструктура", exact=True)
        expect(link).to_have_count(0)
        login(page)
        page.goto("/")
        expect(page.get_by_role("heading", name="Обзор", exact=True)).to_be_visible()
        expect(page.locator(".infra-overview, .infra-compact")).to_be_visible()
        link.click()
        expect(page.get_by_role("heading", name="Инфраструктура", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Обновить", exact=True)).to_be_visible()
        assert page.request.get("/api/infrastructure").ok


def check_resource_tiles(page):
    tiles = page.locator(".infra-tiles > .infra-tile")
    expect(tiles).to_have_count(4)
    expect(tiles.locator("svg.infra-gauge")).to_have_count(3)
    for index, (title, tone, value) in enumerate([
        ("CPU", "good", 20), ("RAM", "warning", 85), ("HDD", "critical", 95),
        ("Хвосты", "serious", None),
    ]):
        tile = tiles.nth(index)
        expect(tile).to_contain_text(title)
        expect(tile).to_have_class(re.compile(rf"\b{tone}\b"))
        if value is not None:
            expect(tile).to_contain_text(re.compile(rf"\b{value}\s*%"))
    boxes = [tiles.nth(i).bounding_box() for i in range(4)]
    assert max(b["y"] for b in boxes) - min(b["y"] for b in boxes) < 2
    assert all(a["x"] + a["width"] <= b["x"] for a, b in zip(boxes, boxes[1:]))


@allure.suite("Web")
@allure.title("Обзор и инфраструктура показывают занятость CPU, RAM, HDD и отдельный счетчик хвостов")
def test_web_infrastructure_remnants(web_browser, base_url):
    page_time = datetime.now(timezone.utc).isoformat()
    host = dict(host_id="lab", observed_at=page_time, complete=True, stale=False,
                candidate_count=1, reclaimable_bytes=1024, cpu_percent=20, memory_used_bytes=85,
                build_cache_bytes=1073741824, build_cache_reclaimable_bytes=536870912,
                build_cache_observed_at=page_time,
                memory_total_bytes=100, disk_free_bytes=5, disk_total_bytes=100)
    common = dict(stand_id="sample", stand_name="QA", project=PROJECT, compose_project="fixture",
                  in_use=False, health=None, image=None, service=None)
    rows = [
        dict(common, kind="volume", id="old", name="data-old", state=None, size_bytes=1024,
             classification="candidate", reason="Ресурс остался после удаления стенда"),
        dict(common, kind="container", id="app", name="app-stopped", state="exited", size_bytes=None,
             stand_id="current", stand_name="Current", classification="normal", reason=None),
    ]
    with portal_page(web_browser, base_url) as page:
        login(page)
        page.route("**/api/infrastructure/summary", lambda r: r.fulfill(json={"hosts": [host], "grafana_url": None}))
        page.route("**/api/infrastructure", lambda r: r.fulfill(json={"hosts": [dict(host, resources=rows)], "grafana_url": None}))
        page.goto("/")
        cache = page.locator(".infra-build-cache")
        expect(cache).to_contain_text("1 ГиБ")
        expect(cache).to_contain_text("512 МиБ")
        check_resource_tiles(page)
        remnants = page.get_by_role("link", name=re.compile("Хвосты"))
        expect(remnants).to_contain_text("1 КиБ")
        remnants.click()
        expect(page).to_have_url(re.compile(r"/infrastructure\?.*classification=attention"))
        check_resource_tiles(page)
        expect(cache).to_contain_text("512 МиБ")
        expect(page.get_by_text("Ресурс остался после удаления стенда", exact=True)).to_be_visible()
        expect(page.locator("tbody tr")).to_have_count(1)
        expect(page.get_by_text("Остановлен · 1", exact=True)).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator(".infra-tiles > .infra-tile")).to_have_count(4)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.set_viewport_size({"width": 1440, "height": 1000})
        page.get_by_role("combobox", name="Оценка", exact=True).select_option("")
        expect(page.locator("tbody tr")).to_have_count(2)
        expect(page.get_by_text("app-stopped", exact=True)).to_be_visible()


@allure.suite("Web")
@allure.title("Вход администратора и выход из Portal")
def test_web_login_and_logout(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        login(page)
        page.get_by_role("button", name="Выйти", exact=True).click()
        expect(page.get_by_role("link", name="Войти", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Выйти", exact=True)).to_have_count(0)
        page.goto(f"/projects/{PROJECT}/documents")
        expect(page.locator(".project-doc-card")).to_have_count(4)  # Guest keeps read access.
        assert page.request.get("/api/users").status == 401


@allure.suite("Web")
@allure.title("Каталог документов: группы, статусы, ссылки и нейтральный контур")
def test_web_document_catalog(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        login(page)
        open_documents(page)
        check_catalog(page)
        check_borders(page)


@allure.suite("Web")
@allure.title("Светлая тема: документы доступны на узком экране")
def test_web_documents_mobile_light(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        login(page)
        page.get_by_role("link", name="release-admin", exact=True).click()
        themes = page.get_by_role("radiogroup", name="Тема оформления")
        expect(themes).to_be_visible()
        original = themes.locator("input:checked").input_value()
        try:
            if original != "light":
                with page.expect_response(lambda r: urlsplit(r.url).path == "/api/profile"
                                           and r.request.method == "PATCH") as response:
                    themes.get_by_role("radio", name="Светлая", exact=True).check()
                assert response.value.ok, "Не сохранена светлая тема"
            expect(page.locator("html")).to_have_attribute("data-theme", "light")
            page.set_viewport_size({"width": 390, "height": 844})
            open_documents(page)
            check_catalog(page)
            check_borders(page)
            expect(page.locator("html")).to_have_css("color-scheme", "light")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), \
                "Страница требует горизонтальной прокрутки"
            for _, title, *_ in DOCUMENTS:
                card = card_for(page, title)
                assert card.evaluate("e => e.scrollWidth <= e.clientWidth"), title
                for link in card.get_by_role("link").all():
                    link.scroll_into_view_if_needed()
                    expect(link).to_be_in_viewport()
        finally:
            if original != "light":
                page.goto("/profile")
                themes = page.get_by_role("radiogroup", name="Тема оформления")
                with page.expect_response(lambda r: urlsplit(r.url).path == "/api/profile"
                                           and r.request.method == "PATCH") as response:
                    themes.locator(f'input[value="{original}"]').check()
                assert response.value.ok, "Не восстановлена исходная тема"


@allure.suite("Web")
@allure.title("Markdown документа и переход из связанного этапа")
def test_web_document_and_stage_navigation(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        login(page)
        open_documents(page)
        title = page.get_by_role("link", name="Синтетические ФТТ", exact=True)
        document_href = title.get_attribute("href")
        title.click()
        expect(page.get_by_role("heading", name="Синтетический Markdown ФТТ", exact=True)).to_be_visible()
        expect(page.locator(".project-doc-detail")).to_have_attribute("data-doc-tone", "approved")
        expect(page.get_by_role("link", name="Источник", exact=True)).to_have_attribute(
            "href", "https://example.invalid/portal-release/ftt")
        page.get_by_role("link", name="К документации", exact=True).click()
        expect(card_for(page, "Синтетические ФТТ")).to_be_visible()
        page.get_by_role("navigation", name="Разделы проекта").get_by_role(
            "link", name="Этапы", exact=True).click()
        stage = page.get_by_role("link", name="Приемка релиза", exact=True)
        expect(stage).to_have_attribute("href", re.compile(rf"^/projects/{PROJECT}/stages/[^/]+$"))
        stage.click()
        expect(page.get_by_role("heading", name="Приемка релиза", exact=True)).to_be_visible()
        linked_document = page.get_by_role("link", name=re.compile("Синтетические ФТТ"))
        expect(linked_document).to_have_attribute("href", document_href)
        linked_document.click()
        expect(page.get_by_role("heading", name="Синтетический Markdown ФТТ", exact=True)).to_be_visible()


@allure.suite("Web")
@allure.title("Существующий прогон: успешный результат и фильтры тестов")
def test_web_existing_run_results(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        login(page)
        page.get_by_role("navigation", name="Основные разделы").get_by_role(
            "link", name="Прогоны", exact=True).click()
        page.locator('a[href="/runs/portal-release-fixture-run"]').click()
        expect(page.get_by_role("heading", name="release-fixture", exact=True)).to_be_visible()
        expect(page.get_by_text("portal-release-fixture-run", exact=True)).to_be_visible()
        result = page.locator("dl.facts > div").filter(has=page.get_by_text("Результат", exact=True))
        expect(result.locator("dd")).to_have_text("1 из 1")
        row = page.get_by_role("row").filter(has=page.get_by_role("cell", name="fixture/health", exact=True))
        expect(row).to_be_visible()
        expect(row.get_by_role("cell", name="GET", exact=True)).to_be_visible()
        expect(row.get_by_role("cell", name="200", exact=True)).to_be_visible()
        expect(row.locator(".tag.good")).to_contain_text("✓")
        filters = page.get_by_role("group", name="Фильтр тестов")
        filters.get_by_role("button", name="Упавшие", exact=True).click()
        expect(row).to_have_count(0)
        filters.get_by_role("button", name="Прошедшие", exact=True).click()
        expect(row).to_be_visible()
        expect(filters.get_by_role("button", name="Прошедшие", exact=True)).to_have_attribute("aria-pressed", "true")


@allure.suite("Web")
@allure.title("Последовательный выбор фильтров багов сохраняется после обновления страницы")
def test_bug_filters_survive_fast_changes(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        login(page)
        page.goto(base_url.rstrip("/") + "/bugs")
        opened = page.get_by_role("checkbox", name="Только открытые")
        severity = page.get_by_role("combobox", name="Серьёзность")
        search = page.get_by_role("searchbox", name="Поиск багов")
        opened.click()
        severity.select_option("major")
        search.fill("missing-case")
        expect(page.get_by_text("По выбранным фильтрам багов нет", exact=True)).to_be_visible()
        page.reload()
        expect(opened).to_be_checked()
        expect(severity).to_have_value("major")
        expect(search).to_have_value("missing-case")


SCRIPT_TITLE = "Синтетический скрипт QA"
SCRIPT_API = f"/api/projects/{PROJECT}/scripts/demo-script"


def open_script(page: Page):
    page.goto(f"/projects/{PROJECT}/scripts")
    card = page.locator(".project-script-card").filter(
        has=page.get_by_role("heading", name=SCRIPT_TITLE, exact=True))
    expect(card).to_be_visible()
    return card


def script_requests(page: Page):
    requests = []
    page.on("request", lambda request: requests.append(request)
            if urlsplit(request.url).path.startswith(SCRIPT_API + "/") else None)
    return requests


def check_no_automatic_send(page: Page, requests):
    # Небольшое окно после готовности iframe: ловим отложенный автоматический send.
    page.wait_for_timeout(500)
    assert not [r for r in requests if urlsplit(r.url).path.endswith("/send")], \
        "Открытие скрипта автоматически отправило тестовый запрос"


@allure.suite("Web")
@allure.title("Play сразу открывает обычную сессию администратора без отправки проверки")
def test_web_script_admin_opens_immediately(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        login(page)
        requests = script_requests(page)
        card = open_script(page)
        with page.expect_response(lambda r: urlsplit(r.url).path == SCRIPT_API + "/sessions"
                                  and r.request.method == "POST") as response:
            card.get_by_role("button", name=f"Открыть скрипт: {SCRIPT_TITLE}", exact=True).click()
        assert response.value.status == 200
        assert response.value.json()["destructive"] is False
        expect(page).to_have_url(re.compile(rf"/projects/{PROJECT}/scripts/demo-script/launch$"))
        frame = page.locator("iframe.project-script-frame")
        expect(frame).to_be_visible()
        expect(frame).to_have_attribute("src", SCRIPT_API + "/launch")
        expect(frame).to_have_attribute("sandbox", "allow-scripts allow-downloads allow-modals")
        content = page.frame_locator("iframe.project-script-frame")
        expect(content.get_by_role("heading", name=SCRIPT_TITLE, exact=True)).to_be_visible()
        expect(content.locator("#run-check")).to_be_enabled()
        expect(content.locator("#mode")).to_have_text("Обычный режим")
        expect(page.get_by_role("button", name="Запустить", exact=True)).to_have_count(0)
        check_no_automatic_send(page, requests)
        sessions = [r for r in requests if urlsplit(r.url).path == SCRIPT_API + "/sessions"
                    and r.method == "POST"]
        assert len(sessions) == 1, "Play должен создать ровно одну сессию"
        assert sessions[0].post_data_json == {"environment_id": None, "destructive": False}


@pytest.mark.parametrize("username", [None, "release-viewer"], ids=["guest", "viewer"])
@allure.suite("Web")
@allure.title("Гость и наблюдатель открывают статический просмотр без сессии запуска")
def test_web_script_readers_preview(web_browser, base_url, username):
    with portal_page(web_browser, base_url) as page:
        if username:
            login(page, username)
        requests = script_requests(page)
        card = open_script(page)
        download = card.get_by_role("button", name="Скачать ZIP", exact=True)
        expect(download).to_be_visible()
        if username is None:
            with page.expect_download() as result:
                download.click()
            assert result.value.suggested_filename == "demo-script.zip"
            assert result.value.failure() is None
        card.get_by_role("button", name=f"Открыть скрипт: {SCRIPT_TITLE}", exact=True).click()
        expect(page).to_have_url(re.compile(rf"/projects/{PROJECT}/scripts/demo-script/launch$"))
        frame = page.locator("iframe.project-script-frame")
        expect(frame).to_be_visible()
        expect(frame).to_have_attribute("src", SCRIPT_API + "/preview")
        expect(frame).to_have_attribute("sandbox", "")
        content = page.frame_locator("iframe.project-script-frame")
        expect(content.get_by_role("heading", name=SCRIPT_TITLE, exact=True)).to_be_visible()
        content.locator("summary").filter(has_text="Шаг проверки").click()
        expect(content.get_by_text("Синтетический ожидаемый результат", exact=True)).to_be_visible()
        expect(content.get_by_role("button", name="Выполнить проверку", exact=True)).to_be_disabled()
        expect(page.get_by_role("button", name="Запустить", exact=True)).to_have_count(0)
        check_no_automatic_send(page, requests)
        assert not [r for r in requests if urlsplit(r.url).path == SCRIPT_API + "/sessions"], \
            "Просмотр не должен создавать сессию запуска"


@allure.suite("Web")
@allure.title("Редактор Test System заполняет вьюпорт под отдельной панелью, сохранение и отмена работают")
def test_web_test_system_editor_viewport(web_browser, base_url):
    with portal_page(web_browser, base_url) as page:
        login(page)
        page.goto("/test-system")
        edit = page.get_by_role("button", name="Редактировать схему", exact=True)
        viewer = page.locator('iframe[title="Просмотр Test System"]')
        editor = page.get_by_role("dialog", name="Редактирование Test System", exact=True)
        save = editor.get_by_role("button", name="Сохранить", exact=True)
        discard = editor.get_by_role("button", name="Не сохранять", exact=True)
        writes = []

        def save_request(request):
            return urlsplit(request.url).path == "/api/test-system/diagram" and request.method == "PUT"

        page.on("request", lambda request: writes.append(request) if save_request(request) else None)
        edit.click()
        expect(save).to_be_enabled(timeout=30_000)
        for width, height in ((1440, 1000), (390, 720)):
            page.set_viewport_size({"width": width, "height": height})
            layout = editor.evaluate("""dialog => {
                const bar = dialog.querySelector('.test-system-editor-actions');
                const frame = dialog.querySelector('iframe');
                const b = bar.getBoundingClientRect();
                const f = frame.getBoundingClientRect();
                return {
                    barTop: b.top, barBottom: b.bottom, frameTop: f.top, frameLeft: f.left,
                    frameRight: f.right, frameBottom: f.bottom,
                    buttonsInBar: Array.from(bar.querySelectorAll('button')).every(button => {
                        const r = button.getBoundingClientRect();
                        return r.top >= b.top && r.bottom <= b.bottom && r.left >= b.left && r.right <= b.right;
                    }),
                    frameUncovered: document.elementFromPoint(f.left + f.width / 2, f.top + 2) === frame
                };
            }""")
            assert layout["barTop"] == pytest.approx(0, abs=1), layout
            assert 0 < layout["barBottom"] < 100 and layout["buttonsInBar"], layout
            assert layout["frameTop"] == pytest.approx(layout["barBottom"], abs=1), layout
            assert layout["frameLeft"] == pytest.approx(0, abs=1), layout
            assert layout["frameRight"] == pytest.approx(width, abs=1), layout
            assert layout["frameBottom"] == pytest.approx(height, abs=1) and layout["frameUncovered"], layout

        discard.click()
        expect(viewer).to_be_visible()
        expect(editor).to_have_count(0)
        assert not writes

        edit.click()
        expect(save).to_be_enabled(timeout=30_000)
        with page.expect_response(lambda response: save_request(response.request)) as saved:
            save.click()
        assert saved.value.ok, saved.value.text()
        expect(viewer).to_be_visible()
        expect(editor).to_have_count(0)
        assert len(writes) == 1
