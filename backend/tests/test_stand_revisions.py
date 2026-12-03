"""Real local Git histories, no network or installed stand required."""
import copy
from datetime import datetime
import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from portal import stand_revisions as revisions


def git(path, *args, date=None):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid")
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.check_output(["git", "-C", str(path), *args], env=env, stderr=subprocess.PIPE, text=True).strip()


@pytest.fixture
def history(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "commit", "--allow-empty", "-m", "base", date="2024-01-02T03:04:05+03:00")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--allow-empty", "-m", "next", date="2025-02-03T04:05:06+03:00")
    tip = git(repo, "rev-parse", "HEAD")
    config = tmp_path / "hosts.json"
    config.write_text(json.dumps({"schema_version": 1, "hosts": [{"id": "local", "title": "Local",
        "port_range": [20000, 20100], "repositories": {"TEST": {"app": str(repo)}}}]}), encoding="utf-8")
    monkeypatch.setenv("PORTAL_STAND_HOSTS", str(config))
    clear_cache()
    yield repo, base, tip, config
    clear_cache()


def clear_cache():
    for function in (revisions._repository, revisions._commit_date, revisions._ahead, revisions._origin):
        function.cache_clear()


def component(sha, ref="main"):
    return {"id": "api", "repository": "app", "sha": sha, "requested_ref": ref}


def observe(c, *, current=True):
    return revisions.component_revisions("TEST", "local", [c], current=current)[0]


def test_commit_date_is_saved_sha_and_branch_ahead(history):
    _, base, tip, _ = history
    actual = observe(component(base))
    assert actual["commit_date"] == "2024-01-02T03:04:05+03:00"
    assert actual["has_new_commits"] is True
    assert actual["revision_source"] == "local"
    assert datetime.fromisoformat(actual["revision_checked_at"]).utcoffset().total_seconds() == 0
    assert observe(component(tip))["has_new_commits"] is False


def test_diverged_branch_and_branch_behind_are_unknown(history):
    repo, base, tip, _ = history
    git(repo, "checkout", "--detach", base)
    git(repo, "commit", "--allow-empty", "-m", "diverged")
    other = git(repo, "rev-parse", "HEAD")
    assert observe(component(other))["has_new_commits"] is None
    git(repo, "update-ref", "refs/heads/main", base)
    clear_cache()
    assert observe(component(tip))["has_new_commits"] is None


@pytest.mark.parametrize("ref", ["HEAD", "missing", "refs/tags/release", "release", "sha", "short-sha"])
def test_non_branch_and_unknown_refs_have_no_signal(history, ref):
    repo, base, _, _ = history
    git(repo, "tag", "release")
    ref = base if ref == "sha" else base[:8] if ref == "short-sha" else ref
    result = observe(component(base, ref))
    assert result["commit_date"]
    assert result["has_new_commits"] is None


def test_ambiguous_name_requires_explicit_branch(history):
    repo, base, _, _ = history
    git(repo, "tag", "main")
    assert observe(component(base))["has_new_commits"] is None
    assert observe(component(base, "refs/heads/main"))["has_new_commits"] is True


def test_origin_source_uses_only_observed_tracking_refs(history):
    repo, base, tip, config = history
    data = json.loads(config.read_text())
    data["hosts"][0]["ref_source"] = "origin"
    config.write_text(json.dumps(data), encoding="utf-8")
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    assert observe(component(base))["has_new_commits"] is False
    git(repo, "update-ref", "refs/remotes/origin/main", tip)
    clear_cache()
    assert observe(component(base))["has_new_commits"] is True
    git(repo, "update-ref", "refs/remotes/origin-tags/main", tip)
    clear_cache()
    assert observe(component(base))["has_new_commits"] is None
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    clear_cache()
    assert observe(component(base, "refs/heads/main"))["has_new_commits"] is None


def test_symbolic_branch_not_treated_as_named_branch(history):
    repo, base, _, _ = history
    git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/main")
    assert observe(component(base, "alias"))["has_new_commits"] is None


def test_history_gets_date_without_live_signal_and_snapshot_stays_immutable(history):
    _, base, _, _ = history
    items = [component(base)]
    before = copy.deepcopy(items)
    actual = revisions.component_revisions("TEST", "local", items)
    assert actual[0]["commit_date"]
    assert actual[0]["has_new_commits"] is None
    assert items == before


def test_unknown_is_safe_and_does_not_expose_installation(history, monkeypatch):
    _, base, _, config = history
    assert observe(component("f" * 40))["commit_date"] is None
    config.write_text("invalid", encoding="utf-8")
    actual = observe(component(base))
    assert all(value is None for value in actual.values())
    monkeypatch.delenv("PORTAL_STAND_HOSTS")
    assert observe(component(base)) == actual


def test_unavailable_clone_is_throttled(history, monkeypatch):
    repo, base, _, _ = history
    calls = []
    def unavailable(*args):
        calls.append(args)
        raise revisions.catalog.CatalogError("Private path, output and credentials")
    monkeypatch.setattr(revisions.catalog, "checked_clone", unavailable)
    for _ in range(3):
        assert all(v is None for v in observe(component(base)).values())
    assert len(calls) == 1


def test_polling_and_duplicate_components_share_git_observations(history, monkeypatch):
    _, base, _, _ = history
    calls = []
    original = revisions.catalog._git
    def tracked(path, *args):
        calls.append(args)
        assert args[0] not in ("fetch", "pull", "checkout")
        return original(path, *args)
    monkeypatch.setattr(revisions.catalog, "_git", tracked)
    for _ in range(3):
        revisions.component_revisions("TEST", "local", [component(base), component(base)], current=True)
    assert len(calls) == 6  # clone twice, refs, origin, date and ancestry once each
    now = revisions.monotonic()
    monkeypatch.setattr(revisions, "monotonic", lambda: now + revisions.TTL_SECONDS)
    assert observe(component(base))["has_new_commits"] is True
    assert len(calls) == 12


def test_build_projection_uses_metadata_without_changing_snapshot(history):
    from portal.stand_execution import build_out
    from portal.registry import _managed_stand
    _, base, _, _ = history
    build = SimpleNamespace(id="b", project="TEST", stand_id="s", job_id=1, status="done",
        created=datetime(2026, 1, 1), started=None, finished=None, template_key="t", template_version="1",
        snapshot={"components": [component(base)]}, result={}, images=[], artifact_refs=[])
    before = copy.deepcopy(build.snapshot)
    historic = build_out(build, host_id="local")
    assert historic["components"][0]["commit_date"]
    assert historic["components"][0]["has_new_commits"] is None
    assert build_out(build, host_id="local", current=True)["components"][0]["has_new_commits"] is True
    row = SimpleNamespace(id="s", project="TEST", deployed_build_id="b", target_host="local",
        status="ready", name="Example", environments=[], mode="persistent", expires=None)
    assert "commit_date" not in _managed_stand(row, builds={"b": build}).build_info["components"][0]
    info = _managed_stand(row, builds={"b": build}, repository_sources={}).build_info
    assert info["components"][0] == {"name": "api", "ref": "main", "commit": base,
                                    **observe(component(base))}
    assert _managed_stand(row, builds={}).build_info is None
    assert build.snapshot == before


@pytest.mark.parametrize("url,provider,expected", [
    ("https://git.example/team/sub/repo.git", "gitlab", "https://git.example/team/sub/repo/-/commit/"),
    ("https://github.com/owner/repo.git", "github", "https://github.com/owner/repo/commit/"),
    ("https://git.example:8443/fork/repo", "github", "https://git.example:8443/fork/repo/commit/"),
    ("https://github.com/owner/repo/", "github", "https://github.com/owner/repo/commit/"),
    ("https://user:secret@git.example/team/repo", "gitlab", None),
    ("http://git.example/team/repo", "gitlab", None),
    ("git@git.example:team/repo.git", "gitlab", None),
    ("file:///private/repo", "gitlab", None),
    ("javascript:alert(1)", "github", None),
    ("https://git.example/team/repo?token=secret", "gitlab", None),
    ("https://git.example/team/repo#secret", "gitlab", None),
    ("https://git.example/team/%2e%2e/repo", "gitlab", None),
    ("https://git.example/team/../repo", "gitlab", None),
    ("https://git.example/team/repo", "other", None),
    ("https://git.example/repo", "gitlab", None),
    ("https://github.com/team/sub/repo", "github", None),
])
def test_commit_url_is_exact_and_safe(url, provider, expected):
    sha = "Ab" * 20
    assert revisions.commit_url(url, provider, sha) == (expected + sha.lower() if expected else None)
    assert revisions.commit_url(url, provider, "aabbccdd") is None


def test_links_use_actual_fork_on_registered_server(history):
    repo, base, _, _ = history
    git(repo, "remote", "add", "origin", "https://git.example/fork/actual.git")
    sources = {("TEST", "app"): ("https://git.example/upstream/original.git", "gitlab", "https://git.example")}
    result = revisions.component_revisions("TEST", "local", [component(base)], sources=sources)[0]
    assert result["commit_url"] == f"https://git.example/fork/actual/-/commit/{base}"
    assert "original" not in result["commit_url"]


@pytest.mark.parametrize("origin", ["https://user:secret@git.example/team/repo", "ssh://git@git.example/team/repo",
    "https://another.example/team/repo", "https://git.example/team/repo?token=secret"])
def test_unusable_actual_origin_does_not_link_to_registered_upstream(history, origin):
    repo, base, _, _ = history
    git(repo, "remote", "add", "origin", origin)
    sources = {("TEST", "app"): ("https://git.example/upstream/repo", "gitlab", "https://git.example")}
    result = revisions.component_revisions("TEST", "local", [component(base)], sources=sources)[0]
    assert result["commit_url"] is None
    assert "secret" not in json.dumps(result)


def test_public_origin_can_be_identified_without_guessing_internal_provider(history):
    repo, base, _, _ = history
    git(repo, "remote", "add", "origin", "https://github.com/fork/repo.git")
    assert observe(component(base))["commit_url"] == f"https://github.com/fork/repo/commit/{base}"
    git(repo, "remote", "set-url", "origin", "https://internal.example/team/repo.git")
    clear_cache()
    assert observe(component(base))["commit_url"] is None


def test_registered_source_does_not_require_accessible_clone(history):
    _, base, _, _ = history
    sources = {("TEST", "app"): ("https://git.example/team/repo.git", "gitlab", "https://git.example")}
    result = revisions.component_revisions("TEST", "missing-host", [component(base)], sources=sources)[0]
    assert result["commit_date"] is None
    assert result["commit_url"] == f"https://git.example/team/repo/-/commit/{base}"


def test_repository_source_projection_uses_registered_provider():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from portal.models import Base, GitServer, StandRepository
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(GitServer(id="g", title="Known", provider="gitlab", base_url="https://git.example"))
        session.add(StandRepository(project="TEST", key="app", title="App", components=["api"],
            git_url="https://git.example/team/repo.git", git_server_id="g"))
        session.commit()
        assert revisions.repository_sources(session, ["TEST"]) == {
            ("TEST", "app"): ("https://git.example/team/repo.git", "gitlab", "https://git.example")}
        assert revisions.repository_sources(session, ["OTHER"]) == {}
    engine.dispose()


def test_short_legacy_commit_url_requires_explicit_opt_in():
    url = "https://git.example/team/repo.git"
    assert revisions.commit_url(url, "gitlab", "a1b2c3d") is None
    assert revisions.commit_url(url, "gitlab", "a1b2c3d", allow_short=True) == "https://git.example/team/repo/-/commit/a1b2c3d"
    assert revisions.commit_url(url, "gitlab", "a1b2c3", allow_short=True) is None
