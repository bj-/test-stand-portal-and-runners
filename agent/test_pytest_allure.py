"""Набор приемки не может завершиться успешно без обязательного отчета."""

import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

with patch.dict(os.environ, {"PORTAL_URL": "https://portal.invalid", "AGENT_TOKEN": "fixture-agent"}):
    spec = importlib.util.spec_from_file_location("fixture_portal_agent", Path(__file__).with_name("agent.py"))
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)


class PytestAllureTests(unittest.TestCase):
    def run_with(self, suite, allure):
        job = {"project": "FIXTURE", "suite": "API.yaml", "env": "fixture", "requested_by": "fixture",
               "destructive": False, "tags": [], "groups": []}
        with patch.object(agent, "pytest_venv", return_value=Path("python")), \
                patch.object(agent.subprocess, "run", return_value=Mock(stdout=suite)), \
                patch.object(agent, "stream", return_value=0), \
                patch.object(agent, "allure_single_file", return_value=allure), \
                patch.object(agent, "write_pytest_run", return_value="fixture-run") as write:
            try:
                return agent.run_pytest(Mock(cancel=False), 1, job, Path("tests"), Path("results"))
            finally:
                if allure is None and suite != "{}":
                    write.assert_not_called()
                else:
                    self.assertEqual(write.call_args.args[-1], allure)

    def test_required_report_is_missing(self):
        with self.assertRaisesRegex(RuntimeError, "Обязательный Allure-отчет не собран"):
            self.run_with('{"require_allure": true}', None)

    def test_required_report_is_saved(self):
        self.assertEqual(self.run_with('{"require_allure": true}', Path("allure.html")), (0, "fixture-run"))

    def test_existing_suites_without_option_are_unchanged(self):
        self.assertEqual(self.run_with("{}", None), (0, "fixture-run"))
