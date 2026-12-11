"""Каталог и HTTP-границы коллекций проверяются без внешних запросов."""
import base64
import http.cookiejar
import io
import json
import urllib.response
from email.message import Message

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from portal import project_scripts as scripts
from portal.auth import Principal, visitor
from portal.db import get_session
from portal.models import Base, Project


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    config = tmp_path / "projects.yaml"
    config.write_text(yaml.safe_dump({"projects": {"ACME": {"title": "Acme", "results": "acme"},
                                                "OTHER": {"title": "Other", "results": "other"}}}))
    monkeypatch.setenv("PORTAL_PROJECTS", str(config))
    monkeypatch.setenv("PORTAL_ARTIFACTS", str(tmp_path / "artifacts"))
    root = tmp_path / "packages"
    monkeypatch.setenv("PORTAL_PROJECT_SCRIPTS", str(root))
    app = FastAPI()
    app.include_router(scripts.router)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    scripts._sessions.clear()
    with Session(engine) as session:
        session.add(Project(code="LAB", title="Lab"))
        session.commit()
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[visitor] = lambda: Principal("tester", "tester")
        with TestClient(app) as client:
            yield client, root, app
    scripts._sessions.clear()
    engine.dispose()


def package(root, identifier="checks", **extra):
    folder = root / identifier
    folder.mkdir(parents=True, exist_ok=True)
    data = {"project": "ACME", "title": "Проверки", "description": "Функциональные проверки",
            "targets": [{"base_url": "https://api.example.test/v1", "routes": [
                {"method": "GET", "path": "/v1/items/{id}"}, {"method": "POST", "path": "/v1/items"}]}], **extra}
    (folder / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    (folder / "index.html").write_text("<!doctype html><title>Проверки</title>", encoding="utf-8")
    (folder / "local.zip").write_bytes(b"ZIP artifact")
    return folder


BASE = "/api/projects/ACME/scripts/checks"


def create(client, base=BASE):
    response = client.post(base + "/sessions", json={})
    assert response.status_code == 200, response.text
    return base + "/sessions/" + response.json()["id"]


def test_catalog_projects_files_permissions(catalog):
    client, root, app = catalog
    folder = package(root)
    package(root, "lab", project="LAB", targets=[])
    assert client.get("/api/projects/OTHER/scripts").json() == []
    assert [i["id"] for i in client.get("/api/projects/LAB/scripts").json()] == ["lab"]
    assert client.get("/api/projects/MISSING/scripts").status_code == 404
    assert client.get(BASE.replace("ACME", "OTHER") + "/launch").status_code == 404
    item = client.get("/api/projects/ACME/scripts").json()[0]
    assert item == {"id": "checks", "title": "Проверки", "description": "Функциональные проверки",
                    "can_run": True, "can_download": True, "has_launch": True, "has_archive": True}
    html = client.get(BASE + "/launch")
    assert html.content == (folder / "index.html").read_bytes()
    assert "sandbox allow-scripts allow-downloads allow-modals" in html.headers["content-security-policy"]
    assert "connect-src 'none'" in html.headers["content-security-policy"]
    assert "frame-ancestors 'self'" in html.headers["content-security-policy"]
    assert html.headers["cache-control"] == "no-store"
    assert html.headers["x-content-type-options"] == "nosniff"
    archive = client.get(BASE + "/download")
    assert archive.content == b"ZIP artifact"
    assert archive.headers["content-disposition"] == 'attachment; filename="checks.zip"'
    app.dependency_overrides[visitor] = lambda: Principal("reader", "viewer")
    assert client.get("/api/projects/ACME/scripts").json()[0]["can_run"] is False
    assert client.get(BASE + "/download").status_code == 200
    assert client.get(BASE + "/launch").status_code == 403
    assert client.post(BASE + "/sessions", json={}).status_code == 403
    app.dependency_overrides[visitor] = lambda: Principal("guest", "viewer", is_guest=True)
    item = client.get("/api/projects/ACME/scripts").json()[0]
    assert item["has_launch"] and item["has_archive"] and not item["can_run"] and item["can_download"]
    assert client.get(BASE + "/download").content == b"ZIP artifact"
    assert client.get(BASE + "/launch").status_code == 401
    assert client.post(BASE + "/sessions", json={}).status_code == 401
    app.dependency_overrides[visitor] = lambda: Principal("guest", "viewer", is_guest=True, permissions=frozenset())
    assert client.get("/api/projects/ACME/scripts").status_code == 403
    assert client.get(BASE + "/download").status_code == 403
    for role in ("llm", "agent"):
        app.dependency_overrides[visitor] = lambda: Principal("other", role)
        assert client.get("/api/projects/ACME/scripts").status_code == 403
        assert client.get(BASE + "/download").status_code == 403


def test_default_artifacts_root_and_manifest_boundaries(catalog, monkeypatch):
    client, root, _ = catalog
    monkeypatch.delenv("PORTAL_PROJECT_SCRIPTS")
    package(root.parent / "artifacts" / "project-scripts")
    assert client.get("/api/projects/ACME/scripts").json()[0]["id"] == "checks"
    assert client.get(BASE.replace("checks", "bad.name") + "/download").status_code == 404


def test_package_can_opt_in_to_its_own_profile_controls(catalog):
    client, root, _ = catalog
    package(root, "embedded", frame_profiles=True)
    package(root, "legacy", frame_profiles=False)
    package(root, "invalid-mode", frame_profiles="true")
    items = client.get("/api/projects/ACME/scripts").json()
    assert [item["id"] for item in items] == ["embedded", "legacy"]
    assert items[0]["frame_profiles"] is True and "frame_profiles" not in items[1]


def test_preview_is_separate_and_respects_read_policy(catalog):
    client, root, app = catalog
    folder = package(root)
    (folder / "index.html").write_text("<script>const privateLaunchMarkup = true</script>", encoding="utf-8")
    assert client.get(BASE + "/preview").status_code == 404
    (folder / "preview.html").write_text("<button disabled>Run</button>", encoding="utf-8")

    for principal in (Principal("guest", "viewer", is_guest=True), Principal("viewer", "viewer")):
        app.dependency_overrides[visitor] = lambda: principal
        item = client.get("/api/projects/ACME/scripts").json()[0]
        assert item["has_preview"] and not item["can_run"]
        response = client.get(BASE + "/preview")
        assert response.status_code == 200 and response.text == "<button disabled>Run</button>"
        csp = response.headers["content-security-policy"]
        assert csp.startswith("sandbox;") and "script-src 'none'" in csp
        assert client.get(BASE + "/launch").status_code in (401, 403)
        assert client.post(BASE + "/sessions", json={}).status_code in (401, 403)

    app.dependency_overrides[visitor] = lambda: Principal("guest", "viewer", is_guest=True, permissions=frozenset())
    assert client.get(BASE + "/preview").status_code == 403


def test_optional_files_and_invalid_installations(catalog):
    client, root, _ = catalog
    folder = package(root, targets=[])
    (folder / "index.html").unlink()
    assert client.get("/api/projects/ACME/scripts").json()[0]["can_run"] is False
    assert client.get(BASE + "/launch").status_code == 404
    assert client.post(BASE + "/sessions", json={}).status_code == 404
    assert client.get(BASE + "/download").status_code == 200
    (folder / "local.zip").unlink()
    assert client.get(BASE + "/download").status_code == 404
    package(root, "invalid", targets=[{"base_url": "https://api.example.test/v1", "routes": [
        {"method": "GET", "path": "/outside"}]}])
    package(root, "bad-placeholder", targets=[{"base_url": "https://api.example.test", "routes": [
        {"method": "GET", "path": "/prefix{id}"}]}])
    package(root, "bad-base", targets=[{"base_url": "https://user:pw@api.example.test", "routes": []}])
    package(root, "Bad-Id")
    assert [i["id"] for i in client.get("/api/projects/ACME/scripts").json()] == ["checks"]


def test_aliases_and_size_limits(catalog, monkeypatch):
    client, root, _ = catalog
    folder = package(root)
    other = package(root, "other", project="OTHER")
    try:
        (root / "alias").symlink_to(other, target_is_directory=True)
        (folder / "index.html").unlink()
        (folder / "index.html").symlink_to(other / "index.html")
    except OSError as error:
        pytest.skip(f"Создание ссылок недоступно: {type(error).__name__}")
    assert client.get(BASE + "/launch").status_code == 404
    assert client.get("/api/projects/OTHER/scripts/alias/download").status_code == 404
    monkeypatch.setattr(scripts, "MAX_ZIP", 2)
    assert client.get(BASE + "/download").status_code == 404


@pytest.mark.parametrize("url", [
    "https://other.example.test/v1/items/1", "http://api.example.test/v1/items/1",
    "https://api.example.test:0/v1/items/1", "https://api.example.test/v1/items/..;ignored",
    "https://api.example.test:444/v1/items/1", "https://api.example.test/v1/items",
    "https://api.example.test/v1/items/1/extra", "https://api.example.test/v1/items/../items/1",
    "https://api.example.test/v1/items/%2e%2e", "https://api.example.test/v1/items/a%2fb",
    "https://api.example.test/v1/items/%252e%252e", "https://api.example.test/v1/items/1#secret",
    "https://user:pw@api.example.test/v1/items/1", "https://api.example.test./v1/items/1",
    "file:///v1/items/1", "//api.example.test/v1/items/1",
])
def test_unregistered_urls_never_reach_transport(catalog, monkeypatch, url):
    client, root, _ = catalog
    package(root)
    endpoint = create(client)
    monkeypatch.setattr(scripts, "_transport", lambda *args: pytest.fail("запрещенная сеть"))
    assert client.post(endpoint + "/send", json={"method": "GET", "url": url}).status_code in (403, 422)


@pytest.mark.parametrize("headers", [{"Host": "evil"}, {"Cookie": "portal_session=x"},
    {"X-Forwarded-For": "127.0.0.1"}, {"Accept": "ok\r\nInjected: true"}, {"Accept": "x", "accept": "y"}])
def test_unapproved_headers_never_reach_transport(catalog, monkeypatch, headers):
    client, root, _ = catalog
    package(root)
    endpoint = create(client)
    monkeypatch.setattr(scripts, "_transport", lambda *args: pytest.fail("запрещенная сеть"))
    assert client.post(endpoint + "/send", json={"method": "GET", "url": "https://api.example.test/v1/items/1",
                                                "headers": headers}).status_code == 422


def test_sessions_jars_reset_and_scope(catalog, monkeypatch):
    client, root, app = catalog
    package(root)
    package(root, "second")
    endpoint = create(client)
    other_session = create(client)
    seen = []

    def transport(method, url, headers, body, jar):
        seen.append(([c.value for c in jar], method, url, headers, body))
        jar.set_cookie(http.cookiejar.Cookie(0, "test", str(len(seen)), None, False,
            "api.example.test", False, False, "/", True, True, None, True, None, None, {}))
        return {"status": 200, "ms": 1, "size": 2, "headers": [], "sentHeaders": [], "text": "ok"}

    monkeypatch.setattr(scripts, "_transport", transport)
    request = {"method": "GET", "url": "https://api.example.test:443/v1/items/123?filter=a%20b", "jar": "run-one"}
    for target, jar in [(endpoint, "run-one"), (endpoint, "run-one"), (other_session, "run-one"),
                        (endpoint, "run-two"), (endpoint, None), (endpoint, None)]:
        response = client.post(target + "/send", json={**request, "jar": jar})
        assert response.status_code == 200, response.text
        assert response.json()["cookies"] == ["test"]
    assert [entry[0] for entry in seen] == [[], ["1"], [], [], [], []]
    assert client.post(endpoint + "/reset", json={"prefix": "run-"}).json() == {"ok": True}
    assert client.post(endpoint + "/send", json=request).status_code == 200
    assert seen[-1][0] == []
    assert client.post(endpoint.replace("checks", "second") + "/send", json=request).status_code == 404
    app.dependency_overrides[visitor] = lambda: Principal("different", "tester")
    assert client.post(endpoint + "/reset", json={}).status_code == 404
    app.dependency_overrides[visitor] = lambda: Principal("tester", "tester")
    assert client.post(endpoint + "/reset", headers={"Authorization": "Bearer different"}, json={}).status_code == 404
    package(root, description="Установка изменена")
    assert client.post(endpoint + "/send", json=request).status_code == 404


def test_json_csrf_caps_and_expiry(catalog, monkeypatch):
    client, root, _ = catalog
    package(root)
    assert client.post(BASE + "/sessions", content="{", headers={"Content-Type": "application/json"}).status_code == 422
    assert client.post(BASE + "/sessions", content="[]", headers={"Content-Type": "application/json"}).status_code == 422
    assert client.post(BASE + "/sessions", content="{}", headers={"Content-Type": "text/plain"}).status_code == 415
    for origin in ["null", "https://other.example.test"]:
        assert client.post(BASE + "/sessions", json={}, headers={"Origin": origin}).status_code == 403
    assert client.post(BASE + "/sessions", json={"targets": []}).status_code == 422
    endpoint = create(client)
    sid = endpoint.rsplit("/", 1)[1]
    scripts._sessions[sid].expires = 0
    assert client.post(endpoint + "/reset", json={}).status_code == 404
    monkeypatch.setattr(scripts, "MAX_JSON", 2)
    assert client.post(BASE + "/sessions", json={"long": "value"}).status_code == 413


def test_session_jar_limits_and_read_only_send(catalog, monkeypatch):
    client, root, app = catalog
    package(root)
    endpoint = create(client)
    monkeypatch.setattr(scripts, "MAX_USER_SESSIONS", 1)
    assert client.post(BASE + "/sessions", json={}).status_code == 429
    monkeypatch.setattr(scripts, "MAX_JARS", 1)
    monkeypatch.setattr(scripts, "_transport", lambda *args: {"status": 200})
    request = {"method": "GET", "url": "https://api.example.test/v1/items/1", "jar": "first"}
    assert client.post(endpoint + "/send", json=request).status_code == 200
    assert client.post(endpoint + "/send", json={**request, "jar": "second"}).status_code == 429
    app.dependency_overrides[visitor] = lambda: Principal("tester", "viewer")
    assert client.post(endpoint + "/send", json=request).status_code == 403
    assert client.post(endpoint + "/reset", json={}).status_code == 403


def test_bodies_methods_limits_and_no_local_targets(catalog, monkeypatch):
    client, root, _ = catalog
    package(root)
    endpoint = create(client)
    seen = []
    monkeypatch.setattr(scripts, "_transport", lambda *args: seen.append(args) or {"status": 200})
    request = {"method": "POST", "url": "https://api.example.test/v1/items"}
    assert client.post(endpoint + "/send", json={**request, "body": {"kind": "json", "data": {"a": 1}}}).status_code == 200
    assert json.loads(seen[-1][3]) == {"a": 1}
    assert client.post(endpoint + "/send", json={**request, "body": {"kind": "text", "data": "sample"}}).status_code == 200
    assert seen[-1][3] == b"sample"
    multipart = {"kind": "multipart", "fields": {"label": "one"}, "files": [
        {"field": "upload", "filename": "one.txt", "type": "text/plain", "b64": base64.b64encode(b"file").decode()}]}
    assert client.post(endpoint + "/send", json={**request, "body": multipart}).status_code == 200
    assert b'filename="one.txt"' in seen[-1][3] and b"file" in seen[-1][3]
    assert client.post(endpoint + "/send", json={**request, "method": "TRACE"}).status_code == 422
    assert client.post(endpoint + "/send", json={**request, "method": "DELETE"}).status_code == 403
    assert client.post(endpoint + "/send", json={**request, "body": {"kind": "file", "path": "/etc/passwd"}}).status_code == 422
    multipart["files"][0]["b64"] = "!!!"
    assert client.post(endpoint + "/send", json={**request, "body": multipart}).status_code == 422
    monkeypatch.setattr(scripts, "MAX_BODY", 2)
    assert client.post(endpoint + "/send", json={**request, "body": {"kind": "json", "data": "long"}}).status_code == 413
    package(root, "local", targets=[])
    local = create(client, BASE.replace("checks", "local"))
    assert client.post(local + "/send", json=request).status_code == 403


def test_transport_no_redirect_proxy_or_secret_headers(monkeypatch):
    calls = []
    message = Message()
    message["Set-Cookie"] = "secret=value"
    message["Content-Type"] = "text/plain"

    class FakeResponse(io.BytesIO):
        code = 302
        headers = message

    response = FakeResponse(b"redirect")
    def build(*handlers):
        assert any(isinstance(h, scripts.NoRedirect) for h in handlers)
        assert next(h for h in handlers if isinstance(h, scripts.urllib.request.ProxyHandler)).proxies == {}
        assert next(h for h in handlers if isinstance(h, scripts.urllib.request.HTTPSHandler))._context.verify_mode != 0

        class Opener:
            def open(self, request, timeout):
                calls.append(request)
                raise scripts.urllib.error.HTTPError(request.full_url, 302, "Found", message, response)
        return Opener()

    monkeypatch.setattr(scripts.urllib.request, "build_opener", build)
    result = scripts._transport("GET", "https://api.example.test/v1/items/1", {"Authorization": "Bearer secret"}, None,
                                http.cookiejar.CookieJar())
    assert len(calls) == 1
    assert result["status"] == 302 and result["text"] == "redirect"
    assert not any(k.lower() == "set-cookie" for k, _ in result["headers"])
    assert ["Authorization", "[скрыто]"] in result["sentHeaders"]
    assert scripts.NoRedirect().redirect_request(None, None, 302, "Found", message, "https://other.test") is None


def test_network_error_is_sanitized(monkeypatch):
    class Opener:
        def open(self, *args, **kwargs):
            raise scripts.urllib.error.URLError("credential secret at private host")
    monkeypatch.setattr(scripts.urllib.request, "build_opener", lambda *args: Opener())
    result = scripts._transport("GET", "https://api.example.test/v1/items/1", {}, None, http.cookiejar.CookieJar())
    assert "error" in result and "secret" not in result["error"]


def test_transport_binary_and_response_limit(monkeypatch):
    class FakeResponse(io.BytesIO):
        code = 200
        headers = Message()
        headers["Content-Type"] = "application/pdf"

    class Opener:
        def open(self, *args, **kwargs):
            return FakeResponse(b"PDF")

    monkeypatch.setattr(scripts.urllib.request, "build_opener", lambda *args: Opener())
    result = scripts._transport("GET", "https://api.example.test/v1/items/1", {}, None, http.cookiejar.CookieJar())
    assert result["b64"] == "UERG" and "text" not in result
    monkeypatch.setattr(scripts, "MAX_RESPONSE", 1)
    result = scripts._transport("GET", "https://api.example.test/v1/items/1", {}, None, http.cookiejar.CookieJar())
    assert "error" in result


def test_real_opener_cookie_processing_and_redirect_refusal(monkeypatch):
    seen = []

    def open_http(handler, request):
        seen.append(dict(request.header_items()))
        headers = Message()
        headers["Set-Cookie"] = "functional=one; Path=/; HttpOnly"
        headers["Location"] = "http://unregistered.example.test/blocked"
        response = urllib.response.addinfourl(io.BytesIO(b"ok"), headers, request.full_url, 302)
        response.msg = "Found"
        return response

    # Реальная цепочка urllib handlers, только открытие сокета заменено in-memory ответом.
    monkeypatch.setattr(scripts.urllib.request.HTTPHandler, "http_open", open_http)
    jar = http.cookiejar.CookieJar()
    for _ in range(2):
        result = scripts._transport("GET", "http://api.example.test/v1/items/1", {}, None, jar)
        assert result["status"] == 302 and result["text"] == "ok"
    assert len(seen) == 2
    assert "Cookie" not in seen[0]
    assert seen[1]["Cookie"] == "functional=one"
    assert not any(key.lower() == "set-cookie" for key, _ in result["headers"])
    assert ["Cookie", "[скрыто]"] in result["sentHeaders"]
