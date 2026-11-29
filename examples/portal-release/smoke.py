"""GET-only приемка кандидата; финальный код возврата выставляет reporter."""
import json
import os
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from fixture import ADMIN_TOKEN, BUG, PROJECT, RUN, VIEWER_TOKEN


def checks():
    return [
        ("health", "/api/health", None, 200, lambda x: x == {"status": "ok"}),
        ("frontend", "/", None, 200, lambda x: 'id="root"' in x and "<script" in x),
        ("projects", "/api/projects", None, 200,
         lambda x: any(p["code"] == PROJECT and p["title"] == "Portal release fixture" for p in x)),
        ("runs", f"/api/runs?project={PROJECT}", None, 200,
         lambda x: x["total"] == 1 and len(x["items"]) == 1 and x["items"][0]["id"] == RUN),
        ("run detail", f"/api/runs/{RUN}", None, 200,
         lambda x: x["id"] == RUN and x["passed"] == 1 and len(x["results"]) == 1
         and x["results"][0]["verdict"] == "passed" and x["has_allure"] is False),
        ("bugs", f"/api/bugs?project={PROJECT}", None, 200,
         lambda x: len(x) == 1 and x[0]["id"] == BUG and x[0]["severity"] == "minor"),
        ("statistics", f"/api/stats?project={PROJECT}", None, 200,
         lambda x: x["runs"] == 1 and x["tests_executed"] == 1 and x["pass_rate"] == 1.0),
        ("viewer identity", "/api/auth/me", VIEWER_TOKEN, 200,
         lambda x: x["role"] == "viewer" and x["is_guest"] is False),
        ("admin users", "/api/users", ADMIN_TOKEN, 200,
         lambda x: {(u["login"], u["role"]) for u in x}
         >= {("release-" + r, r) for r in ("admin", "tester", "developer", "viewer")}),
        ("viewer cannot list users", "/api/users", VIEWER_TOKEN, 403,
         lambda x: isinstance(x["detail"], str) and bool(x["detail"])),
        ("guest cannot list users", "/api/users", None, 401,
         lambda x: isinstance(x["detail"], str) and bool(x["detail"])),
    ]


def request(base_url, path, token):
    headers = {"Authorization": "Bearer " + token} if token else {}
    req = urllib.request.Request(base_url.rstrip("/") + path, headers=headers, method="GET")
    try:
        response = urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        body = response.read().decode("utf-8")
        if path != "/":
            if "application/json" not in response.headers.get("Content-Type", ""):
                raise ValueError("Ожидался JSON Content-Type")
            body = json.loads(body)
        elif "text/html" not in response.headers.get("Content-Type", ""):
            raise ValueError("Ожидался HTML Content-Type")
        return response.status, body


def run(base_url, output):
    output = Path(output)
    allure = output / "allure-results"
    allure.mkdir(parents=True, exist_ok=False)
    cases = []
    for name, path, token, expected, predicate in checks():
        start = int(time.time() * 1000)
        error = None
        try:
            status, actual = request(base_url, path, token)
            if status != expected:
                raise ValueError(f"HTTP {status}, ожидался {expected}")
            if not predicate(actual):
                raise ValueError("Ответ не соответствует fixture/контракту")
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            error = str(exc)
        stop = int(time.time() * 1000)
        uid = str(uuid.uuid4())
        record = {"uuid": uid, "name": name if not error else "❔ не разобрано · " + name,
                  "fullName": "portal_release." + name, "historyId": "portal_release." + name,
                  "status": "failed" if error else "passed", "stage": "finished",
                  "start": start, "stop": stop,
                  "labels": [{"name": "suite", "value": "Test Portal release"},
                             {"name": "tag", "value": "priority:P1"}]}
        if error:
            record["statusDetails"] = {"message": error}
        (allure / (uid + "-result.json")).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        cases.append({"name": name, "path": path, "passed": error is None,
                      "message": error, "duration": (stop - start) / 1000})
    failures = sum(not c["passed"] for c in cases)
    (output / "results.json").write_text(json.dumps({"tests": len(cases), "failures": failures,
                                                    "checks": cases}, ensure_ascii=False, indent=2), encoding="utf-8")
    suite = ET.Element("testsuite", name="portal-release", tests=str(len(cases)), failures=str(failures))
    for case in cases:
        node = ET.SubElement(suite, "testcase", name=case["name"], classname="portal_release", time=str(case["duration"]))
        if not case["passed"]:
            ET.SubElement(node, "failure", message=case["message"])
    ET.ElementTree(suite).write(output / "junit.xml", encoding="utf-8", xml_declaration=True)
    (output / "report.md").write_text(
        f"# Приемка Test Portal\n\nПроверок: {len(cases)}, ошибок: {failures}.\n\n" +
        ("Падения требуют разбора; релиз не принят.\n" if failures else "Все GET-проверки прошли.\n") +
        "\nЭто API/UI smoke, не полная регрессия и не проверка управления стендами.\n", encoding="utf-8")
    return failures


if __name__ == "__main__":
    failures = run(os.environ.get("BASE_URL", "http://portal:8080"), os.environ.get("OUTPUT_DIR", "/results"))
    print(f"Smoke: {failures} failed; reporter creates HTML and sets final status")
