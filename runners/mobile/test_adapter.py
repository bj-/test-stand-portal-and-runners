"""Appium contract with stubbed HTTP requests; no device or credentials."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from runners.mobile import __main__ as adapter
from runners.mobile.settings import validate_options


class MobileAdapterTests(unittest.TestCase):
    def test_options_require_explicit_session_and_copy_capabilities(self):
        for options in [[], {"unknown": 1}, {"create_session": "true"}, {"create_session": True}, {"capabilities": {"platformName": "Android"}}, {"timeout_seconds": float("nan")}, {"create_session": True, "capabilities": {"value": object()}}]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                validate_options(options)
        original = {"create_session": True, "capabilities": {"platformName": "Android", "appium:options": {"noReset": True}}}
        clean = validate_options(original)
        clean["capabilities"]["appium:options"]["noReset"] = False
        self.assertTrue(original["capabilities"]["appium:options"]["noReset"])

    def test_connectivity_never_implies_device_acceptance(self):
        with patch.object(adapter, "request", return_value={"value": {"ready": True}}) as request:
            checks, metrics, code = adapter.run("http://appium", validate_options({}), "run-neutral")
        self.assertEqual(code, 0)
        self.assertEqual(request.call_count, 1)
        self.assertIn("device not verified", checks[0]["message"])
        self.assertFalse(metrics["device_verified"])
        self.assertFalse(metrics["session_requested"])

    def test_explicit_session_created_and_closed_without_secrets_in_result(self):
        options = validate_options({"create_session": True, "capabilities": {"platformName": "Android", "appium:token": "secret-neutral"}})
        replies = [{"value": {"ready": True}}, {"value": {"sessionId": "session-neutral", "capabilities": options["capabilities"]}}, {"value": None}]
        with patch.object(adapter, "request", side_effect=replies) as request:
            checks, metrics, code = adapter.run("http://appium", options, "run-neutral")
        self.assertEqual(code, 0)
        self.assertTrue(metrics["session_created"])
        self.assertTrue(metrics["session_closed"])
        self.assertFalse(metrics["device_verified"])
        self.assertEqual(request.call_args_list[1].args[5]["capabilities"]["alwaysMatch"], options["capabilities"])
        self.assertEqual(request.call_args_list[2].args[1], "/session/session-neutral")
        self.assertNotIn("secret-neutral", json.dumps([checks, metrics]))
        self.assertNotIn("session-neutral", json.dumps([checks, metrics]))

    def test_not_ready_and_failed_session_are_infrastructure(self):
        cases = [({"value": {"ready": False}}, {}), ({"value": {"ready": True}}, {"create_session": True, "capabilities": {"platformName": "Android"}})]
        for status, raw in cases:
            with self.subTest(raw=raw), patch.object(adapter, "request", side_effect=[status, OSError("secret-neutral")]):
                checks, metrics, code = adapter.run("http://appium", validate_options(raw), "run-neutral")
            self.assertEqual(code, 2)
            self.assertFalse(checks[-1]["passed"])
            self.assertNotIn("secret-neutral", json.dumps([checks, metrics]))

    def test_unavailable_appium_writes_safe_result(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"RUN_TARGET": "http://appium", "RUN_OUTPUT": temporary}, clear=True), patch.object(adapter, "request", side_effect=OSError("secret-neutral")):
            self.assertEqual(adapter.main(), 2)
            text = (Path(temporary) / "checks.json").read_text(encoding="utf-8")
            self.assertNotIn("secret-neutral", text)
            self.assertFalse(json.loads(text)["metrics"]["device_verified"])


if __name__ == "__main__":
    unittest.main()
