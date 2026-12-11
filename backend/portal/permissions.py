"""Human operational permissions. System roles and administrative access stay separate."""
from dataclasses import dataclass

from sqlalchemy.orm import Session

from .models import RolePolicy


ADMIN, TESTER, DEVELOPER, VIEWER, AGENT, LLM = "admin", "tester", "developer", "viewer", "agent", "llm"
GUEST = "guest"  # Политика анонимного просмотра, не роль учетной записи или токена.
UPDATER = "updater"
USER_ROLES = (ADMIN, TESTER, DEVELOPER, VIEWER)
EDITABLE_ROLES = (TESTER, DEVELOPER, VIEWER, GUEST)
POLICY_ROLES = (*USER_ROLES, GUEST)

PROJECT_READ = "project.read"
RUN_CREATE = "run.create"
RUN_DESTRUCTIVE = "run.destructive"
JOB_CANCEL_OWN = "job.cancel_own"
JOB_CANCEL_ANY = "job.cancel_any"
STAND_CREATE = "stand.create"
STAND_PERMANENT = "stand.permanent"
STAND_REBUILD_OWN = "stand.rebuild_own"
STAND_REBUILD_ANY = "stand.rebuild_any"
STAND_DIAGNOSTICS = "stand.diagnostics"
STAND_LEGACY_OPERATE = "stand.legacy_operate"
STAND_LEGACY_RESET = "stand.legacy_reset"
DATA_READ = "test_data.read"
DATA_EDIT_OWN = "test_data.edit_own"
DATA_MANAGE = "test_data.manage"
DATA_APPLY = "test_data.apply"
RESULT_SYNC = "result.sync"


@dataclass(frozen=True)
class Permission:
    title: str
    group: str
    default: tuple[str, ...]
    requires: tuple[str, ...] = ()


_TEAM = (TESTER, DEVELOPER)
_TEST = (TESTER,)
PERMISSIONS = {
    PROJECT_READ: Permission("Просматривать раздел «Проекты»", "Проекты", (GUEST,)),
    RUN_CREATE: Permission("Запускать тесты", "Прогоны и задачи", _TEAM),
    RUN_DESTRUCTIVE: Permission("Запускать разрушающие тесты", "Прогоны и задачи", _TEST, (RUN_CREATE,)),
    JOB_CANCEL_OWN: Permission("Отменять свои задачи", "Прогоны и задачи", _TEAM),
    JOB_CANCEL_ANY: Permission("Отменять чужие задачи", "Прогоны и задачи", _TEST, (JOB_CANCEL_OWN,)),
    STAND_CREATE: Permission("Создавать временные стенды", "Стенды", _TEAM),
    STAND_PERMANENT: Permission("Создавать постоянные стенды", "Стенды", _TEST, (STAND_CREATE,)),
    STAND_REBUILD_OWN: Permission("Пересобирать и перезапускать свои стенды", "Стенды", _TEAM),
    STAND_REBUILD_ANY: Permission("Пересобирать и перезапускать чужие стенды", "Стенды", _TEST, (STAND_REBUILD_OWN,)),
    STAND_DIAGNOSTICS: Permission("Запрашивать состояние и логи стендов", "Стенды", _TEAM),
    STAND_LEGACY_OPERATE: Permission("Пересобирать, перезапускать и засевать стенды из конфигурации", "Стенды", _TEST),
    STAND_LEGACY_RESET: Permission("Сбрасывать данные на стендах из конфигурации", "Стенды", _TEST),
    DATA_READ: Permission("Просматривать тестовые данные", "Тестовые данные", _TEAM),
    DATA_EDIT_OWN: Permission("Создавать и править свои наборы данных", "Тестовые данные", _TEAM, (DATA_READ,)),
    DATA_MANAGE: Permission("Править чужие наборы и привязки к стендам", "Тестовые данные", _TEST, (DATA_EDIT_OWN,)),
    DATA_APPLY: Permission("Применять наборы и запрашивать выборки", "Тестовые данные", _TEAM, (DATA_READ,)),
    RESULT_SYNC: Permission("Синхронизировать результаты тестирования", "Результаты", _TEST),
}


def available_permissions(role: str) -> frozenset[str]:
    if role == GUEST:
        return frozenset({PROJECT_READ})
    return frozenset(PERMISSIONS.keys() - {PROJECT_READ}) if role in USER_ROLES else frozenset()


def defaults(role: str) -> frozenset[str]:
    return frozenset(key for key in available_permissions(role) if role == ADMIN or role in PERMISSIONS[key].default)


def permission_set(session: Session, role: str) -> frozenset[str]:
    if role not in EDITABLE_ROLES:
        return defaults(role)
    policy = session.get(RolePolicy, role)
    if policy is None:
        return defaults(role)
    keys = frozenset(policy.permissions) & available_permissions(role)
    # Older saved policies stay valid if a later release adds a prerequisite.
    return closure(keys)


def closure(keys) -> frozenset[str]:
    pending = list(keys)
    all_keys = set(pending)
    while pending:
        for key in PERMISSIONS[pending.pop()].requires:
            if key not in all_keys:
                pending.append(key)
                all_keys.add(key)
    return frozenset(all_keys)
