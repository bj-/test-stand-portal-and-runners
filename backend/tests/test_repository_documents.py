"""Проверки каталога на нейтральном временном Git-репозитории."""
import os
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
import yaml

from portal import ai_guard, repository_documents as catalog


@dataclass(frozen=True)
class Project:
    code: str
    tests: Path | None
    documents_index: str = "docs/sources/sources.yaml"


def git(repo, *args, input=None):
    return subprocess.run(["git", "-C", str(repo), *args], input=input, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode().strip()


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "neutral-repository"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Neutral Test")
    git(repo, "config", "core.autocrlf", "false")
    return Project("neutral-project", repo)


def commit(project, documents=None, files=None):
    index = project.tests / project.documents_index
    index.parent.mkdir(parents=True, exist_ok=True)
    if documents is not None:
        index.write_text(yaml.safe_dump({"documents": documents}, allow_unicode=True), encoding="utf-8", newline="\n")
    for name, text in (files or {}).items():
        path = index.parent / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    git(project.tests, "add", "--all")
    git(project.tests, "commit", "--allow-empty", "-m", "neutral fixture")
    return git(project.tests, "rev-parse", "HEAD")


def document(**changes):
    return {"id": "plan", "title": "План проверок", "kind": "pmi", "output": "pmi/plan.md", **changes}


def only(project):
    return next(iter(catalog.repository_documents(project).values()))


def test_metadata_and_only_declared_markdown(project):
    sha = commit(project, [document(version="1.2", status="draft", drive_url="https://docs.example.invalid/original",
                                    internal_note="never public", local_file="never public"),
                           document(id="original", output="original.docx"),
                           document(id="without-copy", output=None),
                           document(id="missing", output="pmi/missing.md")],
                 {"pmi/plan.md": "# Проверки\n", "unlisted.md": "not catalogued", "original.docx": "original"})
    docs = catalog.repository_documents(project)
    assert len(docs) == 2
    doc = next(d for d in docs.values() if d.source_id == "plan")
    assert len(doc.id) == 36 and doc.id.startswith("git-")
    assert docs[doc.id] is doc
    assert doc.public() == {
        "id": doc.id, "title": "План проверок", "source_url": "https://docs.example.invalid/original",
        "origin": "repository", "source_id": "plan", "kind": "pmi", "version": "1.2", "status": "draft",
        "path": "docs/sources/pmi/plan.md", "commit": sha, "available": True,
    }
    assert doc.markdown() == "# Проверки\n"
    missing = next(d for d in docs.values() if d.source_id == "missing")
    assert missing.available is False and missing.markdown() == ""


def test_pinned_snapshot_detached_head_ignores_worktree_and_keeps_identity(project):
    first_sha = commit(project, [document()], {"pmi/plan.md": "committed first"})
    git(project.tests, "checkout", "--detach", first_sha)
    first = only(project)
    (project.tests / "docs/sources/pmi/plan.md").write_text("uncommitted", encoding="utf-8")
    (project.tests / project.documents_index).write_text("invalid: worktree", encoding="utf-8")
    assert only(project).markdown() == "committed first"
    second_sha = commit(project, [document(title="Новое название", output="pmi/renamed.md")],
                        {"pmi/renamed.md": "committed second"})
    second = only(project)
    assert first.id == second.id
    assert first.commit == first_sha and second.commit == second_sha
    assert first.markdown() == "committed first" and second.markdown() == "committed second"
    assert only(replace(project, code="other-project")).id != first.id


def test_closed_fragments_removed_before_publication(project):
    body = "before\n" + ai_guard.BEGIN + "neutral private fixture" + ai_guard.END + "\nafter"
    commit(project, [document()], {"pmi/plan.md": body})
    assert only(project).markdown() == "before\n" + ai_guard.HIDDEN + "\nafter"


def test_head_change_during_catalog_read_does_not_mix_snapshots(project, monkeypatch):
    first_sha = commit(project, [document()], {"pmi/plan.md": "first snapshot"})
    original_read = catalog._Snapshot.read
    moved = False

    def read(snapshot, path, *args, **kwargs):
        nonlocal moved
        result = original_read(snapshot, path, *args, **kwargs)
        if not moved:
            moved = True
            commit(project, [document(title="Second snapshot")], {"pmi/plan.md": "second snapshot"})
        return result

    monkeypatch.setattr(catalog._Snapshot, "read", read)
    doc = only(project)
    assert doc.commit == first_sha and doc.title == "План проверок"
    assert doc.markdown() == "first snapshot"


def test_git_replace_objects_are_ignored(project):
    commit(project, [document()], {"pmi/plan.md": "original blob"})
    oid = git(project.tests, "rev-parse", "HEAD:docs/sources/pmi/plan.md")
    replacement = git(project.tests, "hash-object", "-w", "--stdin", input=b"replacement blob")
    git(project.tests, "replace", oid, replacement)
    assert git(project.tests, "cat-file", "blob", oid) == "replacement blob"
    assert only(project).markdown() == "original blob"


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,test", "//example.invalid",
                                  "file:///tmp/a", "https://user:password@example.invalid",
                                  "https://example.invalid:bad", "https://example.invalid/\na", "https:\\example.invalid"])
def test_unsafe_original_urls_are_empty(project, url):
    commit(project, [document(source_url=url)], {"pmi/plan.md": "text"})
    assert only(project).source_url == ""


def test_url_fallback_and_numeric_version(project):
    commit(project, [document(drive_url="javascript:bad", source_url="https://example.invalid/source", version=2)],
           {"pmi/plan.md": "text"})
    assert only(project).source_url == "https://example.invalid/source"
    assert only(project).version == "2"


@pytest.mark.parametrize("path", ["../a.md", "/a.md", "a/../b.md", "a//b.md", "./a.md", "a\\b.md",
                                  "C:/a.md", ".git/config",
                                  "a/./b.md", "a\x00.md", "a\n.md"])
def test_unsafe_declared_paths_fail_closed(project, path):
    commit(project, [document(output=path)])
    with pytest.raises(catalog.RepositoryDocumentsError, match="^Repository documents are unavailable\\.$"):
        catalog.repository_documents(project)


@pytest.mark.parametrize("path", ["a/RESTRICTED/file.md", "sg-restricted/a.md"])
def test_restricted_output_does_not_hide_allowed_neighbors(project, path):
    commit(project, [document(id="closed", output=path), document()], {"pmi/plan.md": "allowed"})
    assert only(project).markdown() == "allowed"


@pytest.mark.parametrize("path", ["../sources.yaml", ".git/config", "restricted/index.yaml", "sg-restricted/index.yaml"])
def test_unsafe_index_paths_fail_before_git(project, path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unsafe index must be rejected before invoking Git")
    monkeypatch.setattr(subprocess, "run", forbidden)
    with pytest.raises(catalog.RepositoryDocumentsError):
        catalog.repository_documents(replace(project, documents_index=path))


@pytest.mark.parametrize("target", ["document", "parent", "index", "submodule", "directory"])
def test_git_symlink_special_and_directory_entries_rejected(project, target):
    commit(project, [document()], {"pmi/plan.md": "text"})
    if target == "directory":
        commit(project, [document(output="directory.md")], {"directory.md/child.md": "child"})
    else:
        path = {"document": "docs/sources/pmi/plan.md", "parent": "docs/sources/pmi",
                "index": project.documents_index, "submodule": "docs/sources/pmi/plan.md"}[target]
        if target == "parent":
            git(project.tests, "rm", "-r", "--cached", "docs/sources/pmi")
        else:
            git(project.tests, "rm", "--cached", path)
        oid = (git(project.tests, "rev-parse", "HEAD") if target == "submodule"
               else git(project.tests, "hash-object", "-w", "--stdin", input=b"neutral-target"))
        git(project.tests, "update-index", "--add", "--cacheinfo",
            "160000" if target == "submodule" else "120000", oid, path)
        git(project.tests, "commit", "-m", "neutral special entry")
    if target == "index":
        with pytest.raises(catalog.RepositoryDocumentsError):
            catalog.repository_documents(project)
    else:
        doc = only(project)
        assert doc.available is False and doc.markdown() == ""


@pytest.mark.parametrize("limit", ["index", "markdown", "count"])
def test_limits(project, monkeypatch, limit):
    commit(project, [document()], {"pmi/plan.md": "large enough body"})
    monkeypatch.setattr(catalog, {"index": "MAX_INDEX_BYTES", "markdown": "MAX_MARKDOWN_BYTES", "count": "MAX_DOCUMENTS"}[limit], 1)
    if limit == "count":
        commit(project, [document(), document(id="another", output="another.md")])
    if limit == "markdown":
        doc = only(project)
        assert doc.available is False and doc.markdown() == ""
    else:
        with pytest.raises(catalog.RepositoryDocumentsError):
            catalog.repository_documents(project)


def test_oversize_markdown_does_not_hide_neighbor(project, monkeypatch):
    commit(project, [document(), document(id="short", output="short.md")],
           {"pmi/plan.md": "too long", "short.md": "ok"})
    monkeypatch.setattr(catalog, "MAX_MARKDOWN_BYTES", 2)
    docs = {doc.source_id: doc for doc in catalog.repository_documents(project).values()}
    assert docs["plan"].available is False
    assert docs["short"].available is True and docs["short"].markdown() == "ok"


@pytest.mark.parametrize("contents", [b"\xff", b"text\x00binary"])
def test_markdown_must_be_utf8_text(project, contents):
    commit(project, [document()], {"pmi/plan.md": "text"})
    (project.tests / "docs/sources/pmi/plan.md").write_bytes(contents)
    git(project.tests, "add", "--all")
    git(project.tests, "commit", "-m", "neutral invalid encoding")
    with pytest.raises(catalog.RepositoryDocumentsError):
        only(project).markdown()


@pytest.mark.parametrize("contents", ["[invalid", "documents: {}", "documents: [null]", "documents: [1]",
                                      "documents: []\n" + ai_guard.BEGIN,
                                      "documents: [{id: duplicate, output: a.md}, {id: duplicate, output: b.md}]"])
def test_invalid_index_has_fixed_error(project, contents):
    commit(project, [], {})
    (project.tests / project.documents_index).write_text(contents, encoding="utf-8")
    git(project.tests, "add", "--all")
    git(project.tests, "commit", "-m", "neutral invalid index")
    with pytest.raises(catalog.RepositoryDocumentsError) as error:
        catalog.repository_documents(project)
    assert str(error.value) == catalog.ERROR_MESSAGE
    assert str(project.tests) not in str(error.value)


def test_disabled_missing_git_missing_index_and_non_root_clone(project, monkeypatch):
    assert catalog.repository_documents(replace(project, documents_index="", tests=None)) == {}
    with pytest.raises(catalog.RepositoryDocumentsError):
        catalog.repository_documents(project)
    commit(project, [], {})
    with pytest.raises(catalog.RepositoryDocumentsError):
        catalog.repository_documents(replace(project, documents_index="missing.yaml"))
    with pytest.raises(catalog.RepositoryDocumentsError):
        catalog.repository_documents(replace(project, tests=project.tests / "docs"))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError("private-path")))
    with pytest.raises(catalog.RepositoryDocumentsError) as error:
        catalog.repository_documents(project)
    assert str(error.value) == catalog.ERROR_MESSAGE


def test_git_read_only_environment_and_timeout(project, monkeypatch):
    commit(project, [document()], {"pmi/plan.md": "text"})
    before = git(project.tests, "status", "--porcelain=v1")
    original_run = subprocess.run
    calls = []
    monkeypatch.setenv("GIT_DIR", "untrusted-location")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "alias.untrusted")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "!unexpected-command")

    def run(args, **kwargs):
        calls.append(args)
        assert kwargs["shell"] is False and kwargs["timeout"] == catalog.GIT_TIMEOUT
        assert kwargs["stdin"] == subprocess.DEVNULL
        env = kwargs["env"]
        assert "GIT_DIR" not in env and "GIT_CONFIG_COUNT" not in env
        assert env["GIT_NO_REPLACE_OBJECTS"] == "1" and env["GIT_NO_LAZY_FETCH"] == "1"
        assert env["GIT_OPTIONAL_LOCKS"] == "0" and env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert "safe.directory=" + str(project.tests.absolute()) in args
        assert not {"fetch", "checkout", "pull", "reset", "show"}.intersection(args)
        return original_run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    assert only(project).markdown() == "text"
    assert calls
    monkeypatch.setattr(subprocess, "run", original_run)
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_CONFIG_COUNT")
    assert git(project.tests, "status", "--porcelain=v1") == before

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("private-path", catalog.GIT_TIMEOUT, stderr=b"private-output")
    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(catalog.RepositoryDocumentsError) as error:
        catalog.repository_documents(project)
    assert str(error.value) == catalog.ERROR_MESSAGE


def test_list_reads_only_index_blob_then_markdown_reads_pinned_blob(project, monkeypatch):
    commit(project, [document()], {"pmi/plan.md": "text"})
    index_oid = git(project.tests, "rev-parse", "HEAD:" + project.documents_index)
    document_oid = git(project.tests, "rev-parse", "HEAD:docs/sources/pmi/plan.md")
    original_git = catalog._Snapshot.git
    blob_reads = []

    def run(snapshot, *args):
        if args[:2] == ("cat-file", "blob"):
            blob_reads.append(args[2])
        return original_git(snapshot, *args)

    monkeypatch.setattr(catalog._Snapshot, "git", run)
    doc = only(project)
    assert doc.available is True
    assert blob_reads == [index_oid]
    assert doc.markdown() == "text"
    assert blob_reads == [index_oid, document_oid]


@pytest.mark.parametrize("field", ["id", "title", "kind", "version", "status", "output", "source_url"])
def test_yaml_escaped_surrogates_never_reach_public_json(project, field):
    commit(project, [document(**{field: "\ud800"})], {"pmi/plan.md": "text"})
    if field == "source_url":
        assert only(project).source_url == ""
    else:
        with pytest.raises(catalog.RepositoryDocumentsError):
            catalog.repository_documents(project)


def test_yaml_escaped_closed_block_in_metadata_is_rejected(project):
    commit(project, [], {})
    # В Git индекс не содержит буквального маркера, но YAML декодирует его в title.
    encoded = "\\u003c!-- ai-restricted:begin --\\u003e"
    index = 'documents: [{id: plan, title: "' + encoded + '", output: plan.md}]'
    (project.tests / project.documents_index).write_text(index, encoding="utf-8")
    git(project.tests, "add", "--all")
    git(project.tests, "commit", "-m", "neutral escaped marker")
    with pytest.raises(catalog.RepositoryDocumentsError):
        catalog.repository_documents(project)
