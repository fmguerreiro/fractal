import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class InstalledCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.site = Path(temporary.name) / "site"
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--no-index",
                        "--no-build-isolation", "--target", cls.site, ROOT], check=True)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def fractal(self, *args, **env):
        return subprocess.run([self.site / "bin/fractal", *args], cwd=self.root, capture_output=True, text=True,
                              env={**os.environ, "PYTHONPATH": str(self.site), **env})

    def link_compiler(self, directory):
        modules = directory / "node_modules"
        modules.mkdir(parents=True)
        (modules / "typescript").symlink_to(ROOT / "node_modules/typescript", target_is_directory=True)

    @unittest.skipUnless(shutil.which("node"), "TypeScript scans require Node.js")
    def test_typescript_scan_uses_its_own_compiler_not_the_projects(self):
        home = self.root / "home"
        web = self.root / "web"
        web.mkdir()
        (web / "tsconfig.json").write_text("{}")
        (web / "page.ts").write_text("import { label } from './label';\n")
        (web / "label.ts").write_text("export const label = 1;\n")
        self.link_compiler(self.root)
        missing = self.fractal("scan", "typescript", "web", HOME=str(home))
        self.assertEqual(missing.returncode, 2)
        self.assertIn("npm install --prefix ~/.cache/fractal", missing.stderr)

        self.link_compiler(home / ".cache/fractal")
        found = self.fractal("scan", "typescript", "web", HOME=str(home))
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual([(edge["from"], edge["to"]) for edge in json.loads(found.stdout)["graph"]["edges"]],
                         [("web/page.ts", "web/label.ts")])

    @unittest.skipUnless(shutil.which("go"), "Terraform scans require Go")
    def test_terraform_scan_finds_modules(self):
        (self.root / "infra/network").mkdir(parents=True)
        (self.root / "infra/main.tf").write_text('module "network" {\n  source = "./network"\n}\n')
        (self.root / "infra/network/main.tf").write_text("locals {}\n")
        found = self.fractal("scan", "terraform", "infra")
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual(len(json.loads(found.stdout)["graph"]["calls"]), 1)
