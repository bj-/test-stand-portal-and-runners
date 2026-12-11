"""Appium connectivity probe and opt-in W3C session lifecycle."""

import json
import os
from pathlib import Path
import sys
import time
import urllib.parse
import urllib.request
import uuid

from .settings import validate_options


def write_result(directory, checks, metrics):
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / (".checks-" + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps({"checks": checks, "metrics": metrics}, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(directory / "checks.json")
    finally:
        temporary.unlink(missing_ok=True)


def request(target, path, options, run_id, method="GET", body=None):
    data = None if body is None else json.dumps(body, allow_nan=False).encode("utf-8")
    headers = {"X-Run-ID": run_id, "Content-Type": "application/json"}
    query = urllib.request.Request(target.rstrip("/") + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(query, timeout=options["timeout_seconds"]) as response:
        if response.status != 200:
            raise RuntimeError("Unexpected Appium HTTP status")
        return json.load(response)


def run(target, options, run_id):
    checks = []
    metrics = {"device_verified": False, "session_requested": options["create_session"], "session_created": False, "session_closed": False}
    started = time.monotonic()
    status = request(target, "/status", options, run_id)
    value = status.get("value") if isinstance(status, dict) else None
    if not isinstance(value, dict) or not isinstance(value.get("ready"), bool):
        raise RuntimeError("Invalid Appium status response")
    checks.append({"name": "Appium connectivity (/status)", "passed": True, "duration": time.monotonic() - started, "message": "Appium HTTP endpoint reachable; device not verified"})
    if not value["ready"]:
        checks.append({"name": "Appium ready", "passed": False, "duration": 0.0, "message": "Appium reports ready=false; device not verified"})
        return checks, metrics, 2
    if not options["create_session"]:
        return checks, metrics, 0
    started = time.monotonic()
    try:
        result = request(target, "/session", options, run_id, "POST", {"capabilities": {"alwaysMatch": options["capabilities"], "firstMatch": [{}]}})
        session_value = result.get("value") if isinstance(result, dict) else None
        session_id = session_value.get("sessionId") if isinstance(session_value, dict) else None
        if not isinstance(session_id, str) or not session_id or session_value.get("error"):
            raise RuntimeError("Appium did not create a W3C session")
        metrics["session_created"] = True
        checks.append({"name": "W3C session creation", "passed": True, "duration": time.monotonic() - started, "message": "Session created from explicit capabilities; device acceptance not performed"})
    except Exception as error:
        checks.append({"name": "W3C session creation", "passed": False, "duration": time.monotonic() - started, "message": f"Session infrastructure error: {type(error).__name__}"})
        return checks, metrics, 2
    started = time.monotonic()
    try:
        result = request(target, "/session/" + urllib.parse.quote(session_id, safe=""), options, run_id, "DELETE")
        if not isinstance(result, dict) or "value" not in result or (isinstance(result["value"], dict) and result["value"].get("error")):
            raise RuntimeError("Appium did not acknowledge session closure")
        metrics["session_closed"] = True
        checks.append({"name": "W3C session closure", "passed": True, "duration": time.monotonic() - started, "message": "Session closed"})
    except Exception as error:
        checks.append({"name": "W3C session closure", "passed": False, "duration": time.monotonic() - started, "message": f"Session cleanup error: {type(error).__name__}; close the session on the Appium host"})
        return checks, metrics, 2
    return checks, metrics, 0


def main():
    started = time.monotonic()
    directory = Path(os.environ.get("RUN_OUTPUT", "/results"))
    metrics = {"device_verified": False, "session_requested": False, "session_created": False, "session_closed": False}
    try:
        options = validate_options(json.loads(os.environ.get("RUN_OPTIONS", "{}")))
        target = os.environ["RUN_TARGET"]
        parsed = urllib.parse.urlsplit(target)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("RUN_TARGET must be an HTTP(S) base URL without credentials, query or fragment")
        run_id = os.environ.get("RUN_ID", "")
        print(f"Mobile run: {run_id}; device acceptance is not performed", flush=True)
        checks, metrics, code = run(target, options, run_id)
    except Exception as error:
        checks = [{"name": "Appium infrastructure", "passed": False, "duration": time.monotonic() - started, "message": f"Appium connectivity/configuration error: {type(error).__name__}; device not verified"}]
        code = 2
    try:
        write_result(directory, checks, metrics)
    except OSError as error:
        print(f"Cannot write checks.json: {type(error).__name__}", file=sys.stderr)
        return 2
    print(f"Mobile result: exit {code}; checks.json", flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
