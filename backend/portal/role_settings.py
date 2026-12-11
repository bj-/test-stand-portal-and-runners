"""Editable role matrix. Only an administrator can change operational grants."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import ADMIN, require
from .db import get_session
from .models import RolePolicy
from .permissions import EDITABLE_ROLES, PERMISSIONS, POLICY_ROLES, available_permissions, closure, defaults, permission_set

router = APIRouter(prefix="/api/admin/role-permissions", tags=["role-permissions"], dependencies=[Depends(require(ADMIN))])


class PermissionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    permissions: list[str] | None = Field(max_length=len(PERMISSIONS))  # null restores defaults


def _role(session: Session, role: str) -> dict:
    return {"role": role, "permissions": sorted(permission_set(session, role)),
            "defaults": sorted(defaults(role)), "editable": role in EDITABLE_ROLES,
            "available": sorted(available_permissions(role))}


@router.get("")
def policies(session: Session = Depends(get_session)):
    return {"permissions": [{"key": key, "title": item.title, "group": item.group, "requires": item.requires}
                            for key, item in PERMISSIONS.items()],
            "roles": [_role(session, role) for role in POLICY_ROLES]}


@router.put("/{role}")
def set_policy(role: str, data: PermissionsIn, session: Session = Depends(get_session)):
    if role not in EDITABLE_ROLES:
        raise HTTPException(422, "права этой роли не настраиваются")
    policy = session.get(RolePolicy, role)
    if data.permissions is None:
        if policy:
            session.delete(policy)
    else:
        keys = set(data.permissions)
        if len(keys) != len(data.permissions) or not keys <= available_permissions(role):
            raise HTTPException(422, "список содержит неприменимые, неизвестные или повторяющиеся права")
        if keys != closure(keys):
            raise HTTPException(422, "не выбраны базовые права, необходимые для отмеченных действий")
        if policy is None:
            session.add(RolePolicy(role=role, permissions=sorted(keys)))
        else:
            policy.permissions = sorted(keys)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "матрица уже изменена, обновите страницу") from None
    return _role(session, role)
