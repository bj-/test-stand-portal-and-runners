"""Проверки запускаются только на выделенном стенде с публичными синтетическими данными."""

import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import allure
import pytest

PROJECT = "release-fixture"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@pytest.fixture(scope="session")
def origin():
    url = urlsplit(os.environ.get("AUTOTEST_BASE_URL", ""))
    if (url.scheme not in {"http", "https"} or url.hostname not in {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
            or url.port is None or url.username is not None or url.password is not None
            or url.path not in {"", "/"} or url.query or url.fragment):
        pytest.fail("Выберите адрес выделенного локального кандидата в карточке управляемого стенда.", pytrace=False)
    return f"{url.scheme}://{url.netloc}"


def read_json(base, path, *, status=200, token=None):
    assert path.startswith("/api/")
    request = Request(base + path, headers={"Authorization": "Bearer " + token} if token else {})
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        response = opener.open(request, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        assert response.status == status, f"GET {path}: HTTP {response.status}, ожидался {status}"
        assert response.headers.get_content_type() == "application/json", f"GET {path}: ожидался JSON"
        return json.loads(response.read(1024 * 1024))


@pytest.fixture(scope="session")
def base_url(origin):
    # Не передаем даже публичные fixture-токены другому порталу, если перепутан адрес.
    assert read_json(origin, "/api/projects") == [{"code": PROJECT, "title": "Portal release fixture"}], (
        "Для этого набора нужен отдельный кандидат с синтетическим проектом release-fixture"
    )
    return origin


@pytest.fixture
def get(origin, request):
    def request_json(path, *, status=200, token=None):
        host = origin if token is None else request.getfixturevalue("base_url")
        return read_json(host, path, status=status, token=token)
    return request_json


def pytest_runtest_setup(item):
    allure.dynamic.tag("priority:P1")


def pytest_sessionfinish(session):
    """Пометка для разбора, пока к падению не привязан реальный дефект."""
    output = session.config.getoption("allure_report_dir", default=None)
    if output:
        for path in Path(output).glob("*-result.json"):
            result = json.loads(path.read_text(encoding="utf-8"))
            if result["status"] in {"failed", "broken"}:
                result["name"] = "❔ не разобрано · " + result["name"]
                path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
