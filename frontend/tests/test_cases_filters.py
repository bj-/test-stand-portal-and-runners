"""Регрессия фильтра «Все» на UI Portal с двумя тестовыми профилями."""
import os
import shutil
from urllib.parse import parse_qs, urlsplit

import allure
from playwright.sync_api import expect, sync_playwright


def test_all_directions():
    profiles = [
        dict(code="DEMO", title="API", runner="newman", directions=["API"]),
        dict(code="UI", title="UI", runner="pytest", directions=["Web", "API"]),
    ]
    plans = []

    def catalog(route):
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        if url.path == "/api/projects":
            return route.fulfill(json=[dict(code="DEMO", title="Демо", profiles=profiles)])
        code = url.path.split("/")[3]
        ref = "main" if code == "DEMO" else "feature"
        kind = query.get("kind", [""])[0]
        if url.path.endswith("/branches"):
            return route.fulfill(json=dict(refs=[ref], current=ref))
        if url.path.endswith("/tree"):
            rows = [dict(id="T1", kind="API", title="Запрос", tree=["API"], documented=True)]
            if code == "UI":
                rows.append(dict(id="T2", kind="Web", title="Форма", tree=["Web"], documented=True))
            items = [i for i in rows if not kind or i["kind"] == kind]
            return route.fulfill(json=dict(ref=ref, snapshot=code, owner="DEMO", bindings={}, screens=[],
                                           modules=[], shared=[], issues=[], items=items, total=len(items),
                                           runner=profiles[int(code == "UI")]["runner"], size=len(rows)))
        if url.path.endswith("/outcomes"):
            verdict = "passed" if code == "DEMO" else "failed"
            return route.fulfill(json=dict(latest={"T1": dict(verdict=verdict, run="1")}, bugs={}))
        if url.path.endswith("/plan"):
            data = route.request.post_data_json
            plans.append((code, data["ref"], data["snapshot"], data["path"], data.get("identities")))
            return route.fulfill(json=dict(common=[], skipped=[], tasks=[]))
        if url.path.endswith("/detail"):
            return route.fulfill(json=dict(history=[], item=dict(
                id=query["identity"][0], title=code, documented=True, requirements=[], tags=[],
                resources=[], prerequisites=[], steps=[], suites=[])))
        return route.fulfill(json=[])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        page = browser.new_page()
        try:
            page.route("**/api/projects", catalog)
            page.route("**/api/projects/*/cases/**", catalog)
            page.goto(os.getenv("PORTAL_URL", "http://127.0.0.2:18080").rstrip("/") + "/tests?project=DEMO&kind=Web")
            mode = page.get_by_role("group", name="Направление")
            root = page.locator(".case-scroll > .case-branch > .case-folder .sub")
            for label, count in [("Web", 1), ("API", 2)]:
                mode.get_by_text(label, exact=True).click()
                expect(root).to_have_text(str(count))
                mode.get_by_text("Все", exact=True).click()
                expect(root).to_have_text("3")
                expect(page.get_by_role("combobox", name="Исполнитель тестов")).to_have_value("*")
            page.reload()
            expect(root).to_have_text("3")
            page.locator(".case-folder strong").get_by_text("API", exact=True).click()
            expect(page.locator(".case-launch")).to_have_count(2)
            assert sorted(plans) == [("DEMO", "main", "DEMO", ["API"], None),
                                     ("UI", "feature", "UI", ["API"], None)]
            for code, verdict in [("DEMO", "passed"), ("UI", "failed")]:
                page.locator(f'.case-choice[data-verdict="{verdict}"]').click()
                expect(page.locator("#case-detail .case-heading h2")).to_have_text(code)
                assert "source=" + code in page.url
            page.reload()
            expect(page.locator("#case-detail .case-heading h2")).to_have_text("UI")
            page.locator('.case-filters [data-verdict="failed"]').click()
            expect(root).to_have_text("1")
            page.locator(".case-folder strong").get_by_text("API", exact=True).click()
            expect(page.locator(".case-launch")).to_have_count(1)
            assert plans[-1] == ("UI", "feature", "UI", ["API"], ["T1"])
            mode.get_by_text("Все", exact=True).click()
            expect(root).to_have_text("3")
        finally:
            allure.attach(page.screenshot(), "Общее дерево", allure.attachment_type.PNG)
            browser.close()
