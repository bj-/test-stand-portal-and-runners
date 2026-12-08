"""Настройки и запросы обновлений. Команды выполняет служба на хосте."""
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool

from .auth import ADMIN, UPDATER, Principal, require
from .update_control import atomic_json, control_dir, maintenance_active
from .version_info import get_version_info, valid_version

router = APIRouter(prefix="/api/admin/updates", dependencies=[Depends(require(ADMIN, UPDATER))])
PHASE_MESSAGES = {
    "queued": "Запрос ожидает обработки.", "idle": "Ожидание следующей проверки.",
    "checking": "Проверка обновлений.", "available": "Доступна новая версия.",
    "up_to_date": "Установлена актуальная версия.", "draining": "Ожидание завершения задач.",
    "preparing": "Подготовка новой версии.", "backing_up": "Создание резервной копии.",
    "activating": "Установка обновления.", "resuming": "Возобновление выдачи задач.",
    "rolling_back": "Восстановление предыдущей версии.", "unchanged": "Установлена актуальная версия.",
    "succeeded": "Операция завершена.",
    "recovery_required": "Требуется восстановление администратором сервера. Выдача новых задач приостановлена.",
    "building": "Сборка новой версии.", "applying": "Установка обновления.",
    "restarting": "Перезапуск портала.", "verifying": "Проверка портала после обновления.",
    "done": "Операция завершена.", "failed": "Обновление завершилось ошибкой. Подробности доступны администратору сервера.",
    "error": "Ошибка обновления. Подробности доступны администратору сервера.",
    "rolled_back": "Восстановлена предыдущая версия.", "disabled": "Обновления не настроены.",
    "paused": "Установка отменена из-за паузы обновлений. После включения её можно запросить снова.",
    "channel_changed": "Канал обновлений изменился. Повторите проверку или установку для выбранного канала.",
    "channel_behind": "В выбранной ветке еще нет установленной ревизии. Текущая версия сохранена.",
}
FIELDS = {"id", "action", "requested_by", "created_at", "started_at", "finished_at", "updated_at",
          "current_revision", "available_revision", "last_checked_at", "last_operation_id", "phase"}
REVISION = re.compile(r"^[a-fA-F0-9]{7,64}$")
POLICY_GENERATION = re.compile(r"[a-f0-9]{32}")
BRANCH_REF = re.compile(r"refs/(?:heads|tags)/[A-Za-z0-9_./-]{1,200}")
CHANNELS = ("stable", "dev")


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UpdatePolicyRequest(EmptyRequest):
    paused: StrictBool


class UpdateChannelRequest(EmptyRequest):
    channel: Literal["stable", "dev"]


def _directory() -> Path:
    directory = control_dir()
    if directory is None:
        raise HTTPException(503, "обновления не настроены")
    return directory


def _read(path: Path) -> dict | None:
    try:
        with path.open("rb") as stream:
            raw = stream.read(32_769)
        data = json.loads(raw) if len(raw) <= 32_768 else None
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise HTTPException(503, "состояние обновления временно недоступно") from None


def _policy(directory: Path) -> tuple[bool, str | None]:
    data = _read(directory / "policy.json")
    if data is None:
        return False, None
    paused, generation = data.get("paused"), data.get("generation")
    if not isinstance(paused, bool) or not isinstance(generation, str) or not POLICY_GENERATION.fullmatch(generation):
        raise HTTPException(503, "настройка обновлений временно недоступна")
    return paused, generation


def _channels(worker: dict) -> dict[str, str]:
    values = worker.get("channels")
    if not isinstance(values, dict):
        return {}
    channels = {channel: values[channel] for channel in CHANNELS if isinstance(values.get(channel), str)
                and BRANCH_REF.fullmatch(values[channel])}
    return channels if "stable" in channels else {}


def _channel(directory: Path, channels: dict[str, str]) -> tuple[str, str | None]:
    data = _read(directory / "channel.json") if "dev" in channels else None
    if data is None:
        return "stable", None
    value, generation = data.get("channel"), data.get("generation")
    if (value not in CHANNELS or not isinstance(generation, str) or not POLICY_GENERATION.fullmatch(generation)):
        raise HTTPException(503, "настройка канала обновлений временно недоступна")
    return value, generation


def _public(data: dict) -> dict:
    result = {key: value[:200] for key, value in data.items() if key in FIELDS and isinstance(value, str)}
    for key in ("current_version", "available_version"):
        if valid_version(data.get(key)):
            result[key] = data[key]
    for key in ("current_revision", "available_revision"):
        if key in result and not REVISION.fullmatch(result[key]):
            result.pop(key)
    phase = result.get("phase", "idle")
    if data.get("checked_channel") in CHANNELS:
        result["checked_channel"] = data["checked_channel"]
    result["phase"] = phase if phase in PHASE_MESSAGES else "unknown"
    # Host diagnostics/logs can contain secrets: never forward arbitrary text.
    result["message"] = PHASE_MESSAGES.get(phase, "Состояние обновления уточняется.")
    if phase in {"failed", "recovery_required", "rolling_back", "rolled_back"}:
        failure_phase = data.get("failure_phase")
        if isinstance(failure_phase, str) and failure_phase in PHASE_MESSAGES:
            result["failure_phase"] = failure_phase
        error_code = data.get("error_code")
        if isinstance(error_code, str) and error_code in {"command_timeout", "update_failed"}:
            result["error_code"] = error_code
    return result


@router.get("")
def status():
    directory = control_dir()
    if directory is None:
        return {"enabled": False, "pause_supported": False, "paused": False,
                "phase": "disabled", "message": PHASE_MESSAGES["disabled"], "maintenance": False,
                "current_version": get_version_info()["release"]}
    data = _read(directory / "status.json") or {"phase": "idle"}
    paused, _ = _policy(directory)
    channels = _channels(data)
    channel, _ = _channel(directory, channels)
    public = _public(data)
    if "checked_channel" in public and public["checked_channel"] != channel:
        for field in ("available_version", "available_revision", "last_checked_at"):
            public.pop(field, None)
        if public["phase"] in {"available", "unchanged", "channel_behind"}:
            public.update(phase="idle", message="Для выбранного канала еще не выполнена проверка.")
    public.setdefault("current_version", get_version_info()["release"])
    return {**public, "enabled": bool(data.get("enabled", True)),
            "pause_supported": data.get("pause_supported") is True, "paused": paused,
            "channels": channels, "channel": channel,
            "maintenance": maintenance_active()}


@router.put("/policy", dependencies=[Depends(require(ADMIN))])
def set_policy(data: UpdatePolicyRequest):
    directory = _directory()
    worker = _read(directory / "status.json") or {}
    if worker.get("pause_supported") is not True:
        raise HTTPException(503, "служба обновлений пока не поддерживает паузу")
    paused, _ = _policy(directory)
    if data.paused != paused:
        try:
            atomic_json(directory / "policy.json", {"paused": data.paused, "generation": uuid4().hex})
        except OSError:
            raise HTTPException(503, "не удалось сохранить настройку обновлений") from None
    return {"paused": data.paused}


@router.put("/channel", dependencies=[Depends(require(ADMIN))])
def set_channel(data: UpdateChannelRequest):
    directory = _directory()
    worker = _read(directory / "status.json") or {}
    channels = _channels(worker)
    if "dev" not in channels:
        raise HTTPException(503, "канал разработки не настроен в службе обновлений")
    current, _ = _channel(directory, channels)
    if data.channel != current:
        try:
            atomic_json(directory / "channel.json", {"channel": data.channel, "generation": uuid4().hex})
        except OSError:
            raise HTTPException(503, "не удалось сохранить канал обновлений") from None
    return {"channel": data.channel}


def _queue(action: str, principal: Principal) -> dict:
    directory = _directory()
    channels = _channels(_read(directory / "status.json") or {})
    channel, channel_generation = _channel(directory, channels)
    request = {"id": str(uuid4()), "action": action, "requested_by": principal.name,
               "created_at": datetime.now(UTC).isoformat()}
    if action == "apply":
        paused, generation = _policy(directory)
        if paused:
            raise HTTPException(409, "установка обновлений приостановлена")
    else:
        generation = None
    queued = {**request, "policy_generation": generation} if generation else request
    if channel_generation:
        queued = {**queued, "channel": channel, "channel_generation": channel_generation}
    try:
        atomic_json(directory / "requests" / f"{request['id']}.json", queued)
    except OSError:
        raise HTTPException(503, "не удалось сохранить запрос обновления") from None
    return {**request, "phase": "queued", "message": PHASE_MESSAGES["queued"]}


@router.post("/check", status_code=202)
def check(data: EmptyRequest | None = None, principal: Principal = Depends(require(ADMIN, UPDATER))):
    return _queue("check", principal)


@router.post("/apply", status_code=202)
def apply(data: EmptyRequest | None = None, principal: Principal = Depends(require(ADMIN, UPDATER))):
    return _queue("apply", principal)


@router.get("/{operation_id}")
def operation(operation_id: str):
    directory = _directory()
    try:
        identifier = str(UUID(operation_id))
    except ValueError:
        raise HTTPException(404, "операция не найдена") from None
    data = _read(directory / "operations" / f"{identifier}.json")
    if data is None:
        request = _read(directory / "requests" / f"{identifier}.json")
        data = {**request, "phase": "queued"} if request else None
    if data is None:
        raise HTTPException(404, "операция не найдена")
    return {**_public(data), "id": identifier}
