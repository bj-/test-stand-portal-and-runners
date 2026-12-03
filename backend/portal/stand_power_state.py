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
POWER_CAPABILITY = "stand-template-v1-power"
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


def power_fields(job):
    return {"power_job_id": job.id if job else None, "power_status": job.status if job else None,
            "power_action": (job.spec or {}).get("action") if job else None,
            "power_message": job.message if job else None}


def latest_power_job(session, project, stand, kind):
    jobs = session.scalars(select(Job).where(Job.project == project,
        Job.target == stand, Job.kind == kind).order_by(Job.id.desc()))
    return next((job for job in jobs if (job.spec or {}).get("action") in POWER_ACTIONS), None)
