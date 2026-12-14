import json
from pathlib import Path
import tomllib
import unittest


class ReleaseManifestTests(unittest.TestCase):
    def test_documented_modules_and_package_versions_agree(self):
        root = Path(__file__).resolve().parents[1]

        def read(path):
            return (root / path).read_text(encoding="utf-8")

        info = json.loads(read("versions.json"))
        modules = info["modules"]
        self.assertEqual(set(modules), {"portal-api", "portal-ui", "agent", "runner-newman", "stands",
                                        "monitoring", "scheduler", "updater", "installer", "local-launcher", "site-deployment",
                                        "recipe-api-stack", "recipe-node-libatomic"})
        for version in (info["release"], *modules.values()):
            self.assertRegex(version, r"\A(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}\Z")
        self.assertEqual(info["release"], read("VERSION").strip())
        self.assertEqual(modules["portal-api"], tomllib.loads(read("backend/pyproject.toml"))["project"]["version"])
        ui = json.loads(read("frontend/package.json"))
        lock = json.loads(read("frontend/package-lock.json"))
        self.assertEqual({ui["version"], lock["version"], lock["packages"][""]["version"]}, {modules["portal-ui"]})
        self.assertEqual(modules["runner-newman"], read("runner/VERSION").strip())
        self.assertIn(f'VERSION = "{modules["scheduler"]}"', read("scheduler/worker.py"))
