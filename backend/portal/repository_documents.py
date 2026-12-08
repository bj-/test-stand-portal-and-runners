"""Каталог объявленных Markdown-копий из неизменяемого снимка Git."""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

import yaml

from . import ai_guard
from .config import ProjectConfig

MAX_INDEX_BYTES = 1024 * 1024
MAX_MARKDOWN_BYTES = 2 * 1024 * 1024
MAX_DOCUMENTS = 500
GIT_TIMEOUT = 10
ERROR_MESSAGE = "Repository documents are unavailable."


class RepositoryDocumentsError(Exception):
    """Безопасная для API ошибка без путей установки и вывода Git."""

    def __init__(self) -> None:
        super().__init__(ERROR_MESSAGE)


@dataclass(frozen=True)
class RepositoryDocument:
    id: str
    title: str
    source_url: str
    source_id: str
    kind: str
    version: str
    status: str
    path: str
    commit: str
    available: bool
    _snapshot: _Snapshot | None = field(default=None, repr=False, compare=False)
    _oid: str = field(default="", repr=False)

    def public(self) -> dict:
        return {
            "id": self.id, "title": self.title, "source_url": self.source_url,
            "origin": "repository", "source_id": self.source_id, "kind": self.kind,
            "version": self.version, "status": self.status, "path": self.path,
            "commit": self.commit, "available": self.available,
        }

    def markdown(self) -> str:
        if not self.available or self._snapshot is None:
            return ""
        return ai_guard.strip_blocks(self._snapshot.read_oid(self._oid, MAX_MARKDOWN_BYTES))


def _path(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise RepositoryDocumentsError()
    value.encode("utf-8", errors="strict")
    parts = value.split("/")
    if (PurePosixPath(value).is_absolute() or any(p in ("", ".", "..") for p in parts)
            or any(p.casefold() in (".git", "restricted", "sg-restricted") for p in parts)
            or "\\" in value or ":" in value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise RepositoryDocumentsError()
    return value


def _metadata(value: object, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise RepositoryDocumentsError()
    result = str(value)
    result.encode("utf-8", errors="strict")
    if (len(result) > 4096 or (required and not result.strip())
            or ai_guard.BEGIN in result or ai_guard.END in result
            or any(ord(c) < 32 or ord(c) == 127 for c in result)):
        raise RepositoryDocumentsError()
    return result


def _source_url(item: dict) -> str:
    for key in ("drive_url", "source_url", "url"):
        value = item.get(key)
        if not isinstance(value, str) or not value or len(value) > 4096:
            continue
        try:
            value.encode("utf-8", errors="strict")
        except UnicodeError:
            continue
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value:
            continue
        try:
            parsed = urlsplit(value)
            if (parsed.scheme.lower() in ("http", "https") and parsed.hostname
                    and parsed.username is None and parsed.password is None):
                parsed.port  # Отбрасывает некорректные номера портов.
                return value
        except ValueError:
            continue
    return ""


class _Snapshot:
    def __init__(self, repository: object) -> None:
        if repository is None:
            raise RepositoryDocumentsError()
        self.repository = os.path.abspath(os.fspath(repository))
        self.env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        self.env.update({
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1",
        })
        # Запрещаем поиск родительского репозитория, если tests указывает не на корень клона.
        if self.git("rev-parse", "--show-prefix").strip():
            raise RepositoryDocumentsError()
        self.commit = self.git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", self.commit):
            raise RepositoryDocumentsError()

    def git(self, *args: str) -> bytes:
        try:
            result = subprocess.run(
                ["git", "--no-replace-objects", "--no-optional-locks", "--literal-pathspecs",
                 "-C", self.repository, "-c", "safe.directory=" + self.repository,
                 "-c", "protocol.allow=never", "-c", "core.fsmonitor=false",
                 "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args],
                env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=GIT_TIMEOUT, check=False, shell=False,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            raise RepositoryDocumentsError() from None
        if result.returncode:
            raise RepositoryDocumentsError()
        return result.stdout

    def entry(self, path: str) -> tuple[str, str] | None:
        raw = self.git("ls-tree", "-z", "--full-tree", self.commit, "--", path)
        if not raw:
            return None
        try:
            header, returned_path = raw.removesuffix(b"\0").split(b"\t", 1)
            mode, kind, oid = header.decode("ascii").split(" ")
            if returned_path.decode("utf-8") != path or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
                raise ValueError
            return mode + " " + kind, oid
        except (UnicodeError, ValueError):
            raise RepositoryDocumentsError() from None

    def read(self, path: str, limit: int) -> str:
        entry = self.entry(path)
        if entry is None:
            raise RepositoryDocumentsError()
        mode, oid = entry
        if mode not in ("100644 blob", "100755 blob"):
            raise RepositoryDocumentsError()
        return self.read_oid(oid, limit)

    def read_oid(self, oid: str, limit: int) -> str:
        try:
            size = int(self.git("cat-file", "-s", oid))
            if size < 0 or size > limit:
                raise RepositoryDocumentsError()
            raw = self.git("cat-file", "blob", oid)
            if len(raw) != size or b"\0" in raw:
                raise RepositoryDocumentsError()
            return raw.decode("utf-8", errors="strict")
        except (UnicodeError, ValueError):
            raise RepositoryDocumentsError() from None

    def documents(self, paths: list[str]) -> dict[str, tuple[str, int]]:
        """Только метаданные дерева; небольшие партии помещаются в Windows argv."""
        result: dict[str, tuple[str, int]] = {}
        pending = list(dict.fromkeys(paths))
        while pending:
            batch: list[str] = []
            length = 0
            while pending and length + len(pending[0]) < 8000:
                path = pending.pop(0)
                batch.append(path)
                length += len(path) + 1
            raw = self.git("ls-tree", "-l", "-z", "--full-tree", self.commit, "--", *batch)
            for line in raw.split(b"\0"):
                if not line:
                    continue
                try:
                    header, encoded_path = line.split(b"\t", 1)
                    mode, kind, oid, size = header.decode("ascii").split()
                    path = encoded_path.decode("utf-8", errors="strict")
                    if path not in batch or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
                        raise ValueError
                    if mode in ("100644", "100755") and kind == "blob":
                        size = int(size)
                        if 0 <= size <= MAX_MARKDOWN_BYTES:
                            result[path] = oid, size
                except (UnicodeError, ValueError):
                    raise RepositoryDocumentsError() from None
        return result


def repository_documents(project: ProjectConfig) -> dict[str, RepositoryDocument]:
    """Читает только объявленные .md; не обращается к файлам рабочего дерева."""
    index = getattr(project, "documents_index", "")
    if not index:
        return {}
    try:
        index = _path(index)
        snapshot = _Snapshot(project.tests)
        text = snapshot.read(index, MAX_INDEX_BYTES)
        if ai_guard.BEGIN in text or ai_guard.END in text:
            raise RepositoryDocumentsError()
        data = yaml.safe_load(text)
        if not isinstance(data, dict) or not isinstance(data.get("documents"), list):
            raise RepositoryDocumentsError()
        entries = data["documents"]
        if len(entries) > MAX_DOCUMENTS:
            raise RepositoryDocumentsError()
        declarations: list[tuple[dict, str, str]] = []
        seen: set[str] = set()
        for item in entries:
            if not isinstance(item, dict):
                raise RepositoryDocumentsError()
            source_id = _metadata(item.get("id"), required=True)
            if source_id in seen:
                raise RepositoryDocumentsError()
            seen.add(source_id)
            # Нет Markdown-копии - оригинал другого формата в каталог не импортируется.
            if item.get("output") in (None, ""):
                continue
            output = item["output"]
            if isinstance(output, str) and ai_guard.in_restricted_dir(output):
                continue
            output = _path(output)
            path = _path(str(PurePosixPath(index).parent / output))
            if PurePosixPath(path).suffix.lower() != ".md":
                continue
            declarations.append((item, source_id, path))
        blobs = snapshot.documents([path for _, _, path in declarations])
        result: dict[str, RepositoryDocument] = {}
        for item, source_id, path in declarations:
            document_id = "git-" + uuid5(NAMESPACE_URL, json.dumps(
                ["portal-repository-document", project.code, source_id], ensure_ascii=True,
                separators=(",", ":"),
            )).hex
            result[document_id] = RepositoryDocument(
                id=document_id, title=_metadata(item.get("title", source_id), required=True),
                source_url=_source_url(item), source_id=source_id,
                kind=_metadata(item.get("kind")), version=_metadata(item.get("version")),
                status=_metadata(item.get("status")), path=path, commit=snapshot.commit,
                available=path in blobs, _snapshot=snapshot,
                _oid=blobs[path][0] if path in blobs else "",
            )
        return result
    except RepositoryDocumentsError:
        raise
    except (OSError, TypeError, ValueError, UnicodeError, yaml.YAMLError, RecursionError):
        raise RepositoryDocumentsError() from None
