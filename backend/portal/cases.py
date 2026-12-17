"""Каталог исполняемых тестов. Читаем только данные из Git, без импорта кода."""
import hashlib
import json
import re
import subprocess
from pathlib import PurePosixPath
from threading import Lock
from typing import Literal

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, insert, or_, select, text
from sqlalchemy.orm import Session

from .auth import Principal, require_projects
from .db import get_session
from .jobs import (SAFE_REF, JobIn, catalog_branches, _project, _run_target, job_out, queue_reasons,
                   queue_run, runners, validate_run)
from .models import CatalogCase, Job, Run, TestResult
from .test_catalog import Repository, newman_ids, private, pytest_ids

router = APIRouter(prefix="/api/projects/{code}/cases", dependencies=[Depends(require_projects)])
locks = [Lock() for _ in range(32)]
Kind = Literal["Web", "Mobile", "API", "E2E", "Other"]
MANIFEST = "catalog/tests.json"


class Card(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,159}$")
    title: str = Field(min_length=1, max_length=320)
    kind: Kind
    version: str = Field(min_length=1, max_length=64)
    goal: str = ""
    prerequisites: list[str] = []
    steps: list[tuple[str, str]] = []
    requirements: list[str] = []
    resources: list[str] = []
    limits: str = ""
    tags: list[str] = []
    variants: dict[str, list[str]] = {}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def read_cards(repo):
    if MANIFEST not in repo.files:
        return {}
    raw = repo.read(MANIFEST)
    if private(raw):
        raise ValueError("закрытый манифест")
    manifest = json.loads(raw)
    if manifest["schema"] != 1:
        raise ValueError("версия манифеста")
    return {key: Card.model_validate_json(json.dumps(item)).model_dump(mode="json")
            for key, item in manifest["tests"].items()}


def direction(runner, suite, path):
    if runner == "newman":
        return "API"
    label = f"{suite} {path}".lower()
    for match, name in (("e2e", "E2E"), ("mobile|android|ios|appium", "Mobile"),
                        ("webui|web|browser", "Web"), ("api", "API")):
        if re.search(rf"(^|[\W_])({match})([\W_]|$)", label):
            return name
    return "Other"


def describe(repo, runner, path, selector, cards, suite):
    if runner == "pytest":
        meta = repo.functions[path][selector]
        version = meta["hash"]
        title = meta["title"] or selector.split("::")[-1]
        result = selector.replace(".py::", "::", 1).replace("::", "/", selector.count("::") - 1)
        source = selector
    else:
        meta = repo.requests[path]
        version = repo.oids[path] if repo.commit else digest(repo.read(path))
        title, result, source = selector.split("/")[-1], selector, path
    item = dict(id="auto-" + digest(source)[:24], title=title, kind=direction(runner, suite, path),
                version=version[:12], tags=meta.get("tags", []), requirements=[], resources=[], steps=[],
                prerequisites=[], goal="", limits="", variants={})
    item.update(cards.get(source, {}))
    if "sg-restricted" in item["tags"]:
        raise ValueError("закрытая карточка")
    return dict(**item, selector=selector, source=source, result=result, line=meta.get("line"),
                fingerprint=version, priority=meta.get("priority"), method=meta.get("method"),
                suites=[], documented=source in cards)


def collect(repo, runner, capability):
    cards = read_cards(repo)
    suites = sorted(f for f in repo.files if f.startswith("suites/") and f.endswith(".yaml") and not private(f))
    repo.prefetch(suites)
    items, issues = {}, []
    for path in suites:
        try:
            if private(repo.read(path)):
                continue
            suite = repo.yaml(path)
            if not isinstance(suite, dict):
                raise ValueError()
            # Один репозиторий может использоваться проектами с разными исполнителями.
            if (runner == "pytest") == bool(suite.get("collection")):
                continue
            if runner == "pytest" and not suite.get("paths") and not any(k in suite for k in ("args", "markers", "require_allure")):
                continue
            display = suite.get("portal")
            name = (display.get("title") if isinstance(display, dict) else None) or path[7:-5]
            ids = (pytest_ids if runner == "pytest" else newman_ids)(repo, suite, public=True)
        except (ValueError, SyntaxError, TypeError, KeyError, AttributeError, yaml.YAMLError):
            issues.append(path)
            continue
        for ident in ids:
            file = ident.split("::", 1)[0] if runner == "pytest" else repo.sources[ident]
            source = ident if runner == "pytest" else file
            if source not in items:
                items[source] = describe(repo, runner, file, ident, cards, path)
            item = items[source]
            if not item["documented"] and item["kind"] == "Other" and re.search(
                    r"(^|[-_.])(appium|android|ios|mobile)([-_.]|$)", capability, re.I):
                item["kind"] = "Mobile"
            variants = item["variants"].get(path, [])
            if variants and (runner != "pytest" or len(set(variants)) != len(variants)
                             or any(not re.fullmatch(r"[^\[\]\r\n\x00]{1,160}", x) for x in variants)):
                raise ValueError("варианты")
            destructive = suite.get("only") == "destructive" or repo.requests.get(file, {}).get("destructive", False)
            item["suites"].append(dict(path=path, name=name, gate=bool(suite.get("gate")),
                                       hidden=display is False, destructive=destructive))
    if len({x["id"] for x in items.values()}) != len(items):
        raise ValueError("дубли ID")
    return list(items.values()), issues


def inventory(session, project, ref):
    if not SAFE_REF.fullmatch(ref) or ".." in ref or not project.tests or not project.tests.is_dir():
        raise HTTPException(422, "Проверьте ветку и доступность репозитория тестов.")
    try:
        repo = Repository(project.tests, ref, lazy=True)
        base = f"v2:{project.code}:{project.runner}:{project.run_capability}:{repo.root}:"
        key = digest(base + (repo.commit or ref))
        with locks[int(key[:4], 16) % len(locks)]:
            if session.get_bind().dialect.name == "postgresql":
                session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": int(key[:15], 16)})
            if repo.commit and (row := session.get(CatalogCase, (key, ""))):
                return key, row.payload
            repo.list_files()
            items, issues = collect(repo, project.runner, project.run_capability)
            if not repo.commit:
                key = digest(base + json.dumps([items, issues], sort_keys=True))
                if row := session.get(CatalogCase, (key, "")):
                    return key, row.payload
            info = dict(commit=repo.commit, runner=project.runner, issues=issues, size=len(items))
            rows = [dict(snapshot=key, identity="", kind="", search="", payload=info)]
            for item in items:
                searchable = [item[k] for k in ("id", "title", "source", "goal", "tags", "requirements", "method",
                                                  "priority", "resources", "steps", "suites")]
                rows.append(dict(snapshot=key, identity=item["id"], kind=item["kind"],
                                 search=json.dumps(searchable, ensure_ascii=False).casefold(), payload=item))
            session.execute(insert(CatalogCase), rows)
            session.commit()
            return key, info
    except subprocess.TimeoutExpired:
        raise HTTPException(503, "Git не успел прочитать индекс тестов. Повторите запрос.") from None
    except (ValueError, TypeError, KeyError, OSError, AttributeError, subprocess.SubprocessError, yaml.YAMLError):
        raise HTTPException(422, "Проверьте ветку, уникальность ID и формат catalog/tests.json.") from None


@router.get("/branches")
def branches(code: str, session: Session = Depends(get_session)):
    project = _project(session, code)
    if not project.tests or not project.tests.is_dir():
        return dict(refs=[], current=None)
    refs = catalog_branches(code, session)
    current = "main" if "main" in refs else next(iter(refs), None)
    if (project.tests / ".git").exists():
        head = subprocess.run(["git", "-c", f"safe.directory={project.tests.resolve()}", "-C", str(project.tests),
                               "branch", "--show-current"], capture_output=True, text=True, timeout=10)
        if head.stdout.strip() in refs:
            current = head.stdout.strip()
        if current:
            original = current
            repo = Repository(project.tests, current, lazy=True)
            def has_suite(sha):
                return any(line.endswith(".yaml") and not private(line) for line in
                           repo.git("ls-tree", "-r", "--name-only", sha, "--", "suites/").stdout.splitlines())
            if not has_suite(repo.commit):
                # Не переключаем рабочее дерево и не просматриваем историю всех коммитов.
                recent = repo.git("for-each-ref", "--sort=-committerdate", "--format=%(refname)",
                                  "refs/remotes/origin/", "refs/heads/").stdout.splitlines()
                names = [n.removeprefix("refs/remotes/origin/").removeprefix("refs/heads/") for n in recent]
                for name in list(dict.fromkeys(n for n in names if n != current and n in refs))[:12]:
                    alt = Repository(project.tests, name, lazy=True)
                    if has_suite(alt.commit):
                        return dict(refs=refs, current=name, empty_ref=original)
    return dict(refs=refs, current=current)


@router.get("")
def browse(code: str, ref: str = "main", q: str = Query("", max_length=300), kind: Kind | None = None,
           offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
           session: Session = Depends(get_session)):
    key, info = inventory(session, _project(session, code), ref)
    where = [CatalogCase.snapshot == key, CatalogCase.identity != ""]
    if kind:
        where.append(CatalogCase.kind == kind)
    for word in q.casefold().split()[:20]:
        where.append(CatalogCase.search.contains(word, autoescape=True))
    total = session.scalar(select(func.count()).select_from(CatalogCase).where(*where))
    rows = session.scalars(select(CatalogCase.payload).where(*where)
                           .order_by(CatalogCase.identity).limit(limit).offset(offset))
    return dict(**info, ref=ref, snapshot=key, total=total, offset=offset,
                items=[{k: item[k] for k in ("id", "kind", "title", "selector", "version", "documented")}
                       for item in rows])


def get_case(session, project, ref, snapshot, identity):
    key, info = inventory(session, project, ref)
    if key != snapshot:
        raise HTTPException(409, "Ветка изменилась. Обновите каталог и проверьте выбор.")
    row = session.get(CatalogCase, (key, identity))
    if not row or not identity:
        raise HTTPException(404, "Тест отсутствует в этой версии.")
    return info, row.payload


@router.get("/detail")
def detail(code: str, ref: str, snapshot: str, identity: str, offset: int = Query(0, ge=0),
           session: Session = Depends(get_session)):
    project = _project(session, code)
    info, item = get_case(session, project, ref, snapshot, identity)
    path = item["result"]
    legacy = TestResult.path == path
    if info["runner"] == "pytest":
        legacy = or_(legacy, TestResult.path.startswith(path + "[", autoescape=True))
    # Идентификаторы запросов Postman уникальны только внутри коллекции.
    else:
        legacy = legacy & Run.suite.in_([PurePosixPath(x["path"]).stem for x in item["suites"]])
    job_key = Job.spec["catalog_id"].as_string()
    history = (select(Run, TestResult, Job.id, job_key, Job.spec["catalog_version"].as_string())
               .select_from(TestResult).join(Run, TestResult.run_id == Run.id)
               .outerjoin(Job, (Job.run_id == Run.id) & (Job.project == Run.project) & (Job.kind == "run"))
               .where(Run.project == code, TestResult.gate.is_(False),
                      or_((job_key == identity) & (TestResult.path == Job.spec["catalog_result"].as_string()),
                          (job_key == identity) & (func.substr(TestResult.path, 1, func.length(
                              Job.spec["catalog_base"].as_string()) + 1) == Job.spec["catalog_base"].as_string() + "["),
                          job_key.is_(None) & legacy))
               .order_by(Run.started.desc(), Run.id.desc(), TestResult.position).offset(offset).limit(31))
    visits = []
    from .main import _allure_file
    for run, test, job, saved_id, version in session.execute(history):
        if private(test.path):
            continue
        visits.append(dict(run=run.id, job=job, verdict=test.verdict, when=run.started, env=run.stand_name,
                           build=run.build, branch=run.tests_branch, commit=run.tests_commit, ms=test.time_ms,
                           path=test.path, version=version, matched_by="id" if saved_id else "path",
                           allure=bool(_allure_file(session, run)), bugs=run.bug_ids))
    return dict(item=item, history=visits[:30], more=len(visits) > 30)


class Launch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: str = Field(pattern=r"^[a-f0-9]{64}$")
    identity: str
    ref: str
    suite: str
    env: str
    stand_id: str | None = None
    variant: str | None = None
    destructive: bool = False


@router.post("/launch", status_code=201)
def launch(code: str, data: Launch, principal: Principal = Depends(runners), session: Session = Depends(get_session)):
    project = _project(session, code)
    info, item = get_case(session, project, data.ref, data.snapshot, data.identity)
    suite = next((s for s in item["suites"] if s["path"] == data.suite), None)
    if not suite or suite["hidden"]:
        raise HTTPException(422, "Набор недоступен для прямого запуска. Используйте исполнитель проекта.")
    if suite["destructive"] and not data.destructive:
        raise HTTPException(422, "Подтвердите изменение данных.")
    if data.variant is not None and data.variant not in item["variants"].get(data.suite, []):
        raise HTTPException(422, "Вариант отсутствует в наборе.")
    request = JobIn(project=code, suite=data.suite, env=data.env, stand_id=data.stand_id,
                    ref=data.ref, tests_commit=info["commit"], destructive=data.destructive, test_ids=[item["selector"]])
    validate_run(project, request, principal)
    project, stand = _run_target(session, project, request)
    suffix = f"[{data.variant}]" if data.variant is not None else ""
    job = queue_run(session, project, data.suite, data.env, data.ref, principal.name,
                    test_ids=[item["selector"] + suffix], stand=stand, destructive=data.destructive)
    job.spec = {**job.spec, "tests_commit": info["commit"], "catalog_id": item["id"],
                "catalog_version": item["version"], "catalog_result": item["result"] + suffix,
                "catalog_base": item["result"]}
    session.commit()
    return job_out(job, queue_reasons(session, [job]))
