import base64
import os
import zlib
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from portal import test_system
from portal.auth import Principal, visitor
from portal.db import get_session
from portal.main import app
from portal.models import Base

MODEL = '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel>'
XML = f'<mxfile><diagram id="first" name="Схема">{MODEL}</diagram></mxfile>'
PREFIX = "/api/test-system"


@pytest.fixture
def portal(tmp_path, monkeypatch):
    assets = tmp_path / "bundled"
    assets.mkdir()
    (assets / "Test-System.drawio").write_text(XML, encoding="utf-8")
    (assets / "viewer.html").write_text("<!doctype html><title>Test System</title>", encoding="utf-8")
    drawio = tmp_path / "drawio"
    drawio.mkdir()
    for name in ("index.html", "js/viewer-static.min.js", "js/app.min.js", "js/PreConfig.js",
                 "styles/grapheditor.css", "stencils/general.xml", "resources/grapheditor_ru.txt",
                 "fonts/font.woff2", "images/icon.svg", "WEB-INF/web.xml", "META-INF/context.xml",
                 ".hidden.js", "js/.hidden.js", "styles/editor.html", "secret.env"):
        file = drawio / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(name, encoding="utf-8")
    monkeypatch.setattr(test_system, "ASSETS", assets)
    monkeypatch.setenv("PORTAL_DRAWIO_DIR", str(drawio))
    monkeypatch.setenv("PORTAL_ARTIFACTS", str(tmp_path / "artifacts"))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        app.dependency_overrides[get_session] = lambda: session
        try:
            yield TestClient(app), tmp_path
        finally:
            app.dependency_overrides.pop(visitor, None)
            app.dependency_overrides.pop(get_session, None)
    engine.dispose()


def admin():
    app.dependency_overrides[visitor] = lambda: Principal("admin", "admin")


def compressed(model=MODEL):
    encoder = zlib.compressobj(wbits=-15)
    data = encoder.compress(quote(model).encode()) + encoder.flush()
    return base64.b64encode(data).decode()


def test_guest_reads_default_and_local_viewer(portal):
    client, _ = portal
    result = client.get(f"{PREFIX}/diagram")
    assert result.status_code == 200 and result.text == XML
    assert result.headers["cache-control"] == "no-store"
    assert result.headers["content-type"].startswith("text/plain; charset=utf-8")
    viewer = client.get(f"{PREFIX}/view")
    assert viewer.status_code == 200 and "Test System" in viewer.text
    assert "frame-ancestors 'self'" in viewer.headers["content-security-policy"]
    assert "https:" not in viewer.headers["content-security-policy"]
    for name in ("js/viewer-static.min.js", "styles/grapheditor.css", "stencils/general.xml",
                 "resources/grapheditor_ru.txt", "fonts/font.woff2", "images/icon.svg"):
        assert client.get(f"{PREFIX}/drawio-viewer/{name}").status_code == 200


@pytest.mark.parametrize("role", [None, "viewer", "tester", "developer"])
def test_editor_and_save_require_admin(portal, role):
    client, _ = portal
    if role:
        app.dependency_overrides[visitor] = lambda: Principal("reader", role)
    expected = 403 if role else 401
    for path in ("editor/", "editor/index.html", "editor/js/app.min.js"):
        assert client.get(f"{PREFIX}/{path}").status_code == expected
    assert client.put(f"{PREFIX}/diagram", json={"xml": XML}).status_code == expected


def test_admin_editor_and_persisted_diagram(portal):
    client, tmp = portal
    admin()
    editor = client.get(f"{PREFIX}/editor/")
    assert editor.status_code == 200
    assert editor.headers["cache-control"] == "no-store"
    assert "connect-src 'self'" in editor.headers["content-security-policy"]
    assert client.get(f"{PREFIX}/editor/js/PreConfig.js").status_code == 200
    changed = XML.replace("Схема", "Изменено")
    assert client.put(f"{PREFIX}/diagram", json={"xml": changed}).json() == {"ok": True}
    persisted = tmp / "artifacts/test-system/Test-System.drawio"
    assert persisted.read_text(encoding="utf-8") == changed
    assert (tmp / "bundled/Test-System.drawio").read_text(encoding="utf-8") == XML
    assert list(persisted.parent.iterdir()) == [persisted]
    app.dependency_overrides.pop(visitor)
    # Новый клиент читает сохраненный файл без состояния в памяти процесса.
    with TestClient(app) as restarted:
        assert restarted.get(f"{PREFIX}/diagram").text == changed


def test_compressed_and_mixed_pages(portal):
    client, _ = portal
    admin()
    xml = f'<mxfile><diagram>{compressed()}</diagram><diagram>{MODEL}</diagram></mxfile>'
    assert client.put(f"{PREFIX}/diagram", json={"xml": xml}).status_code == 200
    assert client.get(f"{PREFIX}/diagram").text == xml


@pytest.mark.parametrize("xml", [
    "", "bad XML", "<mxfile/>", MODEL, "<mxfile><unexpected/></mxfile>",
    "<mxfile><diagram/></mxfile>", "<mxfile><diagram>not-base64</diagram></mxfile>",
    "<mxfile><diagram><notModel/></diagram></mxfile>",
    "<mxfile><diagram><mxGraphModel/></diagram></mxfile>",
    f"<mxfile><diagram>{MODEL}{MODEL}</diagram></mxfile>",
    '<!DOCTYPE mxfile [<!ENTITY x "value">]><mxfile><diagram>&x;</diagram></mxfile>',
    f"<mxfile><diagram>{compressed('<!DOCTYPE mxGraphModel><mxGraphModel><root/></mxGraphModel>')}</diagram></mxfile>",
])
def test_invalid_xml_does_not_replace_saved_diagram(portal, xml):
    client, tmp = portal
    admin()
    assert client.put(f"{PREFIX}/diagram", json={"xml": XML}).status_code == 200
    assert client.put(f"{PREFIX}/diagram", json={"xml": xml}).status_code == 422
    assert (tmp / "artifacts/test-system/Test-System.drawio").read_text(encoding="utf-8") == XML


def test_size_and_compression_limits(portal, monkeypatch):
    client, tmp = portal
    admin()
    monkeypatch.setattr(test_system, "MAX_XML_BYTES", 100)
    assert client.put(f"{PREFIX}/diagram", json={"xml": XML}).status_code == 413
    monkeypatch.setattr(test_system, "MAX_XML_BYTES", 5 * 1024 * 1024)
    monkeypatch.setattr(test_system, "MAX_EXPANDED_BYTES", 20)
    xml = f"<mxfile><diagram>{compressed()}</diagram></mxfile>"
    assert client.put(f"{PREFIX}/diagram", json={"xml": xml}).status_code == 422
    assert not (tmp / "artifacts/test-system/Test-System.drawio").exists()


@pytest.mark.parametrize("name", ["index.html", "js/app.min.js", "js/PreConfig.js", "styles/editor.html",
                                       "WEB-INF/web.xml", ".hidden.js", "styles/%2e%2e/js/app.min.js"])
def test_guest_cannot_fetch_editor_assets(portal, name):
    client, _ = portal
    assert client.get(f"{PREFIX}/drawio-viewer/{name}").status_code == 404


@pytest.mark.parametrize("name", ["WEB-INF/web.xml", "META-INF/context.xml", ".hidden.js", "js/.hidden.js",
                                       "secret.env", "%2e%2e/outside.txt", "js%5capp.min.js", "C:%5cfile.js"])
def test_admin_asset_boundaries(portal, name):
    client, _ = portal
    admin()
    assert client.get(f"{PREFIX}/editor/{name}").status_code == 404


def test_symlink_cannot_escape_static_root(portal):
    client, tmp = portal
    outside = tmp / "outside.js"
    outside.write_text("private", encoding="utf-8")
    try:
        os.symlink(outside, tmp / "drawio/styles/escape.js")
    except OSError:
        pytest.skip("создание symlink недоступно на этой машине")
    assert client.get(f"{PREFIX}/drawio-viewer/styles/escape.js").status_code == 404
    admin()
    assert client.get(f"{PREFIX}/editor/styles/escape.js").status_code == 404


def test_missing_installation_has_useful_error(portal):
    client, tmp = portal
    (tmp / "drawio/js/viewer-static.min.js").unlink()
    assert client.get(f"{PREFIX}/view").status_code == 503
    admin()
    (tmp / "drawio/index.html").unlink()
    assert client.get(f"{PREFIX}/editor/").status_code == 503


def test_atomic_failure_preserves_diagram(portal, monkeypatch):
    client, tmp = portal
    admin()
    assert client.put(f"{PREFIX}/diagram", json={"xml": XML}).status_code == 200

    def fail_replace(*_args):
        raise OSError("unavailable")

    with monkeypatch.context() as scoped:
        scoped.setattr(test_system.os, "replace", fail_replace)
        assert client.put(f"{PREFIX}/diagram", json={"xml": XML.replace("Схема", "Новое")}).status_code == 503
    persisted = tmp / "artifacts/test-system/Test-System.drawio"
    assert persisted.read_text(encoding="utf-8") == XML
    assert list(persisted.parent.iterdir()) == [persisted]
