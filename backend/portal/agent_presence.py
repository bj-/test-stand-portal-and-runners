"""Read-only executor health, from authenticated polls and running job heartbeats."""
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select

from .auth import AGENT, now
from .models import ApiToken, InfrastructureSnapshot, Job
from .update_control import control_dir

FRESH = timedelta(seconds=45)
OFFLINE = timedelta(seconds=90)
VERSION = r"^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}$"
SLUG = r"^[a-z0-9][a-z0-9_-]{0,62}$"
logger = logging.getLogger(__name__)


class Monitor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
    id: str = Field(pattern=SLUG)
    name: str = Field(min_length=1, max_length=80)
    source: Literal["queue", "docker", "updater"] = "queue"
    token_name: str | None = Field(default=None, min_length=1, max_length=120)
    optional: bool = False
    capabilities: list[str] = Field(default_factory=list, max_length=64)
    container: str | None = None

    @model_validator(mode="after")
    def check_identity(self):
        if (self.source == "queue") != bool(self.token_name):
            raise ValueError("Only a queue worker must reference an agent credential")
        if self.source != "queue" and self.capabilities:
            raise ValueError("Only a queue worker can claim jobs")
        return self


def monitors():
    path = os.getenv("PORTAL_AGENT_MONITORS")
    folder = control_dir()
    if not path and not folder:
        return []
    file = Path(path) if path else folder / "agent-monitors.json"
    try:
        if file.stat().st_size > 65536:
            raise ValueError("oversized monitor configuration")
        rows = [Monitor.model_validate(item) for item in json.loads(file.read_text(encoding="utf-8"))]
        tokens = [row.token_name for row in rows if row.token_name]
        if len(set(tokens)) != len(tokens) or len({(row.host, row.id) for row in rows}) != len(rows):
            raise ValueError("duplicate monitor identity")
        return rows
    except FileNotFoundError:
        if path:
            logger.warning("Agent monitor configuration missing")
    except (OSError, TypeError, ValueError, ValidationError):
        # Never log the contents, including credential names or malformed input.
        logger.warning("Invalid agent monitor configuration")
    return []


def record_claim(session, token, capabilities, bound_host, version):
    """Called under the queue lock. Never use the caller's unverified host_id."""
    moment = now()
    caps = sorted({c for c in capabilities if 0 < len(c) <= 128})[:64]
    if (token.last_claim is None or moment - token.last_claim >= timedelta(seconds=10)
            or token.claim_capabilities != caps or token.claim_host != bound_host or token.agent_version != version):
        token.last_claim, token.claim_host = moment, bound_host
        token.claim_capabilities, token.agent_version = caps, version


def _updater():
    folder = control_dir()
    if folder:
        try:
            path = folder / "updater-heartbeat.json"
            if path.stat().st_size > 512:
                return None, None
            data = json.loads(path.read_text(encoding="utf-8"))
            stamp = datetime.fromisoformat(data["at"])
            version = data.get("version")
            if stamp.tzinfo and isinstance(version, str) and re.fullmatch(VERSION, version):
                return stamp.astimezone(UTC).replace(tzinfo=None), version
        except (KeyError, OSError, TypeError, ValueError, OverflowError):
            pass
    return None, None


def _state(moment, seen, busy, optional, container_running):
    age = moment - seen if seen else timedelta.max
    if timedelta(0) <= age <= FRESH:
        return "busy" if busy else "idle"
    if optional and not busy and not container_running:
        return "disabled"
    return "stale" if FRESH < age <= OFFLINE else "offline"


def _iso(value):
    return value.replace(tzinfo=UTC).isoformat() if value else None


def _automatic(token, host):
    # Do not expose credential names or let agents choose arbitrary public labels.
    uid = sha256(token.name.encode()).hexdigest()[:10]
    labels = {"stand-template-v1": "Управляемые стенды", "stand-host": "Управление стендами",
              "newman": "Newman", "pytest": "Pytest"}
    label = next((v for k, v in labels.items() if k in (token.claim_capabilities or ())), "Агент")
    return Monitor(host=host, id="worker-" + uid, name=f"{label} · {uid[:4]}", token_name=token.name)


def _collect(session, snapshots, queued, profiles):
    moment = now()
    tokens = {t.name: t for t in session.scalars(select(ApiToken).where(ApiToken.role == AGENT, ApiToken.active.is_(True)))}
    running = list(session.scalars(select(Job).where(Job.status == "running").order_by(Job.id)))
    configured = {m.token_name for m in profiles}
    hosts = set(snapshots) | {m.host for m in profiles}
    known = {(m.host, m.id) for m in profiles}
    for token in tokens.values():
        if not token.last_claim or token.name in configured:
            continue
        host = token.stand_host or (next(iter(hosts)) if len(hosts) == 1 else "unassigned")
        profile = _automatic(token, host)
        if (host, profile.id) not in known:
            profiles.append(profile)
    rows = []
    for profile in profiles:
        token = tokens.get(profile.token_name)
        snapshot = snapshots.get(profile.host)
        seen = version = bound_host = None
        caps = profile.capabilities
        work = [j for j in running if token and j.agent == token.name]
        if profile.source == "docker":
            seen = snapshot.received_at if snapshot else None
            version = (snapshot.last_attempt or {}).get("version") if snapshot else None
        elif profile.source == "updater":
            seen, version = _updater()
        elif token:
            # A configured host is for display only. Routing still requires the
            # real binding verified by /claim, including after a credential move.
            bound_host = token.stand_host if not token.last_claim or token.stand_host == token.claim_host else None
            if token.last_claim:
                caps = token.claim_capabilities or []
            seen = max((stamp for stamp in [token.last_claim, *(j.heartbeat for j in work)] if stamp), default=None)
            version = token.agent_version
        active_container = bool(profile.container and snapshot and snapshot.complete
            and moment - snapshot.received_at <= OFFLINE and any(
                r["kind"] == "container" and r["name"] == profile.container and r["state"] == "running"
                for r in (snapshot.last_success or {}).get("resources", ())))
        state = _state(moment, seen, bool(work), profile.optional, active_container)
        rows.append(dict(id=profile.id, name=profile.name, host=profile.host, state=state,
                         last_seen=_iso(seen), version=version, started_at=_iso(min(
                             (j.started for j in work if j.started), default=None)),
                         running_jobs=[j.id for j in work], waiting_jobs=[],
                         token_name=profile.token_name, capabilities=caps, bound_host=bound_host))
    reasons = {}
    if queued:
        from .agent_queue import evaluate_queue
        reasons = evaluate_queue(session, [r for r in rows if r["token_name"]], running, queued)
        for row in rows:
            if row["waiting_jobs"] and row["state"] in ("disabled", "offline", "stale"):
                row["state"] = "offline"
    return rows, reasons


def _queued(session):
    return list(session.scalars(select(Job).where(Job.status == "queued").order_by(Job.id)))


def wait_reasons(session):
    queued = _queued(session)
    if not queued:
        return {}
    snapshots = {r.host_id: r for r in session.scalars(select(InfrastructureSnapshot))}
    return _collect(session, snapshots, queued, monitors())[1]


def views(session, snapshots, *, details):
    rows, _ = _collect(session, snapshots, _queued(session), monitors())
    result = defaultdict(list)
    for row in rows:
        # Explicit projection for guest and admin; never export credentials or capabilities.
        item = {k: row[k] for k in ("id", "name", "state", "last_seen", "version")}
        item.update(running_count=len(row["running_jobs"]), waiting_count=len(row["waiting_jobs"]),
                    running_jobs=row["running_jobs"] if details else [],
                    waiting_jobs=row["waiting_jobs"] if details else [],
                    started_at=row["started_at"] if details else None)
        result[row["host"]].append(item)
    return result
