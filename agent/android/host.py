"""Запуск одного выделенного Android AVD по сигналу контейнера. Стандартная библиотека Python."""
import hashlib
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    tmp.replace(path)


def demand(path, now):
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        token = data["token"]
        if (re.fullmatch("[0-9a-f]{32}", token) and type(data["job"]) is int and data["job"] > 0
                and -15 <= now - data["at"] <= 60):
            return token, data["job"]
    except (KeyError, TypeError, ValueError, OSError):
        pass
    return "", 0


class Idle:
    def __init__(self, seconds):
        self.seconds = seconds
        self.since = None

    def expired(self, busy, now):
        if busy:
            self.since = None
        elif self.since is None:
            self.since = now
        return self.since is not None and now - self.since >= self.seconds


class Device:
    def __init__(self, cfg, root):
        self.cfg, self.root = cfg, root
        self.env = {**os.environ, **cfg["env"]}
        self.env["PATH"] = os.pathsep.join([*cfg["paths"], os.environ["PATH"]])
        self.port = int(cfg["console"])
        self.serial = f"emulator-{self.port}"
        self.tools = Path(self.env["ANDROID_HOME"])
        self.server = int(cfg["appium_port"])
        self.avd = cfg["avd"]
        self.flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.appium = self.emulator = None
        self.owned = False

    def adb(self, *args, timeout=8, check=True):
        result = subprocess.run([self.tools / "platform-tools/adb.exe", "-s", self.serial, *args],
                                timeout=timeout, check=check, env=self.env, capture_output=True,
                                encoding="utf8", errors="replace", creationflags=self.flags)
        return result.stdout.strip()

    def spawn(self, name, args):
        with (self.root / (name + ".log")).open("ab") as log:
            return subprocess.Popen(args, env=self.env, creationflags=self.flags, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT)

    def same(self):
        try:
            return self.adb("emu", "avd", "name", check=False, timeout=3).splitlines()[0] == self.avd
        except (OSError, IndexError, subprocess.TimeoutExpired):
            return False

    def healthy(self):
        try:
            if not self.appium or self.appium.poll() is not None:
                return False
            with urlopen(f"http://127.0.0.1:{self.server}/status", timeout=2) as result:
                return json.load(result)["value"]["ready"]
        except (OSError, KeyError, ValueError):
            return False

    def ensure(self):
        if self.owned and self.same() and self.healthy():
            return "reused"
        self.stop()
        for port in (self.port, self.port+1, self.server):
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    raise RuntimeError(f"Порт {port} уже занят, чужой процесс не остановлен")
        apk = Path(self.cfg["apk"])
        with apk.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != self.cfg["sha256"]:
                raise RuntimeError("APK изменился, проверьте сборку и контрольную сумму")
        self.emulator = self.spawn("emulator", [
            self.tools / "emulator/emulator.exe", "-avd", self.avd, "-port", str(self.port),
            "-no-window", "-no-audio", "-no-snapshot", "-no-boot-anim", "-gpu", self.cfg.get("gpu", "auto"),
            "-cores", str(self.cfg.get("cores", 4)), "-memory", str(self.cfg.get("memory", 4096)), "-no-metrics"])
        self.owned = True
        deadline = time.monotonic()+180
        while time.monotonic() < deadline:
            if self.emulator.poll() is not None:
                raise RuntimeError("Эмулятор завершился при запуске, см. emulator.log")
            try:
                if self.adb("shell", "getprop", "sys.boot_completed", check=False) == "1" and self.same():
                    break
            except subprocess.TimeoutExpired:
                pass
            time.sleep(2)
        else:
            raise RuntimeError("Истекло время загрузки Android")
        self.adb("shell", "input", "keyevent", "82", check=False)
        self.adb("shell", "svc", "power", "stayon", "true")
        self.adb("shell", "input", "keyevent", "KEYCODE_HOME")
        # sys.boot_completed может опережать фактическую готовность SystemUI.
        stable = None
        limit = time.monotonic() + 60
        while time.monotonic() < limit:
            windows = self.adb("shell", "dumpsys", "window", timeout=12)
            focus = next((line for line in windows.splitlines() if "mCurrentFocus=" in line), "")
            if "launcher" in focus.lower() and "Not Responding" not in focus:
                stable = stable or time.monotonic()
                if time.monotonic() - stable >= 8:
                    break
            else:
                stable = None
            time.sleep(2)
        else:
            raise RuntimeError("Android не показал стабильный домашний экран после загрузки")
        self.adb("install", "-r", str(apk), timeout=120)
        if not self.adb("shell", "pm", "path", self.cfg["package"]).startswith("package:"):
            raise RuntimeError("Не найден пакет приложения")
        self.appium = self.spawn("appium", [self.cfg["node"], self.cfg["appium_js"], "--address", "127.0.0.1",
                                          "--port", str(self.server), "--session-override", "--log-level", "warn",
                                          "--default-capabilities", json.dumps({"appium:systemPort":self.cfg["system_port"]})])
        for _ in range(45):
            if self.healthy():
                return "started"
            if self.appium.poll() is not None:
                break
            time.sleep(1)
        raise RuntimeError("Appium не готов, см. appium.log")

    def stop(self):
        if self.appium and self.appium.poll() is None:
            self.appium.terminate()
            self.appium.wait(timeout=12)
        if self.owned and self.same():
            self.adb("emu", "kill", check=False)
        if self.emulator and self.emulator.poll() is None:
            try:
                self.emulator.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.emulator.terminate()
                self.emulator.wait(timeout=10)
        self.owned = False
        self.emulator = self.appium = None


def main(config):
    root = config.parent
    cfg = json.loads(config.read_text(encoding="utf8"))
    logging.basicConfig(filename=root/"host.log", level=logging.INFO, format="%(asctime)s %(message)s")
    lock = socket.socket()
    lock.bind(("127.0.0.1", cfg["lock_port"]))
    ipc = Path(cfg["ipc"])
    device = Device(cfg, root)
    idle = Idle(cfg.get("idle_seconds", 3600))
    last = None
    response = {"state":"off"}
    logging.info("ready, idle=%s", idle.seconds)
    try:
        while not (root/"shutdown").exists():
            try:
                token, job = demand(ipc/"request.json", time.time())
                if token and token != last:
                    logging.info("job %s", job)
                    write(ipc/"response.json", dict(token=token, state="starting"))
                    try:
                        mode = device.ensure()
                        response = dict(token=token, state="ready", mode=mode, job=job)
                        logging.info("%s job %s", mode, job)
                    except Exception as exc:
                        logging.exception("start")
                        response = dict(token=token, state="failed", error=str(exc)[:300])
                        device.stop()
                last = token
                if idle.expired(bool(token), time.monotonic()) and device.owned:
                    device.stop()
                    logging.info("stopped after idle")
                    response = {"state":"off"}
                if not token and device.owned:
                    response = dict(state="idle", remaining=max(0, int(idle.seconds-(time.monotonic()-idle.since))))
                if token or device.owned or response["state"] == "off":
                    write(ipc/"response.json", response)
                    if response["state"] == "off":
                        response = {"state":"waiting"}
            except (OSError, subprocess.SubprocessError):
                logging.exception("host")
            time.sleep(2)
    finally:
        device.stop()
        write(ipc/"response.json", {"state":"off"})


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).with_name("profile.json").resolve())
