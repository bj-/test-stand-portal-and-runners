"""Opt-in host gateway. Only the regular stand executor may operate the stack."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auth import ADMIN, TESTER, Principal, now, require
from .db import get_session
from .models import Job, StandEnergy
from .stand_power_state import OBSERVATION_TTL, latest_power_job, legacy_state
from .stands import _busy, _project, _stand, ensure_project

router = APIRouter(prefix="/api/projects/{code}/stands/{name}/energy")
PENDING = ("queued", "running")
TTL = timedelta(seconds=40)


class Settings(BaseModel):
    action: Literal["save", "hold", "release", "sleep"] = "save"
    enabled: bool = False
    minutes: int = Field(default=60, ge=1, le=10080)
    wake_http: bool = True
    wake_run: bool = True


class Pulse(BaseModel):
    active: bool = False
    touched: bool = False
    wake: bool = False


def supported(stand):
    return (stand.source == "yaml" and stand.power_state_file and stand.workdir
            and {"start", "stop"} <= stand.commands.keys() and stand.sleep_key_sha256)


def _context(session, code, name):
    from .jobs import _claim_lock
    from .managed_stands import _mutation_lock

    project = _project(session, code)
    stand = _stand(project, name)
    if project.owner or not supported(stand):
        raise HTTPException(404, "Шлюз сна не подключен")
    _mutation_lock(session)
    _claim_lock(session)
    row = session.get(StandEnergy, (code, name))
    if not row:
        row = StandEnergy(project=code, stand=name, activity=now())
        session.add(row)
        session.flush()
    return project, stand, row


def phase(state, job):
    if job and (job.spec or {}).get("energy"):
        if job.status in PENDING:
            return "waking" if job.spec["action"] == "start" else "sleeping"
        if job.status == "done" and job.spec["action"] == "stop" and state == "stopped":
            return "asleep"
        if job.status == "failed" and (state != "ready" or job.spec["action"] == "start"):
            return "error"
    return state or "unknown"


def _power(session, project, stand, action, after=None):
    ensure_project(session, project)
    title = "Пробуждение" if action == "start" else "Сон"
    job = Job(project=project.code, kind="stand", target=stand.name, title=f"{title} · {stand.title}",
              created_by="stand-energy", created=now(), status="queued",
              spec=dict(project=project.code, stand=stand.name, action=action, workdir=stand.workdir,
                        command=stand.commands[action], env={}, lock=True, requested_by="stand-energy",
                        energy=True, after_sleep=after))
    session.add(job)
    session.flush()
    return job


def before_run(session, project, stand, power):
    """Caller holds queue locks. Enqueue start before the first run, including during shutdown."""
    owner = _project(session, project.owner) if project.owner else project
    target = _stand(owner, stand.name)
    row = session.get(StandEnergy, (owner.code, stand.name))
    status = phase(legacy_state(stand), power)
    if status == "waking":
        return True
    if status in ("asleep", "sleeping") and row and row.wake_run and supported(target):
        _power(session, owner, target, "start", power.id)
        return True
    return False


def dependency(session, job, stand, project):
    """Return waiting/failed or None, before the ordinary claim state checks."""
    spec = job.spec
    if job.kind == "run":
        power = latest_power_job(session, project.owner or project.code, stand.name, "stand")
        if power and power.spec.get("energy"):
            if power.status in PENDING:
                return "waiting"
            if power.spec["action"] == "start" and power.status != "done":
                return "failed"
        state = legacy_state(stand)
        # Keep the same job while the host refreshes its observation. A fresh
        # positive observation is still mandatory. Never infer ready from a run.
        stamp = spec.get("_missing_observation")
        if state is None:
            instant = now()
            if stamp is None:
                job.spec = {**spec, "_missing_observation": instant.isoformat()}
                job.message = "Ожидает свежих сведений о состоянии стенда"
                return "waiting"
            try:
                elapsed = instant - datetime.fromisoformat(stamp)
            except (ValueError, TypeError, OverflowError):
                return "failed"
            if timedelta(0) <= elapsed < OBSERVATION_TTL:
                return "waiting"
        if stamp is not None:
            job.spec = {k: v for k, v in spec.items() if k != "_missing_observation"}
        if state != "ready":
            return "failed"
    elif spec.get("energy"):
        if spec["action"] == "stop":
            if now() - job.created > TTL or not supported(stand):
                return "failed"
        elif spec.get("after_sleep"):
            stop = session.get(Job, spec["after_sleep"])
            if stop and stop.status in PENDING:
                return "waiting"
            if not stop or stop.status != "done" or not supported(stand):
                return "failed"
    return None


def _last(session, project, stand, row):
    # Include even short jobs that start and finish between two gateway pulses.
    finished = session.scalar(select(func.max(Job.finished)).where(
        Job.project.in_(project.history_codes), Job.finished > row.activity,
        ((Job.kind == "run") & (Job.spec["stand"].as_string() == stand.name))
        | ((Job.kind == "stand") & (Job.target == stand.name) & Job.spec["lock"].as_boolean())))
    return finished or row.activity


def _online(row):
    return bool(row.heartbeat and now() - row.heartbeat < TTL)


def describe(session, project, stand, state, power, principal, busy):
    if not supported(stand):
        return None
    row = session.get(StandEnergy, (project.code, stand.name))
    if not row:
        return None
    last = _last(session, project, stand, row)
    current = phase(state, power)
    due = max(last + timedelta(minutes=row.minutes), row.pinned or last)
    connected = _online(row) and row.connected
    return dict(enabled=row.enabled, minutes=row.minutes, wake_http=row.wake_http, wake_run=row.wake_run,
                active=busy or connected, online=_online(row), phase=current,
                can_edit=not principal.is_guest and principal.role in (ADMIN, TESTER),
                activity=last.replace(tzinfo=UTC), pinned=row.pinned and row.pinned.replace(tzinfo=UTC),
                requested=bool(row.requested and now() - row.requested < TTL),
                due=due.replace(tzinfo=UTC) if row.enabled and current == "ready" and not busy
                and not connected and _online(row) else None)


@router.put("")
def configure(code: str, name: str, data: Settings, principal: Principal = Depends(require(ADMIN, TESTER)),
              session: Session = Depends(get_session)):
    project, stand, row = _context(session, code, name)
    row.requested = None
    if data.action == "sleep":
        if (not _online(row) or row.connected or legacy_state(stand) != "ready"
                or _busy(session, project, stand, include_waiting=True)):
            raise HTTPException(409, "Шлюз недоступен, стенд занят или выключен")
        row.requested = now()
    elif data.action == "hold":
        row.pinned = now() + timedelta(hours=2)
    elif data.action == "release":
        row.pinned = None
    else:
        row.enabled, row.minutes = data.enabled, data.minutes
        row.wake_http, row.wake_run = data.wake_http, data.wake_run
        row.activity = now()
    session.commit()
    return {"ok": True}


@router.post("/pulse")
def pulse(code: str, name: str, data: Pulse, x_stand_key: str = Header(default=""),
          session: Session = Depends(get_session)):
    from .update_control import maintenance_active

    if len(x_stand_key) < 32:
        raise HTTPException(403)
    target = _stand(_project(session, code), name)
    if not compare_digest(sha256(x_stand_key.encode()).hexdigest(), target.sleep_key_sha256):
        raise HTTPException(403)
    project, stand, row = _context(session, code, name)
    job = latest_power_job(session, code, name, "stand")
    state = legacy_state(stand)
    current = phase(state, job)
    busy = _busy(session, project, stand, include_waiting=True)
    stamp = now()
    if busy or data.active or data.touched or data.wake or row.connected or not _online(row):
        row.activity = stamp
    row.heartbeat, row.connected = stamp, data.active
    requested = row.requested and stamp - row.requested < TTL
    row.requested = None
    if not maintenance_active():
        if current == "asleep" and data.wake and row.wake_http and not busy:
            job = _power(session, project, stand, "start", job.id)
        elif (current == "ready" and not busy and not data.active and not data.touched and not data.wake
              and (requested or (row.enabled and (not row.pinned or stamp >= row.pinned)
                                 and stamp - _last(session, project, stand, row) >= timedelta(minutes=row.minutes)))):
            job = _power(session, project, stand, "stop")
    result = dict(phase=phase(state, job), wake_http=row.wake_http)
    session.commit()
    return result
