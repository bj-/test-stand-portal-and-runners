"""Independent roles; no daemon, network, or real credentials required."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import portal_local


def module(relative, name):
    spec = importlib.util.spec_from_file_location(name, portal_local.REPO / relative)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


portal = module("portal/portal.py", "portal_role")
agent = module("agents/stand-worker/worker.py", "worker_role")


class RoleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        for name in ("Dockerfile", "docker-compose.yaml"):
            (self.source / name).write_text("fixture\n", encoding="utf-8")
        self.workspace = self.root / "portal"

    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return portal.main(["--workspace", str(self.workspace), "--portal-source", str(self.source), *args])

    def test_portal_install_is_independent_and_preserves_identity(self):
        self.assertEqual(self.invoke("install", "--bind", "0.0.0.0", "--port", "8765"), 0)
        self.assertFalse((self.workspace / "agent").exists())
        data = portal_local.load_workspace(self.workspace)
        secret = portal_local.env_password(self.workspace)
        with patch.dict(portal_local.os.environ, {"PORTAL_COOKIE_SECURE": "false"}):
            env = portal_local.docker_environment(self.workspace, data)
        self.assertEqual(env["PORTAL_BIND"], "0.0.0.0:8765")
        self.assertNotIn("PORTAL_COOKIE_SECURE", env)  # Compose uses the workspace .env value
        self.assertEqual(self.invoke("install"), 0)
        self.assertEqual(secret, portal_local.env_password(self.workspace))
        self.assertEqual(self.invoke("install", "--bind", "127.0.0.1"), 1)
        with patch.object(portal_local, "check_docker", return_value="docker"), \
             patch.object(portal_local, "run_compose", return_value=0) as run, \
             patch.object(portal_local.agent_local, "stop") as stop:
            for command in ("start", "update"):
                self.assertEqual(self.invoke(command), 0)
                self.assertEqual(run.call_args.args[0][-3:], ["up", "-d", "--build"])
            self.assertEqual(self.invoke("stop"), 0)
            self.assertEqual(run.call_args.args[0][-1], "down")
            stop.assert_not_called()
        self.assertFalse((self.workspace / "agent").exists())

    def test_ordinary_init_preserves_mode_and_rejects_explicit_role_changes(self):
        def invoke(*args):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return portal_local.main(["--workspace", str(self.workspace), *args])

        self.assertEqual(self.invoke("install"), 0)
        self.assertEqual(invoke("init"), 0)
        self.assertEqual(invoke("init", "--with-agent"), 1)
        self.assertEqual(invoke("agent-init"), 1)
        self.assertEqual(invoke("agent-start"), 1)
        self.assertFalse((self.workspace / "agent").exists())

        self.workspace = self.root / "existing-workspace"
        self.assertEqual(invoke("--portal-source", str(self.source), "init", "--with-agent"), 0)
        marker = self.workspace / portal_local.MARKER
        data = json.loads(marker.read_text(encoding="utf-8"))
        data.pop("portal_only")
        data.pop("bind")
        marker.write_text(json.dumps(data), encoding="utf-8")
        token = (self.workspace / "agent/token").read_bytes()
        self.assertEqual(invoke("init", "--with-agent"), 0)
        self.assertEqual(self.invoke("install"), 1)
        self.assertEqual((self.workspace / "agent/token").read_bytes(), token)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), data)

    def test_portal_install_uses_bundle_when_no_source_was_given(self):
        with patch.object(portal_local, "REPO", self.source), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(portal.main(["--workspace", str(self.workspace), "install"]), 0)
        self.assertEqual(portal_local.load_workspace(self.workspace)["portal_source"], str(self.source))

    def test_remote_registration_and_worker_require_no_shared_workspace(self):
        self.assertEqual(self.invoke("install"), 0)
        self.assertEqual(self.invoke("configure-host", "--host", "demo-host"), 0)
        token = self.workspace / "agent/demo-host.token"
        before = token.read_bytes()
        self.assertEqual(self.invoke("configure-host", "--host", "demo-host"), 0)
        self.assertEqual(token.read_bytes(), before)
        self.assertFalse((self.workspace / "agent/config.json").exists())
        with patch.object(portal_local, "check_docker", return_value="docker"), \
             patch.object(portal_local, "run_compose", return_value=0) as run:
            self.assertEqual(self.invoke("register-host", "--host", "demo-host"), 0)
            command = run.call_args.args[0]
            self.assertIn("/config/local-agent/demo-host.token", command)
            self.assertIn("demo-host", command)
        worker_workspace = self.root / "remote-worker"
        options = ["--workspace", str(worker_workspace), "configure", "--portal-url", "https://portal.example.invalid",
                   "--host", "demo-host", "--token-file", str(token)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(agent.main(options), 0)
            self.assertEqual(agent.main(options), 0)
            self.assertEqual(agent.main(["--workspace", str(worker_workspace), "check"]), 0)
        config = json.loads((worker_workspace / "agent/config.json").read_text())
        self.assertEqual(config["host_id"], "demo-host")
        self.assertEqual((worker_workspace / "agent/token").read_bytes(), before)
        self.assertNotIn(str(self.workspace), json.dumps(config))
        with patch.object(agent.worker, "main", return_value=0) as run:
            self.assertEqual(agent.main(["--workspace", str(worker_workspace), "start"]), 0)
            self.assertEqual(run.call_args.args[0], ["--config", str(worker_workspace / "agent/config.json")])


if __name__ == "__main__":
    unittest.main()
