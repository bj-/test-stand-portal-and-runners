import json

import pytest

from portal import version_info
from portal.main import app
from test_jobs import installation, session, web


@pytest.fixture
def manifest(tmp_path, monkeypatch):
    path = tmp_path / "versions.json"
    monkeypatch.setattr(version_info, "MANIFEST_PATH", path)
    monkeypatch.setattr(version_info, "_package_version", lambda: "0.3.2")
    return path


def test_public_build_inventory_is_available_without_login(web, manifest):
    inventory = {"release": "0.4.0", "modules": {"portal-api": "0.4.1", "agent": "0.2.0", "monitoring": "0.1.0"}}
    manifest.write_text(json.dumps({**inventory, "host_secret": "hidden"}), encoding="utf-8")
    response = web().get("/api/version")
    assert response.status_code == 200
    assert response.json() == inventory
    assert version_info.get_version_info()["modules"]["portal-api"] == "0.4.1"


@pytest.mark.parametrize("contents", [None, "broken", "[]", "x" * 32_769,
    '{"release":"0.4.0","modules":{"agent":"0.4.0"}}',
    '{"release":"v0.4.0","modules":{"portal-api":"0.4.0"}}',
    '{"release":"0.4.0","modules":{"portal-api":"0.4.0","agent":"secret"}}',
    '{"release":"0.4.0","modules":{"portal-api":"0.4.0","https://secret":"0.4.0"}}'])
def test_missing_or_invalid_manifest_falls_back_to_api_only(manifest, contents):
    if contents is not None:
        manifest.write_text(contents, encoding="utf-8")
    assert version_info.get_version_info() == {"release": "0.3.2", "modules": {"portal-api": "0.3.2"}}


def test_package_fallback_uses_installed_metadata_then_source(tmp_path, monkeypatch):
    monkeypatch.setattr(version_info.metadata, "version", lambda name: "0.5.1")
    assert version_info._package_version() == "0.5.1"
    package = tmp_path / "pyproject.toml"
    package.write_text('[project]\nversion = "0.6.2"\n', encoding="utf-8")
    monkeypatch.setattr(version_info, "PACKAGE_PATH", package)
    def missing(name):
        raise version_info.metadata.PackageNotFoundError(name)
    monkeypatch.setattr(version_info.metadata, "version", missing)
    assert version_info._package_version() == "0.6.2"
    package.write_text('[project]\nversion = "secret"\n', encoding="utf-8")
    assert version_info._package_version() == "0.0.0"


@pytest.mark.parametrize("value", ["v1.2.3", "01.2.3", "1.2", "1.2.3-rc.1", "1.2.3+build", "1.2.3\n", "１.2.3", None, 123])
def test_strict_plain_version(value):
    assert not version_info.valid_version(value)


def test_fastapi_version_matches_built_api():
    assert app.version == version_info.get_version_info()["modules"]["portal-api"]
