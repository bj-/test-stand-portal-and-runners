"""Managed stand actions use host-bound jobs and the existing frozen retry flow."""
from fastapi import HTTPException
from sqlalchemy import select

from .auth import ADMIN, TESTER, USER_ROLES, cookie_user, now
from .models import Job, StandBuild, StandInstance
from .permissions import STAND_DIAGNOSTICS, STAND_REBUILD_ANY, STAND_REBUILD_OWN
from .stand_power_state import POWER_ACTIONS, POWER_CAPABILITY, POWER_FROM, latest_power_job
from .stands import ACTIONS, ActionOut

MANAGED_ACTIONS = ("deploy", "restart", "status", "logs", *POWER_ACTIONS)


def power_job(session, instance):
    return latest_power_job(session, instance.project, instance.id, "stand-control")


def control_pending(session, project, instance):
    from .stands import lock_key, locks

    jobs = session.scalars(select(Job).where(Job.project == instance.project,
        Job.status.in_(("queued", "running"))))
    return any(lock_key(project, job) == f"{instance.project}:stand:{instance.id}" and
        (locks(job) or job.kind == "stand-control") for job in jobs)


def power_metadata(session, instance, action):
    current = "paused" if instance.paused else instance.status
    build = session.get(StandBuild, instance.deployed_build_id) if instance.deployed_build_id else None
    if (current not in POWER_FROM[action] or build is None or build.status != "done"
            or build.project != instance.project or build.stand_id != instance.id):
        raise HTTPException(409, "действие недоступно в текущем состоянии стенда")
    restore = instance.status
    if action == "start":
        stop = next((job for job in session.scalars(select(Job).where(Job.project == instance.project,
            Job.target == instance.id, Job.kind == "stand-control", Job.status == "done").order_by(Job.id.desc()))
            if (job.spec or {}).get("action") == "stop"), None)
        if (stop is None or stop.spec.get("expected_build_id") != instance.deployed_build_id
                or stop.spec.get("restore_status") not in ("ready", "limited")):
            raise HTTPException(409, "не найден подтвержденный результат остановки этой сборки")
        restore = stop.spec["restore_status"]
    return {"expected_status": current, "expected_build_id": instance.deployed_build_id,
            "restore_status": restore}


def finish_power(session, job):
    action = (job.spec or {}).get("action")
    if action not in POWER_ACTIONS or job.status != "done":
        return
    instance = session.get(StandInstance, job.target)
    if action == "pause":
        instance.paused = True
    elif action == "resume":
        instance.paused = False
    else:
        instance.status = "stopped" if action == "stop" else job.spec["restore_status"]


def latest_build(session, code, instance_id):
    return session.scalar(select(StandBuild).where(StandBuild.project == code,
        StandBuild.stand_id == instance_id).order_by(StandBuild.created.desc(), StandBuild.id.desc()).limit(1))


def managed_actions(session, project, stand, principal):
    code = project.code
    instance = session.get(StandInstance, stand.name)
    if instance is None or instance.project != code or instance.deleted_at is not None:
        return []
    from .stands import deleting_stands

    available = stand.name not in deleting_stands(session, code)
    build = latest_build(session, code, stand.name)
    if build is None:
        return []
    browser_owner = principal.is_browser and principal.name == instance.owner_login
    pending = control_pending(session, project, instance)
    power = power_job(session, instance)
    power_pending = bool(power and power.status in ("queued", "running"))
    permissions = {name: principal.permits(STAND_DIAGNOSTICS) for name in ("logs", "status")}
    manage = principal.permits(STAND_REBUILD_ANY) or (principal.permits(STAND_REBUILD_OWN) and browser_owner)
    permissions["deploy"] = manage and not power_pending and not instance.paused
    permissions["restart"] = manage and not power_pending and not instance.paused and instance.status != "stopped"
    for action in POWER_ACTIONS:
        try:
            power_metadata(session, instance, action)
            permissions[action] = (principal.role in (ADMIN, TESTER) or browser_owner) and not pending
        except HTTPException:
            permissions[action] = False
    return [ActionOut(name=name, title=ACTIONS[name].title, destructive=ACTIONS[name].destructive,
        allowed=bool(available and not principal.is_guest and permissions[name]))
        for name in MANAGED_ACTIONS]


def queue_action(session, project, stand, action, data, principal, request):
    from .jobs import _claim_lock
    from .managed_stands import _commit, _mutation_lock
    from .stand_execution import available_instance, queue_rebuild, require_owner

    if action not in MANAGED_ACTIONS:
        raise HTTPException(404, "у стенда нет такого действия")
    rebuilding = action in ("deploy", "restart")
    allowed = (principal.role in USER_ROLES if action in POWER_ACTIONS
               else principal.permits(STAND_REBUILD_OWN if rebuilding else STAND_DIAGNOSTICS))
    if not allowed:
        raise HTTPException(403, "недостаточно прав для этого действия")
    if data.params:
        raise HTTPException(422, "управляемое действие использует сохранённые версии без параметров")
    if action == "stop" and not data.confirm:
        raise HTTPException(422, "остановку стенда нужно явно подтвердить")
    owner = cookie_user(request, session) if ((action in POWER_ACTIONS and principal.role not in (ADMIN, TESTER))
        or rebuilding and not principal.permits(STAND_REBUILD_ANY)) else None
    _mutation_lock(session)
    _claim_lock(session)
    try:
        instance = available_instance(session, project.code, stand.name)
        if owner:
            if action in POWER_ACTIONS:
                if instance.owner_login != owner.login:
                    raise HTTPException(403, "это действие доступно только автору стенда, тестировщику или администратору")
            else:
                require_owner(instance, principal, owner)
        build = latest_build(session, project.code, instance.id)
        if build is None:
            raise HTTPException(409, "сначала дождитесь подготовки первой сборки стенда")
        if rebuilding and instance.paused:
            raise HTTPException(409, "сначала продолжите работу стенда")
        if action == "deploy":
            job = queue_rebuild(session, project, instance, build.id, principal.name)
        else:
            metadata = {}
            if action in POWER_ACTIONS:
                if control_pending(session, project, instance):
                    raise HTTPException(409, "стенд уже ожидает или выполняет другую операцию")
                metadata = power_metadata(session, instance, action)
            elif action == "restart":
                power = power_job(session, instance)
                if instance.status == "stopped" or power and power.status in ("queued", "running"):
                    raise HTTPException(409, "стенд остановлен или ожидает запуска либо остановки")
            job = Job(project=project.code, kind="stand-control", status="queued", target=instance.id,
                title=ACTIONS[action].title + ": " + instance.name,
                created_by=owner.login if owner else principal.name, created=now(),
                spec={"schema_version": 1, "project": project.code, "stand": instance.id,
                      "target_host": instance.target_host, "action": action, "lock": ACTIONS[action].lock, **metadata})
            session.add(job)
        _commit(session)
        return {"id": job.id, "message": "Действие поставлено в очередь. Результат появится в журнале задачи."}
    except Exception:
        session.rollback()
        raise


def require_control_agent(session, job, principal):
    """Log and finish keep checking the same live host binding as job claiming."""
    from .stand_execution import bound_agent

    token = bound_agent(session, principal)
    if token is None or token.stand_host != (job.spec or {}).get("target_host"):
        raise HTTPException(403, "агент не привязан к хосту управления")
    instance = session.get(StandInstance, job.target)
    if (instance is None or instance.project != job.project or instance.deleted_at is not None
            or instance.target_host != token.stand_host or job.spec.get("stand") != instance.id
            or job.spec.get("project") != instance.project):
        raise HTTPException(409, "управляемый стенд недоступен")
    if job.spec.get("action") in POWER_ACTIONS and (
            ("paused" if instance.paused else instance.status) != job.spec.get("expected_status")
            or instance.deployed_build_id != job.spec.get("expected_build_id")):
        raise HTTPException(409, "состояние стенда изменилось после постановки действия в очередь")
