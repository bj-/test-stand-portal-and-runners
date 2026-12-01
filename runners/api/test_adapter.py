"""API adapter contract without Docker or network listeners."""

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from runners.api import __main__ as adapter
from runners.api.settings import validate_options


def response(body):
    result = io.BytesIO(json.dumps(body).encode())
    result.status = 200
    return result


class ApiAdapterTests(unittest.TestCase):
    def test_options_reject_non_json_shapes_and_nonfinite_numbers(self):
        for options in [[], {"unknown": 1}, {"readiness_seconds": True}, {"readiness_seconds": float("nan")}, {"expected_version": ""}]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                validate_options(options)
        self.assertEqual(validate_options({})["expected_version"], "1.0.0")

    def test_module_reuse_success_and_wrong_expectation(self):
        for expected, code in [("1.0.0", 0), ("unexpected", 1)]:
            replies = [response({"status": "ok"}), response({"status": "ok"}), response({"version": "1.0.0"})]
            with self.subTest(expected=expected), patch.object(adapter.urllib.request, "urlopen", side_effect=replies) as request:
                checks, actual = adapter.run("http://stand", validate_options({"expected_version": expected}), "run-neutral")
            self.assertEqual(actual, code)
            self.assertEqual(checks[1]["passed"], code == 0)
            self.assertEqual(request.call_args_list[0].args[0].get_header("X-run-id"), "run-neutral")

    def test_infrastructure_and_invalid_options_write_result(self):
        for raw in ["{}", "[]", '{"readiness_seconds":NaN}']:
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as temporary:
                with patch.dict(os.environ, {"RUN_TARGET": "http://stand", "RUN_OUTPUT": temporary, "RUN_OPTIONS": raw}, clear=True), patch.object(adapter.urllib.request, "urlopen", side_effect=OSError("unavailable")):
                    self.assertEqual(adapter.main(), 2)
                result = json.loads((Path(temporary) / "checks.json").read_text(encoding="utf-8"))
                self.assertFalse(result["checks"][0]["passed"])
                self.assertEqual(list(Path(temporary).iterdir()), [Path(temporary) / "checks.json"])


if __name__ == "__main__":
    unittest.main()
