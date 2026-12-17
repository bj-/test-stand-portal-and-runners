"""Включение локальных исполнителей Compose по данным очереди. Входные имена заданы на хосте."""
import json
import logging
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def needed(config, summary):
    """Portal определяет совместимость, блокировки, паузу при обновлении и наличие заданий."""
    for host in summary["hosts"]:
        if host["host_id"] != config["host"]:
            continue
        for agent in host["agents"]:
            profile = config["agents"].get(agent["id"])
            if profile and agent["waiting_count"] and not agent["running_count"]:
                yield agent["id"], profile


def start(profile, run):
    name = profile["container"]
    inspect = run(["inspect", "--type", "container", name])
    if inspect.returncode:
        return "absent"
    container, = json.loads(inspect.stdout)
    labels = container["Config"].get("Labels") or {}
    if (container["Name"] != "/" + name or
            labels.get("com.docker.compose.project") != profile["project"] or
            labels.get("com.docker.compose.service") != profile["service"]):
        return "mismatch"
    state = container["State"]["Status"]
    if state not in ("created", "exited"):
        return state
    # Между inspect и start обновление может пересоздать контейнер под тем же именем.
    return "started" if run(["start", container["Id"]]).returncode == 0 else "failed"


def docker(args):
    return subprocess.run(["docker", *args], timeout=30, capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def main(path):
    config = json.loads(path.read_text(encoding="utf8"))
    logging.basicConfig(filename=path.with_suffix(".log"), level=logging.INFO, format="%(asctime)s %(message)s")
    lock = socket.socket()
    lock.bind(("127.0.0.1", config["lock_port"]))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(config["portal"].rstrip("/") + "/api/infrastructure/summary")
    if config.get("token_file"):
        request.add_header("Authorization", "Bearer " + Path(config["token_file"]).read_text().strip())
    backoff = {}
    last_error = None
    logging.info("ready")
    while not path.with_suffix(".stop").exists():
        try:
            with opener.open(request, timeout=8) as response:
                summary = json.load(response)
            for key, profile in needed(config, summary):
                if backoff.get(key, 0) > time.monotonic():
                    continue
                state = start(profile, docker)
                if state != "running":
                    logging.info("%s %s", key, state)
                backoff[key] = time.monotonic() + (6 if state == "running" else 45)
            last_error = None
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            if last_error != type(exc).__name__:
                last_error = type(exc).__name__
                logging.warning("%s", last_error)
        time.sleep(5)


if __name__ == "__main__":
    main(Path(__file__).with_suffix(".json") if len(sys.argv) == 1 else Path(sys.argv[1]))
