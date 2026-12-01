"""Browser contract with a fake Playwright API; no browser dependency."""

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from runners.web import __main__ as adapter
from runners.web.settings import validate_options


class WebAdapterTests(unittest.TestCase):
    def test_options(self):
        self.assertEqual(validate_options({})["expected_title"], "Stand Demo")
        for options in [[], {"unknown": 1}, {"timeout_seconds": False}, {"timeout_seconds": float("inf")}, {"expected_title": ""}]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                validate_options(options)

    def test_assertions_failure_evidence_and_navigation_infrastructure(self):
        for failure, code in [(None, 0), ("assertion", 1), ("navigation", 2)]:
            manager, playwright, browser, context, page = [MagicMock() for _ in range(5)]
            manager.__enter__.return_value = playwright
            playwright.chromium.launch.return_value = browser
            browser.new_context.return_value = context
            context.new_page.return_value = page
            page.goto.return_value = SimpleNamespace(ok=True)
            expectation = MagicMock()
            if failure == "assertion":
                expectation.to_have_title.side_effect = AssertionError("wrong title")
            if failure == "navigation":
                page.goto.side_effect = RuntimeError("unavailable")
            fake = SimpleNamespace(sync_playwright=lambda: manager, expect=lambda _target: expectation)
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary, patch.dict(sys.modules, {"playwright.sync_api": fake}):
                checks, actual = adapter.run("http://stand", validate_options({}), Path(temporary), "run-neutral")
                self.assertEqual(actual, code)
                self.assertEqual(any(not item["passed"] for item in checks), bool(code))
                self.assertTrue((Path(temporary) / "console.json").exists())
                if code:
                    page.screenshot.assert_called_once()
                    context.tracing.stop.assert_called_once_with(path=str(Path(temporary) / "trace.zip"))
                else:
                    page.screenshot.assert_not_called()
                    context.tracing.stop.assert_called_once_with()
                context.close.assert_called_once()
                browser.close.assert_called_once()

    def test_missing_runtime_writes_infrastructure_result(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"RUN_TARGET": "http://stand", "RUN_OUTPUT": temporary}, clear=True), patch.object(adapter, "run", side_effect=ImportError("playwright")):
            self.assertEqual(adapter.main(), 2)
            result = json.loads((Path(temporary) / "checks.json").read_text(encoding="utf-8"))
            self.assertFalse(result["checks"][0]["passed"])


if __name__ == "__main__":
    unittest.main()
