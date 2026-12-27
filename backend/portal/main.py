import asyncio
import re
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import (stand_energy, ai_guard, git_servers, help, jobs, managed_stands, project_scripts, project_workspace, registration, role_settings,
               stand_execution, stand_expiry, stands, test_data, test_system, updates, users)
from .auth import COOKIE, LLM, READERS, USER_ROLES, Principal, require_permission, require_read
from .config import artifacts_dir, static_dir
from .db import get_session
from .importer import sync_project
from .models import Bug, Run, TestResult
from .permissions import RESULT_SYNC
from .cases import router as cases_router
from .live_steps import router as live_steps_router
from .project_summaries import router as project_summaries_router
from .infrastructure import router as infrastructure_router
from .scheduler import router as scheduler_router
from .registry import RegistryError, history_codes, load_registry
from .version_info import get_version_info


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop = asyncio.Event()
    expiration = asyncio.create_task(stand_expiry.run(stop))
    try:
        yield
    finally:
        stop.set()
        await expiration


app = FastAPI(title="Test Portal", version=get_version_info()["modules"]["portal-api"],
              docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.exception_handler(RegistryError)
async def registry_error(request: Request, error: RegistryError):
    return JSONResponse(status_code=409, content={"detail": str(error)})


@app.middleware("http")
async def clear_invalid_session_cookie(request: Request, call_next):
    response = await call_next(request)
    # Dependency Response headers are not copied to FileResponse or error responses.
    if getattr(request.state, "clear_portal_session", False):
        response.delete_cookie(COOKIE)
    return response


# Предметный просмотр доступен гостю с ролью viewer; sync отдельно требует входа и роли.
# Токен llm получает отчёт без закрытых частей, Allure - нет
# (сырые запросы и ответы не отфильтровать): ADR 0002, п. 8.
api = APIRouter(prefix="/api", dependencies=[Depends(require_read(*READERS))])
people = Depends(require_read(*USER_ROLES))


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    code: str
    title: str
    profiles: list[dict] | None = None


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project: str
    suite: str
    kind: str | None
    modules: list
    started: datetime | None
    finished: datetime | None
    who: str | None
    trigger: str | None
    stand_name: str | None
    stand_url: str | None
    stand_kind: str | None
    build: str | None
    tests_branch: str | None
    tests_commit: str | None
    engine_version: str | None
    runner: str | None
    gate_failed: bool
    tests: int
    passed: int
    failed: int
    errors: int
    no_checks: int
    skipped: int
    checks: int
    checks_failed: int
    bug_ids: list


class ResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    position: int
    path: str
    name: str
    method: str | None
    url: str | None
    code: int | None
    time_ms: int | None
    verdict: str
    gate: bool
    groups: list


class RunDetail(RunOut):
    results: list[ResultOut]
    has_report: bool
    has_allure: bool


class RunPage(BaseModel):
    total: int
    items: list[RunOut]


class BugOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project: str
    number: int
    title: str
    module: str | None
    type: str | None
    severity: str | None
    priority: str | None
    status: str | None
    restricted: bool
    groups: list
    stand: str | None
    found_date: str | None
    run_id: str | None
    tracker: str | None


class BugDetail(BugOut):
    # restricted_body сюда не входит: ADR 0002, п. 8
    body: str
    has_allure: bool | None = None


class Compare(BaseModel):
    base: str
    target: str
    new_failures: list[str]
    fixed: list[str]
    still_failing: list[str]
    added: list[str]
    removed: list[str]


class TrendPoint(BaseModel):
    id: str
    started: datetime | None
    suite: str
    passed: int
    failed: int
    other: int


class CountItem(BaseModel):
    name: str
    count: int


class FailingTest(BaseModel):
    path: str
    failed: int
    runs: int


class Stats(BaseModel):
    runs: int
    tests_executed: int
    pass_rate: float | None
    trend: list[TrendPoint]
    bugs_by_severity: list[CountItem]
    bugs_by_status: list[CountItem]
    top_failing: list[FailingTest]
    unstable: list[FailingTest]


def _run_or_404(session: Session, run_id: str) -> Run:
    run = session.get(Run, run_id)
    if run is None:
        raise HTTPException(404, "прогон не найден")
    return run


def _run_file(session: Session, run: Run, name: str) -> Path | None:
    """Файл прогона в клоне результатов. Пути берутся из индекса, но наружу не выходим в любом случае."""
    project = stands._project(session, run.project)
    if project.results is None:
        return None
    root = (project.results / run.path).resolve()
    file = (root / name).resolve()
    if not file.is_relative_to(project.results) or not file.is_file():
        return None
    return file


def _allure_file(session: Session, run: Run) -> Path | None:
    """Allure хранится вне git: прогоны портала лежат в артефактах, локальные - рядом с результатами, если есть."""
    uploaded = artifacts_dir() / run.id / "allure-report.html"
    return uploaded if uploaded.is_file() else _run_file(session, run, "allure-report.html")


def _main_stands(query):
    """Статистика - только по постоянным стендам: временные проверяют одну ветку (ADR 0002, п. 10)."""
    return query.where(Run.stand_kind.is_distinct_from("ephemeral"))


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/version")
def version() -> dict:
    return get_version_info()


@api.get("/openapi.json", include_in_schema=False)
def openapi() -> dict:
    return get_openapi(title=app.title, version=app.version, routes=app.routes)


@api.post("/sync", dependencies=[Depends(require_permission(RESULT_SYNC))])
def sync(project: str | None = None, session: Session = Depends(get_session)) -> dict:
    registry = load_registry(session)
    selected = registry.projects.values()
    if project:
        owner = stands._project(session, project)
        selected = [owner, *owner.profiles.values()]
    result = {code: {"error": error} for code, error in registry.errors.items()} if not project else {}
    for item in selected:
        if item.results is None:
            result[item.code] = {"skipped": "репозиторий результатов не настроен"}
        else:
            result[item.code] = vars(sync_project(session, item))
    return result


@api.get("/projects", response_model=list[ProjectOut], response_model_exclude_none=True)
def projects(session: Session = Depends(get_session)):
    return load_registry(session).summaries


@api.get("/runs", response_model=RunPage)
def runs(
    project: str | None = None,
    suite: str | None = None,
    stand: str | None = None,
    q: str = Query("", max_length=200),
    problems: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
):
    query = select(Run)
    if project:
        query = query.where(Run.project.in_(history_codes(session, project)))
    if suite:
        query = query.where(Run.suite == suite)
    if stand:
        query = query.where(Run.stand_name == stand)
    if term := q.strip():
        query = query.where(or_(*(column.icontains(term, autoescape=True) for column in (
            Run.id, Run.suite, Run.stand_name, Run.tests_branch, Run.tests_commit, Run.who,
        ))))
    if problems:
        query = query.where(or_(Run.failed > 0, Run.errors > 0, Run.gate_failed))
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    items = session.scalars(query.order_by(Run.started.desc().nulls_last(), Run.id.desc()).limit(limit).offset(offset)).all()
    return RunPage(total=total or 0, items=items)


@api.get("/runs/{run_id}", response_model=RunDetail)
def run_detail(run_id: str, session: Session = Depends(get_session)):
    run = _run_or_404(session, run_id)
    detail = RunOut.model_validate(run).model_dump()
    return RunDetail(
        **detail,
        results=[ResultOut.model_validate(r) for r in run.results],
        has_report=_run_file(session, run, "report.md") is not None,
        has_allure=_allure_file(session, run) is not None,
    )


@api.get("/runs/{run_id}/report", response_class=PlainTextResponse)
def run_report(run_id: str, principal: Principal = Depends(require_read(*READERS)), session: Session = Depends(get_session)):
    run = _run_or_404(session, run_id)
    if principal.role == LLM and ai_guard.in_restricted_dir(run.path):
        raise HTTPException(403, "прогон закрыт для ассистента: читает человек")
    file = _run_file(session, run, "report.md")
    if file is None:
        raise HTTPException(404, "отчёта нет")
    text = file.read_text(encoding="utf-8")
    # Ассистенту - как autotest.py view движка: блоки ai-restricted скрыты.
    return ai_guard.strip_blocks(text) if principal.role == LLM else text


@api.get("/runs/{run_id}/allure", dependencies=[people])
def run_allure(run_id: str, session: Session = Depends(get_session)):
    file = _allure_file(session, _run_or_404(session, run_id))
    if file is None:
        raise HTTPException(404, "отчёта Allure нет: он хранится вне git")
    return FileResponse(file, media_type="text/html")


@api.get("/runs/{base}/compare/{target}", response_model=Compare)
def compare(base: str, target: str, session: Session = Depends(get_session)):
    old = {r.path: r.verdict for r in _run_or_404(session, base).results}
    new = {r.path: r.verdict for r in _run_or_404(session, target).results}
    both = old.keys() & new.keys()
    return Compare(
        base=base,
        target=target,
        new_failures=sorted(p for p in both if new[p] == "failed" and old[p] != "failed"),
        fixed=sorted(p for p in both if old[p] == "failed" and new[p] != "failed"),
        still_failing=sorted(p for p in both if old[p] == "failed" and new[p] == "failed"),
        added=sorted(new.keys() - old.keys()),
        removed=sorted(old.keys() - new.keys()),
    )


@api.get("/bugs", response_model=list[BugOut])
def bugs(
    project: str | None = None,
    severity: str | None = None,
    status: str | None = None,
    session: Session = Depends(get_session),
):
    query = select(Bug)
    if project:
        query = query.where(Bug.project.in_(history_codes(session, project)))
    if severity:
        query = query.where(Bug.severity == severity)
    if status:
        query = query.where(Bug.status == status)
    return session.scalars(query.order_by(Bug.number.desc())).all()


@api.get("/bugs/{bug_id}", response_model=BugDetail)
def bug_detail(bug_id: str, session: Session = Depends(get_session)):
    bug = session.get(Bug, bug_id)
    if bug is None:
        raise HTTPException(404, "баг не найден")
    result = BugDetail.model_validate(bug)
    # Старые индексы сохраняли только последнюю часть кода проекта с дефисом.
    if not bug.restricted and result.run_id:
        from .case_outcomes import bug_keys
        run_id, _ = bug_keys(result.body)
        if run_id and run_id.endswith("-" + result.run_id):
            result.run_id = run_id
    if result.run_id:
        run = session.get(Run, result.run_id)
        try:
            result.has_allure = run is not None and _allure_file(session, run) is not None
        except (OSError, HTTPException):
            # Архивный проект может больше не входить в конфигурацию установки.
            result.has_allure = None
    return result


@api.get("/bugs/{bug_id}/screens/{name}", response_class=FileResponse)
def bug_screen(bug_id: str, name: str, session: Session = Depends(get_session)):
    """Показываем только PNG, на которые явно ссылается открытая карточка."""
    missing = HTTPException(404, "снимок не найден")
    bug = session.get(Bug, bug_id)
    if (not bug or bug.restricted or not re.fullmatch(r"BUG-[A-Z0-9_-]+-[0-9]+", bug_id)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}\.png", name)
            or f"/api/bugs/{bug_id}/screens/{name})" not in bug.body):
        raise missing
    results = stands._project(session, bug.project).results
    if not results:
        raise missing
    # Как и при импорте карточек, каталог bugs может быть отдельным зеркалом.
    # Вложенные ссылки в самом дереве вложений не разрешаем.
    root = (results / "bugs").resolve()
    folder = root / "attachments" / bug_id / "screens"
    file = folder / name
    if file.resolve() != file or not file.is_file() or file.stat().st_size > 8 * 1024 * 1024:
        raise missing
    with file.open("rb") as source:
        if source.read(8) != b"\x89PNG\r\n\x1a\n":
            raise missing
    return FileResponse(file, media_type="image/png", headers={
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
    })


@api.get("/stats", response_model=Stats)
def stats(project: str | None = None, last: int = Query(30, ge=2, le=200), session: Session = Depends(get_session)):
    query = _main_stands(select(Run))
    codes = history_codes(session, project) if project else ()
    if project:
        query = query.where(Run.project.in_(codes))
    recent = session.scalars(query.order_by(Run.started.desc().nulls_last()).limit(last)).all()
    recent.reverse()

    history: dict[str, list[str]] = defaultdict(list)
    for run in recent:
        for result in run.results:
            key = f"{run.project} / {result.path}" if len(codes) > 1 else result.path
            history[key].append(result.verdict)

    def failing(path: str, verdicts: list[str]) -> FailingTest:
        return FailingTest(path=path, failed=verdicts.count("failed"), runs=len(verdicts))

    top = sorted((failing(p, v) for p, v in history.items() if "failed" in v), key=lambda t: -t.failed)[:15]
    unstable = [
        failing(path, verdicts)
        for path, verdicts in history.items()
        if sum(a != b for a, b in zip(verdicts, verdicts[1:])) >= 2
    ]
    unstable.sort(key=lambda t: -t.runs)

    bug_query = select(Bug)
    if project:
        bug_query = bug_query.where(Bug.project.in_(codes))
    all_bugs = session.scalars(bug_query).all()
    passed = sum(r.passed for r in recent)
    executed = sum(r.passed + r.failed + r.errors for r in recent)
    count = lambda values: [CountItem(name=k or "-", count=v) for k, v in Counter(values).most_common()]  # noqa: E731
    return Stats(
        runs=len(recent),
        tests_executed=executed,
        pass_rate=round(passed / executed, 4) if executed else None,
        trend=[
            TrendPoint(
                id=r.id, started=r.started, suite=r.suite, passed=r.passed, failed=r.failed,
                other=r.errors + r.no_checks + r.skipped,
            )
            for r in recent
        ],
        bugs_by_severity=count(b.severity for b in all_bugs),
        bugs_by_status=count(b.status for b in all_bugs),
        top_failing=top,
        unstable=unstable[:15],
    )


app.include_router(users.router)
app.include_router(registration.router)
app.include_router(role_settings.router)
app.include_router(updates.router)
app.include_router(cases_router)
app.include_router(live_steps_router)
app.include_router(jobs.router)
app.include_router(managed_stands.router)
app.include_router(git_servers.router)
app.include_router(stand_execution.router)
app.include_router(test_data.router)
app.include_router(stand_energy.router)
app.include_router(stands.router)
app.include_router(help.router)
app.include_router(test_system.router)
app.include_router(infrastructure_router)
app.include_router(scheduler_router)
app.include_router(project_summaries_router)
app.include_router(project_workspace.router)
app.include_router(project_scripts.router)
app.include_router(api)


class SpaFiles(StaticFiles):
    """Прямая ссылка на страницу приложения отдаёт index.html; маршруты решает React."""

    async def get_response(self, path, scope):
        try:
            return await super().get_response(path, scope)
        except Exception:
            if path.startswith("api/"):
                raise
            return await super().get_response("index.html", scope)


if static_dir().is_dir():
    app.mount("/", SpaFiles(directory=static_dir(), html=True), name="ui")
