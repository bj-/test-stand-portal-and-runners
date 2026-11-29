"""Static stand operations with local Git fixtures and mocked Docker/HTTP."""
import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


HERE = Path(__file__).resolve().parent


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ops = load("static_stand_ops", "stand_ops.py")
site_module = load("static_site", "site.py")


@pytest.fixture
def installation(tmp_path):
    manifest = tmp_path / "site.json"
    manifest.write_text(json.dumps({"version": 1, "targets": {"demo": {}}}), encoding="utf-8")
    return site_module.Installation(manifest)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repository(installation):
    repo = installation.root / "source"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    git(repo, "add", "Dockerfile")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-q", "-m", "Fixture")
    sha = git(repo, "rev-parse", "HEAD")
    (repo / "Dockerfile").write_text("uncommitted contents\n", encoding="utf-8")
    installation.targets["demo"]["build"] = {"metadata": "state/demo.build.json", "components": [
        {"id": "api", "repository": "source", "ref": "main", "image": "fixture/api:demo",
         "build_args": {"EXAMPLE": "literal $(value) with spaces"}}]}
    return repo, sha


def test_build_exports_committed_tree_without_mutating_checkout(installation, repository, monkeypatch):
    repo, sha = repository
    before = git(repo, "status", "--porcelain")
    real_run = subprocess.run
    commands = []
    def run(command, **kwargs):
        if command[:2] != ["docker", "build"]:
            return real_run(command, **kwargs)
        commands.append(command)
        assert (Path(command[-1]) / "Dockerfile").read_text() == "FROM scratch\n"
        assert not (Path(command[-1]) / ".git").exists()
        assert kwargs == {"check": True}
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(ops.subprocess, "run", run)
    result = ops.build(installation, "demo")
    assert result["components"] == [{"name": "api", "ref": "main", "commit": sha, "image": "fixture/api:demo"}]
    assert commands[0][2:6] == ["-t", "fixture/api:demo", "--build-arg", "EXAMPLE=literal $(value) with spaces"]
    assert json.loads((installation.root / "state/demo.build.json").read_text()) == result
    assert git(repo, "status", "--porcelain") == before
    assert not Path(commands[0][-1]).exists()


def test_failed_build_keeps_previous_metadata(installation, repository, monkeypatch):
    output = installation.root / "state/demo.build.json"
    output.parent.mkdir()
    output.write_text('{"previous":true}')
    real_run = subprocess.run
    def run(command, **kwargs):
        if command[:2] == ["docker", "build"]:
            raise subprocess.CalledProcessError(1, command)
        return real_run(command, **kwargs)
    monkeypatch.setattr(ops.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        ops.build(installation, "demo")
    assert output.read_text() == '{"previous":true}'


@pytest.mark.parametrize("fail_patch", [False, True])
def test_target_and_patch_layer(installation, repository, monkeypatch, fail_patch):
    patch = installation.root / "patch"
    patch.mkdir()
    (patch / "Dockerfile").write_text("ARG BASE\nFROM ${BASE}\n", encoding="utf-8")
    cfg = installation.targets["demo"]["build"]
    cfg["components"][0].update(target="dev", patch_context="patch")
    cfg["metadata"] = "demo.build.json"
    output = installation.root / cfg["metadata"]
    output.write_text('{"previous":true}')
    real_run = subprocess.run
    commands = []
    def run(command, **kwargs):
        if command[:2] != ["docker", "build"]:
            return real_run(command, **kwargs)
        commands.append(command)
        if len(commands) == 2 and fail_patch:
            raise subprocess.CalledProcessError(1, command)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(ops.subprocess, "run", run)
    if fail_patch:
        with pytest.raises(subprocess.CalledProcessError):
            ops.build(installation, "demo")
        assert output.read_text() == '{"previous":true}'
    else:
        result = ops.build(installation, "demo")
        assert json.loads(output.read_text()) == result
        assert result["components"][0]["image"] == "fixture/api:demo"
    assert commands[0][2:6] == ["-t", "fixture/api:demo-raw", "--target", "dev"]
    assert commands[1] == ["docker", "build", "--build-arg", "BASE=fixture/api:demo-raw", "-t", "fixture/api:demo", str(patch)]
    assert not Path(commands[0][-1]).exists()


@pytest.mark.parametrize("raw", [json.dumps([{"Service": "api", "State": "running", "Health": "healthy"}]),
                                 '{"Service":"api","State":"running","Health":"healthy"}\n'])
def test_info_legacy_shape_and_no_implicit_http(installation, monkeypatch, raw):
    installation.targets["demo"]["info"] = {"services": ["api", "missing"], "output": "state/demo.info.json"}
    compose = MagicMock(return_value=(["docker", "compose", "ps"], {"ONLY": "fixture"}))
    monkeypatch.setattr(installation, "compose", compose)
    monkeypatch.setattr(ops.subprocess, "run", MagicMock(return_value=SimpleNamespace(stdout=raw)))
    opener = MagicMock()
    monkeypatch.setattr(ops, "build_opener", opener)
    result = ops.info(installation, "demo")
    compose.assert_called_once_with("demo", ["ps", "-a", "--format", "json"])
    assert result["stand"] == "demo" and result["components"] == []
    assert [check["ok"] for check in result["health"]] == [True, False]
    assert json.loads((installation.root / "state/demo.info.json").read_text()) == result
    opener.assert_not_called()


def test_info_reads_metadata_and_explicit_probe(installation, monkeypatch):
    (installation.root / "demo.build.json").write_text(json.dumps({"built": "fixture", "components": [{"name": "api", "commit": "a" * 40}]}))
    installation.targets["demo"]["info"] = {"services": ["api"], "metadata": "demo.build.json", "output": "demo.info.json",
                                             "probes": [{"name": "API", "url": "http://example.invalid/health"}]}
    monkeypatch.setattr(installation, "compose", lambda *_: (["docker", "compose"], {}))
    monkeypatch.setattr(ops.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout='[{"Service":"api","State":"exited"}]'))
    opener = MagicMock()
    opener.open.return_value.__enter__.return_value.status = 200
    monkeypatch.setattr(ops, "build_opener", lambda *_: opener)
    result = ops.info(installation, "demo")
    assert result["components"][0]["commit"] == "a" * 40
    assert result["built"] == "fixture"
    assert [check["ok"] for check in result["health"]] == [False, True]
    request = opener.open.call_args.args[0]
    assert request.full_url == "http://example.invalid/health" and request.get_method() == "GET"


def test_output_must_stay_under_installation(installation):
    installation.targets["demo"]["info"] = {"services": ["api"], "output": "../escape.info.json"}
    with pytest.raises(ValueError, match="root"):
        ops.info(installation, "demo")
