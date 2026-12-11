import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("observability_role", ROOT / "role.py")
role = importlib.util.module_from_spec(spec)
spec.loader.exec_module(role)


class RoleTests(unittest.TestCase):
    def test_repeat_install_preserves_credentials_and_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = Path(temporary) / "installation.env"
            with patch.object(role.subprocess, "run"):
                role.main(["--env-file", str(env), "install", "--stand-target", "host.docker.internal:18080"])
                original = env.read_bytes()
                role.main(["--env-file", str(env), "install"])
            self.assertEqual(env.read_bytes(), original)
            self.assertEqual(role.read_env(env)["STAND_METRICS_TARGET"], "host.docker.internal:18080")

    def test_check_stop_and_update_do_not_remove_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = Path(temporary) / "installation.env"
            env.write_text("OBS_ADMIN_PASSWORD=sample\n", encoding="utf-8")
            for action, endings in [("check", [["config", "--quiet"]]),
                                    ("stop", [["stop"]]),
                                    ("update", [["pull"], ["up", "-d"]])]:
                with self.subTest(action=action), patch.object(role.subprocess, "run") as run:
                    original = env.read_bytes()
                    role.main(["--env-file", str(env), action])
                    self.assertEqual([call.args[0][-len(end):] for call, end in zip(run.call_args_list, endings)], endings)
                    self.assertEqual(run.call_count, len(endings))
                    self.assertEqual(env.read_bytes(), original)

    def test_overrides_are_explicit(self):
        command = role.compose(Path("installation.env"), {})
        self.assertNotIn(str(ROOT / "compose.shared.yaml"), command)
        command = role.compose(Path("installation.env"), {"OBS_SHARED_NETWORK": "sample", "OBS_EXPOSE_PROMETHEUS": "1"})
        self.assertIn(str(ROOT / "compose.shared.yaml"), command)
        self.assertIn(str(ROOT / "compose.prometheus.yaml"), command)

    def test_dashboard_correlates_without_run_id_loki_label(self):
        dashboard = json.loads((ROOT / "grafana/dashboards/stand.json").read_text())
        queries = [target["expr"] for panel in dashboard["panels"] for target in panel["targets"]]
        self.assertTrue(any('engine="k6"' in query for query in queries))
        self.assertTrue(any('engine="jmeter"' in query for query in queries))
        self.assertTrue(any("| json | run_id" in query for query in queries))
        alloy = (ROOT / "config.alloy").read_text()
        self.assertIn('regex = "environment|service|level"', alloy)


if __name__ == "__main__":
    unittest.main()
