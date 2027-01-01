import importlib.util
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "fractal_planner.py"
MIXED_GRAMMARS = all(importlib.util.find_spec(name) for name in
                     ("tree_sitter", "tree_sitter_lua", "tree_sitter_ruby"))


class AutoScanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def put(self, name, contents):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    def files(self):
        return {str(path.relative_to(self.root)): path.read_bytes()
                for path in self.root.rglob("*") if path.is_file()}

    def command(self, *args, no_site=False, empty_path=False):
        env = os.environ.copy()
        if empty_path:
            env["PATH"] = ""
        return subprocess.run([sys.executable, *(["-S"] if no_site else []), "-B", str(CLI), *args],
                              cwd=self.root, env=env, capture_output=True, encoding="utf-8")

    def json_command(self, *args, status=0, **kwargs):
        result = self.command(*args, **kwargs)
        self.assertEqual(result.returncode, status, result.stderr)
        return json.loads(result.stdout)

    def test_empty_scan_and_detect_are_successful(self):
        self.put("README.txt", "nothing to scan\n")
        for args in (("detect",), ("scan",), ("scan", "auto")):
            with self.subTest(args=args):
                result = self.json_command(*args)
                self.assertEqual(result["languages"], {})
                self.assertEqual(result["diagnostics"], [])
                if args[0] == "scan":
                    self.assertEqual(result["reports"], {})
                    self.assertEqual(result["errors"], {})

    def test_markdown_preserves_partial_results_and_quotes_paths(self):
        self.put("app.py", "from helper import value\n")
        self.put("helper.py", "value = 1\n")
        self.put("odd`dir\n# heading/broken.py", "def broken(:\n")
        self.put("App.vue", "<div />")
        before = self.files()
        result = self.command("scan", "--format", "markdown", empty_path=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("_app/helper.py", result.stdout)
        self.assertIn("sole consumer", result.stdout)
        self.assertIn("node", result.stdout)
        self.assertIn(r"odd\x60dir\n# heading/broken.py", result.stdout)
        self.assertNotIn("\n# heading", result.stdout)
        self.assertEqual(self.files(), before)

    def test_detect_and_scan_respect_directory_scope(self):
        self.put("inside/a.py", "value = 1\n")
        self.put("inside/b.py", "value = 2\n")
        self.put("outside/other.rb", "VALUE = 3\n")
        for args in (("detect", "inside"), ("scan", "inside"), ("scan", "auto", "inside")):
            with self.subTest(args=args):
                result = self.json_command(*args)
                self.assertEqual(result["languages"], {
                    "python": {"files": 2, "missing": [], "scanner": "python"}})
                self.assertEqual(result["diagnostics"], [])
                if args[0] == "scan":
                    self.assertEqual(set(result["reports"]), {"python"})
                    self.assertEqual(result["errors"], {})
                    files = result["reports"]["python"]["graph"]["files"]
                    self.assertEqual({file["path"] for file in files}, {"inside/a.py", "inside/b.py"})

    @unittest.skipUnless(shutil.which("go"), "Terraform scans require Go")
    def test_invalid_code_policy_preserves_terraform_recommendations(self):
        self.put("app.py", "value = 1\n")
        self.put("infra/main.tf", "locals {}\n")
        self.put("invalid.json", "{")
        for policy in ("invalid.json", "missing.json"):
            with self.subTest(policy=policy):
                result = self.json_command("scan", "--policy", policy, "--recommend", status=2)
                self.assertEqual(set(result["errors"]), {"python"})
                self.assertIn("recommendations", result["reports"]["terraform"])

    def test_shared_scanner_is_reported_once_even_when_tool_missing(self):
        self.put("App.svelte", "<div>Hello</div>\n")
        self.put("App.vue", "<template><div /></template>\n")
        detected = self.json_command("detect", empty_path=True)
        self.assertEqual(set(detected["languages"]), {"svelte", "vue"})
        for info in detected["languages"].values():
            self.assertEqual(info["files"], 1)
            self.assertEqual(info["scanner"], "svelte")
            self.assertIn("node", info["missing"])
        scanned = self.json_command("scan", status=2, empty_path=True)
        self.assertEqual(scanned["languages"], detected["languages"])
        self.assertEqual(scanned["reports"], {})
        self.assertEqual(set(scanned["errors"]), {"svelte"})
        self.assertTrue(scanned["errors"]["svelte"])
        markdown = self.command("scan", "--format", "markdown", empty_path=True)
        self.assertEqual(markdown.returncode, 2)
        self.assertIn("vue", markdown.stdout)
        self.assertIn("svelte", markdown.stdout)

    def test_shared_scanner_success_includes_both_component_languages(self):
        self.put("App.svelte", "<div>Hello</div>\n")
        self.put("App.vue", "<template><div /></template>\n")
        detected = self.json_command("detect")
        missing = detected["languages"]["svelte"]["missing"]
        if missing:
            self.skipTest("Component scanner dependencies unavailable: " + ", ".join(missing))
        result = self.json_command("scan")
        self.assertEqual(result["errors"], {})
        self.assertEqual(set(result["reports"]), {"svelte"})
        self.assertEqual(result["languages"]["vue"]["scanner"], "svelte")
        files = result["reports"]["svelte"]["graph"]["files"]
        self.assertEqual({file["path"] for file in files}, {"App.svelte", "App.vue"})
        markdown = self.command("scan", "--format", "markdown")
        self.assertEqual(markdown.returncode, 0, markdown.stderr)
        self.assertIn("vue", markdown.stdout)
        self.assertIn("svelte", markdown.stdout)

    def test_partial_scan_keeps_successful_report_and_prints_errors(self):
        self.put("ok.py", "value = 1\n")
        self.put("unavailable.rb", "VALUE = 1\n")
        result = self.json_command("scan", status=2, no_site=True)
        self.assertEqual(set(result["languages"]), {"python", "ruby"})
        self.assertEqual(result["languages"]["python"]["missing"], [])
        self.assertIn("tree_sitter", result["languages"]["ruby"]["missing"])
        self.assertIn("tree_sitter_ruby", result["languages"]["ruby"]["missing"])
        self.assertEqual(set(result["reports"]), {"python"})
        self.assertEqual(set(result["errors"]), {"ruby"})
        self.assertTrue(result["errors"]["ruby"])
        self.assertIn("graph", result["reports"]["python"])

    def test_partial_failure_prevents_both_diff_and_apply(self):
        self.put("unavailable.rb", "VALUE = 1\n")
        self.put("policy.json", "{}")
        before = self.files()
        for flag in ("--diff", "--apply"):
            with self.subTest(flag=flag):
                result = self.command("scan", "auto", "--policy", "policy.json", flag, no_site=True)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("tree_sitter", result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(self.files(), before)

    def test_unsupported_scanner_blocks_otherwise_valid_moves(self):
        self.mixed_project()
        self.put("other.py", "value = 1\n")
        before = self.files()
        result = self.command("scan", "--apply", "--policy", "policy.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("python does not support", result.stderr)
        self.assertEqual(self.files(), before)

    def test_writes_require_policy_and_checkout_root(self):
        self.put(".git", "gitdir: elsewhere\n")
        self.put("feature/helper.py", "value = 1\n")
        self.put("feature/screen.py", "from helper import value\n")
        self.put("policy.json", json.dumps({"movable": ["feature/helper.py"]}))
        before = self.files()
        for args in (("scan", "--diff"), ("scan", "--apply"),
                     ("scan", "feature", "--policy", "policy.json", "--diff"),
                     ("scan", "feature", "--policy", "policy.json", "--apply")):
            with self.subTest(args=args):
                result = self.command(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(self.files(), before)

    def mixed_project(self):
        self.put("feature/helper.lua", "return {}\n")
        self.put("feature/screen.lua", "local h = require 'feature.helper' -- keep\n")
        self.put("feature/helper.rb", "VALUE = 42\n")
        self.put("feature/screen.rb", "require_relative 'helper'\n")
        self.put("policy.json", json.dumps({"movable": ["feature/helper.lua", "feature/helper.rb"]}))

    @unittest.skipUnless(MIXED_GRAMMARS, "Lua and Ruby parsers unavailable")
    def test_mixed_diff_and_apply_move_and_rewrite_both_languages(self):
        self.mixed_project()
        before = self.files()
        args = ("scan", "auto", "--policy", "policy.json")
        preview = self.json_command(*args, "--diff")
        self.assertEqual(self.files(), before)
        self.assertEqual(set(preview["reports"]), {"lua", "ruby"})
        self.assertEqual(preview["errors"], {})
        self.assertIn("feature.screen.helper", preview["reports"]["lua"]["diff"])
        self.assertIn("screen/helper", preview["reports"]["ruby"]["diff"])
        applied = self.json_command(*args, "--apply")
        self.assertEqual(applied["errors"], {})
        for language in ("lua", "ruby"):
            self.assertEqual(applied["reports"][language]["diff"], preview["reports"][language]["diff"])
        self.assertFalse((self.root / "feature/helper.lua").exists())
        self.assertFalse((self.root / "feature/helper.rb").exists())
        self.assertEqual((self.root / "feature/screen/helper.lua").read_text(), "return {}\n")
        self.assertEqual((self.root / "feature/screen/helper.rb").read_text(), "VALUE = 42\n")
        self.assertEqual((self.root / "feature/screen.lua").read_text(),
                         "local h = require 'feature.screen.helper' -- keep\n")
        self.assertEqual((self.root / "feature/screen.rb").read_text(),
                         "require_relative 'screen/helper'\n")

    @unittest.skipUnless(MIXED_GRAMMARS, "Lua and Ruby parsers unavailable")
    def test_later_scanner_refusal_leaves_earlier_scanner_unchanged(self):
        self.mixed_project()
        self.put("feature/screen.rb", "require_relative 'helper'\nrequire_relative name\n")
        before = self.files()
        lua = self.json_command("scan", "lua", "--policy", "policy.json", "--diff")
        self.assertIn("feature.screen.helper", lua["diff"])
        self.assertEqual(self.files(), before)
        for flag in ("--diff", "--apply"):
            with self.subTest(flag=flag):
                result = self.command("scan", "auto", "--policy", "policy.json", flag)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("dynamic", result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(self.files(), before)
