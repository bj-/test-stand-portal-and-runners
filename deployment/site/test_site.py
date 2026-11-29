import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase, main, mock


SCRIPT = Path(__file__).with_name("site.py")
spec = importlib.util.spec_from_file_location("deployment_site", SCRIPT)
site = importlib.util.module_from_spec(spec)
spec.loader.exec_module(site)


class SiteTests(TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.directory).resolve()
        self.config = self.root / "site.json"
        self.make("site.env", "TOKEN_FROM_FILE='synthetic value'\n")
        self.make("overlay.yaml", "services: {}\n")
        self.make("active/docker-compose.yaml", "services: {}\n")
        self.make("candidate/docker-compose.yaml", "services: {}\n")
        self.make("candidate/agent/agent.py", "")
        self.profile = {
            "portal": True, "project": "temp-site-test", "project_directory": "@platform",
            "active_release": "current.env", "platform_code": "active",
            "compose_files": ["@platform/docker-compose.yaml", "overlay.yaml"],
            "env_files": ["site.env"],
            "optional_compose_files": ["optional.yaml"],
            "paths": {"PORTAL_DATA": "data"},
            "agents": {"runs": {"env_files": ["site.env"], "from_env": {"AGENT_TOKEN": "TOKEN_FROM_FILE"}}},
        }

    def make(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        return path

    def load(self):
        self.config.write_text(json.dumps({"version": 1, "targets": {"portal": self.profile}}), encoding="utf-8")
        return site.Installation(self.config)

    def test_candidate_overrides_pointer_without_changing_it(self):
        pointer = self.make("current.env", "PORTAL_CODE='active'\nPORTAL_IMAGE='example:active'\n")
        configured = self.load()
        before = pointer.read_bytes()
        current, env = configured.compose("portal", ["config", "--quiet"], {})
        self.assertIn(str(self.root / "active" / "docker-compose.yaml"), current)
        self.assertEqual(env["PORTAL_IMAGE"], "example:active")
        candidate, env = configured.compose("portal", ["config", "--quiet"], {
            "PORTAL_UPDATER_CODE": str(self.root / "candidate"), "PORTAL_UPDATER_IMAGE": "example:candidate"})
        self.assertIn(str(self.root / "candidate" / "docker-compose.yaml"), candidate)
        self.assertIn(str(self.root / "overlay.yaml"), candidate)
        self.assertEqual(env["PORTAL_IMAGE"], "example:candidate")
        self.assertEqual(env["TEST_STANDS_CONFIG_ROOT"], str(self.root))
        self.assertEqual(pointer.read_bytes(), before)

    def test_plan_runs_without_docker_or_env_output(self):
        self.load()
        proc = subprocess.run([sys.executable, str(SCRIPT), "--config", str(self.config), "portal", "plan", "ps"],
                              capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(proc.stdout)[-1], "ps")
        self.assertNotIn("synthetic value", proc.stdout)

    def test_agent_alias_reads_secret_only_into_process_environment(self):
        self.profile["platform_code"] = "candidate"
        command, env = self.load().agent("portal", "runs", {})
        self.assertEqual(command[-1], str(self.root / "candidate" / "agent" / "agent.py"))
        self.assertEqual(env["AGENT_TOKEN"], "synthetic value")
        self.assertNotIn("synthetic value", " ".join(command))

    def test_site_and_platform_relative_paths_cannot_escape_root(self):
        self.profile["env_files"] = ["../.env"]
        with self.assertRaisesRegex(site.SiteError, "leaves its configured root"):
            self.load().compose("portal", ["ps"], {})
        self.profile["env_files"] = []
        self.profile["compose_files"] = ["@platform/../overlay.yaml"]
        with self.assertRaisesRegex(site.SiteError, "leaves its configured root"):
            self.load().compose("portal", ["ps"], {})

    def test_failed_backup_does_not_publish_partial_file(self):
        self.profile["backup"] = {"directory": "backups"}
        loaded = self.load()
        with mock.patch.object(site.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "docker")):
            with self.assertRaises(subprocess.CalledProcessError):
                loaded.backup("portal")
        self.assertEqual(list((self.root / "backups").iterdir()), [])


if __name__ == "__main__":
    main()
