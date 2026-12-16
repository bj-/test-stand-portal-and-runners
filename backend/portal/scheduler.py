"""Dedicated, agent-bound scheduler API. Never accepts executable commands or raw logs."""
from datetime import UTC, datetime, timedelta
import secrets
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from sqlalchemy import select, text, func
from sqlalchemy.orm import Session

from .auth import ADMIN, Principal, now, require, token_hash
from .db import get_session
from .models import SchedulerAgent as Agent, SchedulerTask as Task, SchedulerRun as Run, SchedulerAudit as Audit
from .schedule_clock import validate_schedule, next_run

router = APIRouter(prefix="/api/scheduler")
admin = require(ADMIN)
ACTIVE = {"queued", "running"}
TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "skipped"}
MESSAGES = {"queued": "Ожидание агента.", "running": "Задача выполняется.",
            "succeeded": "Задача завершена.", "failed": "Ошибка выполнения задачи.",
            "cancelled": "Задача остановлена.", "timed_out": "Превышено время выполнения.",
            "skipped": "Запуск пропущен."}

# Protocol diagnostics are keys, never arbitrary command output or exception text.
DIAGNOSTICS = {
    ("failed", "Worker interrupted; automatic replay suppressed"): "Агент перезапущен. Повторный запуск заблокирован во избежание дубля.",
    ("failed", "Action is not locally allowlisted"): "Действие отсутствует в списке разрешенных на исполнителе.",
    ("failed", "Local process could not be started"): "Не удалось запустить процесс. Проверьте путь и права исполнителя.",
    ("skipped", "Latest dependency result is not successful"): "Нет успешного последнего запуска зависимой задачи.",
    ("skipped", "Previous execution is active"): "Предыдущий запуск еще выполняется.",
    ("skipped", "Configuration is no longer current"): "Настройки задачи изменились до запуска.",
    ("skipped", "Required network service unavailable"): "Запуск пропущен. Нет соединения с нужным сервисом.",
    ("failed", "Network prerequisite check failed"): "Не удалось выполнить проверку подключения.",
    ("cancelled", "Worker stopped"): "Исполнитель остановлен.",
    ("cancelled", "Stopped by administrator"): "Запуск остановлен администратором.",
    ("running", "Retry pending"): "Ожидается повтор после ошибки.",
    ("running", "Retry after execution timeout"): "Ожидается повтор после превышения времени.",
}


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskInput(Empty):
    name: str = Field(min_length=1, max_length=120)
    agent_id: str = Field(min_length=1, max_length=36)
    action: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    cron: str = Field(min_length=1, max_length=200)
    timezone: str = Field(min_length=1, max_length=100)
    enabled: StrictBool
    timeout_seconds: int = Field(strict=True, ge=1, le=86400)
    retries: int = Field(strict=True, ge=0, le=5)
    depends_on: str | None = Field(max_length=36)

    @field_validator("name")
    @classmethod
    def name_valid(cls, value):
        if not value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError("некорректное имя")
        return value.strip()

    @model_validator(mode="after")
    def schedule_valid(self):
        validate_schedule(self.cron, self.timezone)
        return self


class TaskUpdate(TaskInput):
    revision: int = Field(strict=True, ge=1)


class AgentInput(Empty):
    name: str = Field(min_length=1, max_length=120)


class Report(Empty):
    id: str = Field(min_length=1, max_length=36)
    task_id: str = Field(min_length=1, max_length=36)
    revision: int = Field(strict=True, ge=1)
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out", "skipped"]
    trigger: Literal["manual", "schedule"]
    started_at: datetime | None
    finished_at: datetime | None
    exit_code: int | None = Field(strict=True, ge=-2147483648, le=2147483647)
    attempt: int = Field(strict=True, ge=1, le=6)
    message: str = Field(max_length=1000)

    @field_validator("id")
    @classmethod
    def uuid_valid(cls, value):
        UUID(value)
        return value

    @field_validator("started_at", "finished_at")
    @classmethod
    def utc_time(cls, value):
        if value is not None:
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("нужен часовой пояс")
            return value.astimezone(UTC).replace(tzinfo=None)
        return value

    @model_validator(mode="after")
    def valid_times(self):
        if self.status in TERMINAL and self.finished_at is None:
            raise ValueError("нужно время завершения")
        if self.status in ACTIVE and self.finished_at is not None:
            raise ValueError("задача еще не завершена")
        if self.status == "running" and self.started_at is None:
            raise ValueError("нужно время начала")
        if self.started_at and self.finished_at and self.finished_at < self.started_at:
            raise ValueError("завершение раньше начала")
        if self.status in ACTIVE and self.exit_code is not None:
            raise ValueError("код выхода до завершения")
        if self.status == "succeeded" and self.exit_code != 0:
            raise ValueError("успех требует код выхода 0")
        return self


class SyncInput(Empty):
    version: str = Field(max_length=64)
    actions: list[str] = Field(max_length=200)
    runs: list[Report] = Field(max_length=500)

    @field_validator("actions")
    @classmethod
    def actions_valid(cls, values):
        import re
        if len(set(values)) != len(values) or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", a) for a in values):
            raise ValueError("некорректные действия")
        return values


def mutation(session: Session = Depends(get_session)):
    # Serialize scheduler writers across API workers, including empty-agent registration.
    # SQLite's explicit write transaction also avoids read-then-write lock promotion races.
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("LOCK TABLE scheduler_agents IN SHARE ROW EXCLUSIVE MODE"))
    elif session.get_bind().dialect.name == "sqlite":
        if not session.connection().connection.driver_connection.in_transaction:
            session.execute(text("BEGIN IMMEDIATE"))
    try:
        yield session
    finally:
        if session.in_transaction():
            session.rollback()


def iso(value):
    return value.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if value else None


def run_out(run):
    return {"id": run.id, "task_id": run.task_id, "task_name": run.task_name, "status": run.status,
            "trigger": run.trigger, "started_at": iso(run.started_at), "finished_at": iso(run.finished_at),
            "exit_code": run.exit_code, "attempt": run.attempt, "message": run.message}


def config(task):
    return {key: getattr(task, key) for key in ("id", "revision", "name", "action", "cron", "timezone", "enabled",
                                               "timeout_seconds", "retries", "depends_on")}


def active(session, task_id):
    return session.scalar(select(Run).where(Run.task_id == task_id, Run.status.in_(ACTIVE)))


def task_get(session, id):
    task = session.get(Task, id)
    if task is None or task.deleted_at:
        raise HTTPException(404, "задача не найдена")
    return task


def task_out(session, task):
    last = session.scalar(select(Run).where(Run.task_id == task.id).order_by(Run.created_at.desc(), Run.id.desc()).limit(1))
    return {**config(task), "agent_id": task.agent_id, "next_run_at":
            iso(next_run(task.cron, task.timezone, datetime.now(UTC))) if task.enabled else None,
            "last_run": run_out(last) if last else None}


def audit(session, actor, action, target):
    session.add(Audit(actor=actor, action=action, target_id=target))


def validate_task(session, body, id=None):
    agent = session.get(Agent, body.agent_id)
    if agent is None or agent.revoked:
        raise HTTPException(422, "агент не найден")
    if body.action not in agent.actions:
        raise HTTPException(422, "действие отсутствует у агента")
    seen = {id} if id else set()
    dependency = body.depends_on
    while dependency:
        if dependency in seen:
            raise HTTPException(422, "цикл зависимостей")
        seen.add(dependency)
        parent = session.get(Task, dependency)
        if parent is None or parent.deleted_at or parent.agent_id != body.agent_id:
            raise HTTPException(422, "зависимость должна существовать на том же агенте")
        dependency = parent.depends_on
    if id and session.scalar(select(Task.id).where(Task.depends_on == id, Task.deleted_at.is_(None), Task.agent_id != body.agent_id)):
        raise HTTPException(422, "другие задачи зависят от агента этой задачи")


@router.get("")
def overview(task_id: str | None = None, principal: Principal = Depends(admin), session: Session = Depends(get_session)):
    agents = session.scalars(select(Agent).where(Agent.revoked.is_(False)).order_by(Agent.name)).all()
    tasks = session.scalars(select(Task).where(Task.deleted_at.is_(None)).order_by(Task.name)).all()
    runs = select(Run).order_by(Run.created_at.desc(), Run.id.desc()).limit(200)
    if task_id:
        runs = runs.where(Run.task_id == task_id)
    moment = now()
    return {"agents": [{"id": a.id, "name": a.name, "online": bool(a.last_seen_at and moment-a.last_seen_at < timedelta(seconds=90)),
                        "version": a.version, "last_seen_at": iso(a.last_seen_at), "actions": a.actions} for a in agents],
            "tasks": [task_out(session, t) for t in tasks], "runs": [run_out(r) for r in session.scalars(runs)]}


@router.post("/agents", status_code=201)
def create_agent(body: AgentInput, principal: Principal = Depends(admin), session: Session = Depends(mutation)):
    token, id = secrets.token_urlsafe(32), str(uuid4())
    session.add(Agent(id=id, name=body.name, token_hash=token_hash(token)))
    audit(session, principal.name, "agent.create", id)
    session.commit()
    return {"id": id, "token": token}


@router.delete("/agents/{id}", status_code=204)
def delete_agent(id: str, principal: Principal = Depends(admin), session: Session = Depends(mutation)):
    agent = session.get(Agent, id)
    if agent is None or agent.revoked:
        raise HTTPException(404, "агент не найден")
    if session.scalar(select(Task.id).where(Task.agent_id == id, Task.deleted_at.is_(None)).limit(1)):
        raise HTTPException(409, "у агента есть задачи")
    agent.revoked = True
    audit(session, principal.name, "agent.revoke", id)
    session.commit()


@router.post("/tasks", status_code=201)
def create_task(body: TaskInput, principal: Principal = Depends(admin), session: Session = Depends(mutation)):
    validate_task(session, body)
    task = Task(id=str(uuid4()), **body.model_dump())
    session.add(task)
    session.flush()
    audit(session, principal.name, "task.create", task.id)
    result = task_out(session, task)
    session.commit()
    return result


@router.put("/tasks/{id}")
def update_task(id: str, body: TaskUpdate, principal: Principal = Depends(admin), session: Session = Depends(mutation)):
    task = task_get(session, id)
    if task.revision != body.revision or active(session, id):
        raise HTTPException(409, "задача изменена или выполняется")
    if body.agent_id != task.agent_id:
        raise HTTPException(422, "смена агента запрещена: создайте новую задачу")
    validate_task(session, body, id)
    for key, value in body.model_dump(exclude={"revision"}).items():
        setattr(task, key, value)
    task.revision += 1
    audit(session, principal.name, "task.update", id)
    session.flush()
    result = task_out(session, task)
    session.commit()
    return result


@router.delete("/tasks/{id}", status_code=204)
def delete_task(id: str, revision: int = Query(ge=1), principal: Principal = Depends(admin), session: Session = Depends(mutation)):
    task = task_get(session, id)
    if task.revision != revision or active(session, id):
        raise HTTPException(409, "задача изменена или выполняется")
    if session.scalar(select(Task.id).where(Task.depends_on == id, Task.deleted_at.is_(None)).limit(1)):
        raise HTTPException(409, "есть зависимые задачи")
    task.deleted_at = now()
    task.revision += 1
    audit(session, principal.name, "task.delete", id)
    session.commit()


@router.post("/tasks/{id}/run", status_code=201)
def run_task(id: str, body: Empty, principal: Principal = Depends(admin), session: Session = Depends(mutation)):
    task = task_get(session, id)
    if active(session, id):
        raise HTTPException(409, "задача уже выполняется")
    run = Run(id=str(uuid4()), task_id=id, task_name=task.name, revision=task.revision, status="queued", trigger="manual",
              attempt=1, message=MESSAGES["queued"])
    session.add(run)
    audit(session, principal.name, "task.run", id)
    session.flush()
    result = run_out(run)
    session.commit()
    return result


@router.post("/tasks/{id}/stop")
def stop_task(id: str, body: Empty, principal: Principal = Depends(admin), session: Session = Depends(mutation)):
    task_get(session, id)
    runs = session.scalars(select(Run).where(Run.task_id == id, Run.status.in_(ACTIVE)).order_by(Run.status.desc())).all()
    if not runs:
        raise HTTPException(409, "задача не выполняется")
    for run in runs:
        run.cancel_requested = True
    run = runs[0]
    audit(session, principal.name, "task.stop", id)
    session.commit()
    return run_out(run)


def apply_report(session, agent, report):
    task = session.get(Task, report.task_id)
    if task is None or task.agent_id != agent.id:
        raise HTTPException(403, "задача недоступна агенту")
    run = session.get(Run, report.id)
    if run and (run.task_id != task.id or run.revision != report.revision or run.trigger != report.trigger):
        raise HTTPException(409, "конфликт идентификатора запуска")
    if report.revision > task.revision:
        raise HTTPException(409, "некорректная ревизия или попытка")
    if run and run.status in TERMINAL:
        if report.status in ACTIVE:
            return  # Delayed intermediate state cannot undo a terminal result.
        if run.status != report.status:
            raise HTTPException(409, "запуск уже завершен")
        return
    if run is None:
        if report.trigger != "schedule":
            raise HTTPException(409, "ручной запуск не запрошен сервером")
        if report.status == "queued":
            raise HTTPException(422, "плановый запуск должен начаться или завершиться")
        other = session.scalar(select(Run).where(Run.task_id == task.id, Run.status == "running"))
        if other and report.status in ACTIVE:
            raise HTTPException(409, "задача уже выполняется")
        run = Run(id=report.id, task_id=task.id, task_name=task.name, revision=report.revision, trigger=report.trigger)
    elif report.attempt < run.attempt or (run.status == "running" and report.status == "queued"):
        raise HTTPException(409, "состояние запуска устарело")
    if report.status == "running" and session.scalar(select(Run.id).where(
        Run.task_id == task.id, Run.status == "running", Run.id != report.id)):
        raise HTTPException(409, "задача уже выполняется")
    for key in ("status", "started_at", "finished_at", "exit_code", "attempt"):
        setattr(run, key, getattr(report, key))
    # Only predefined diagnostics are exposed; arbitrary runner output may contain credentials.
    run.message = DIAGNOSTICS.get((report.status, report.message), MESSAGES[report.status])
    session.add(run)
    session.flush()


def sync_agent(request: Request, session: Session = Depends(mutation)) -> Agent:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(401, "нужен токен агента планировщика")
    agent = session.scalar(select(Agent).where(Agent.token_hash == token_hash(header[7:].strip()), Agent.revoked.is_(False)))
    if agent is None:
        raise HTTPException(401, "неверный токен агента планировщика")
    return agent


@router.post("/sync")
def sync(body: SyncInput, agent: Agent = Depends(sync_agent), session: Session = Depends(mutation)):
    for report in body.runs:
        apply_report(session, agent, report)
    agent.last_seen_at, agent.version, agent.actions = now(), body.version, body.actions
    tasks = session.scalars(select(Task).where(Task.agent_id == agent.id, Task.deleted_at.is_(None))).all()
    active_runs = session.scalars(select(Run).join(Task, Run.task_id == Task.id).where(Task.agent_id == agent.id, Run.status.in_(ACTIVE))).all()
    running_tasks = {r.task_id for r in active_runs if r.status == "running"}
    result = {"agent_id": agent.id, "tasks": [config(t) for t in tasks],
              "requests": [{"id": r.id, "task_id": r.task_id, "revision": r.revision} for r in active_runs
                           if r.trigger == "manual" and r.status == "queued" and (r.cancel_requested or r.task_id not in running_tasks)],
              "cancel": [r.id for r in active_runs if r.cancel_requested]}
    session.commit()
    return result


def scheduler_stats(session: Session) -> dict:
    """Bounded query count for Prometheus; never emits task/agent names."""
    moment = now()
    total = session.scalar(select(func.count()).select_from(Task).where(Task.deleted_at.is_(None)))
    enabled = session.scalar(select(func.count()).select_from(Task).where(Task.deleted_at.is_(None), Task.enabled.is_(True)))
    running = session.scalar(select(func.count(func.distinct(Run.task_id))).join(Task, Run.task_id == Task.id).where(Task.deleted_at.is_(None), Run.status.in_(ACTIVE)))
    offline = session.scalar(select(func.count()).select_from(Agent).where(Agent.revoked.is_(False),
        (Agent.last_seen_at.is_(None)) | (Agent.last_seen_at <= moment-timedelta(seconds=90))))
    ranked = select(Run.task_id, Run.status, func.row_number().over(partition_by=Run.task_id,
        order_by=(Run.created_at.desc(), Run.id.desc())).label("position")).subquery()
    failed = session.scalar(select(func.count()).select_from(ranked).join(Task, ranked.c.task_id == Task.id).where(
        Task.deleted_at.is_(None), ranked.c.position == 1, ranked.c.status.in_(["failed", "timed_out"])))
    successes = select(func.max(Run.finished_at).label("finished")).join(Task, Run.task_id == Task.id).where(
        Task.deleted_at.is_(None), Run.status == "succeeded").group_by(Run.task_id).subquery()
    oldest = session.scalar(select(func.min(successes.c.finished)))
    return dict(total=total, enabled=enabled, running=running, failed=failed, offline=offline,
                oldest_success_age_seconds=max(0, (moment-oldest).total_seconds()) if oldest else None)
