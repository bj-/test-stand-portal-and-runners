"""Один контейнер закреплен за одним AVD. Хост получает только номер задания и срок активности."""
import json
import os
import secrets
import threading
import time
from pathlib import Path

import agent

IPC = Path("/device")


def signal_host(token, job):
    tmp = IPC/"request.tmp"
    tmp.write_text(json.dumps(dict(token=token, job=job, at=time.time())), encoding="utf8")
    tmp.replace(IPC/"request.json")


def keep_alive(stop, token, job):
    while not stop.wait(8):
        try:
            signal_host(token, job)
        except OSError:
            continue


def acquire(job, token):
    log = agent.Log(job)
    log.write("Android: ожидаем готовность эмулятора и Appium\n")
    deadline = time.monotonic()+360
    while time.monotonic()<deadline:
        if log.cancel:
            return False
        try:
            data = json.loads((IPC/"response.json").read_text(encoding="utf8"))
        except (OSError, ValueError):
            data = {}
        if data.get("token") == token:
            if data.get("state") == "ready":
                mode = "запущен" if data["mode"] == "started" else "повторно использован"
                log.write(f"Android: эмулятор {mode}\n")
                log.flush()
                return not log.cancel
            if data.get("state") == "failed":
                raise RuntimeError(data.get("error", "Ошибка подготовки Android"))
        time.sleep(2)
        log.flush()
    raise RuntimeError("Нет ответа диспетчера Android за 360 секунд")


def dispatch(job):
    job_id, spec = job["id"], job["spec"]
    token = secrets.token_hex(16)
    stop = threading.Event()
    thread = threading.Thread(target=keep_alive, args=(stop, token, job_id), daemon=True)
    try:
        try:
            if (job["kind"] != "run" or spec.get("runner") != "pytest"
                    or spec["project"] != os.environ["ANDROID_PROJECT"]):
                raise RuntimeError("Задание не соответствует профилю Android")
            signal_host(token, job_id)
            thread.start()
            ready = acquire(job_id, token)
        except (OSError, RuntimeError) as exc:
            agent.api("POST", f"/api/agent/jobs/{job_id}/finish", {"status": "failed", "message": str(exc)})
            return
        if ready:
            agent.execute(job)
        else:
            agent.api("POST", f"/api/agent/jobs/{job_id}/finish", {"status":"cancelled"})
    finally:
        stop.set()
        if thread.is_alive():
            thread.join()
        signal_host("", 0)


if __name__ == "__main__":
    if os.environ.get("ANDROID_ADAPTER"):
        import adapter
        adapter.start()
    agent.main(dispatch)
