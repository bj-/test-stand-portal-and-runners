"""Playwright checks for the neutral Stand Demo page."""

import json
import os
from pathlib import Path
import sys
import time
import urllib.parse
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


def run(target, options, directory, run_id):
    from playwright.sync_api import expect, sync_playwright

    directory.mkdir(parents=True, exist_ok=True)
    checks, console = [], []
    code = 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(extra_http_headers={"X-Run-ID": run_id})
            context.set_default_timeout(options["timeout_seconds"] * 1000)
            context.tracing.start(screenshots=True, snapshots=True, sources=False)
            page = context.new_page()
            page.on("console", lambda message: console.append({"type": message.type, "text": message.text[:2000]}) if len(console) < 100 else None)
            started = time.monotonic()
            try:
                response = page.goto(target.rstrip("/") + "/", wait_until="domcontentloaded")
                if response is None or not response.ok:
                    raise RuntimeError("Page navigation did not return a successful HTTP response")
                assertions = [
                    ("page title", lambda: expect(page).to_have_title(options["expected_title"], timeout=options["timeout_seconds"] * 1000)),
                    ("page heading", lambda: expect(page.get_by_role("heading", level=1)).to_have_text(options["expected_heading"], timeout=options["timeout_seconds"] * 1000)),
                    ("ready element", lambda: expect(page.get_by_test_id("ready")).to_have_text(options["expected_ready"], timeout=options["timeout_seconds"] * 1000)),
                ]
                for name, assertion in assertions:
                    check_started = time.monotonic()
                    try:
                        assertion()
                        checks.append({"name": name, "passed": True, "duration": time.monotonic() - check_started, "message": ""})
                    except AssertionError:
                        checks.append({"name": name, "passed": False, "duration": time.monotonic() - check_started, "message": "Expected page assertion failed; see failure.png and trace.zip"})
                        code = 1
            except Exception as error:
                checks.append({"name": "web infrastructure", "passed": False, "duration": time.monotonic() - started, "message": f"Browser/navigation error: {type(error).__name__}"})
                code = 2
            finally:
                if code:
                    try:
                        page.screenshot(path=str(directory / "failure.png"), full_page=True)
                    except Exception:
                        console.append({"type": "diagnostic", "text": "Failure screenshot unavailable"})
                context.tracing.stop(path=str(directory / "trace.zip")) if code else context.tracing.stop()
                (directory / "console.json").write_text(json.dumps(console, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                context.close()
        finally:
            browser.close()
    return checks, code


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
        print(f"Web run: {run_id}", flush=True)
        checks, code = run(target, options, directory, run_id)
    except Exception as error:
        checks = [{"name": "web infrastructure", "passed": False, "duration": time.monotonic() - started, "message": f"Infrastructure error: {type(error).__name__}"}]
        code = 2
    try:
        write_result(directory, checks)
    except OSError as error:
        print(f"Cannot write checks.json: {type(error).__name__}", file=sys.stderr)
        return 2
    print(f"Web result: exit {code}; checks.json", flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
