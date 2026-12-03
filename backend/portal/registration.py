"""Registration requests never grant a session or create an account until approved."""
import re
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import auth
from .db import get_session
from .models import RegistrationRequest, User

router = APIRouter(prefix="/api", tags=["registration"])
LOGIN = re.compile(r"[a-z0-9][a-z0-9._@+-]{2,79}")
reviewers = auth.require(auth.ADMIN, auth.TESTER)
RequestedRole = Literal["tester", "developer", "viewer"]


class RegistrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str = Field(max_length=80)
    name: str = Field(default="", max_length=200)
    requested_role: RequestedRole
    password: SecretStr


class RegistrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    login: str
    name: str
    requested_role: RequestedRole
    status: Literal["pending", "approved", "rejected"]
    created_at: datetime
    reviewed_at: datetime | None = None
    reviewed_by: str | None = None

    @field_validator("created_at", "reviewed_at")
    @classmethod
    def as_utc(cls, value: datetime | None) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None else None


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approved", "rejected"]


def matching_account(session: Session, login: str) -> bool:
    return session.scalar(select(User.login).where(func.lower(User.login) == login).limit(1)) is not None


@router.post("/auth/register", response_model=RegistrationOut, status_code=202)
def register(data: RegistrationIn, session: Session = Depends(get_session)):
    login = data.login.strip().lower()
    if not LOGIN.fullmatch(login):
        raise HTTPException(422, "логин должен содержать 3–80 символов: латиница, цифры, точка, дефис, _, @ или +")
    password = data.password.get_secret_value()
    auth.check_new_password(password)
    if len(password) > 256:
        raise HTTPException(422, "пароль длиннее 256 символов")
    conflict = "логин занят или заявка уже подана"
    if login == auth.ADMIN or matching_account(session, login) or session.get(RegistrationRequest, login):
        raise HTTPException(409, conflict)
    item = RegistrationRequest(login=login, name=data.name.strip(), requested_role=data.requested_role,
                               password_hash=auth.hash_password(password), status="pending", created_at=auth.now())
    session.add(item)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, conflict) from None
    return item


@router.get("/registrations", response_model=list[RegistrationOut], dependencies=[Depends(reviewers), Depends(auth.cookie_user)])
def registrations(status: Literal["pending", "approved", "rejected"] = "pending", session: Session = Depends(get_session)):
    return list(session.scalars(select(RegistrationRequest).where(RegistrationRequest.status == status)
                                .order_by(RegistrationRequest.created_at, RegistrationRequest.login)))


@router.post("/registrations/{login}/decision", response_model=RegistrationOut, dependencies=[Depends(reviewers)])
def decide(login: str, data: DecisionIn, reviewer: User = Depends(auth.cookie_user), session: Session = Depends(get_session)):
    item = session.get(RegistrationRequest, login)
    if item is None:
        raise HTTPException(404, "заявка не найдена")
    if item.status != "pending":
        raise HTTPException(409, "заявка уже рассмотрена")
    password_hash = item.password_hash
    if data.decision == "approved" and (item.requested_role not in auth.USER_ROLES[1:] or not password_hash
                                       or matching_account(session, login)):
        raise HTTPException(409, "нельзя одобрить заявку: логин занят или роль недоступна")
    # One decision wins even if two reviewers opened the same request.
    changed = session.execute(update(RegistrationRequest).where(
        RegistrationRequest.login == login, RegistrationRequest.status == "pending",
    ).values(status=data.decision, reviewed_by=reviewer.login, reviewed_at=auth.now(), password_hash=None))
    if changed.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "заявка уже рассмотрена")
    if data.decision == "approved":
        session.add(User(login=login, name=item.name, role=item.requested_role, password_hash=password_hash, active=True))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "логин уже используется") from None
    return item
