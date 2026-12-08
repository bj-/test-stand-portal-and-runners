"""Описание проектов, документы Markdown и этапы без изменения конфигурации стендов."""
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import ADMIN, USER_ROLES, require
from .db import get_session
from .models import Project, ProjectDocument, ProjectStage, ProjectStageDocument
from .stands import _project, ensure_project
from .test_data import DataRoute

MAX_BODY = 2 * 1024 * 1024


class WorkspaceRoute(DataRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded_body(request):
            if request.method in {"POST", "PUT", "PATCH"}:
                chunks, size = [], 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_BODY:
                        raise HTTPException(413, "тело запроса превышает 2 MiB")
                    chunks.append(chunk)
                request._body = b"".join(chunks)
            return await handler(request)

        return bounded_body


router = APIRouter(prefix="/api/projects", route_class=WorkspaceRoute)
readers = Depends(require(*USER_ROLES))
admins = Depends(require(ADMIN))


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @model_validator(mode="after")
    def valid_text(self):
        for value in self.model_dump().values():
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, str):
                    try:
                        item.encode("utf-8")
                    except UnicodeError:
                        raise ValueError("нужны полные Unicode символы") from None
                    if "\x00" in item:
                        raise ValueError("NUL недопустим")
        return self


class ProjectIn(Input):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(max_length=20000)

    @field_validator("title")
    @classmethod
    def nonblank_title(cls, value):
        if not value.strip():
            raise ValueError("нужно непустое название")
        return value


class DocumentIn(Input):
    title: str = Field(min_length=1, max_length=200)
    source_url: str = Field(min_length=1, max_length=2048)
    markdown: str = Field(max_length=1024 * 1024)

    _title = field_validator("title")(ProjectIn.nonblank_title.__func__)

    @field_validator("markdown")
    @classmethod
    def markdown_size(cls, value):
        try:
            if len(value.encode("utf-8")) > 1024 * 1024:
                raise ValueError("Markdown превышает 1 MiB в UTF-8")
        except UnicodeError:
            raise ValueError("нужны полные Unicode символы") from None
        return value

    @field_validator("source_url")
    @classmethod
    def source_link(cls, value):
        try:
            url = urlsplit(value)
            if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                    or url.password is not None or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value)):
                raise ValueError()
            url.port
        except ValueError:
            raise ValueError("нужна ссылка HTTP(S) без учетных данных") from None
        return value


class StageIn(ProjectIn):
    position: int = Field(ge=0, le=2147483647)
    document_ids: list[str] = Field(max_length=1000)

    @field_validator("document_ids")
    @classmethod
    def unique_documents(cls, value):
        if len(set(value)) != len(value) or any(not item or len(item) > 36 for item in value):
            raise ValueError("нужны уникальные идентификаторы документов")
        return value


def _commit(session):
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "конфликт записи проекта") from None


def _project_row(session, code):
    project = _project(session, code)
    ensure_project(session, project)
    return session.get(Project, code)


def _detail(session, code):
    project = _project(session, code)
    row = session.get(Project, code)
    return {"code": code, "title": project.title, "description": row.description if row else ""}


@router.get("/{code}", dependencies=[readers])
def get_project(code: str, session: Session = Depends(get_session)):
    return _detail(session, code)


@router.patch("/{code}", dependencies=[admins])
def update_project(code: str, body: ProjectIn, session: Session = Depends(get_session)):
    row = _project_row(session, code)
    row.title = row.title_override = body.title
    row.description = body.description
    _commit(session)
    return _detail(session, code)


def _id(value):
    try:
        if not value or len(value) > 36 or "\x00" in value:
            raise ValueError()
        value.encode("utf-8")
    except (ValueError, UnicodeError):
        raise HTTPException(422, "неверный идентификатор") from None
    return value


def _document(session, code, document_id):
    _project(session, code)
    row = session.get(ProjectDocument, _id(document_id))
    if row is None or row.project != code:
        raise HTTPException(404, "документ не найден")
    return row


def _document_out(row, *, detail=False):
    result = {"id": row.id, "title": row.title, "source_url": row.source_url}
    if detail:
        result["markdown"] = row.markdown
    return result


@router.get("/{code}/documents", dependencies=[readers])
def list_documents(code: str, session: Session = Depends(get_session)):
    _project(session, code)
    # Markdown не загружается даже из БД при выдаче списка.
    rows = session.execute(select(ProjectDocument.id, ProjectDocument.title, ProjectDocument.source_url)
                           .where(ProjectDocument.project == code).order_by(ProjectDocument.title, ProjectDocument.id))
    return [dict(row._mapping) for row in rows]


@router.post("/{code}/documents", status_code=201, dependencies=[admins])
def create_document(code: str, body: DocumentIn, session: Session = Depends(get_session)):
    _project_row(session, code)
    row = ProjectDocument(id=str(uuid4()), project=code, **body.model_dump())
    session.add(row)
    _commit(session)
    return _document_out(row, detail=True)


@router.get("/{code}/documents/{document_id}", dependencies=[readers])
def get_document(code: str, document_id: str, session: Session = Depends(get_session)):
    return _document_out(_document(session, code, document_id), detail=True)


@router.put("/{code}/documents/{document_id}", dependencies=[admins])
def update_document(code: str, document_id: str, body: DocumentIn, session: Session = Depends(get_session)):
    row = _document(session, code, document_id)
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    _commit(session)
    return _document_out(row, detail=True)


def _stage(session, code, stage_id, *, lock=False):
    _project(session, code)
    query = select(ProjectStage).where(ProjectStage.project == code, ProjectStage.id == _id(stage_id))
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "этап не найден")
    return row


def _stage_out(row, document_ids):
    return {"id": row.id, "title": row.title, "description": row.description,
            "position": row.position, "document_ids": document_ids}


def _document_ids(session, stage_id):
    return list(session.scalars(select(ProjectStageDocument.document_id)
                                .where(ProjectStageDocument.stage_id == stage_id)
                                .order_by(ProjectStageDocument.position)))


def _write_stage(session, row, body):
    ids = body.document_ids
    found = set(session.scalars(select(ProjectDocument.id).where(
        ProjectDocument.project == row.project, ProjectDocument.id.in_(ids))))
    if found != set(ids):
        raise HTTPException(422, "документы должны принадлежать проекту этапа")
    for key in ("title", "description", "position"):
        setattr(row, key, getattr(body, key))
    session.add(row)
    session.flush()
    session.execute(delete(ProjectStageDocument).where(ProjectStageDocument.stage_id == row.id))
    session.add_all([ProjectStageDocument(project=row.project, stage_id=row.id, document_id=document_id,
                                         position=position) for position, document_id in enumerate(ids)])
    _commit(session)
    return _stage_out(row, ids)


@router.get("/{code}/stages", dependencies=[readers])
def list_stages(code: str, session: Session = Depends(get_session)):
    _project(session, code)
    rows = session.scalars(select(ProjectStage).where(ProjectStage.project == code)
                           .order_by(ProjectStage.position, ProjectStage.id)).all()
    links = {}
    for stage_id, document_id in session.execute(select(ProjectStageDocument.stage_id, ProjectStageDocument.document_id)
                                               .where(ProjectStageDocument.project == code)
                                               .order_by(ProjectStageDocument.position)):
        links.setdefault(stage_id, []).append(document_id)
    return [_stage_out(row, links.get(row.id, [])) for row in rows]


@router.post("/{code}/stages", status_code=201, dependencies=[admins])
def create_stage(code: str, body: StageIn, session: Session = Depends(get_session)):
    _project_row(session, code)
    return _write_stage(session, ProjectStage(id=str(uuid4()), project=code), body)


@router.get("/{code}/stages/{stage_id}", dependencies=[readers])
def get_stage(code: str, stage_id: str, session: Session = Depends(get_session)):
    return _stage_out(_stage(session, code, stage_id), _document_ids(session, stage_id))


@router.put("/{code}/stages/{stage_id}", dependencies=[admins])
def update_stage(code: str, stage_id: str, body: StageIn, session: Session = Depends(get_session)):
    return _write_stage(session, _stage(session, code, stage_id, lock=True), body)
