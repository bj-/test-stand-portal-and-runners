"""Targeted offline contract/configuration checks; never launches either engine."""
import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import execute
from settings import validate_exporters, validate_options, validate_origin, validate_run_id


class LoadTests(unittest.TestCase):
    @contextlib.contextmanager
    def output(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("LOAD_TEST_TMP")) as path:
            yield Path(path)

    def test_defaults_and_caps(self):
        self.assertEqual(validate_options({})["vus"], 1)
        self.assertEqual(validate_options({"engine": "jmeter", "vus": 5, "duration_seconds": 60})["engine"], "jmeter")
        for options in ([], {"path": "/"}, {"engine": "other"}, {"vus": True},
                        {"vus": 6}, {"vus": 0}, {"duration_seconds": 4},
                        {"duration_seconds": 61}, {"duration_seconds": 5.0},
                        {"max_error_rate": -0.1}, {"max_error_rate": 1.1},
                        {"max_p95_ms": float("nan")}, {"max_p95_ms": float("inf")},
                        {"max_p95_ms": True}, {"max_p95_ms": 0}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                validate_options(options)

    def test_origin_and_id(self):
        for target in ("http://example.test:8080", "https://example.test", "http://[::1]:8080"):
            validate_origin(target)
        for target in ("file:///tmp/x", "http://example.test/", "http://example.test/path",
                       "http://a:b@example.test", "http://example.test?q=1", "http://example.test#x",
                       "http://example.test:0", "http://bad${x}:80", "http://exa mple.test"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                validate_origin(target)
        validate_run_id("neutral_1-2")
        for value in ("", "x\n", "../run", "x" * 65):
            with self.assertRaises(ValueError):
                validate_run_id(value)

    def test_exporter_validation(self):
        validate_exporters("alloy:4318", "http://alloy:8086/write")
        validate_exporters("", "")
        for endpoint in ("http://alloy:4318", "alloy", "alloy:4318/v1/metrics", "user@alloy:4318"):
            with self.assertRaises(ValueError):
                validate_exporters(endpoint, "")
        for endpoint in ("http://alloy/write", "http://alloy:8086/", "http://alloy:8086/write?db=x"):
            with self.assertRaises(ValueError):
                validate_exporters("", endpoint)

    def test_k6_config_and_no_environment_override(self):
        with self.output() as output, patch.dict(os.environ, {"K6_VUS": "1000", "HTTP_PROXY": "bad"}):
            command, env = execute.child_configuration("k6", validate_options({}), "http://target:80", "run", output, "alloy:4318", "")
            self.assertEqual(command[:2], ["k6", "run"])
            self.assertEqual(env["K6_OTEL_EXPORTER_TYPE"], "http")
            self.assertEqual(env["K6_OTEL_HTTP_EXPORTER_ENDPOINT"], "alloy:4318")
            self.assertNotIn("K6_VUS", env)
            self.assertNotIn("HTTP_PROXY", env)
            command, env = execute.child_configuration("k6", validate_options({}), "http://target", "run", output, "", "")
            self.assertNotIn("--out", command)
            self.assertNotIn("K6_OTEL_EXPORTER_TYPE", env)

    def test_jmeter_config_export_toggle_and_cli(self):
        with self.output() as output:
            options = validate_options({"engine": "jmeter", "vus": 5})
            for endpoint in ("", "http://alloy:8086/write"):
                command, env = execute.child_configuration("jmeter", options, "https://target:9443", "run", output, "", endpoint)
                self.assertEqual(command[1], "-n")
                for flag in ("-t", "-q", "-l", "-j", "-e", "-o"):
                    self.assertIn(flag, command)
                tree = ET.parse(output / "health.jmx")
                self.assertEqual(tree.find(".//BackendListener").get("enabled"), "true" if endpoint else "false")
                props = (output / "run.properties").read_text()
                self.assertIn("application=stand-run\n", props)
                self.assertIn("target_port=9443\n", props)
                self.assertIn("target_scheme=https\n", props)
                self.assertIn("-Xmx256m", env["HEAP"])

    def test_jmx_neutral_scope_and_spacing(self):
        tree = ET.parse(execute.HERE / "health.jmx")
        self.assertEqual(len(tree.findall(".//HTTPSamplerProxy")), 1)
        props = {node.get("name"): node.text for node in tree.findall(".//HTTPSamplerProxy/*")}
        self.assertEqual(props["HTTPSampler.path"], "/health")
        self.assertEqual(props["HTTPSampler.method"], "GET")
        self.assertEqual(props["HTTPSampler.follow_redirects"], "false")
        self.assertEqual(props["HTTPSampler.auto_redirects"], "false")
        self.assertEqual(tree.find(".//ConstantTimer/stringProp").text, "1000")
        self.assertEqual(tree.find(".//ThreadGroup/stringProp[@name='ThreadGroup.ramp_time']").text, "2")
        self.assertEqual(tree.find(".//ResponseAssertion/intProp").text, "8")

    def test_k6_summary_math(self):
        with self.output() as output:
            path = output / "summary.json"
            path.write_text(json.dumps({"metrics": {
                "http_reqs": {"values": {"count": 20}},
                "health_errors": {"values": {"rate": .05}},
                "http_req_duration": {"values": {"p(95)": 123.5}}}}))
            self.assertEqual(execute.k6_metrics(path), {"requests": 20, "error_rate": .05, "p95_ms": 123.5})

    def test_jmeter_summary_math_and_status(self):
        with self.output() as output:
            path = output / "results.jtl"
            rows = [f"{i},GET /health,{'302' if i == 20 else '200'},true" for i in range(1, 21)]
            path.write_text("elapsed,label,responseCode,success\n" + "\n".join(rows))
            self.assertEqual(execute.jmeter_metrics(path), {"requests": 20, "error_rate": .05, "p95_ms": 19.0})
            for elapsed in ("NaN", "-1", "inf"):
                path.write_text(f"elapsed,label,responseCode,success\n{elapsed},GET /health,200,true\n")
                with self.assertRaises(ValueError):
                    execute.jmeter_metrics(path)

    def test_threshold_equality_and_failures(self):
        options = validate_options({"max_error_rate": .1, "max_p95_ms": 100})
        self.assertTrue(all(c["passed"] for c in execute.evaluate({"requests": 10, "error_rate": .1, "p95_ms": 100}, options, 1)))
        self.assertFalse(any(c["passed"] for c in execute.evaluate({"requests": 10, "error_rate": .2, "p95_ms": 101}, options, 1)))
        for metrics in ({"requests": 0, "error_rate": 0, "p95_ms": 0},
                        {"requests": 1, "error_rate": float("nan"), "p95_ms": 0}):
            with self.assertRaises(ValueError):
                execute.evaluate(metrics, options, 1)

    def test_main_exit_codes_and_atomic_contract(self):
        for expected, error_rate, engine_code in ((0, 0, 0), (1, .5, 0), (2, 0, 7)):
            with self.output() as output:
                def fake_child(command, env, dest, timeout):
                    self.assertEqual(timeout, 55)
                    return engine_code
                with patch.dict(os.environ, {"RUN_OUTPUT": str(output), "LOAD_ENGINE": "k6",
                                             "RUN_OPTIONS": "{}", "RUN_TARGET": "http://target", "RUN_ID": "run"}, clear=True), \
                        patch.object(execute, "run_child", side_effect=fake_child), \
                        patch.object(execute, "k6_metrics", return_value={"requests": 5, "error_rate": error_rate, "p95_ms": 5}):
                    self.assertEqual(execute.main(), expected)
                data = json.loads((output / "checks.json").read_text())
                self.assertTrue(data["checks"])
                for check in data["checks"]:
                    self.assertEqual(set(check), {"name", "passed", "duration", "message"})
                    self.assertIs(type(check["passed"]), bool)
                    self.assertGreaterEqual(check["duration"], 0)
                self.assertFalse((output / "checks.json.tmp").exists())

    def test_engine_mismatch_is_infrastructure_without_child(self):
        with self.output() as output, patch.dict(os.environ, {"RUN_OUTPUT": str(output), "LOAD_ENGINE": "jmeter", "RUN_OPTIONS": "{}"}, clear=True), patch.object(execute, "run_child") as child:
            self.assertEqual(execute.main(), 2)
            child.assert_not_called()

    def test_child_timeout_and_cancel_stop_process(self):
        for failure in (execute.subprocess.TimeoutExpired("engine", 1), execute.Cancelled("cancel")):
            with self.output() as output, patch.object(execute.subprocess, "Popen") as popen, patch.object(execute, "stop_child") as stop:
                popen.return_value.wait.side_effect = failure
                with self.assertRaises(type(failure)):
                    execute.run_child(["engine"], {}, output, 1)
                stop.assert_called_once_with(popen.return_value)
                self.assertIsNone(execute.ACTIVE)


if __name__ == "__main__":
    unittest.main()
