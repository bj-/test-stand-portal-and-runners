"""Production UI acceptance with an isolated API fixture; no live scheduler mutations."""
import copy
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import allure
from playwright.sync_api import expect, sync_playwright


class SpaHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if not Path(self.directory, self.path.lstrip("/").split("?")[0]).is_file():
            self.path = "/index.html"
        super().do_GET()

    def log_message(self, *_args):
        pass


@allure.title("Планировщик: форма, обновление, операции, токен, удаление, права и мобильная ширина")
def test_scheduler_browser():
    root = Path(__file__).resolve().parents[1]
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SpaHandler, directory=str(root / "dist")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    state = {"role": "admin", "agents": [{"id": "a", "name": "Windows runner", "online": True, "version": "0.16.0", "last_seen_at": "2026-12-14T10:00:00Z", "actions": ["backup"]}], "tasks": [], "runs": [], "requests": []}
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="msedge", headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))

            def api(route):
                path = urlsplit(route.request.url).path
                method = route.request.method
                body = {}
                if path == "/api/auth/me":
                    body = {"name": state["role"], "role": state["role"], "is_guest": state["role"] == "guest", "permissions": [], "must_change_password": False, "password_change_suggested": False}
                elif path == "/api/scheduler" and method == "GET":
                    body = {key: copy.deepcopy(state[key]) for key in ("agents", "tasks", "runs")}
                elif path.startswith("/api/scheduler/"):
                    payload = route.request.post_data_json if method != "DELETE" else None
                    state["requests"].append((method, path, payload))
                    if path == "/api/scheduler/tasks" and method == "POST":
                        body = {**payload, "id": "t", "revision": 1, "next_run_at": "2026-12-15T06:00:00Z", "last_run": None}
                        state["tasks"].append(body)
                    elif path == "/api/scheduler/tasks/t" and method == "PUT":
                        state["tasks"][0].update(payload)
                        state["tasks"][0]["revision"] += 1
                        body = state["tasks"][0]
                    elif path.endswith("/run"):
                        body = {"id": "r", "task_id": "t", "task_name": "Копия", "status": "queued", "trigger": "manual", "started_at": None, "finished_at": None, "exit_code": None, "attempt": 1, "message": "Запрос принят"}
                        state["runs"] = [body]
                        state["tasks"][0]["last_run"] = body
                    elif path.endswith("/stop"):
                        state["runs"][0].update(status="cancelled", finished_at="2026-12-14T10:10:00Z")
                    elif path == "/api/scheduler/tasks/t" and method == "DELETE":
                        assert "revision=" in route.request.url
                        state["tasks"] = []
                    elif path == "/api/scheduler/agents" and method == "POST":
                        state["agents"].append({"id": "new", "name": payload["name"], "online": False, "version": "", "last_seen_at": None, "actions": []})
                        body = {"id": "new", "token": "fixture-one-time-token"}
                    elif path == "/api/scheduler/agents/new" and method == "DELETE":
                        state["agents"] = [agent for agent in state["agents"] if agent["id"] != "new"]
                route.fulfill(json=body)

            page.route("**/api/**", api)
            with allure.step("Создание задачи и сохранение черновика при обновлении"):
                page.goto(base + "/settings/scheduler")
                expect(page.get_by_role("heading", name="Планировщик", exact=True)).to_be_visible()
                expect(page.locator(".top-sections")).not_to_contain_text("Планировщик")
                page.get_by_role("button", name="Новая задача", exact=True).click()
                page.get_by_label("Название", exact=True).fill("Копия")
                page.get_by_role("button", name="Обновить", exact=True).click()
                expect(page.get_by_label("Название", exact=True)).to_have_value("Копия")
                page.get_by_label("Расписание", exact=True).select_option("weekdays")
                page.get_by_role("button", name="Сохранить задачу", exact=True).click()
                expect(page.locator(".scheduler-task-list article")).to_have_count(1)
                assert state["requests"][0][2]["cron"] == "0 9 * * 1-5"

            with allure.step("Пауза, ручной запуск на паузе и остановка"):
                page.get_by_role("button", name="Пауза", exact=True).click()
                expect(page.get_by_role("button", name="Возобновить", exact=True)).to_be_visible()
                page.get_by_role("button", name="Запустить", exact=True).click()
                expect(page.get_by_role("button", name="Остановить", exact=True)).to_be_enabled()
                expect(page.get_by_role("button", name="Изменить", exact=True)).to_be_disabled()
                page.get_by_role("button", name="Остановить", exact=True).click()
                expect(page.get_by_role("button", name="Изменить", exact=True)).to_be_enabled()

            with allure.step("Удаление требует подтверждения, история сохраняется"):
                page.get_by_role("button", name="Удалить", exact=True).click()
                dialog = page.get_by_role("dialog")
                expect(dialog.get_by_role("button", name="Удалить", exact=True)).to_be_disabled()
                dialog.get_by_role("checkbox").check()
                dialog.get_by_role("button", name="Удалить", exact=True).click()
                expect(page.locator(".scheduler-task-list article")).to_have_count(0)
                page.get_by_role("button", name="История и ошибки", exact=True).click()
                expect(page.get_by_role("cell", name="Копия Отменено")).to_be_visible()

            with allure.step("Однократный токен не сохраняется в браузерное хранилище"):
                page.get_by_role("button", name="Исполнители (1)", exact=True).click()
                page.get_by_label("Имя нового исполнителя").fill("Новый runner")
                page.get_by_role("button", name="Добавить исполнителя", exact=True).click()
                expect(page.get_by_label("Токен", exact=True)).to_have_value("fixture-one-time-token")
                assert not page.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage)").find("fixture-one-time-token") >= 0
                page.get_by_role("button", name="Токен сохранен, закрыть", exact=True).click()
                expect(page.get_by_label("Токен", exact=True)).to_have_count(0)
                page.get_by_role("button", name="Обновить", exact=True).click()
                expect(page.get_by_label("Токен", exact=True)).to_have_count(0)
                card = page.locator(".scheduler-agent-list article").filter(has_text="Новый runner")
                card.get_by_role("button", name="Отозвать доступ и удалить").click()
                page.get_by_role("dialog").get_by_role("checkbox").check()
                page.get_by_role("dialog").get_by_role("button", name="Удалить", exact=True).click()
                expect(page.locator(".scheduler-agent-list article")).to_have_count(1)

            with allure.step("Мобильная ширина и ограничения ролей"):
                page.set_viewport_size({"width": 375, "height": 850})
                for tab in ["Задачи (0)", "Исполнители (1)", "Календарь", "История и ошибки"]:
                    page.get_by_role("button", name=tab, exact=True).click()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), tab
                for role in ["tester", "developer", "viewer", "guest"]:
                    state["role"] = role
                    page.goto(base + "/settings/scheduler")
                    expect(page.get_by_role("heading", name="Планировщик", exact=True)).to_have_count(0)
                    expect(page.get_by_role("link", name="Планировщик", exact=True)).to_have_count(0)
                assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
