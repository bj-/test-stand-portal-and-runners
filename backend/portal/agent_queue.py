"""Read-only explanations of the existing job matching and lock rules.

This projection never claims jobs, expires leases, or persists status/messages.
Returned text is safe for a job reader: no other job IDs, owners or agent names.
"""
from fastapi import HTTPException
from sqlalchemy import select

from .models import StandInstance
from .registry import RegistryError, load_registry
from .stand_contract import DATA_CAPABILITY, INPUTS_CAPABILITY
from .stand_power_state import (LEGACY_POWER_CAPABILITY, POWER_ACTIONS, POWER_CAPABILITY,
                                POWER_FROM, legacy_state)
from .stands import lock_key, locks
from .update_control import maintenance_active

WORKSPACE_JOBS = {"stand-build", "stand-delete", "stand-control"}
HEALTHY = {"idle", "busy"}
MAINTENANCE = "Выдача заданий приостановлена на время обновления портала."
CONFIGURATION = "Ожидает доступной конфигурации проекта."
RUNNING_LOCK = "Ожидает завершения другой операции на этом стенде."
QUEUE_ORDER = "Ожидает предыдущего задания в очереди этого стенда."
NO_AGENT = "Нет подходящего агента. Подключите исполнителя с нужными возможностями."
NO_HOST_AGENT = "Нет подходящего агента на целевом хосте. Проверьте привязку и возможности исполнителя."
OFFLINE = "Подходящий агент недоступен. Ожидает его подключения."
DISABLED = "Подходящий агент отключен. Ожидает включения исполнителя."
STALE = "Агент давно не подтверждал подключение. Ожидает свежего запроса исполнителя."
BUSY = "Подходящий агент занят. Ожидает освобождения исполнителя."
POLL = "Ожидает следующего запроса свободного агента."
UPGRADE = "Для задания нужно обновить возможности исполнителя стендов."


def _requirements(project, job):
    from .jobs import MANAGED_PYTEST_CAPABILITY, MANAGED_RUN_CAPABILITY, required_capability

    spec = job.spec or {}
    required = {required_capability(project, job)}
    if spec.get("tests_commit"):
        required.add("test-revision-v1")
    host = spec.get("target_host") if job.kind in WORKSPACE_JOBS else None
    target = spec.get("stand_target") if job.kind == "run" else None
    if target:
        host = target.get("host_id")
        required.add(MANAGED_PYTEST_CAPABILITY if spec.get("runner") == "pytest" else MANAGED_RUN_CAPABILITY)
    if job.kind == "stand-build":
        template = spec.get("template") or {}
        if "backup_restore" in template or any("source_path" in c for c in template.get("components", ())):
            required.add(INPUTS_CAPABILITY)
        if (spec.get("test_data") or {}).get("entries"):
            required.add(DATA_CAPABILITY)
    return required, host


def _matches(agent, required, host):
    return (required <= set(agent.get("capabilities") or [])
            and (host is None or agent.get("bound_host") == host))


def _configuration_reason(project, job, instances, deleting, active):
    """Mirror preflight checks that claim performs, without applying their failures."""
    from .jobs import _run_stand

    spec = job.spec or {}
    if job.kind in WORKSPACE_JOBS:
        instance = instances.get(job.target)
        if (instance is None or instance.project != job.project or instance.deleted_at is not None
                or not spec.get("target_host") or instance.target_host != spec.get("target_host")):
            return "Управляемый стенд недоступен. Проверьте его состояние и целевой хост."
        if job.kind == "stand-control":
            if (job.project, job.target) in deleting:
                return "Стенд ожидает удаления; управление недоступно."
            if spec.get("stand") != instance.id or spec.get("project") != instance.project:
                return "Параметры операции не соответствуют стенду."
            if spec.get("action") in POWER_ACTIONS and (
                    ("paused" if instance.paused else instance.status) != spec.get("expected_status")
                    or instance.deployed_build_id != spec.get("expected_build_id")):
                return "Состояние стенда изменилось после постановки задания."
    if project is None:
        return CONFIGURATION
    target = spec.get("stand_target") if job.kind == "run" else None
    if target:
        try:
            stand = _run_stand(project, job.target, target.get("binding"))
        except HTTPException:
            return "Стенд или опубликованная цель пока не готовы к прогону."
        if not target.get("host_id") or stand.target_host != target.get("host_id"):
            return "Целевой хост прогона не соответствует стенду."
        if (job.project, stand.name) in deleting:
            return "Стенд ожидает удаления; прогон недоступен."
    else:
        if job.kind == "run" and job.target not in project.environments:
            return "Окружение больше не разрешено для запуска. Проверьте настройки проекта."
        stand = next((s for s in project.stands if s.name == job.target), None) if job.kind == "stand" else next(
            (s for s in project.stands if job.target in s.environments), None)
        if job.kind not in WORKSPACE_JOBS and (
                stand is not None and stand.source == "database"
                or any(s.source == "database" and s.name == spec.get("stand") for s in project.stands)):
            return "Для управляемого стенда требуется задание с привязкой к его хосту."
        if job.kind == "stand" and stand is None:
            return "Конфигурация стенда недоступна. Проверьте настройки проекта."
        if stand is not None and stand.power_state_file and (job.kind == "run" or job.kind == "stand" and locks(job)):
            state = legacy_state(stand)
            action = spec.get("action") if job.kind == "stand" else None
            unavailable = (state not in POWER_FROM[action] if action in POWER_ACTIONS
                           else state == "paused" or job.kind == "run" and state == "stopped")
            if unavailable:
                return "Состояние стенда пока не позволяет выполнить задание."
    if job.parent_job_id is not None:
        parent = active.get(job.parent_job_id)
        if (parent is None or parent.kind != "run" or parent.cancel_requested or parent.project != job.project
                or project.stand_of(parent.target) != job.target or not spec.get("data_operation")):
            return "Родительский прогон завершен или недоступен."
    return None


def _running_lock(job, running, projects):
    key = lock_key(projects.get(job.project), job)
    return any(lock_key(projects.get(other.project), other) == key and other.id != job.parent_job_id
               and ((locks(job) and locks(other)) or (job.kind in WORKSPACE_JOBS and other.kind in WORKSPACE_JOBS))
               for other in running)


def evaluate_queue(session, agents, running, queued) -> dict[int, str]:
    """Attach relevant waiting IDs to agent dicts, and explain every queued job.

    Inactive agents get waiting IDs only when no healthy agent can take the job
    and no maintenance, preflight or queue lock prevents execution independently.
    A busy agent is healthy; its own child operation may run through data-claim.
    """
    for agent in agents:
        agent["waiting_jobs"] = []
    queued = sorted((job for job in queued if job.status == "queued"), key=lambda job: job.id)
    running = [job for job in running if job.status == "running"]
    if not queued:
        return {}
    with session.no_autoflush:
        try:
            projects = load_registry(session).projects
        except RegistryError:
            projects = {}
        instances = {row.id: row for row in session.scalars(select(StandInstance))}
        active = {job.id: job for job in running}
        deleting = {(job.project, job.target) for job in [*running, *queued] if job.kind == "stand-delete"}
        draining = maintenance_active()
        prerequisites = {}
        requirements = {}
        for job in queued:
            project = projects.get(job.project)
            prerequisites[job.id] = _configuration_reason(project, job, instances, deleting, active)
            if not prerequisites[job.id] and draining and job.parent_job_id is None:
                prerequisites[job.id] = MAINTENANCE
            requirements[job.id] = _requirements(project, job)

        reasons = {}
        previous = []
        for job in queued:
            if prerequisites[job.id]:
                reasons[job.id] = prerequisites[job.id]
                previous.append(job)
                continue
            matching = [agent for agent in agents if _matches(agent, *requirements[job.id])]
            if _running_lock(job, running, projects):
                reasons[job.id] = RUNNING_LOCK
                previous.append(job)
                continue

            def blocked_by_queue(agent):
                if job.parent_job_id is not None or not locks(job):
                    return False
                key = lock_key(projects.get(job.project), job)
                return any(not prerequisites[other.id] and locks(other)
                           and lock_key(projects.get(other.project), other) == key
                           and _matches(agent, *requirements[other.id]) for other in previous)

            healthy = [agent for agent in matching if agent.get("state") in HEALTHY]
            available = [agent for agent in healthy if not blocked_by_queue(agent)]
            pending = [agent for agent in matching if agent.get("state") not in HEALTHY and not blocked_by_queue(agent)]
            if available:
                for agent in available:
                    agent["waiting_jobs"].append(job.id)
                parent = active.get(job.parent_job_id)
                free = any(agent.get("state") == "idle" or (parent is not None
                           and parent.agent == agent.get("token_name")) for agent in available)
                reasons[job.id] = POLL if free else BUSY
            elif pending:
                for agent in pending:
                    agent["waiting_jobs"].append(job.id)
                states = {agent.get("state") for agent in pending}
                reasons[job.id] = (DISABLED if states == {"disabled"} else STALE if states == {"stale"} else OFFLINE)
            elif matching:
                reasons[job.id] = QUEUE_ORDER
            else:
                required, host = requirements[job.id]
                old = any((host is None or agent.get("bound_host") == host)
                          and POWER_CAPABILITY in required and LEGACY_POWER_CAPABILITY in (agent.get("capabilities") or [])
                          for agent in agents)
                reasons[job.id] = UPGRADE if old else NO_HOST_AGENT if host else NO_AGENT
            previous.append(job)
        return reasons
