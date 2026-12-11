"""Configure synthetic release QA and an optional external Library recipe on a local Portal."""

from __future__ import annotations

import argparse
from getpass import getpass
import hashlib
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener


HERE = Path(__file__).resolve().parent
PROJECTS = {
    "TEST-LIBRARY": ("Test-Library", {"test-library": ["portal"]}),
    "TEST-PORTAL-QA": ("Test Portal — проверка релиза", {"stand-platform": ["portal"], "portal-release-recipe": ["recipe"]}),
}
TEST_REPOSITORIES = {"TEST-LIBRARY": "qa-tests", "TEST-PORTAL-QA": "portal-self-tests"}


def git(path, *args):
    result = subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)
    return result.stdout.decode("utf-8").strip()


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as target:
        pending = Path(target.name)
        try:
            target.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            target.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def seed_git(source, target):
    """Only fixture files from repository examples, never test outputs or private inputs."""
    if not target.exists():
        target.mkdir()
        git(target, "init", "-q", "-b", "main")
        if source is None:
            (target / "README.md").write_text("# Локальные результаты прогонов\n", encoding="utf-8")
    elif git(target, "status", "--porcelain"):
        raise ValueError(f"В сгенерированном репозитории {target.name} есть локальные изменения")
    if source is not None:
        for path in sorted(source.rglob("*")):
            name = path.relative_to(source)
            if path.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in name.parts):
                new = target / name
                new.parent.mkdir(exist_ok=True, parents=True)
                new.write_bytes(path.read_bytes())
    if git(target, "status", "--porcelain"):
        git(target, "add", ".")
        git(target, "-c", "user.name=Local stand setup", "-c", "user.email=setup@localhost",
            "commit", "-q", "-m", "Подготовить локальный рецепт QA")
    return git(target, "rev-parse", "HEAD")


def configure(args):
    projects = dict(PROJECTS)
    if not args.library_template:
        projects.pop("TEST-LIBRARY")
    workspace = args.workspace.resolve(strict=True)
    marker = read(workspace / ".portal-local.json")
    agent = workspace / "agent"
    mirrors = agent / "mirrors"
    config_path, hosts_path = agent / "config.json", agent / "hosts.json"
    config, hosts = read(config_path), read(hosts_path)
    local = next(host for host in hosts["hosts"] if host["id"] == config["host_id"])
    origin = urlsplit(config["portal_url"])
    if origin.scheme != "http" or origin.hostname != "127.0.0.1" or origin.port != marker["port"]:
        raise ValueError("Эта настройка предназначена для отдельной локальной установки")
    source_names = ["stand-platform"] + (["test-library"] if args.library_template else [])
    for name in source_names:
        if not (mirrors / name / ".git").is_dir():
            raise ValueError(f"Нужно зеркало {name} в agent/mirrors")
    origin_dir = workspace / "fixture-origins"
    origin_dir.mkdir(exist_ok=True)
    recipe = origin_dir / "portal-release-recipe"
    recipe_sha = seed_git(HERE.parent / "portal-release", recipe)
    if not (mirrors / recipe.name).exists():
        git(mirrors, "clone", "--quiet", "--no-checkout", str(recipe), recipe.name)
    refspec = ["+refs/heads/*:refs/remotes/origin/*", "+refs/tags/*:refs/remotes/origin-tags/*"]
    for name in [*source_names, recipe.name]:
        git(mirrors / name, "fetch", "--quiet", "--prune", "origin", *refspec)
    seed_git(HERE.parent / "portal-self-tests", mirrors / TEST_REPOSITORIES["TEST-PORTAL-QA"])
    if args.library_template:
        seed_git(HERE.parent / "stand-qa-tests", mirrors / TEST_REPOSITORIES["TEST-LIBRARY"])
    seed_git(None, mirrors / "results-seed")
    config["fetch"] = True
    config["ref_source"] = local["ref_source"] = "origin"
    for code, (_, repos) in projects.items():
        config["catalogs"][code] = {"schema_version": 1, "repositories": [
            {"id": name, "path": str(mirrors / name), "components": components} for name, components in repos.items()
        ]}
        local["repositories"][code] = {name: f"/stand-mirrors/{name}" for name in repos}
    if args.archive:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", args.backup_id):
            raise ValueError("Недопустимый ID бэкапа")
        title = args.backup_title or args.backup_id
        if not title.strip() or not title.isprintable() or len(title) > 200:
            raise ValueError("Недопустимое название бэкапа")
        archive, identity = args.archive.absolute(), args.identity.absolute()
        for path in (archive, identity):
            if not path.is_file() or any(
                    p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                    or (p != path and (p / ".git").exists()) for p in (path, *path.parents)):
                raise ValueError("Архив и ключ должны быть обычными приватными файлами вне Git")
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        metadata = {"title": title, "sha256": digest}
        catalogue = local.setdefault("backups", {}).setdefault("TEST-LIBRARY", {})
        if args.backup_id in catalogue and catalogue[args.backup_id]["sha256"] != digest:
            raise ValueError("Для нового архива используйте новый ID бэкапа")
        catalogue[args.backup_id] = metadata
        config.setdefault("backups", {}).setdefault("TEST-LIBRARY", {})[args.backup_id] = {
            "archive": str(archive), "identity": str(identity), "sha256": digest}
    write(config_path, config)
    write(hosts_path, hosts)
    if args.files_only:
        return
    cookie = CookieJar()
    opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(cookie))

    def api(method, path, body=None, accept=()):
        request = Request(config["portal_url"].rstrip("/") + "/api" + path, method=method,
                          data=json.dumps(body).encode("utf-8") if body is not None else None,
                          headers={"Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code not in accept:
                raise RuntimeError(f"{method} {path} → {exc.code}") from None

    password = os.environ.get("QA_PORTAL_PASSWORD") or getpass("Пароль локального Test Portal: ")
    api("POST", "/auth/login", {"login": args.login, "password": password})
    library = read(args.library_template) if args.library_template else None
    release = read(HERE.parent / "portal-release" / "template.json")
    for component in release["components"]:
        if component["id"] == "recipe":
            component["default_ref"] = recipe_sha
    release["version"] += "+" + recipe_sha[:12]
    specs = {"TEST-LIBRARY": ("Из Git · чистая база или локальный бэкап", library),
             "TEST-PORTAL-QA": ("Test Portal · проверка ветки или тега", release)}
    for code, (title, repos) in projects.items():
        tests = f"/stand-mirrors/{TEST_REPOSITORIES[code]}"
        configuration = {
            "runner": "pytest", "tests": tests, "tests_url": tests,
            "results": f"/stand-mirrors/runs/{code}/results", "results_url": "/stand-mirrors/results-seed",
            "environments": [],
        }
        if code == "TEST-PORTAL-QA":
            configuration["capability"] = "portal-qa"
        api("POST", "/projects", {"code": code, "title": title, "configuration": configuration}, accept=(409,))
        for name, components in repos.items():
            api("PUT", f"/projects/{code}/stand-repositories/{name}", {"title": name, "components": components, "enabled": True})
        template_title, spec = specs[code]
        api("POST", f"/projects/{code}/stand-templates", {"title": template_title, "spec": spec})
        if code == "TEST-PORTAL-QA":
            api("PATCH", f"/projects/{code}/stand-templates/{spec['id']}/{spec['version']}/wizard-settings",
                {"name_ref_exclusions": [], "technical_components": ["recipe"]})
        print(f"{code}: {spec['id']} {spec['version']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--login", default="admin")
    parser.add_argument("--files-only", action="store_true")
    parser.add_argument("--library-template", type=Path, help="Optional trusted external template JSON; synthetic data only")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--identity", type=Path)
    parser.add_argument("--backup-id")
    parser.add_argument("--backup-title")
    args = parser.parse_args()
    if any((args.archive, args.identity, args.backup_id)) and not all((args.archive, args.identity, args.backup_id)):
        parser.error("--archive, --identity и --backup-id передаются вместе")
    if args.archive and not args.library_template:
        parser.error("--archive требует явного --library-template")
    configure(args)
