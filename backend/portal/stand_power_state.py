"""Lifecycle action rules and operator-supplied observations for legacy stands."""
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from sqlalchemy import select

from .models import Job

POWER_FROM = {
    "start": ("stopped",),
    "pause": ("ready", "limited"),
    "stop": ("ready", "limited"),
    "resume": ("paused",),
}
POWER_ACTIONS = tuple(POWER_FROM)
PAUSE_ACTIONS = ("pause", "resume")
LEGACY_POWER_CAPABILITY = "stand-template-v1-power"
POWER_CAPABILITY = "stand-template-v1-power-v2"
POWER_UPGRADE_REQUIRED = "Запуск или остановка ожидают обновленного исполнителя стендов на этом хосте."
PAUSE_CAPABILITY = "stand-template-v1-pause"
OBSERVATION_TTL = timedelta(seconds=60)


def legacy_state(stand, *, now=None):
    """Return only a fresh, locally configured runtime observation, not a health guess."""
    if not stand.power_state_file:
        return None
    try:
        with Path(stand.power_state_file).open("rb") as source:
            raw = source.read(4097)
        if len(raw) > 4096:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("state") not in ("ready", "stopped", "paused"):
            return None
        observed = datetime.fromisoformat(data["observed_at"])
        age = (now or datetime.now(UTC)) - observed
        return data["state"] if timedelta(0) <= age <= OBSERVATION_TTL else None
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None


def latest_build_job(session, project, stand):
    return session.scalar(select(Job).where(Job.project == project, Job.target == stand,
        Job.kind == "stand-build").order_by(Job.id.desc()).limit(1))


def power_fields(session, job, *, build_job=None):
    spec = (job.spec or {}) if job else {}
    action = spec.get("action")
    current = job
    recovery_id = spec.get("recovery_job_id")
    if action == "start" and job.status == "done" and type(recovery_id) is int and recovery_id > job.id:
        latest = build_job or latest_build_job(session, job.project, job.target)
        if (latest and latest.id == recovery_id and latest.kind == "stand-build"
                and latest.project == job.project and latest.target == job.target):
            current = latest
    status = current.status if current else None
    message = current.message if current and status != "done" else None
    if current is not job:
        if status in ("queued", "running"):
            message = "Восстановление из исходной сборки."
        elif status == "failed":
            message = message or "Не удалось восстановить стенд после запуска."
        elif status == "cancelled":
            message = message or "Восстановление стенда отменено."
    return {"power_job_id": current.id if current else None, "power_status": status,
            "power_action": action, "power_message": message}


def latest_power_job(session, project, stand, kind):
    jobs = session.scalars(select(Job).where(Job.project == project,
        Job.target == stand, Job.kind == kind).order_by(Job.id.desc()))
    return next((job for job in jobs if (job.spec or {}).get("action") in POWER_ACTIONS), None)
