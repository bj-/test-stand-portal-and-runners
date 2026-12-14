"""Read-only infrastructure views from host-bound agent observations."""
import hmac
import os
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import agent_presence
from .auth import ADMIN, AGENT, READERS, Principal, now, require, require_read
from .db import get_session
from .jobs import _claim_lock
from .managed_stands import Input
from .models import (ApiToken, InfrastructureBinding, InfrastructureResourceOwner,
                     InfrastructureSnapshot, StandBuild, StandInstance)
from .stand_catalog import CatalogError, load_hosts
from .stand_execution import bound_agent
from .test_data import DataRoute

MAX_PAYLOAD = 4 * 1024 * 1024
FRESH_FOR = timedelta(seconds=90)
BUILD_CACHE_FRESH_FOR = timedelta(minutes=10)
Bytes = Annotated[int, Field(ge=0, le=2**63 - 1)]
Percentage = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Name = Annotated[str, Field(min_length=1, max_length=512)]
HOST_METRICS = ("cpu_percent", "memory_used_bytes", "memory_total_bytes", "disk_free_bytes", "disk_total_bytes")
BUILD_CACHE_METRICS = ("build_cache_bytes", "build_cache_reclaimable_bytes")


class InfrastructureRoute(DataRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request):
            if request.method == "POST":
                chunks, size = [], 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_PAYLOAD:
                        raise HTTPException(413, "снимок превышает 4 MiB")
                    chunks.append(chunk)
                request._body = b"".join(chunks)
            return await handler(request)

        return bounded


router = APIRouter(prefix="/api", route_class=InfrastructureRoute)


class ResourceIn(Input):
    kind: Literal["container", "volume", "network", "image"]
    name: Name
    id: Name
    compose_project: Name | None = None
    service: Name | None = None
    state: Name | None = None
    health: Name | None = None
    image: Name | None = None
    size_bytes: Bytes | None = None
    in_use: bool | None = None
    cpu_percent: Percentage | None = None
    memory_used_bytes: Bytes | None = None


class BindingIn(Input):
    stand_id: str = Field(min_length=1, max_length=128)
    compose_project: Name
    build_id: str | None = Field(default=None, min_length=1, max_length=128)


class SnapshotIn(Input):
    version: str | None = Field(default=None, max_length=32, pattern=agent_presence.VERSION)
    host_id: str = Field(min_length=1, max_length=128)
    observed_at: str = Field(min_length=1, max_length=64)
    complete: bool
    cpu_percent: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)] | None = None
    memory_used_bytes: Bytes | None = None
    memory_total_bytes: Bytes | None = None
    disk_free_bytes: Bytes | None = None
    disk_total_bytes: Bytes | None = None
    build_cache_bytes: Bytes | None = None
    build_cache_reclaimable_bytes: Bytes | None = None
    build_cache_observed_at: str | None = Field(default=None, min_length=1, max_length=64)
    resources: list[ResourceIn] = Field(max_length=10000)
    bindings: list[BindingIn] = Field(default_factory=list, max_length=2000)

    @field_validator("observed_at", "build_cache_observed_at")
    @classmethod
    def utc_time(cls, value):
        if value is None:
            return None
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None or moment.utcoffset() != timedelta(0):
            raise ValueError("нужно время UTC с часовым поясом")
        return moment.isoformat()

    @model_validator(mode="after")
    def consistency(self):
        if self.memory_used_bytes is not None and self.memory_total_bytes is not None:
            if self.memory_used_bytes > self.memory_total_bytes:
                raise ValueError("занятая память превышает общую")
        if self.disk_free_bytes is not None and self.disk_total_bytes is not None:
            if self.disk_free_bytes > self.disk_total_bytes:
                raise ValueError("свободное место превышает объем диска")
        if any(getattr(self, key) is not None for key in BUILD_CACHE_METRICS) and self.build_cache_observed_at is None:
            raise ValueError("для размера кеша нужно время измерения UTC")
        if self.build_cache_bytes is not None and self.build_cache_reclaimable_bytes is not None:
            if self.build_cache_reclaimable_bytes > self.build_cache_bytes:
                raise ValueError("освобождаемый кеш превышает общий объем кеша")
        identities = [(r.kind, r.id) for r in self.resources]
        if len(identities) != len(set(identities)):
            raise ValueError("повтор ID ресурса")
        projects = [b.compose_project for b in self.bindings]
        if len(projects) != len(set(projects)):
            raise ValueError("повтор проекта Compose")
        return self


def _bindings(session, body, observed):
    rows = session.scalars(select(InfrastructureBinding).where(
        InfrastructureBinding.host_id == body.host_id, InfrastructureBinding.valid_until.is_(None))).all()
    current = {row.compose_project: row for row in rows}
    for item in body.bindings:
        stand = session.get(StandInstance, item.stand_id)
        if stand is None:
            # Local agent metadata can contain stands from a previous installation.
            previous = current.pop(item.compose_project, None)
            if previous:
                previous.valid_until = observed
            continue
        if stand.target_host != body.host_id:
            raise HTTPException(403, "стенд привязан к другому хосту")
        build_id = item.build_id or stand.deployed_build_id
        if build_id:
            build = session.get(StandBuild, build_id)
            if build is None or build.stand_id != stand.id or build.project != stand.project:
                raise HTTPException(422, "сборка не принадлежит стенду")
        previous = current.get(item.compose_project)
        if previous and (previous.stand_id, previous.build_id) == (item.stand_id, build_id):
            continue
        if previous:
            previous.valid_until = observed
        row = InfrastructureBinding(host_id=body.host_id, compose_project=item.compose_project,
            stand_id=item.stand_id, build_id=build_id, valid_from=observed)
        session.add(row)
        current[item.compose_project] = row
    session.flush()
    return current


@router.post("/agent/infrastructure", status_code=204)
def ingest(body: SnapshotIn, principal: Principal = Depends(require(AGENT)), session: Session = Depends(get_session)):
    _claim_lock(session)
    token = bound_agent(session, principal)
    if token is None or token.stand_host != body.host_id:
        raise HTTPException(403, "агент не привязан к хосту снимка")
    observed = datetime.fromisoformat(body.observed_at).replace(tzinfo=None)
    received = now()
    if observed > received + timedelta(seconds=30):
        raise HTTPException(422, "время снимка в будущем")
    cache_observed = (datetime.fromisoformat(body.build_cache_observed_at).replace(tzinfo=None)
                      if body.build_cache_observed_at else None)
    if cache_observed and cache_observed > received + timedelta(seconds=30):
        raise HTTPException(422, "время измерения кеша в будущем")
    row = session.get(InfrastructureSnapshot, body.host_id)
    if row and observed < row.attempted_at:
        raise HTTPException(409, "снимок старше последней попытки")
    if row and observed == row.attempted_at:
        return
    try:
        current = _bindings(session, body, observed)
        owners = { (r.kind, r.resource_id): r for r in session.scalars(select(InfrastructureResourceOwner).where(
            InfrastructureResourceOwner.host_id == body.host_id)) }
        prior_bindings = {r.id: r for r in session.scalars(select(InfrastructureBinding).where(
            InfrastructureBinding.host_id == body.host_id))}
        resources = []
        for resource in body.resources:
            stored = resource.model_dump()
            # Only containers expose runtime consumption.
            if resource.kind != "container":
                stored.update(cpu_percent=None, memory_used_bytes=None)
            key = (resource.kind, resource.id)
            owner = owners.get(key)
            binding = current.get(resource.compose_project)
            ambiguous_volume = False
            if owner and resource.kind == "volume":
                previous = prior_bindings[owner.binding_id]
                if previous.compose_project != resource.compose_project:
                    # Volume IDs are names. Changed immutable Compose labels imply recreation.
                    if binding:
                        owner.binding_id = binding.id
                    else:
                        owner = None
                elif binding and previous.stand_id != binding.stand_id:
                    # With a reused name and identical labels Docker gives no creation identity.
                    ambiguous_volume = True
            if owner is None and binding is not None:
                owner = InfrastructureResourceOwner(host_id=body.host_id, kind=resource.kind,
                    resource_id=resource.id, binding_id=binding.id)
                session.add(owner)
            stored["binding_id"] = owner.binding_id if owner and not ambiguous_volume else None
            resources.append(stored)
        if body.complete:
            present = {(resource.kind, resource.id) for resource in body.resources}
            for key, owner in owners.items():
                if key not in present:
                    # A full scan proves disappearance. A later volume with the same name is a new identity.
                    session.delete(owner)
        payload = {**body.model_dump(exclude={"bindings", "resources"}), "resources": resources}
        if row is None:
            row = InfrastructureSnapshot(host_id=body.host_id)
            session.add(row)
        if cache_observed:
            previous_cache = row.build_cache or {}
            previous_observed = previous_cache.get("build_cache_observed_at")
            if previous_observed is None or cache_observed >= datetime.fromisoformat(previous_observed).replace(tzinfo=None):
                row.build_cache = {key: getattr(body, key) for key in (*BUILD_CACHE_METRICS, "build_cache_observed_at")}
        row.attempted_at, row.received_at, row.complete = observed, received, body.complete
        row.last_attempt = payload
        if body.complete:
            row.last_success = payload
        # Only a real /claim can confirm the stand executor is available.
        session.commit()
    except Exception:
        session.rollback()
        raise


def _grafana_url():
    value = os.environ.get("PORTAL_GRAFANA_URL", "").strip().rstrip("/")
    try:
        parts = urlsplit(value)
        path = unquote(parts.path)
        if (parts.scheme in ("http", "https") and parts.hostname and not parts.username and not parts.password
                and not parts.query and not parts.fragment and parts.port != 0 and value.isprintable()
                and (not path or path.startswith("/")) and "\\" not in path and "//" not in path
                and path.isprintable() and all(part not in (".", "..") for part in path.split("/"))):
            return value
    except ValueError:
        pass
    return None


def _classify(resource, bindings, stands, observed):
    result = {key: value for key, value in resource.items() if key != "binding_id"}
    result.update(stand_id=None, stand_name=None, project=None, classification="unknown", reason="Владелец неизвестен")
    binding = bindings.get(resource.get("binding_id"))
    stand = stands.get(binding.stand_id) if binding else None
    if stand is None:
        return result
    result.update(stand_id=stand.id, stand_name=stand.name, project=stand.project,
                  classification="normal", reason=None)
    # A newer lifecycle result cannot be presented as a fact about an older observation.
    if stand.deleted_at is not None and stand.deleted_at <= observed:
        result.update(classification="candidate", reason="Ресурс остался после удаления стенда")
    elif stand.status == "stopped" and stand.updated <= observed and resource["kind"] == "container":
        if resource.get("state") in ("running", "restarting", "paused"):
            result.update(classification="mismatch", reason="Контейнер работает после остановки стенда")
    elif stand.paused and stand.updated <= observed and resource["kind"] == "container":
        if resource.get("state") in ("running", "restarting"):
            result.update(classification="mismatch", reason="Контейнер работает во время паузы стенда")
    return result


def host_views(session, *, details=False):
    snapshots = {row.host_id: row for row in session.scalars(select(InfrastructureSnapshot))}
    agent_hosts = agent_presence.views(session, snapshots, details=details)
    if not details and not snapshots and not agent_hosts and not _grafana_url():
        return []
    stands = {row.id: row for row in session.scalars(select(StandInstance))}
    bindings = {row.id: row for row in session.scalars(select(InfrastructureBinding))}
    hosts = set(snapshots) | set(agent_hosts) | {s.target_host for s in stands.values()}
    hosts.update(session.scalars(select(ApiToken.stand_host).where(ApiToken.role == AGENT,
        ApiToken.active.is_(True), ApiToken.stand_host.is_not(None))))
    try:
        hosts.update(load_hosts())
    except CatalogError:
        # An unavailable optional catalogue must not hide already observed hosts.
        pass
    result = []
    for host in sorted(hosts):
        snapshot = snapshots.get(host)
        payload = (snapshot.last_success or snapshot.last_attempt) if snapshot else None
        observed = datetime.fromisoformat(payload["observed_at"]).replace(tzinfo=None) if payload else None
        complete = bool(snapshot and snapshot.complete)
        stale = not complete or observed is None or not timedelta(0) <= now() - observed <= FRESH_FOR
        resources = [_classify(r, bindings, stands, observed) for r in payload["resources"]] if payload else []
        candidates = [r for r in resources if r["classification"] in ("candidate", "mismatch")]
        count = len(candidates) if snapshot and snapshot.last_success else None
        # Image sizes include shared layers, and in-use or unknown objects are not safely reclaimable.
        known_sizes = all(r["kind"] != "image" and r.get("in_use") is False and r.get("size_bytes") is not None
                          for r in candidates)
        reclaimable = sum(r["size_bytes"] for r in candidates) if count is not None and known_sizes else None
        item = {"host_id": host, "observed_at": payload["observed_at"] if payload else None,
                "stale": stale, "complete": complete, "candidate_count": count, "reclaimable_bytes": reclaimable,
                **{key: payload.get(key) if payload else None for key in HOST_METRICS}}
        cache = (snapshot.build_cache or {}) if snapshot else {}
        cache_time = cache.get("build_cache_observed_at")
        cache_observed = datetime.fromisoformat(cache_time).replace(tzinfo=None) if cache_time else None
        cache_fresh = cache_observed is not None and timedelta(0) <= now() - cache_observed <= BUILD_CACHE_FRESH_FOR
        item.update(build_cache_observed_at=cache_time,
                    **{key: cache.get(key) if cache_fresh else None for key in BUILD_CACHE_METRICS})
        item["agents"] = agent_hosts.get(host, [])
        if details:
            item["resources"] = resources
        result.append(item)
    return result


@router.get("/infrastructure/summary", dependencies=[Depends(require_read(*READERS))])
def summary(session: Session = Depends(get_session)):
    return {"grafana_url": _grafana_url(), "hosts": host_views(session)}


@router.get("/infrastructure", dependencies=[Depends(require(ADMIN))])
def infrastructure(session: Session = Depends(get_session)):
    return {"grafana_url": _grafana_url(), "hosts": host_views(session, details=True)}


def _labels(**labels):
    def escape(value):
        return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
    return "{" + ",".join(f'{key}="{escape(value)}"' for key, value in labels.items()) + "}"


@router.get("/infrastructure/metrics", response_class=PlainTextResponse)
def metrics(request: Request, session: Session = Depends(get_session)):
    secret = os.environ.get("PORTAL_METRICS_TOKEN", "")
    header = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(header.encode(), ("Bearer " + secret).encode()):
        raise HTTPException(403, "доступ к метрикам запрещен")
    series = {"portal_host_" + key: [] for key in HOST_METRICS}
    series.update({name: [] for name in ("portal_docker_candidates", "portal_docker_reclaimable_bytes",
        "portal_host_snapshot_timestamp_seconds", "portal_host_snapshot_complete",
        "portal_container_cpu_percent", "portal_container_memory_used_bytes")})
    series.update({"portal_docker_" + key: [] for key in BUILD_CACHE_METRICS})
    series["portal_agent_up"] = []
    # The scheduler belongs to this Portal installation, including remote executors.
    # Never export task names, identifiers, command lines or executor labels.
    from .scheduler import scheduler_stats
    for key, value in scheduler_stats(session).items():
        if value is not None:
            series["portal_scheduler_" + key] = ['{host="portal"} ' + str(value)]
    for host in host_views(session, details=True):
        labels = _labels(host=host["host_id"])
        for agent in host["agents"]:
            if agent["state"] != "disabled":
                identity = _labels(host=host["host_id"], agent=agent["id"])
                series["portal_agent_up"].append(f'{identity} {int(agent["state"] in ("idle", "busy"))}')
        series["portal_host_snapshot_complete"].append(f'{labels} {int(host["complete"] and not host["stale"])}')
        if host["observed_at"]:
            timestamp = datetime.fromisoformat(host["observed_at"]).timestamp()
            series["portal_host_snapshot_timestamp_seconds"].append(f"{labels} {timestamp}")
        for key in BUILD_CACHE_METRICS:
            if host[key] is not None:
                series["portal_docker_" + key].append(f"{labels} {host[key]}")
        if host["stale"]:
            continue
        for key in HOST_METRICS:
            if host[key] is not None:
                series["portal_host_" + key].append(f"{labels} {host[key]}")
        for key, name in (("candidate_count", "portal_docker_candidates"), ("reclaimable_bytes", "portal_docker_reclaimable_bytes")):
            if host[key] is not None:
                series[name].append(f"{labels} {host[key]}")
        for resource in host["resources"]:
            if resource["kind"] == "container":
                container_labels = _labels(host=host["host_id"], container=resource["id"],
                    compose_project=resource.get("compose_project") or "", stand_id=resource.get("stand_id") or "")
                for key in ("cpu_percent", "memory_used_bytes"):
                    if resource.get(key) is not None:
                        series["portal_container_" + key].append(f"{container_labels} {resource[key]}")
    text = "\n".join(line for name, samples in series.items() for line in
                     [f"# TYPE {name} gauge", *(name + sample for sample in samples)]) + "\n"
    return PlainTextResponse(text, media_type="text/plain; version=0.0.4; charset=utf-8")
