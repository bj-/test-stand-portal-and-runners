"""Container entrypoint for the neutral HTTP smoke module."""

import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .settings import validate_options


def write_result(directory, checks):
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / (".checks-" + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps({"checks": checks}, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(directory / "checks.json")
    finally:
        temporary.unlink(missing_ok=True)


def load_smoke():
    path = Path(__file__).resolve().parents[2] / "examples" / "http-smoke" / "runner.py"
    spec = importlib.util.spec_from_file_location("http_smoke_adapter", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def probe(target, wait_seconds, run_id):
    """Prove HTTP connectivity separately from the smoke assertions."""
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            request = urllib.request.Request(target.rstrip("/") + "/health", headers={"X-Run-ID": run_id})
            with urllib.request.urlopen(request, timeout=2):
                return
        except urllib.error.HTTPError as error:
            error.close()
            return  # A reachable server with a wrong HTTP status is a test failure.
        except OSError:
            if time.monotonic() >= deadline:
                raise RuntimeError("API connectivity probe failed") from None
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))


def run(target, options, run_id):
    probe(target, options["readiness_seconds"], run_id)
    smoke = load_smoke()
    checks = [
        smoke.check(target, "/health", {"status": "ok"}),
        smoke.check(target, "/version", {"version": options["expected_version"]}),
    ]
    return checks, int(any(not check["passed"] for check in checks))


def main():
    started = time.monotonic()
    directory = Path(os.environ.get("RUN_OUTPUT", "/results"))
    try:
        options = validate_options(json.loads(os.environ.get("RUN_OPTIONS", "{}")))
        target = os.environ["RUN_TARGET"]
        parsed = urllib.parse.urlsplit(target)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("RUN_TARGET must be an HTTP(S) base URL without credentials, query or fragment")
        run_id = os.environ.get("RUN_ID", "")
        print(f"API run: {run_id}", flush=True)
        checks, code = run(target, options, run_id)
    except Exception as error:
        checks = [{"name": "api infrastructure", "passed": False, "duration": time.monotonic() - started, "message": f"Infrastructure error: {type(error).__name__}"}]
        code = 2
    try:
        write_result(directory, checks)
    except OSError as error:
        print(f"Cannot write checks.json: {type(error).__name__}", file=sys.stderr)
        return 2
    print(f"API result: exit {code}; checks.json", flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
