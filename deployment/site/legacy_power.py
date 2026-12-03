"""Наблюдение и пауза установленного Compose-проекта на хосте стенда."""
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4


class PowerError(ValueError):
    pass


ID = re.compile(r"[a-f0-9]{64}")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
FORMAT = ('{{.Id}} {{index .Config.Labels "com.docker.compose.project"}} '
          '{{index .Config.Labels "com.docker.compose.oneoff"}} {{.State.Status}}')


def _run(docker, *args):
    try:
        done = subprocess.run([*docker, *args], check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=15, encoding="utf-8", shell=False)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise PowerError("Docker не подтвердил операцию Compose-проекта") from None
    return done.stdout


def containers(docker, project):
    if not PROJECT.fullmatch(project):
        raise PowerError("некорректное имя Compose-проекта")
    ids = _run(docker, "ps", "--all", "--quiet", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}").split()
    if not ids:
        return {}
    if len(ids) != len(set(ids)) or any(not ID.fullmatch(ident) for ident in ids):
        raise PowerError("неверный список контейнеров Compose-проекта")
    inspected = {}
    result = {}
    for line in _run(docker, "container", "inspect", "--format", FORMAT, *ids).splitlines():
        data = line.split()
        if (len(data) != 4 or data[0] not in ids or data[0] in inspected or data[1] != project
                or data[2].lower() not in ("true", "false")):
            raise PowerError("не удалось подтвердить принадлежность контейнера Compose-проекту")
        inspected[data[0]] = data[3]
        if data[2].lower() == "false":
            result[data[0]] = data[3]
    if set(ids) != set(inspected):
        raise PowerError("неполное наблюдение контейнеров Compose-проекта")
    return result


def state(observed):
    states = set(observed.values())
    if states == {"running"}:
        return "ready"
    if states == {"paused"}:
        return "paused"
    if states and states <= {"created", "exited"}:
        return "stopped"
    return None


def change(docker, project, action):
    """Пауза и продолжение не создают контейнеры и не затрагивают одноразовые задачи."""
    if action not in ("pause", "resume"):
        raise PowerError("неизвестная операция")
    target = "paused" if action == "pause" else "running"
    before = containers(docker, project)
    if not before or not set(before.values()) <= {"running", "paused"}:
        raise PowerError("состояние контейнеров не позволяет приостановить или продолжить проект")
    ids = [ident for ident, observed in before.items() if observed != target]
    if ids:
        try:
            _run(docker, "container", "pause" if action == "pause" else "unpause", *ids)
        except PowerError:
            # Если последняя команда прервалась после физического завершения, проверяем факт ниже.
            pass
    after = containers(docker, project)
    if set(after) != set(before) or set(after.values()) != {target}:
        raise PowerError("Docker не подтвердил итоговое состояние всех контейнеров проекта")


def publish(path, docker, project):
    """Атомарно записать карточке только состояние и время. Ошибка Docker означает «неизвестно»."""
    try:
        observed = state(containers(docker, project))
    except PowerError:
        observed = None
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.part")
    try:
        temporary.write_text(json.dumps({"state": observed, "observed_at": datetime.now(UTC).isoformat()}), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return observed
