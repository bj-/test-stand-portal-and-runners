import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import legacy_power as power


PROJECT = "legacy-one"
APP, DB = "1" * 64, "2" * 64


class LegacyPowerCliTests(unittest.TestCase):
    def test_dispatch_and_options(self):
        for action in ("start", "stop", "pause", "resume", "observe"):
            with self.subTest(action=action), patch.object(power, "compose_change") as compose, patch.object(power, "change") as change, patch.object(power, "publish") as publish:
                result = power.main(["--project", PROJECT, "--state-file", "state.json", "--docker", "docker-custom", "--project-directory", "root", "--env-file", "a.env", "--env-file", "b.env", "--compose-file", "a.yaml", "--compose-file", "b.yaml", action])
                self.assertEqual(result, 0)
                publish.assert_called_once_with("state.json", ["docker-custom"], PROJECT)
                if action in ("start", "stop"):
                    compose.assert_called_once_with(["docker-custom"], PROJECT, action, compose_files=["a.yaml", "b.yaml"], project_directory="root", env_files=["a.env", "b.env"])
                elif action != "observe":
                    change.assert_called_once_with(["docker-custom"], PROJECT, action)
                else:
                    compose.assert_not_called()
                    change.assert_not_called()

    def test_error_still_publishes(self):
        with patch.object(power, "compose_change", side_effect=power.PowerError("failure")), patch.object(power, "publish") as publish:
            self.assertEqual(power.main(["--project", PROJECT, "--state-file", "state.json", "start"]), 1)
            publish.assert_called_once()

    def test_unknown_observation(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(power, "containers", side_effect=power.PowerError("offline")):
            file = Path(directory) / "state.json"
            self.assertEqual(power.main(["--project", PROJECT, "--state-file", str(file), "observe"]), 0)
            value = json.loads(file.read_text())
            self.assertIsNone(value["state"])
            self.assertIn("observed_at", value)
            self.assertEqual(list(Path(directory).glob("*.part")), [])

    def test_invalid_states_have_no_side_effect(self):
        for before in ({}, {APP: "running", DB: "exited"}, {APP: "paused"}):
            with self.subTest(before=before), patch.object(power, "containers", return_value=before), patch.object(power, "_run") as run:
                with self.assertRaises(power.PowerError):
                    power.compose_change(["docker"], PROJECT, "start", compose_files=["a.yaml"])
                run.assert_not_called()
        with patch.object(power, "containers") as observe:
            with self.assertRaises(power.PowerError):
                power.compose_change(["docker"], PROJECT, "stop", compose_files=[])
            observe.assert_not_called()

    def test_compose_command_and_ids(self):
        for action, before, after in (("start", "exited", "running"), ("stop", "running", "exited")):
            with self.subTest(action=action), patch.object(power, "containers", side_effect=[{APP: before}, {APP: after}]), patch.object(power, "_inspect", side_effect=[{APP: before}, {APP: after}]), patch.object(power, "_run", return_value=APP) as run:
                power.compose_change(["docker"], PROJECT, action, compose_files=["a.yaml", "b.yaml"], env_files=["a.env", "b.env"], project_directory="root")
                prefix = ("compose", "--project-name", PROJECT, "--project-directory", "root", "--env-file", "a.env", "--env-file", "b.env", "-f", "a.yaml", "-f", "b.yaml")
                operation = ("start", "--wait", "--wait-timeout", "60") if action == "start" else ("stop",)
                self.assertEqual(run.call_args_list[1].args, (["docker"], *prefix, *operation))
                self.assertEqual(run.call_args_list[1].kwargs, {"timeout": 120})

    def test_mismatched_compose_ids_fail_before_mutation(self):
        with patch.object(power, "containers", return_value={APP: "running"}), patch.object(power, "_inspect", return_value={DB: "running"}), patch.object(power, "_run", return_value=DB) as run:
            with self.assertRaises(power.PowerError):
                power.compose_change(["docker"], PROJECT, "stop", compose_files=["a.yaml"])
            self.assertEqual(run.call_count, 1)

    def test_failed_command_and_changed_final_ids_fail(self):
        for final in ({DB: "running"}, {APP: "exited"}):
            with self.subTest(final=final), patch.object(power, "containers", side_effect=[{APP: "exited"}, final]), patch.object(power, "_inspect", return_value={APP: "exited"}), patch.object(power, "_run", return_value=APP):
                with self.assertRaises(power.PowerError):
                    power.compose_change(["docker"], PROJECT, "start", compose_files=["a.yaml"])
        with patch.object(power, "containers", return_value={APP: "exited"}), patch.object(power, "_inspect", return_value={APP: "exited"}), patch.object(power, "_run", side_effect=[APP, power.PowerError("failure")]):
            with self.assertRaises(power.PowerError):
                power.compose_change(["docker"], PROJECT, "start", compose_files=["a.yaml"])

    def test_wrong_labels_and_invalid_ids(self):
        for ids, output in (([APP], f"{APP} wrong false running"), ([APP], ""), (["short"], ""), ([APP, APP], "")):
            with self.subTest(ids=ids), patch.object(power, "_run", return_value=output):
                with self.assertRaises(power.PowerError):
                    power._inspect(["docker"], PROJECT, ids)


if __name__ == "__main__":
    unittest.main()
