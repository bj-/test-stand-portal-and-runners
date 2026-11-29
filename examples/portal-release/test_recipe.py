"""Регрессия smoke на локальном HTTP transport, без Docker и внешних доступов."""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import smoke
from fixture import ADMIN_TOKEN, BUG, PROJECT, RUN, VIEWER_TOKEN


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        token = self.headers.get("Authorization")
        self.server.requests.append((self.command, self.path, token))
        status = 200
        responses = {
            "/api/health": {"status": "ok"},
            "/api/projects": [{"code": PROJECT, "title": "Portal release fixture"}],
            f"/api/runs?project={PROJECT}": {"total": 1, "items": [{"id": RUN}]},
            f"/api/runs/{RUN}": {"id": RUN, "passed": 1, "results": [{"verdict": "passed"}], "has_allure": False},
            f"/api/bugs?project={PROJECT}": [{"id": BUG, "severity": "minor"}],
            f"/api/stats?project={PROJECT}": {"runs": 1, "tests_executed": 1, "pass_rate": 1.0},
            "/api/auth/me": {"role": "viewer", "is_guest": False},
        }
        body = responses.get(self.path)
        content_type = "application/json"
        if self.path == "/":
            body = '<html><div id="root"></div><script src="/assets/app.js"></script></html>'
            content_type = "text/html"
        elif self.path == "/api/users":
            if token == "Bearer " + ADMIN_TOKEN:
                body = [{"login": "release-" + r, "role": r} for r in ("admin", "tester", "developer", "viewer")]
            else:
                status = 403 if token == "Bearer " + VIEWER_TOKEN else 401
                body = {"detail": "denied"}
        if self.server.fault == "malformed" and self.path == "/api/health":
            body = []
        if self.server.fault == "wrong_status" and self.path == "/api/users":
            status = 200
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        data = body if content_type == "text/html" else json.dumps(body)
        self.wfile.write(data.encode())


class SmokeTransportTests(unittest.TestCase):
    def exercise(self, fault=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.fault, server.requests = fault, []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as output:
                failures = smoke.run(f"http://127.0.0.1:{server.server_port}", output)
                result = json.loads((Path(output) / "results.json").read_text(encoding="utf-8"))
                allure = [json.loads(p.read_text(encoding="utf-8")) for p in (Path(output) / "allure-results").glob("*-result.json")]
                self.assertEqual(len(allure), result["tests"])
                self.assertTrue((Path(output) / "junit.xml").is_file())
                self.assertTrue((Path(output) / "report.md").is_file())
                self.assertEqual(failures, result["failures"])
            self.assertTrue(all(method == "GET" for method, _, _ in server.requests))
            return failures, allure, server.requests
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_success_and_read_only_requests(self):
        failures, _, requests = self.exercise()
        self.assertEqual(failures, 0)
        self.assertEqual(len(requests), 11)
        user_tokens = [token for _, path, token in requests if path == "/api/users"]
        self.assertEqual(user_tokens, ["Bearer " + ADMIN_TOKEN, "Bearer " + VIEWER_TOKEN, None])

    def test_malformed_payload_fails_but_finishes_artifacts(self):
        failures, allure, _ = self.exercise("malformed")
        self.assertEqual(failures, 1)
        self.assertEqual(sum(r["status"] == "failed" for r in allure), 1)
        self.assertTrue(next(r for r in allure if r["status"] == "failed")["name"].startswith("❔"))

    def test_wrong_authorization_status_fails(self):
        failures, _, _ = self.exercise("wrong_status")
        self.assertEqual(failures, 2)

    def test_unreachable_api_writes_all_results(self):
        # Allocate then close a socket so connection failures are immediate.
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_port
        server.server_close()
        with tempfile.TemporaryDirectory() as output:
            self.assertEqual(smoke.run(f"http://127.0.0.1:{port}", output), 11)
            self.assertEqual(len(list((Path(output) / "allure-results").glob("*-result.json"))), 11)


if __name__ == "__main__":
    unittest.main()
