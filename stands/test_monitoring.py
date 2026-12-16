"""The host inventory must not modify Docker or interfere with job claims."""
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from stands import monitoring as m, worker


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = {"work_root": self.root, "host_id": "local"}

    def test_docker_without_console_on_windows(self):
        with patch.object(subprocess, "run") as run:
            run.return_value.stdout = "desktop-linux\n"
            self.assertEqual(m.docker("context", "show"), "desktop-linux")
            self.assertEqual(run.call_args.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_all_states_and_references_from_stopped_container(self):
        rows = {
            "container": [["aa", "/db", "demo", "db", "exited", None, "db:1", "sha256:00", ["data"], ["n"]]],
            "image": [["sha256:00", ["db:1"], None, None, 100], ["sha256:01", None, None, None, 10]],
            "volume": [["data", "demo"], ["unused", None]],
            "network": [["n", "demo_default", "demo", 0]],
        }
        with patch.object(m, "inspect_rows", side_effect=rows.get), patch.object(m, "container_stats", return_value={}):
            items = {r["name"]: r for r in m.inventory({"data": 123})}
        self.assertFalse(items["db"]["in_use"])
        self.assertEqual(items["db"]["state"], "exited")
        self.assertTrue(all(items[k]["in_use"] for k in ("data", "db:1", "demo_default")))
        self.assertEqual(items["data"]["size_bytes"], 123)
        self.assertIsNone(items["unused"]["size_bytes"])
        self.assertFalse(items["sha256:01"]["in_use"])

    def test_history_retained_and_host_checked(self):
        path = self.root / "stands" / "stand-test"
        path.mkdir(parents=True)
        project = "stand-" + "a" * 32
        identity = path / ".worker-identity.json"
        identity.write_text(json.dumps({"stand": path.name, "target_host": "local"}))
        (path / "execution.json").write_text(json.dumps({"workspace": str(path), "project_name": project,
                                                        "status": "deleted", "sources": ["private"]}))
        self.assertEqual(m.bindings(self.config), [{"stand_id": path.name, "compose_project": project, "build_id": None}])
        identity.write_text(json.dumps({"stand": path.name, "target_host": "other"}))
        with self.assertRaises(ValueError):
            m.bindings(self.config)

    def test_remote_docker_rejected_before_inventory(self):
        with patch.dict(m.os.environ, DOCKER_HOST="tcp://remote.invalid", DOCKER_CONTEXT=""), patch.object(m, "docker") as run:
            self.assertFalse(m.collect(self.config)["complete"])
            run.assert_not_called()

    def test_timeout_not_empty_success_and_no_job_claim(self):
        api = Mock()
        with patch.object(m, "local_root", side_effect=subprocess.TimeoutExpired("docker", 10)):
            self.assertFalse(m.publish(self.config, api))
        api.request.assert_called_once()
        method, path, body = api.request.call_args.args
        self.assertEqual((method, path, body["complete"]), ("POST", "infrastructure", False))

    def test_counters_and_disk_size_cache(self):
        config = {**self.config, "monitor_disk_path": self.root}
        cache = {}
        with (patch.object(m, "local_root", return_value="/docker"), patch.object(m, "inventory", return_value=[]),
              patch.object(m, "host_counters", side_effect=[(10, 50, 2, 10), (11, 54, 3, 10)] * 2),
              patch.object(m, "volume_sizes", return_value={}) as sizes,
              patch.object(m, "build_cache_usage", return_value={"build_cache_bytes": 42}) as usage):
            first = m.collect(config, cache)
            second = m.collect(config, cache)
        sizes.assert_called_once()
        usage.assert_called_once()
        self.assertEqual((first["build_cache_bytes"], second["build_cache_bytes"]), (42, 42))
        self.assertTrue(first["complete"] and second["complete"])
        self.assertEqual(first["cpu_percent"], 25)
        self.assertEqual(first["memory_used_bytes"], 3)
        self.assertGreater(first["disk_total_bytes"], 0)
        self.assertEqual(m.bytes_value("1.5GiB"), 1536 * 1024**2)
        self.assertEqual(m.bytes_value("4.5MB"), 4500000)
        self.assertIsNone(m.bytes_value("N/A"))

    def test_only_build_cache_is_counted(self):
        rows = "\n".join(json.dumps(dict(Type=kind, Size=size, Reclaimable=reclaimable))
                         for kind, size, reclaimable in [
                             ("Images", "12.5GB", "5.774GB (46%)"),
                             ("Build Cache", "29.36GB", "17.46GB (59%)")])
        with patch.object(m, "docker", return_value=rows) as run:
            result = m.build_cache_usage()
        run.assert_called_once_with("system", "df", "--format", "{{json .}}")
        self.assertEqual(result["build_cache_bytes"], 29360000000)
        self.assertEqual(result["build_cache_reclaimable_bytes"], 17460000000)
        self.assertTrue(result["build_cache_observed_at"].endswith("+00:00"))

    def test_build_cache_zero_unknown_and_unavailable_are_distinct(self):
        for size, reclaimable, expected in [("0B", "0B", 0), ("5GiB", "N/A", None)]:
            row = json.dumps(dict(Type="Build Cache", Size=size, Reclaimable=reclaimable))
            with patch.object(m, "docker", return_value=row):
                self.assertEqual(m.build_cache_usage()["build_cache_reclaimable_bytes"], expected)
        for output in ("", "{}", "invalid", '{"Type":"Build Cache","Size":"1B","Reclaimable":"2B"}'):
            with patch.object(m, "docker", return_value=output):
                self.assertEqual(m.build_cache_usage(), {})
        with patch.object(m, "docker", side_effect=subprocess.TimeoutExpired("docker", 15)):
            self.assertEqual(m.build_cache_usage(), {})

    def test_inventory_command_rejects_option_and_incomplete_batch(self):
        for output in (["--bad"], ["a\nb", '["a", "demo"]']):
            with patch.object(m, "docker", side_effect=output), self.assertRaises(ValueError):
                list(m.inspect_rows("volume"))

    def test_delivery_failure_does_not_end_worker(self):
        event = threading.Event()
        api = Mock()
        def fail(*_):
            event.set()
            raise worker.LeaseLost()
        api.request.side_effect = fail
        with patch.object(m, "collect", return_value={"complete": True}):
            m.publish_loop(self.config, api, event)
        api.request.assert_called_once()

    def test_once_never_requests_a_job(self):
        file = self.root / "config.json"
        token = self.root / "token"
        token.write_text("fixture")
        token.chmod(0o600)
        file.write_text(json.dumps({"schema_version": 1, "host_id": "local", "catalogs": {},
                                    "work_root": str(self.root), "token_file": str(token),
                                    "portal_url": "http://localhost:8080"}))
        with patch.object(m, "publish", return_value=True) as send, patch.object(worker, "Worker") as jobs:
            self.assertEqual(worker.main(["--config", str(file), "--monitor-once"]), 0)
        jobs.assert_not_called()
        send.assert_called_once()
