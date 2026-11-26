import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "fractal_planner.py"


class ScanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, source):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source)

    def cli(self, *args, success=True, script=CLI):
        result = subprocess.run([sys.executable, "-B", str(script), *args], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0 if success else 2, result.stderr)
        return json.loads(result.stdout) if success else result.stderr

    def test_python_finds_src_packages_and_test_references_without_executing_code(self):
        self.write("pyproject.toml", "[project]\nname = 'example'\n")
        self.write("src/pkg/__init__.py", "raise RuntimeError('must not execute')\n")
        self.write("src/pkg/screen.py", "from .support.helper import value\n")
        self.write("src/pkg/other.py", "from .support.helper import value\n")
        self.write("src/pkg/support/helper.py", "value = 42\n")
        self.write("tests/test_screen.py", "import pkg.screen\n")
        self.write("src/pkg/typo.py", "from .missing import name\n")
        self.write("policy.json", json.dumps({"features": {"src": ["src/pkg"]}, "fixed": ["src/pkg/screen.py"]}))
        result = self.cli("scan", "python", "--policy", "policy.json")
        edges = {(e["from"], e["to"]): e for e in result["graph"]["edges"]}
        self.assertTrue(edges["src/pkg/screen.py", "src/pkg/support/helper.py"]["ownership"])
        self.assertFalse(edges["tests/test_screen.py", "src/pkg/screen.py"]["ownership"])
        self.assertTrue(any(d["file"] == "src/pkg/typo.py" and "missing" in d["reason"] for d in result["diagnostics"]))
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]],
                         [("src/pkg/support/helper.py", "src/pkg/helper.py")])
        self.assertEqual(self.cli("scan", "python")["preview"]["moves"], [])

    def test_python_explicit_source_root_resolves_nonstandard_layout(self):
        self.write("modules/acme/service.py", "from acme.helper import value\n")
        self.write("modules/acme/helper.py", "value = 42\n")
        self.write("scripts/import_service.py", "import acme.service\n")
        result = self.cli("scan", "python", "--source-root", "modules")
        edges = {(e["from"], e["to"]) for e in result["graph"]["edges"]}
        self.assertIn(("modules/acme/service.py", "modules/acme/helper.py"), edges)
        self.assertIn(("scripts/import_service.py", "modules/acme/service.py"), edges)

    def test_python_reports_ambiguous_workspace_modules_without_guessing(self):
        self.write("one/pkg/helper.py", "value = 1\n")
        self.write("two/pkg/helper.py", "value = 2\n")
        self.write("entry.py", "from pkg.helper import value\n")
        result = self.cli("scan", "python", "--source-root", "one", "--source-root", "two")
        self.assertTrue(any(d["file"] == "entry.py" and "pkg.helper" in d["reason"]
                            for d in result["diagnostics"]))
        self.assertFalse(any(e["from"] == "entry.py" for e in result["graph"]["edges"]))

    def test_typescript_scans_alias_and_keeps_layout_policy_separate(self):
        self.write("tsconfig.json", '{"compilerOptions":{"baseUrl":".","paths":{"@/*":["src/*"]}}}')
        self.write("src/feature/screen.ts", 'export { value } from "@/feature/helper";\n')
        self.write("src/feature/helper.ts", "export const value = 42;\n")
        self.write("src/feature/screen.test.ts", 'import { value } from "./helper";\n')
        self.write("src/loader.mjs", "export const load = name => import(name);\n")
        self.write("policy.json", json.dumps({"features": {".": ["src/feature"]}, "fixed": ["src/feature/screen.ts"]}))
        result = self.cli("scan", "typescript", "--policy", "policy.json")
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]],
                         [("src/feature/helper.ts", "src/feature/screen/helper.ts")])
        self.assertTrue(any(e["from"] == "src/feature/screen.test.ts" and
                            e["to"] == "src/feature/helper.ts" and not e["ownership"]
                            for e in result["graph"]["edges"]))
        self.assertTrue(any(d["file"] == "src/loader.mjs" for d in result["diagnostics"]))
        self.assertTrue((self.root / "src/feature/helper.ts").is_file())
        self.write("graph.json", json.dumps(result["graph"]))
        self.assertIn("preview only", self.cli("graph.json", "--apply", success=False))
        self.assertEqual(self.cli("graph.json"), result["preview"])

    def test_typescript_scan_requires_compiler_in_fractal_not_in_checkout(self):
        self.write("tsconfig.json", "{}")
        self.write("entry.ts", "export const value = 1;\n")
        dependency = self.root / "node_modules/typescript"
        dependency.parent.mkdir()
        dependency.symlink_to(CLI.parent / "node_modules/typescript", target_is_directory=True)
        with tempfile.TemporaryDirectory() as directory:
            scanner = Path(directory)
            for name in (CLI.name, "dependency_scan.py", "typescript_scan.js"):
                shutil.copyfile(CLI.with_name(name), scanner / name)
            error = self.cli("scan", "typescript", success=False, script=scanner / CLI.name)
        self.assertIn("run npm ci --ignore-scripts in the Fractal checkout", error)

    @unittest.skipUnless(shutil.which("go"), "Go is required for Terraform discovery")
    def test_terraform_scans_calls_without_running_terraform(self):
        self.write("infra/main.tf", 'module "child" { source = "./child" }\n')
        self.write("infra/child/main.tf", 'output "value" { value = 42 }\n')
        result = self.cli("scan", "terraform", "infra")
        self.assertEqual(result["graph"]["modules"], ["infra", "infra/child"])
        self.assertEqual([(e["from"], e["to"]) for e in result["graph"]["calls"]], [("infra", "infra/child")])
        self.assertEqual(result["preview"]["moves"], [])
        self.assertFalse((self.root / "infra/.terraform").exists())
