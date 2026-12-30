"""Каталог исполняемых тестов. Читаем только данные из Git, без импорта кода."""
import hashlib
import json
import re
import subprocess
from pathlib import PurePosixPath
from threading import Lock
from typing import Literal
from uuid import uuid4
from urllib.parse import urlsplit

from .case_tree import folders, plan
from .case_evidence import evidence, screenshot

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query, Response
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
    tree: list[str] = Field(default_factory=list, max_length=12)
    variants: dict[str, list[str]] = {}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def read_cards(repo):
    if MANIFEST not in repo.files:
        return {}, {}
    raw = repo.read(MANIFEST)
    if private(raw):
        raise ValueError("закрытый манифест")
    manifest = json.loads(raw)
    if manifest["schema"] != 1:
        raise ValueError("версия манифеста")
    bindings = manifest.get("bindings", {})
    if not isinstance(bindings, dict) or any(
            not re.fullmatch("[a-z0-9.-]{1,64}", k) or not isinstance(v, list) or not v
            or any(not isinstance(label, str) or not label for label in v) for k, v in bindings.items()):
        raise ValueError("привязки экрана")
    return {key: Card.model_validate_json(json.dumps(item)).model_dump(mode="json")
            for key, item in manifest["tests"].items()}, bindings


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
                prerequisites=[], goal="", limits="", variants={}, tree=[])
    item.update(cards.get(source, {}))
    if "sg-restricted" in item["tags"]:
        raise ValueError("закрытая карточка")
    item.update(selector=selector, source=source, method=meta.get("method"))
    item["tree"] = folders(item, runner, meta)
    return dict(**item, result=result, line=meta.get("line"), outline=meta.get("outline"),
                fingerprint=version, priority=meta.get("priority"),
                suites=[], documented=source in cards)


def collect(repo, runner, capability):
    cards, bindings = read_cards(repo)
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
            selected = {}
            ids = (pytest_ids(repo, suite, public=True, parameter_map=selected) if runner == "pytest"
                   else newman_ids(repo, suite, public=True))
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
                item["kind"] = item["tree"][0] = "Mobile"
            if ident in selected:
                item["variants"] = {**item["variants"], path: selected[ident]}
            variants = item["variants"].get(path, [])
            if variants and (runner != "pytest" or len(set(variants)) != len(variants)
                             or any(not re.fullmatch(r"[^\[\]\r\n\x00]{1,160}", x) for x in variants)):
                raise ValueError("варианты")
            destructive = suite.get("only") == "destructive" or repo.requests.get(file, {}).get("destructive", False)
            item["suites"].append(dict(path=path, name=name, gate=bool(suite.get("gate")),
                                       **({"partial": True} if ident in selected else {}),
                                       hidden=display is False, destructive=destructive,
                                       order=display["order"] if isinstance(display, dict) and
                                       type(display.get("order")) is int else 100000))
    if len({x["id"] for x in items.values()}) != len(items):
        raise ValueError("дубли ID")
    return list(items.values()), issues, bindings


def inventory(session, project, ref):
    if not SAFE_REF.fullmatch(ref) or ".." in ref or not project.tests or not project.tests.is_dir():
        raise HTTPException(422, "Проверьте ветку и доступность репозитория тестов.")
    try:
        repo = Repository(project.tests, ref, lazy=True)
        base = f"v5:{project.code}:{project.runner}:{project.run_capability}:{repo.root}:"
        base += json.dumps(project.case_sections)
        key = digest(base + (repo.commit or ref))
        with locks[int(key[:4], 16) % len(locks)]:
            if session.get_bind().dialect.name == "postgresql":
                session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": int(key[:15], 16)})
            if repo.commit and (row := session.get(CatalogCase, (key, ""))):
                return key, row.payload
            repo.list_files()
            items, issues, bindings = collect(repo, project.runner, project.run_capability)
            for item in items:
                if item["documented"]:
                    continue
                name = item["selector"].split("::")[-1].casefold()
                for label, fragments in project.case_sections.items():
                    if any(part.casefold() in name for part in fragments):
                        item["tree"] = [item["kind"], label]
                        break
            if not repo.commit:
                key = digest(base + json.dumps([items, issues, bindings], sort_keys=True))
                if row := session.get(CatalogCase, (key, "")):
                    return key, row.payload
            info = dict(commit=repo.commit, runner=project.runner, issues=issues, size=len(items), bindings=bindings)
            rows = [dict(snapshot=key, identity="", kind="", search="", payload=info)]
            for item in items:
                searchable = [item[k] for k in ("id", "title", "source", "goal", "tags", "requirements", "method",
                                                  "priority", "resources", "steps", "suites", "tree")]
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
    where = matching(key, kind, q)
    total = session.scalar(select(func.count()).select_from(CatalogCase).where(*where))
    rows = session.scalars(select(CatalogCase.payload).where(*where)
                           .order_by(CatalogCase.identity).limit(limit).offset(offset))
    return dict(**info, ref=ref, snapshot=key, total=total, offset=offset,
                items=[{k: item[k] for k in ("id", "kind", "title", "selector", "version", "documented")}
                       for item in rows])


def matching(key, kind, q):
    where = [CatalogCase.snapshot == key, CatalogCase.identity != ""]
    if kind:
        where.append(CatalogCase.kind == kind)
    for word in q.casefold().split()[:20]:
        where.append(CatalogCase.search.contains(word, autoescape=True))
    return where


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
           env: str | None = Query(None, max_length=320),
           session: Session = Depends(get_session)):
    project = _project(session, code)
    info, item = get_case(session, project, ref, snapshot, identity)
    history = execution_query(code, info, item, identity, env).offset(offset).limit(31)
    visits = []
    from .main import _allure_file
    for run, test, job, saved_id, version in session.execute(history):
        if private(test.path):
            continue
        visits.append(dict(run=run.id, position=test.position, job=job, gate=test.gate, verdict=test.verdict,
                           when=run.started, env=run.stand_name,
                           summary=dict(tests=run.tests, passed=run.passed, failed=run.failed, errors=run.errors,
                                        skipped=run.skipped, no_checks=run.no_checks, gate_failed=run.gate_failed),
                           build=run.build, branch=run.tests_branch, commit=run.tests_commit, ms=test.time_ms,
                           path=test.path, version=version, matched_by="id" if saved_id else "path",
                           allure=bool(_allure_file(session, run)), bugs=run.bug_ids))
    return dict(item=item, history=visits[:30], more=len(visits) > 30, routes=project.case_targets)


def execution_query(code, info, item, identity, env):
    path = item["result"]
    legacy = TestResult.path == path
    if info["runner"] == "pytest":
        legacy = or_(legacy, TestResult.path.startswith(path + "[", autoescape=True))
    # Идентификаторы запросов Postman уникальны только внутри коллекции.
    else:
        legacy = legacy & Run.suite.in_([PurePosixPath(x["path"]).stem for x in item["suites"]])
    job_key = Job.spec["catalog_id"].as_string()
    member = Job.spec["catalog_members"][identity]
    base = member["base"].as_string()
    history = (select(Run, TestResult, Job.id, func.coalesce(job_key, member["id"].as_string()),
                      func.coalesce(Job.spec["catalog_version"].as_string(), member["version"].as_string()))
               .select_from(TestResult).join(Run, TestResult.run_id == Run.id)
               .outerjoin(Job, (Job.run_id == Run.id) & (Job.project == Run.project) & (Job.kind == "run"))
               .where(Run.project == code,
                      or_((job_key == identity) & (TestResult.path == Job.spec["catalog_result"].as_string()),
                          (job_key == identity) & (func.substr(TestResult.path, 1, func.length(
                              Job.spec["catalog_base"].as_string()) + 1) == Job.spec["catalog_base"].as_string() + "["),
                          (member["id"].as_string() == identity) & (
                              (TestResult.path == base) |
                              (func.substr(TestResult.path, 1, func.length(base)+1) == base + "[")),
                          TestResult.gate.is_(False) & job_key.is_(None) &
                          Job.spec["catalog_members"].as_string().is_(None) & legacy))
               .order_by(Run.started.desc().nulls_last(), Run.id.desc(), TestResult.position))
    if env:
        history = history.where(func.coalesce(Job.spec["env"].as_string(), Run.stand_name) == env)
    return history


def _execution(code: str, ref: str, snapshot: str, identity: str, run: str, position: int = Query(ge=0),
              env: str | None = Query(None, max_length=320), session: Session = Depends(get_session)):
    from .main import _allure_file, _run_file

    info, item = get_case(session, _project(session, code), ref, snapshot, identity)
    query = execution_query(code, info, item, identity, env)
    row = session.execute(query.where(Run.id == run, TestResult.position == position)).first()
    if not row:
        raise HTTPException(404, "Выполнение отсутствует в истории теста.")
    record, test = row[:2]
    if (private(test.path) or private(record.path.replace("\\", "/")) or "sg-restricted" in (test.groups or [])
            or any(c in run for c in ("/", "\\", ":")) or run in (".", "..")):
        raise HTTPException(404, "Выполнение недоступно.")
    allure = _allure_file(session, record)
    return evidence(test, item["source"], _run_file(session, record, "results.json"), allure), allure


@router.get("/execution")
def execution(data=Depends(_execution)):
    return data[0]


@router.get("/execution/screenshot", responses={200: {"content": {"image/png": {}}}}, response_class=Response)
def execution_screenshot(image: str = Query(pattern="^[0-9a-f]{32}$"), data=Depends(_execution)):
    details, allure = data
    png = screenshot(allure, details["steps"], image)
    if not png:
        raise HTTPException(404, "Скриншот недоступен.")
    return Response(content=png, media_type="image/png", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


def routed(project, suite, env, stand_id):
    if not project.case_targets or stand_id:
        return env
    for mapping in project.case_targets.values():
        if env in mapping.values():
            for prefix, target in mapping.items():
                if suite.startswith(prefix) and project.stand_of(env) == project.stand_of(target):
                    return target
    raise HTTPException(422, "Для этого набора не настроено окружение выбранного стенда.")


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
    if routed(project, data.suite, data.env, data.stand_id) != data.env:
        raise HTTPException(422, "Окружение не соответствует набору.")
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
    job.spec = {**job.spec, "catalog_snapshot": data.snapshot}
    session.commit()
    return job_out(job, queue_reasons(session, [job]))

def selected(session, key, kind, q):
    return session.scalars(select(CatalogCase.payload).where(*matching(key, kind, q))
                           .order_by(CatalogCase.identity))


def environments(project):
    managed = {env for s in project.stands if s.source == "database" for env in s.environments}
    options = {env: dict(key=env, name=env, env=env, stand_id=None)
               for env in project.environments if env not in managed}
    for stand in project.stands:
        if project.can_run_stand(stand):
            for binding in stand.output_bindings:
                key = f"{stand.name}--{binding}"
                label = stand.title + " · " + stand.output_binding_titles.get(binding, binding)
                options[key] = dict(key=key, name=label, env=binding, stand_id=stand.name)
    if not project.case_targets:
        return [dict(prefix="", name=project.code, options=list(options.values()))]
    groups = {}
    for mapping in project.case_targets.values():
        for prefix, env in mapping.items():
            if env in options:
                groups.setdefault(prefix, {})[env] = options[env]
    return [dict(prefix=k, name=PurePosixPath(k).name, options=list(v.values())) for k, v in groups.items()]


@router.get("/tree")
def tree(code: str, ref: str = "main", q: str = Query("", max_length=300), kind: Kind | None = None,
         session: Session = Depends(get_session)):
    project = _project(session, code)
    key, info = inventory(session, project, ref)
    modules = environments(project)
    items = []
    for item in selected(session, key, kind, q):
        module = next((m["prefix"] for m in modules if any(
            s["path"].startswith(m["prefix"]) for s in item["suites"])), "")
        items.append(dict(module=module, **{k: item[k] for k in (
            "id", "kind", "title", "version", "documented", "tree")}))
    screens = []
    for stand in (project.stands if info["bindings"] or not project.profiles else []):
        for link in stand.links:
            url = link["url"]
            parts = urlsplit(url)
            if (parts.scheme in ("http", "https") and parts.hostname and not parts.username
                    and not parts.query and not parts.fragment and parts.path == "/__portal_picker"):
                screens.append(dict(name=stand.title, url=url, environments=stand.environments))
    owner = _project(session, project.owner) if project.owner else project
    shared = [dict(name=s.name, title=s.title,
                   envs=next((v.environments for v in project.stands if v.name == s.name), []))
              for s in owner.stands if s.source == "yaml"] if owner.profiles else []
    return dict(**info, snapshot=key, ref=ref, total=len(items), items=items, screens=screens,
                modules=modules, owner=owner.code, shared=shared)


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: str
    snapshot: str = Field(pattern=r"^[a-f0-9]{64}$")
    path: list[str] = Field(max_length=64)
    kind: Kind | None = None
    q: str = Field("", max_length=300)
    suite: str | None = None
    identities: list[str] | None = Field(default=None, min_length=1, max_length=30000)


class GroupLaunch(Group):
    env: str
    stand_id: str | None = None
    destructive: bool = False
    allow_partial: bool = False
    module_envs: dict[str, str] = {}


def selection(session, project, data):
    key, info = inventory(session, project, data.ref)
    if key != data.snapshot:
        raise HTTPException(409, "Ветка изменилась. Обновите каталог и проверьте выбор.")
    items = [i for i in selected(session, key, data.kind, data.q) if i["tree"][:len(data.path)] == data.path]
    if data.identities is not None:
        # Фиксируем показанный состав. Обновление результатов не должно расширить запуск.
        wanted = set(data.identities)
        items = [item for item in items if item["id"] in wanted]
        if len(items) != len(data.identities):
            raise HTTPException(409, "Состав группы изменился. Обновите выбор тестов.")
    if not items:
        raise HTTPException(422, "В группе нет подходящих тестов.")
    try:
        tasks, skipped, common = plan(items, data.suite)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return info, tasks, skipped, common


@router.post("/plan")
def preview(code: str, data: Group, session: Session = Depends(get_session)):
    project = _project(session, code)
    _, tasks, skipped, common = selection(session, project, data)
    return dict(skipped=skipped, common=common, routes=project.case_targets, tasks=[
        {**task, "items": [i["id"] for i in task["items"]]} for task in tasks])


def marker(job):
    spec = job.spec
    return dict(id=job.id, status=job.status, target=job.target, run=job.run_id, suite=spec["suite"], env=spec["env"],
                ids=[spec["catalog_id"]] if spec.get("catalog_id") else list(spec["catalog_members"]))


@router.post("/launch-group", status_code=201)
def launch_group(code: str, data: GroupLaunch, principal: Principal = Depends(runners),
                 session: Session = Depends(get_session)):
    project = _project(session, code)
    info, tasks, skipped, _ = selection(session, project, data)
    if not tasks or skipped and not data.allow_partial:
        raise HTTPException(422, "В группе есть тесты со специальным исполнителем. Проверьте состав запуска.")
    requests = []
    for task in tasks:
        if task["destructive"] and not data.destructive:
            raise HTTPException(422, "Подтвердите разрушающий запуск.")
        if data.module_envs:
            prefix = next((m["prefix"] for m in environments(project) if task["suite"].startswith(m["prefix"])), None)
            env = data.module_envs.get(prefix)
            if not env or data.stand_id or env != routed(project, task["suite"], env, None):
                raise HTTPException(422, "Проверьте выбор окружения для каждого модуля.")
        else:
            env = routed(project, task["suite"], data.env, data.stand_id)
        request = JobIn(project=code, suite=task["suite"], env=env, stand_id=data.stand_id,
                        ref=data.ref, tests_commit=info["commit"], destructive=task["destructive"],
                        test_ids=[item["selector"] for item in task["items"]])
        validate_run(project, request, principal)
        requests.append(request)
    for request in {r.env: r for r in requests}.values():
        project, stand = _run_target(session, project, request)
    batch, jobs = str(uuid4()) if len(tasks) > 1 else None, []
    for task, request in zip(tasks, requests):
        job = queue_run(session, project, request.suite, request.env, data.ref, principal.name,
                        test_ids=request.test_ids, stand=stand, destructive=request.destructive,
                        tests_commit=info["commit"], batch_id=batch)
        job.spec = {**job.spec, "catalog_snapshot": data.snapshot, "catalog_members": {
            i["id"]: dict(id=i["id"], version=i["version"], base=i["result"]) for i in task["items"]}}
        jobs.append(job)
    session.commit()
    return dict(batch=batch, jobs=[marker(job) for job in jobs], skipped=skipped)


@router.get("/outcomes")
def case_outcomes(code: str, ref: str, snapshot: str, targets: str = Query("{}", max_length=6000),
                  session: Session = Depends(get_session)):
    from .case_outcomes import outcomes

    project = _project(session, code)
    key, info = inventory(session, project, ref)
    if key != snapshot:
        raise HTTPException(409, "Ветка изменилась. Обновите каталог.")
    try:
        selected_targets = json.loads(targets)
        allowed = {m["prefix"]: {o["key"] for o in m["options"]} for m in environments(project)}
        if not isinstance(selected_targets, dict) or any(
                k not in allowed or v not in allowed[k] for k, v in selected_targets.items()):
            raise ValueError()
    except (ValueError, TypeError):
        raise HTTPException(422, "Проверьте выбранные окружения.") from None
    return outcomes(session, code, key, info["runner"], selected_targets)


@router.get("/activity")
def activity(code: str, ref: str, snapshot: str, env: list[str] = Query(default=[]),
             session: Session = Depends(get_session)):
    _project(session, code)
    query = select(Job).where(Job.project == code, Job.kind == "run", Job.spec["ref"].as_string() == ref,
                              Job.spec["catalog_snapshot"].as_string() == snapshot).order_by(Job.id.desc())
    if env:
        query = query.where(Job.spec["env"].as_string().in_(env))
    active = Job.status.in_(("queued", "running"))
    recent = list(session.scalars(query.where(~active).limit(20)))
    scores = {run.id: dict(passed=run.passed, total=run.tests, failed=run.failed+run.errors)
              for run in session.scalars(select(Run).where(Run.project == code, Run.id.in_(
                  [j.run_id for j in recent if j.run_id])))}
    return [marker(j) for j in session.scalars(query.where(active))] + [
        dict(**marker(j), score=scores.get(j.run_id)) for j in recent]
