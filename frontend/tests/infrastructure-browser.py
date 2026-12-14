"""Local production-dist checks. Uses mocked API responses, Python Playwright and installed Edge."""
import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import allure
from playwright.sync_api import expect, sync_playwright


class SpaHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if not Path(self.directory, self.path.lstrip("/").split("?")[0]).is_file():
            self.path = "/index.html"
        super().do_GET()

    def log_message(self, *_args):
        pass


@allure.title("Мониторинг: кеш, пять графиков, права, Test System и адаптивность production-сборки")
def test_monitoring_browser():
    root = Path(__file__).resolve().parents[1]
    output = root / "artifacts" / "monitoring-browser"
    output.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SpaHandler, directory=str(root / "dist")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    fixture = {
        "host_id": "docker-1", "observed_at": "2026-12-14T10:00:00+00:00", "stale": False,
        "complete": True, "cpu_percent": 20, "memory_used_bytes": 1024, "memory_total_bytes": 4096,
        "disk_free_bytes": 1024 ** 3, "disk_total_bytes": 4 * 1024 ** 3,
        "candidate_count": 1, "reclaimable_bytes": 1024,
        "build_cache_bytes": 4096, "build_cache_reclaimable_bytes": 2048,
        "build_cache_observed_at": "2026-12-14T09:59:00+00:00",
        "resources": [{"kind": "container", "name": "demo-api", "id": "container-id", "state": "running",
                       "health": "healthy", "image": "demo:1", "compose_project": "demo-1", "service": "api",
                       "size_bytes": 1024, "in_use": True, "cpu_percent": 12, "memory_used_bytes": 512,
                       "stand_id": "stand-1", "stand_name": "Demo", "project": "demo",
                       "classification": "mismatch", "reason": "Контейнер работает после остановки стенда"}],
    }
    scenario = {"role": "admin", "host": fixture}
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="msedge", headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))

            def api(route):
                path = urlsplit(route.request.url).path
                if path == "/api/auth/me":
                    body = {"name": scenario["role"], "role": scenario["role"], "is_guest": scenario["role"] == "guest",
                            "permissions": [], "must_change_password": False, "password_change_suggested": False, "theme": scenario.get("theme", "light")}
                elif path in ("/api/infrastructure", "/api/infrastructure/summary"):
                    body = {"grafana_url": "http://grafana.invalid", "hosts": [scenario["host"]] if scenario["host"] else []}
                else:
                    body = []
                route.fulfill(json=body)

            page.route("**/api/**", api)
            page.route("http://grafana.invalid/**", lambda route: route.fulfill(content_type="text/html", body="<p>Grafana fixture</p>"))

            with allure.step("Администратор: четыре карточки и отдельный кеш, переход к списку"):
                page.goto(base)
                expect(page.locator(".infra-tile")).to_have_count(4)
                expect(page.get_by_role("link", name="Test System", exact=True)).to_be_visible()
                expect(page.locator("svg.infra-gauge")).to_have_count(3)
                expect(page.locator(".infra-build-cache")).to_contain_text("Потенциально освобождаемо: 2 КиБ")
                page.locator(".infra-tile").last.click()
                expect(page).to_have_url(base + "/infrastructure?host=docker-1&classification=attention")
                expect(page.get_by_role("heading", name="Инфраструктура", exact=True)).to_be_visible()
                expect(page.locator(".infra-counts")).to_contain_text("Контейнеров на хосте 1")
                expect(page.locator(".infra-build-cache")).to_contain_text("объемы не суммируются")
                expect(page.get_by_text("demo-api", exact=True)).to_be_visible()
                url_with_filters = page.url
                page.locator(".infra-tile").first.click()
                expect(page.locator("iframe")).to_have_count(5)
                expect(page).to_have_url(url_with_filters)
                page.locator(".infra-disclosure").click()
                page.get_by_label("Группировка").select_option("compose")
                expect(page.get_by_role("heading", name="demo-1", exact=True)).to_be_visible()
                page.get_by_label("Поиск", exact=True).fill("does-not-exist")
                expect(page.get_by_text("По выбранным фильтрам ресурсов нет.")).to_be_visible()
                page.get_by_role("button", name="Сбросить фильтры").click()

            with allure.step("Мобильная ширина 375px: плашки, фильтры и графики без переполнения страницы"):
                page.set_viewport_size({"width": 375, "height": 850})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Страница инфраструктуры шире окна"
                page.screenshot(path=str(output / "infrastructure-mobile.png"), full_page=True)
                allure.attach.file(str(output / "infrastructure-mobile.png"), attachment_type=allure.attachment_type.PNG)
                page.goto(base)
                expect(page.locator(".infra-tile")).to_have_count(4)
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Обзор шире окна"
                tiles = page.locator(".infra-tile")
                assert tiles.nth(1).bounding_box()["y"] == tiles.nth(0).bounding_box()["y"]
                assert tiles.nth(2).bounding_box()["y"] > tiles.nth(0).bounding_box()["y"]
                scenario["theme"] = "dark"
                page.reload()
                expect(page.locator("svg.infra-gauge")).to_have_count(3)
                page.screenshot(path=str(output / "overview-dark-mobile.png"), full_page=True)
                allure.attach.file(str(output / "overview-dark-mobile.png"), attachment_type=allure.attachment_type.PNG)
                scenario["theme"] = "light"

            with allure.step("Гость: нет админ-навигации, пять lazy панелей и повторное раскрытие"):
                scenario["role"] = "guest"
                page.reload()
                expect(page.locator(".infra-tile")).to_have_count(4)
                expect(page.locator("nav.top-sections a[href='/infrastructure']")).to_have_count(0)
                expect(page.get_by_role("link", name="Test System", exact=True)).to_be_visible()
                expect(page.locator("iframe")).to_have_count(0)
                page.locator(".infra-tile").first.click()
                expect(page.locator("iframe")).to_have_count(5)
                urls = page.locator("iframe").evaluate_all("frames => frames.map(frame => frame.src)")
                assert [parse_qs(urlsplit(url).query)["panelId"][0] for url in urls] == ["1", "2", "3", "4", "7"]
                page.get_by_label("Период").select_option("now-24h")
                expect(page.locator("iframe").last).to_have_attribute("src", "http://grafana.invalid/d-solo/portal-overview/portal-overview?orgId=1&var-host=docker-1&from=now-24h&to=now&refresh=20s&panelId=7")
                page.locator(".infra-disclosure").click()
                expect(page.locator("iframe")).to_have_count(0)
                page.locator(".infra-tile").last.click()
                expect(page.locator("iframe")).to_have_count(5)
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Графики шире окна"
                page.screenshot(path=str(output / "overview-guest-mobile.png"), full_page=True)
                allure.attach.file(str(output / "overview-guest-mobile.png"), attachment_type=allure.attachment_type.PNG)
                page.goto(base + "/infrastructure")
                expect(page.get_by_text("Для этой страницы нужно")).to_be_visible()

            with allure.step("Первые кадры без кеша, неактуальный кеш и достоверный ноль"):
                scenario["role"] = "admin"
                scenario["host"] = {key: value for key, value in fixture.items() if not key.startswith("build_cache_")}
                page.goto(base)
                expect(page.locator(".infra-build-cache")).to_contain_text("Свежая проверка кеша недоступна")
                scenario["host"] = {**fixture, "build_cache_bytes": None, "build_cache_reclaimable_bytes": None}
                page.reload()
                expect(page.locator(".infra-build-cache")).to_contain_text("Всего: нет данных")
                scenario["host"] = {**fixture, "build_cache_bytes": 0, "build_cache_reclaimable_bytes": 0}
                page.reload()
                expect(page.locator(".infra-build-cache")).to_contain_text("Всего: 0 Б")
                expect(page.locator(".infra-build-cache")).to_contain_text("Потенциально освобождаемо: 0 Б")
                scenario["host"] = None
                page.reload()
                expect(page.locator(".infra-compact")).to_contain_text("подключенных хостов пока нет")
                expect(page.locator(".infra-tile")).to_have_count(0)

            assert errors == [], json.dumps(errors, ensure_ascii=False)
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
