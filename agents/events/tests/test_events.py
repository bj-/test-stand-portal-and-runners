import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer

spec = importlib.util.spec_from_file_location("events_role", Path(__file__).resolve().parents[1] / "role.py")
role = importlib.util.module_from_spec(spec)
spec.loader.exec_module(role)


class EventTests(unittest.TestCase):
    def setUp(self):
        root = os.environ.get("EVENTS_TEST_TMP")
        if root:
            Path(root).mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=root, prefix="unit-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.token = self.root / "token"
        self.token.write_text("unit-test-token-123456789", encoding="utf-8")
        self.hook = self.root / "hook.py"
        self.hook.write_text("import os,sys,json\nfrom pathlib import Path\np=Path('calls')\nwith p.open('a') as f: f.write(json.dumps(dict(os.environ),sort_keys=True)+'\\n')\nsys.exit(7 if sys.argv[1]=='fail' else 0)\n", encoding="utf-8")
        self.cfg = dict(schema_version=1, state_dir=str(self.root / "state"), secret_file=str(self.token), repositories={"demo": dict(source=str(self.root / "repo"), action="build-and-test", target="demo-local", branches=["main"], tags=["v*"])}, hooks={k: [sys.executable, str(self.hook), k] for k in ("build", "ready", "test")})
        self.config_path = self.root / "config.json"
        self.save()
        self.agent = role.Agent(role.load_config(self.config_path))

    def save(self):
        self.config_path.write_text(json.dumps(self.cfg), encoding="utf-8")

    def event(self, delivery="ci-1", **updates):
        return dict(dict(schema_version=1, delivery_id=delivery, repository="demo", ref="refs/heads/main", sha="a" * 40), **updates)

    def execute(self, job_id):
        with self.agent.worker():
            return self.agent.run_one(job_id)

    def test_durable_delivery_and_canonical(self):
        first = self.agent.enqueue(self.event())
        restarted = role.Agent(role.load_config(self.config_path))
        self.assertEqual(first["job_id"], restarted.enqueue(self.event())["job_id"])
        self.assertTrue(restarted.enqueue(self.event("git-1"), "git")["duplicate"])
        self.assertEqual(len(restarted.status()), 1)
        with self.assertRaises(ValueError):
            restarted.enqueue(self.event(sha="b" * 40))

    def test_validation_rejects_commands_and_untrusted_fields(self):
        for event in (self.event(command=["bad"]), self.event(ref="main"), self.event(ref="refs/heads/a..b"), self.event(sha="z" * 40), self.event(repository="unknown"), self.event(delivery_id="bad id"), self.event(ref="refs/heads/other"), self.event(schema_version=True)):
            with self.subTest(event=event), self.assertRaises(ValueError):
                self.agent.enqueue(event)

    def test_chain_env_and_explicit_retry(self):
        first = self.agent.enqueue(self.event())["job_id"]
        self.assertEqual(self.execute(first)["status"], "succeeded")
        calls = [json.loads(x) for x in (self.agent.state / "calls").read_text().splitlines()]
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]["STAND_EVENT_JOB_ID"], first)
        self.assertEqual(calls[0]["STAND_EVENT_SHA"], "a" * 40)
        self.assertEqual(calls[0]["STAND_EVENT_TARGET"], "demo-local")
        self.assertNotIn("Authorization", calls[0])
        retry = self.agent.retry(first)["job_id"]
        self.assertNotEqual(first, retry)
        self.assertEqual(self.agent.status(retry)["retry_of"], first)
        self.assertEqual(self.execute(retry)["status"], "succeeded")
        self.assertEqual(self.agent.enqueue(self.event("another"))["job_id"], first)

    def test_ready_failure_stops_test_and_build_failure_stops_ready(self):
        for stage, count in (("ready", 2), ("build", 1)):
            with self.subTest(stage=stage):
                self.agent.config["hooks"] = copy.deepcopy(self.cfg["hooks"])
                self.agent.config["hooks"][stage][-1] = "fail"
                job_id = self.agent.enqueue(self.event(stage, sha=("b" if stage == "ready" else "c") * 40))["job_id"]
                before = len(list((self.agent.state / "logs").glob("*.log")))
                result = self.execute(job_id)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error"], f"{stage} exited 7")
                self.assertEqual(len(list((self.agent.state / "logs").glob("*.log"))) - before, count)

    def test_worker_lock_and_crash_requires_explicit_retry(self):
        job_id = self.agent.enqueue(self.event())["job_id"]
        with self.agent.worker():
            with self.assertRaises(ValueError):
                with self.agent.worker():
                    pass
            with self.agent.db() as db:
                db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (job_id,))
        with self.agent.worker():
            self.assertEqual(self.agent.status(job_id)["status"], "interrupted")
            self.assertIsNone(self.agent.run_one())
        self.assertNotEqual(self.agent.retry(job_id)["job_id"], job_id)

    def test_config_disallows_load_and_relative_executable(self):
        for mutation in (lambda: self.cfg["repositories"]["demo"].update(action="load"), lambda: self.cfg["hooks"].update(build=["python", "hook.py"])):
            mutation()
            self.save()
            with self.assertRaises(ValueError):
                role.load_config(self.config_path)
            self.cfg["repositories"]["demo"]["action"] = "build-and-test"

    def test_http_auth_accept_status_and_health(self):
        server = HTTPServer(("127.0.0.1", 0), role.handler_for(self.agent))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        with urllib.request.urlopen(base + "/healthz") as response:
            self.assertEqual(response.status, 200)
        data = json.dumps(self.event()).encode()
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(urllib.request.Request(base + "/v1/events", data=data))
        self.assertEqual(error.exception.code, 401)
        error.exception.close()
        headers = {"Authorization": "Bearer " + self.agent.secret()}
        request = urllib.request.Request(base + "/v1/events", data=data, headers=headers)
        with urllib.request.urlopen(request) as response:
            self.assertEqual(response.status, 202)
            job_id = json.load(response)["job_id"]
        with urllib.request.urlopen(urllib.request.Request(base + "/v1/jobs/" + job_id, headers=headers)) as response:
            self.assertEqual(json.load(response)["status"], "queued")
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(urllib.request.Request(base + "/v1/events", data=b"{}", headers=headers))
        self.assertEqual(error.exception.code, 400)
        error.exception.close()

    def test_local_git_all_selected_filters_and_cross_source_dedup(self):
        repo = self.root / "repo"
        def git(*args):
            return subprocess.run(["git", *args], cwd=repo if repo.exists() else self.root, check=True, capture_output=True, text=True).stdout.strip()
        git("init", "--initial-branch=main", str(repo))
        (repo / "file").write_text("neutral\n", encoding="utf-8")
        git("add", "file")
        git("-c", "user.name=Unit", "-c", "user.email=unit@example.invalid", "commit", "-m", "fixture")
        sha = git("rev-parse", "HEAD")
        git("branch", "excluded")
        git("-c", "user.name=Unit", "-c", "user.email=unit@example.invalid", "tag", "-a", "v1", "-m", "fixture")
        ci = self.agent.enqueue(self.event(sha=sha))["job_id"]
        results = self.agent.poll()
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r["job_id"] == ci and r["duplicate"] for r in results))
        self.agent.config["watch"] = {"mode": "selected", "repositories": []}
        self.assertEqual(self.agent.poll(), [])
        self.agent.config["watch"]["repositories"] = ["demo"]
        self.assertEqual(len(self.agent.poll()), 2)
        self.assertEqual(len(self.agent.status()), 1)


if __name__ == "__main__":
    unittest.main()
