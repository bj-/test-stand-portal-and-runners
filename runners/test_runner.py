"""Runner contract, independent of the local Compose daemon."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from contracts import common, inventory
from runners import runner


FIXTURES = Path(__file__).resolve().parents[1] / "examples/config-repo"


class RunnerContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def config(self, example, **changes):
        value = json.loads((FIXTURES / f"runners-{example}.json").read_text(encoding="utf-8"))
        value.update(workspace=str(self.root / "workspace"), **changes)
        path = self.root / "runner.json"
        common.write_json(path, value)
        return runner.configure(path)

    def test_load_requires_explicit_confirmation_without_any_docker_or_http(self):
        config = self.config("k6")
        with mock.patch.object(runner, "daemon") as daemon:
            for confirmation in (None, "http://other.example.invalid:18080"):
                with self.assertRaisesRegex(ValueError, "confirm-target"):
                    runner.run(config, confirmation)
            daemon.assert_not_called()
        self.assertFalse(config["workspace"].exists())

    def test_deployed_url_does_not_bypass_load_allowlist(self):
        config = self.config("jmeter")
        receipt = self.root / "receipt.json"
        common.write_json(receipt, {"schema_version": 1, "target": "demo-test", "environment": "test", "status": "success",
                                    "sources": [{"id": "app", "sha": "e" * 40}], "build_id": "different",
                                    "urls": {"baseUrl": "http://unexpected.example.invalid:18080/"}})
        with self.assertRaisesRegex(ValueError, "allowed load target"):
            runner.selected_build(config, receipt)

    def test_inventory_and_role_examples_are_valid_without_deploying(self):
        directory, value = common.read_config(FIXTURES / "inventory.json")
        inventory.validate(directory, value)
        for role in ("api", "mobile", "web", "k6", "jmeter"):
            self.assertEqual(self.config(role)["base_url"].count("://"), 1)

    def test_result_schema_generated_for_failed_check(self):
        result = {"role": "api", "run_id": "8" * 32, "status": "failed", "failures": 1,
                  "stand": {"build_id": "demo", "environment": "dev"},
                  "checks": [{"name": "smoke", "passed": False, "duration": 0.03, "message": "planned failure"}]}
        runner.reports(self.root, result, 0)
        generated = json.loads(next((self.root / "allure-results").glob("*-result.json")).read_text(encoding="utf-8"))
        self.assertEqual(generated["status"], "failed")
        self.assertIn("planned failure", (self.root / "junit.xml").read_text(encoding="utf-8"))
