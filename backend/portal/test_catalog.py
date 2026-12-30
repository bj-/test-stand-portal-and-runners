"""Статический каталог: YAML и AST, без импорта кода репозитория тестов."""
import ast
import fnmatch
from collections import OrderedDict
from threading import Lock
import hashlib
import re
import subprocess
from pathlib import Path, PurePosixPath

import yaml

from .case_outline import pytest_outline, request_outline


class Repository:
    def __init__(self, root: Path, ref: str, *, batch=True, lazy=False):
        self.root = root.resolve()
        self.batch = batch
        self.commit = None
        self.cache = {}
        self.requests = {}
        self.functions = {}
        self.sources = {}
        if (root / ".git").exists():
            for name in (f"refs/remotes/origin/{ref}", f"refs/heads/{ref}", f"refs/tags/{ref}"):
                result = self.git("rev-parse", "--verify", f"{name}^{{commit}}", check=False)
                if result.returncode == 0:
                    self.commit = result.stdout.strip()
                    break
            if not self.commit:
                raise ValueError("ветка каталога отсутствует в локальном зеркале")
            if not lazy:
                self.list_files()
        else:
            if ref != "main":
                raise ValueError("каталог без git доступен только для main")
            self.files = {p.relative_to(root).as_posix() for p in root.rglob("*")
                          if p.is_file() and p.resolve().is_relative_to(self.root)}

    def list_files(self):
        if self.commit:
            listing = self.git("ls-tree", "-rz", "--full-tree", self.commit).stdout
            self.oids = {line.split("\t", 1)[1]: line.split("\t", 1)[0].split()[2]
                         for line in listing.split("\0") if line.startswith("100")}
            self.files = set(self.oids)

    def git(self, *args, check=True, binary=False, input=None):
        return subprocess.run(["git", "-c", f"safe.directory={self.root}", "-c", "core.quotePath=false", "-C", str(self.root), *args],
                              check=check, capture_output=True, text=not binary,
                              encoding=None if binary else "utf-8", input=input, timeout=20)

    def read(self, path):
        path = str(path)
        if path not in self.files or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
            raise ValueError(f"файл отсутствует в репозитории: {path}")
        if not self.commit:
            return (self.root / path).read_text(encoding="utf-8")
        if path not in self.cache:
            self.prefetch([path])
        return self.cache[path]

    def prefetch(self, paths):
        if not self.commit:
            return
        # ls-tree уже отдал blob ID. Git не должен заново искать каждый путь от корня.
        paths = sorted(set(paths) - self.cache.keys())
        for i in range(0, len(paths), 512):
            chunk = paths[i:i + 512]
            ids = [self.oids[name] for name in chunk]
            output = self.git("cat-file", "--batch", binary=True,
                              input=("\n".join(ids) + "\n").encode()).stdout
            offset = 0
            for name, oid in zip(chunk, ids):
                end = output.index(b"\n", offset)
                ident, kind, length = output[offset:end].decode().split()
                if ident != oid or kind != "blob":
                    raise ValueError("неожиданный объект каталога")
                offset = end + 1
                self.cache[name] = output[offset:offset + int(length)].decode("utf-8")
                offset += int(length) + 1

    def yaml(self, path):
        return yaml.load(self.read(path), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}


def metadata(description):
    match = re.search(r"^\*\*Метаданные теста:\*\*(.*)$", description or "", re.M)
    text = match[1] if match else ""
    def field(name):
        m = re.search(name + r" (.*?)(?: · |$)", text)
        return re.findall(r"`([^`]+)`", m[1]) if m else []
    kind = re.search(r"вид `(\w+)`", text)
    return {"kind": kind[1] if kind else "test", "profiles": field("профили"),
            "tags": field("метки"), "priority": (field("приоритет") or [None])[0]}


def private(path):
    return any(x in path.lower() for x in ("restricted/", "ai-restricted:", "[draft]"))


def candidates(repo, root, suite):
    items = suite.get("items")
    for path in sorted(repo.files):
        if not path.startswith(root + "/") or not path.endswith(".request.yaml"):
            continue
        ident = path[len(root) + 1:-len(".request.yaml")]
        if items not in (None, "all") and not any(ident == x or (x.endswith("/") and ident.startswith(x)) for x in items):
            continue
        if any(ident == x or ident.startswith(x.rstrip("/") + "/") for x in suite.get("exclude") or []):
            continue
        yield path, ident


_metadata = OrderedDict()
_cache_lock = Lock()


def request_info(digest, raw):
    with _cache_lock:
        if digest in _metadata:
            return _metadata[digest]
    data = yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}
    meta = metadata(data.get("description"))
    flags = " ".join(s.get("code", "") for s in data.get("scripts") or []
                     if s.get("type") in ("beforeRequest", "http:beforeRequest"))
    info = {**meta, "outline": request_outline(data), "method": str(data.get("method") or "")[:12],
            "destructive": bool(re.search(r'needFlag\(\s*"allowDestructive"', flags))}

    with _cache_lock:
        _metadata[digest] = info
        if len(_metadata) > 16000:
            _metadata.popitem(last=False)
    return info


def newman_ids(repo, suite, *, public=False, tags=None, tests=None):
    config = repo.yaml("autotest.yaml") if "autotest.yaml" in repo.files else {}
    root = str(PurePosixPath(config.get("collections", "postman/collections")) / suite["collection"])
    if PurePosixPath(root).is_absolute() or ".." in PurePosixPath(root).parts:
        raise ValueError("каталог коллекций должен находиться внутри репозитория")
    out = []
    selected = [(p, ident) for p, ident in candidates(repo, root, suite) if not public or not private(p)]
    repo.prefetch(p for p, _ in selected)
    for path, ident in selected:
        if path not in repo.requests:
            raw = repo.read(path)
            repo.requests[path] = None if public and private(raw) else request_info(
                hashlib.sha256(raw.encode()).digest(), raw)
        meta = repo.requests[path]
        if meta is None or (public and "sg-restricted" in meta["tags"]):
            continue
        destructive = meta["destructive"]
        groups = {t for t in meta["tags"] if t.startswith("sg-")}
        only = suite.get("only")
        if only not in (None, "destructive", "security", "functional"):
            raise ValueError("неизвестное ограничение only")
        if (only == "destructive" and not destructive) or (only in ("security", "functional") and
                (destructive or bool(groups) != (only == "security"))):
            continue
        if meta["kind"] != "test" or groups & set(suite.get("exclude_groups") or []):
            continue
        if suite.get("profile") and suite["profile"] not in meta["profiles"]:
            continue
        if suite.get("max_priority") and (meta["priority"] is None or meta["priority"] > suite["max_priority"]):
            continue
        wanted_tags = tags or suite.get("tags") or []
        if wanted_tags and not set(wanted_tags) & set(meta["tags"]):
            continue
        if tests and not any(t.lower() in ident.lower() for t in tests):
            continue
        repo.sources[ident] = path
        out.append(ident)
    return out


def definitions(path, raw):
    found = {}

    def collect(node, prefix=""):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.name.startswith("test"):
            return
        title = ""
        sections = {}
        for deco in node.decorator_list:
            if (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                    and deco.func.attr in {"title", "feature", "story"} and deco.args and isinstance(deco.args[0], ast.Constant)
                    and isinstance(deco.args[0].value, str)):
                if deco.func.attr == "title":
                    title = deco.args[0].value
                else:
                    sections[deco.func.attr] = deco.args[0].value[:160]
        ident = f"{path}::{prefix}{node.name}"
        found[ident] = {"title": title[:320], "line": node.lineno, "outline": pytest_outline(node),
                        "sections": [sections[k] for k in ("feature", "story") if k in sections],
                        "hash": hashlib.sha256(ast.dump(node).encode()).hexdigest()}

    for node in ast.parse(raw, filename=path).body:
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for method in node.body:
                collect(method, node.name + "::")
        else:
            collect(node)
    return found


def pytest_ids(repo, suite, *, public=False, parameter_map=None):
    """Сохраняем одну карточку функции. Явный nodeid ограничивает запуск в самом pytest."""
    out = set()
    entire, explicit = set(), {}
    for target in suite.get("paths") or ["."]:
        raw, sep, selector = str(target).partition("::")
        target = raw.replace("\\", "/").rstrip("/")
        if (not target or ".." in PurePosixPath(target).parts or PurePosixPath(target).is_absolute()
                or ":" in target or target.startswith("-")):
            raise ValueError("для статического каталога paths должны быть путями внутри репозитория")
        if sep:
            symbol, bracket, tail = selector.partition("[")
            if (not target.endswith(".py") or target not in repo.files or
                    not all(part.isidentifier() for part in symbol.split("::")) or
                    bracket and not re.fullmatch(r"[^\[\]\r\n\x00]{1,160}\]", tail)):
                raise ValueError("некорректный селектор pytest")
        for path in ([target] if sep else sorted(repo.files)):
            if not (target == "." or path == target or path.startswith(target + "/")) or not path.endswith(".py"):
                continue
            if path != target and not any(fnmatch.fnmatch(PurePosixPath(path).name, pattern) for pattern in ("test_*.py", "*_test.py")):
                continue
            if public and private(path):
                continue
            if path not in repo.functions:
                raw = repo.read(path)
                repo.functions[path] = {} if public and private(raw) else definitions(path, raw)
            if not sep:
                out.update(repo.functions[path])
                entire.update(repo.functions[path])
                continue
            ident = f"{path}::{symbol}"
            if ident not in repo.functions[path]:
                raise ValueError("функция pytest отсутствует в каталоге")
            out.add(ident)
            if bracket:
                explicit.setdefault(ident, set()).add(tail[:-1])
            else:
                entire.add(ident)
    if parameter_map is not None:
        parameter_map.update({k: sorted(v) for k, v in explicit.items() if k not in entire})
    return sorted(out)


def _suite(repo, suite_path):
    if not suite_path.startswith("suites/") or not suite_path.endswith(".yaml"):
        raise ValueError("недопустимый набор")
    suite = repo.yaml(suite_path)
    if not isinstance(suite, dict):
        raise ValueError("набор должен быть объектом YAML")
    return suite


def suite_metadata(root, suite_path, ref, *, repository=None):
    """Проверка набора в выбранном ref без discovery/AST полного каталога тестов."""
    repo = repository if repository is not None else Repository(root, ref, batch=False)
    suite = _suite(repo, suite_path)
    return {"destructive": suite.get("only") == "destructive", "commit": repo.commit}


def selection_preview(root, runner, suite_path, ref, *, tags=None, tests=None, test_ids=None, repository=None):
    """Объем выбранных тестов без импорта кода или выполнения collection hooks."""
    repo = repository if repository is not None else Repository(root, ref)
    suite = _suite(repo, suite_path)
    if runner == "pytest":
        # Количество runtime/параметризованных pytest-тестов статически неизвестно.
        destructive = suite.get("only") == "destructive"
        return {"suite": suite_path, "commit": repo.commit,
                "destructive_count": None if destructive else 0,
                "safe_count": 0 if destructive else None}
    ids = newman_ids(repo, suite, tags=tags, tests=tests)
    if test_ids is not None:
        if not set(test_ids) <= set(ids):
            raise ValueError("выбранные тесты отсутствуют после применения фильтров")
        ids = [ident for ident in ids if ident in test_ids]
    destructive = sum(repo.requests[repo.sources[ident]]["destructive"] for ident in ids)
    return {"suite": suite_path, "commit": repo.commit,
            "destructive_count": None if not ids and suite.get("only") == "destructive" else destructive,
            "safe_count": len(ids) - destructive}


def test_catalog(root, runner, suite_path, ref, *, repository=None):
    repo = repository if repository is not None else Repository(root, ref)
    suite = _suite(repo, suite_path)
    ids = pytest_ids(repo, suite) if runner == "pytest" else newman_ids(repo, suite)
    return {"runner": runner, "ref": ref, "commit": repo.commit, "gate": suite.get("gate"),
            "destructive": suite.get("only") == "destructive",
            "items": [{"id": ident, "label": ident} for ident in ids]}
