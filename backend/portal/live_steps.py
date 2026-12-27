"""Короткий буфер уже маскированных кадров. История и вложения остаются в Allure."""
import base64
import time
from collections import deque
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from .auth import Principal, USER_ROLES, require
from .db import get_session
from .jobs import _agent_job, agents
from .models import Job

router = APIRouter(prefix="/api")
lock = Lock()
frames = deque(maxlen=64)
LIMIT = 512 * 1024


def expire():
    while frames and frames[0][0] < time.monotonic() - 90:
        frames.popleft()


@router.put("/agent/jobs/{job_id}/frame/{number}", status_code=204)
async def publish(job_id: int, number: int, request: Request, principal: Principal = Depends(agents),
                  session: Session = Depends(get_session)):
    frame = bytearray()
    async for piece in request.stream():
        if len(frame) + len(piece) > LIMIT:
            raise HTTPException(413, "Превышен размер кадра")
        frame.extend(piece)
    if number <= 0 or not frame.startswith(b"\x89PNG\r\n\x1a\n") or not frame.endswith(b"IEND\xaeB\x60\x82"):
        raise HTTPException(422, "Ожидается кадр PNG")
    job = _agent_job(session, job_id, principal)
    if job.kind != "run" or job.spec.get("runner") != "pytest":
        raise HTTPException(409, "Нет активного прогона pytest")
    with lock:
        expire()
        frames.append((time.monotonic(), job_id, number, bytes(frame)))
    return Response(status_code=204)


@router.get("/jobs/{job_id}/frame", dependencies=[Depends(require(*USER_ROLES))])
def watch(job_id: int, response: Response, after: int = 0, session: Session = Depends(get_session)):
    response.headers["Cache-Control"] = "no-store"
    job = session.get(Job, job_id)
    if job is None or job.kind != "run":
        raise HTTPException(404, "Прогон не найден")
    with lock:
        expire()
        frame = next((f for f in frames if f[1] == job_id and f[2] > after), None)
    if not frame:
        return dict(status=job.status, number=None)
    return dict(status=job.status, number=frame[2], png=base64.b64encode(frame[3]).decode("ascii"))
