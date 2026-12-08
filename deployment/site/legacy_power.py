"""Наблюдение и пауза установленного Compose-проекта на хосте стенда."""
import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4


class PowerError(ValueError):
    pass


ID = re.compile(r"[a-f0-9]{64}")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
FORMAT = ('{{.Id}} {{index .Config.Labels "com.docker.compose.project"}} '
          '{{index .Config.Labels "com.docker.compose.oneoff"}} {{.State.Status}}')


def _run(docker, *args, timeout=15):
    try:
        done = subprocess.run([*docker, *args], check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, encoding="utf-8", shell=False)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise PowerError("Docker не подтвердил операцию Compose-проекта") from None
    return done.stdout


def containers(docker, project):
    if not PROJECT.fullmatch(project):
        raise PowerError("некорректное имя Compose-проекта")
    ids = _run(docker, "ps", "--all", "--quiet", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}").split()
    return _inspect(docker, project, ids)


def _inspect(docker, project, ids):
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


def compose_change(docker, project, action, *, compose_files, project_directory=None, env_files=()):
    """Start/stop only the verified existing services of an explicit Compose configuration."""
    if action not in ("start", "stop") or not compose_files:
        raise PowerError("start/stop требуют явные Compose-файлы")
    before = containers(docker, project)
    if state(before) not in ("ready", "stopped"):
        raise PowerError("пустой, смешанный или приостановленный проект не допускает start/stop")
    command = ["compose", "--project-name", project]
    if project_directory is not None:
        command.extend(["--project-directory", str(project_directory)])
    for file in env_files:
        command.extend(["--env-file", str(file)])
    for file in compose_files:
        command.extend(["-f", str(file)])

    def matched():
        ids = _run(docker, *command, "ps", "--all", "--quiet").split()
        observed = _inspect(docker, project, ids)
        if set(observed) != set(before):
            raise PowerError("Compose не подтвердил исходный набор контейнеров")
        return observed

    if matched() != before:
        raise PowerError("состояние проекта изменилось до операции")
    operation = ["start", "--wait", "--wait-timeout", "60"] if action == "start" else ["stop"]
    # Allow the Compose wait and graceful shutdown to finish before the host deadline.
    _run(docker, *command, *operation, timeout=120)
    after = containers(docker, project)
    expected = "ready" if action == "start" else "stopped"
    if set(after) != set(before) or state(after) != expected or matched() != after:
        raise PowerError("Docker не подтвердил итоговое состояние всех контейнеров проекта")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--project-directory")
    parser.add_argument("--env-file", action="append", default=[])
    parser.add_argument("--compose-file", action="append", default=[])
    parser.add_argument("--docker", default="docker")
    parser.add_argument("action", choices=("observe", "start", "stop", "pause", "resume"))
    args = parser.parse_args(argv)
    docker = [args.docker]
    failed = False
    try:
        if args.action in ("start", "stop"):
            compose_change(docker, args.project, args.action, compose_files=args.compose_file,
                           project_directory=args.project_directory, env_files=args.env_file)
        elif args.action in ("pause", "resume"):
            change(docker, args.project, args.action)
    except PowerError as error:
        print(str(error), file=sys.stderr)
        failed = True
    finally:
        try:
            publish(args.state_file, docker, args.project)
        except (OSError, ValueError) as error:
            print(f"Не удалось записать наблюдение: {error}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
