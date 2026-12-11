"""Storage and trusted stand lookups for user-owned project script environments."""
import json
import math
import re

from fastapi import HTTPException
from sqlalchemy import and_, exists, or_, select

from .auth import Principal, now
from .models import Job, ProjectScriptEnvironment, StandBuild, StandInstance
from .permissions import ADMIN, RUN_DESTRUCTIVE, TESTER

ENVIRONMENT_BYTES = 64 * 1024
DATA_BYTES = 32 * 1024
MAX_PROFILES = 32
PROFILE_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")


def validate_data(value: object) -> dict:
    """Reject unsupported/deep JSON and unicode that PostgreSQL JSONB cannot store."""
    def check(item, depth=0):
        if depth > 16:
            raise ValueError()
        if isinstance(item, dict):
            for key, value in item.items():
                check(key, depth + 1)
                check(value, depth + 1)
        elif isinstance(item, list):
            for value in item:
                check(value, depth + 1)
        elif isinstance(item, str):
            if "\0" in item:
                raise ValueError()
            item.encode("utf-8")
        elif type(item) is int:
            if not -(2**53 - 1) <= item <= 2**53 - 1:
                raise ValueError()
        elif type(item) is float:
            if not math.isfinite(item):
                raise ValueError()
        elif item is not None and type(item) is not bool:
            raise ValueError()

    try:
        if not isinstance(value, dict):
            raise ValueError()
        check(value)
        if len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()) > DATA_BYTES:
            raise ValueError()
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(422, "нужен объект JSON до 32 КБ без неподдерживаемых значений") from None
    return value


def profile_query(code: str, script: str, principal: Principal):
    return select(ProjectScriptEnvironment).where(ProjectScriptEnvironment.project == code,
                                                  ProjectScriptEnvironment.script == script,
                                                  ProjectScriptEnvironment.owner_login == principal.name)


def own_profile(session, code: str, script: str, principal: Principal, identifier: str) -> ProjectScriptEnvironment:
    if not principal.is_browser:
        raise HTTPException(403, "нужна браузерная сессия пользователя")
    row = (session.scalar(profile_query(code, script, principal).where(ProjectScriptEnvironment.id == identifier))
           if PROFILE_ID.fullmatch(identifier) else None)
    if row is None:
        raise HTTPException(404, "окружение не найдено")
    return row


def ready_stands(session, code: str, stand_id: str | None = None):
    """Use only bindings from the current successful deployment, never profile data."""
    pending = exists(select(Job.id).where(
        Job.project == code,
        Job.target == StandInstance.id,
        Job.kind.in_(("stand-build", "stand-control", "stand-delete")),
        Job.status.in_(("queued", "running")),
    )).correlate(StandInstance)
    query = select(StandInstance, StandBuild).join(StandBuild, and_(StandBuild.id == StandInstance.deployed_build_id,
        StandBuild.stand_id == StandInstance.id, StandBuild.project == StandInstance.project)).where(
        StandInstance.project == code, StandInstance.deleted_at.is_(None), StandInstance.paused.is_(False),
        StandInstance.status.in_(("ready", "limited")), or_(StandInstance.expires.is_(None), StandInstance.expires > now()),
        StandBuild.status == "done", ~pending,
    )
    if stand_id is not None:
        query = query.where(StandInstance.id == stand_id)
    return {stand.id: (stand, (build.result or {}).get("output_bindings") or {})
            for stand, build in session.execute(query.order_by(StandInstance.name, StandInstance.id))}


def can_destroy(principal: Principal, stand: StandInstance | None) -> bool:
    return (principal.role == ADMIN
            or (principal.role == TESTER and principal.permits(RUN_DESTRUCTIVE))
            or (stand is not None and principal.is_browser and stand.owner_login == principal.name))


def public_profile(row: ProjectScriptEnvironment) -> dict:
    return {"id": row.id, "title": row.title, "stand_id": row.stand_id,
            "target_urls": row.settings["target_urls"], "data": row.settings["data"]}
