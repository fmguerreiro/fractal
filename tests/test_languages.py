import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "fractal_planner.py"


class LanguageContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def run_cli(self, *args, exit_code=0):
        result = subprocess.run([sys.executable, "-B", str(CLI), *args], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, exit_code, result.stderr)
        return result.stdout

    def cli(self, *args):
        return json.loads(self.run_cli(*args))

    def files(self):
        return {path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in self.root.rglob("*")
                if path.is_file() and ".git" not in path.relative_to(self.root).parts}

    def exercise_language(self, language, sources, consumer, observer, dependency, destination):
        for path, content in sources.items():
            self.write(path, content)
        before = self.files()
        default = self.cli("scan", language)
        self.assertEqual(self.files(), before)
        edges = {(edge["from"], edge["to"]): edge for edge in default["graph"]["edges"]}
        self.assertTrue(edges[consumer, dependency]["resolved"])
        self.assertTrue(edges[consumer, dependency]["ownership"])
        self.assertTrue(edges[observer, dependency]["resolved"])
        self.assertFalse(edges[observer, dependency]["ownership"])
        proposed = {move["from"]: move["to"] for move in default["preview"]["moves"]}
        owner = Path(proposed.get(consumer, consumer))
        relative = Path(destination).relative_to(Path(consumer).parent)
        self.assertEqual(Path(proposed[dependency]), owner.parent / relative)

        self.write("policy.json", json.dumps({"movable": [dependency]}))
        before = self.files()
        result = self.cli("scan", language, "--policy", "policy.json")
        self.assertEqual(result, self.cli("scan", language, "--policy", "policy.json"))
        self.assertEqual([(move["from"], move["to"]) for move in result["preview"]["moves"]],
                         [(dependency, destination)])
        self.assertEqual(self.files(), before)

        self.write("graph.json", json.dumps(result["graph"]))
        before = self.files()
        self.assertEqual(self.cli("graph.json"), result["preview"])
        self.run_cli("graph.json", "--apply", exit_code=2)
        self.assertEqual(self.files(), before)

    def test_python_contract(self):
        self.exercise_language("python", {
            "feature/screen.py": "from .helper import value\n",
            "feature/helper.py": "value = 42\n",
            "feature/test_screen.py": "from .helper import value\n",
        }, "feature/screen.py", "feature/test_screen.py", "feature/helper.py",
            "feature/_screen/helper.py")

    @unittest.skipUnless(shutil.which("node"), "TypeScript scans require Node.js")
    def test_typescript_contract(self):
        self.exercise_language("typescript", {
            "tsconfig.json": "{}",
            "feature/screen.ts": 'import { value } from "./helper";\n',
            "feature/helper.ts": "export const value = 42;\n",
            "feature/screen.test.ts": 'import { value } from "./helper";\n',
        }, "feature/screen.ts", "feature/screen.test.ts", "feature/helper.ts",
            "feature/screen/helper.ts")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_ruby"),
                         "Ruby scans require the optional Ruby dependencies")
    def test_ruby_contract(self):
        self.exercise_language("ruby", {
            "feature/screen.rb": 'require_relative "helper"\n',
            "feature/helper.rb": "VALUE = 42\n",
            "feature/tests/screen_test.rb": 'require_relative "../helper"\n',
        }, "feature/screen.rb", "feature/tests/screen_test.rb", "feature/helper.rb",
            "feature/screen/helper.rb")

    def exercise_adapter(self, language, sources, consumer, observer, dependency, destination,
                         consumer_file):
        self.exercise_language(language, sources, consumer, observer, dependency, destination)
        if not shutil.which("git"):
            self.skipTest("commit advice requires Git")
        local_vars = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True).splitlines()
        env = {name: value for name, value in os.environ.items() if name not in local_vars}
        subprocess.run(["git", "init", "-q", "--template="], cwd=self.root, env=env, check=True)
        subprocess.run(["git", "add", "--all"], cwd=self.root, env=env, check=True)
        self.write("policy.json", "not JSON")
        self.write(consumer_file, "")
        before = self.files()
        result = subprocess.run(
            [sys.executable, "-B", str(CLI), "check-commit", language, ".",
             "--policy", "policy.json"],
            cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"consider moving {dependency} -> {destination}", result.stderr)
        self.assertEqual(self.files(), before)

    def test_nix_directory_import_vs_computed_path(self):
        self.write("app.nix", "import ./shared/dep.nix")
        self.write("shared/dep.nix", "{}")
        self.write("shared/default.nix", "{}")
        self.write("reader.nix", "builtins . import (./shared)")
        self.write("layout.json", json.dumps({"movable": ["shared/dep.nix"]}))
        args = ("scan", "nix", "--policy", "layout.json")
        report = self.cli(*args, "--diff")
        self.assertIn(("reader.nix", "shared/default.nix"),
                      [(e["from"], e["to"]) for e in report["graph"]["edges"]])
        self.assertIn("rename from shared/dep.nix", report["diff"])
        for expression in ('builtins.readFile ((./shared) + "/dep.nix")',
                           'builtins.readFile (let d = ./shared; in d + "/dep.nix")',
                           'builtins . import (builtins.dirOf ./shared/default.nix + "/dep.nix")'):
            with self.subTest(expression=expression):
                self.write("reader.nix", expression)
                before = self.files()
                self.run_cli(*args, "--apply", exit_code=2)
                self.assertEqual(self.files(), before)

    def test_checked_language_moves(self):
        cases = json.loads((CLI.parent / "tests/fixtures/language-moves.json").read_text())
        for language, case in cases.items():
            with self.subTest(language=language), tempfile.TemporaryDirectory() as directory:
                self.root = Path(directory)
                if language == "swift" and not shutil.which("swiftc"):
                    self.skipTest("Swift scans require swiftc")
                self.exercise_move(language, **case)

    def exercise_move(self, language, sources, consumer, observer, dependency, destination, bad, expected):
        self.exercise_adapter(language, sources, consumer, observer, dependency, destination, consumer)
        self.write("policy.json", json.dumps({"movable": [dependency]}))
        self.write(consumer, sources[consumer])
        args = ("scan", language, "--policy", "policy.json")
        before = self.files()
        diff = self.cli(*args, "--diff")["diff"]
        self.assertIn(f"rename from {dependency}\nrename to {destination}\n", diff)
        self.assertEqual(self.files(), before)

        for path, text in bad.items():
            self.write(path, text)
        invalid = self.files()
        self.run_cli(*args, "--apply", exit_code=2)
        self.assertEqual(self.files(), invalid)
        for path in bad:
            self.write(path, sources[path])

        self.assertEqual(self.cli(*args, "--apply")["diff"], diff)
        after = self.files()
        self.assertNotIn(dependency, after)
        self.assertIn(destination, after)
        for path, fragment in expected.items():
            self.assertIn(fragment.encode(), after[path])
        self.assertEqual(self.cli(*args, "--apply")["diff"], "")
        self.assertEqual(self.files(), after)

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_dart"),
                         "Dart scans require the optional Dart dependencies")
    def test_dart_contract(self):
        self.exercise_adapter("dart", {
            "pubspec.yaml": "name: example\n",
            "lib/screen.dart": "import 'helper.dart';\n",
            "lib/helper.dart": "class Helper {}\n",
            "test/screen_test.dart": "import 'package:example/helper.dart';\n",
        }, "lib/screen.dart", "test/screen_test.dart", "lib/helper.dart",
            "lib/screen/helper.dart", "lib/screen.dart")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_lua"),
                         "Lua scans require the optional Lua dependencies")
    def test_lua_contract(self):
        self.exercise_adapter("lua", {
            "feature/screen.lua": "local helper = require 'feature.helper'\n",
            "feature/helper.lua": "return {}\n",
            "tests/screen_test.lua": "local helper = require 'feature.helper'\n",
        }, "feature/screen.lua", "tests/screen_test.lua", "feature/helper.lua",
            "feature/screen/helper.lua", "feature/screen.lua")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_php"),
                         "PHP scans require the optional PHP dependencies")
    def test_php_contract(self):
        self.exercise_adapter("php", {
            "composer.json": json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}),
            "src/Consumer.php": "<?php use Acme\\Thing;\n",
            "src/Thing.php": "<?php namespace Acme; class Thing {}\n",
            "tests/ThingTest.php": "<?php use Acme\\Thing;\n",
        }, "src/Consumer.php", "tests/ThingTest.php", "src/Thing.php",
            "src/consumer/Thing.php", "src/Consumer.php")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_rust"),
                         "Rust scans require the optional Rust dependencies")
    def test_rust_contract(self):
        self.exercise_adapter("rust", {
            "src/lib.rs": "mod screen; mod helper; mod observer_test;\n",
            "src/screen.rs": "use crate::helper::Thing;\n",
            "src/helper.rs": "pub struct Thing;\n",
            "src/observer_test.rs": "use crate::helper::Thing;\n",
        }, "src/screen.rs", "src/observer_test.rs", "src/helper.rs",
            "src/screen/helper.rs", "src/screen.rs")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_ruby"),
                         "Rails scans require the optional Ruby dependencies")
    def test_rails_contract(self):
        self.exercise_adapter("ruby", {
            "config/application.rb": "class Application < Rails::Application; end\n",
            "app/controllers/users_controller.rb": "User.new\n",
            "app/models/user.rb": "class User; end\n",
            "spec/user_spec.rb": "User.new\n",
        }, "app/controllers/users_controller.rb", "spec/user_spec.rb", "app/models/user.rb",
            "app/controllers/users_controller/user.rb", "app/controllers/users_controller.rb")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_go"),
                         "Go scans require the optional Go dependencies")
    def test_go_contract(self):
        self.exercise_adapter("go", {
            "go.mod": "module example.com/app\n\ngo 1.21\n",
            "screen/screen.go": 'package screen\nimport "example.com/app/helper"\n',
            "helper/helper.go": "package helper\n",
            "tests/screen_test.go": 'package tests\nimport "example.com/app/helper"\n',
        }, "screen", "tests", "helper", "screen/helper", "screen/screen.go")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_java"),
                         "Java scans require the optional Java dependencies")
    def test_java_contract(self):
        self.exercise_adapter("java", {
            "src/screen/Screen.java": "package app.screen;\nimport app.helper.Helper;\nclass Screen {}\n",
            "src/helper/Helper.java": "package app.helper;\npublic class Helper {}\n",
            "test/screen/ScreenTest.java": "package app.test;\nimport app.helper.Helper;\nclass ScreenTest {}\n",
        }, "src/screen", "test/screen", "src/helper", "src/screen/helper",
            "src/screen/Screen.java")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_kotlin"),
                         "Kotlin scans require the optional Kotlin dependencies")
    def test_kotlin_contract(self):
        self.exercise_adapter("kotlin", {
            "src/screen/Screen.kt": "package app.screen\nimport app.helper.Helper\nclass Screen\n",
            "src/helper/Helper.kt": "package app.helper\nclass Helper\n",
            "test/screen/ScreenTest.kt": "package app.test\nimport app.helper.Helper\nclass ScreenTest\n",
        }, "src/screen", "test/screen", "src/helper", "src/screen/helper",
            "src/screen/Screen.kt")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                         importlib.util.find_spec("tree_sitter_c_sharp"),
                         "C# scans require the optional C# dependencies")
    def test_csharp_contract(self):
        self.exercise_adapter("csharp", {
            "src/screen/Screen.cs": "using App.Helper;\nnamespace App.Screen { class Screen {} }\n",
            "src/helper/Helper.cs": "namespace App.Helper { class Helper {} }\n",
            "tests/screen/ScreenTest.cs": "using App.Helper;\nnamespace App.Tests { class ScreenTest {} }\n",
        }, "src/screen", "tests/screen", "src/helper", "src/screen/helper",
            "src/screen/Screen.cs")

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter"), "requires optional parsers")
    def test_imported_malformed_files_stay_put_even_when_opted_in(self):
        for language, suffix, consumer, malformed in (
            ("dart", "dart", "import 'thing.dart';", "import ;"),
            ("lua", "lua", "require 'thing'", "function ("),
            ("php", "php", "<?php require 'thing.php';", "<?php require("),
            ("ruby", "rb", "require_relative 'thing'", "class Thing"),
        ):
            with self.subTest(language=language):
                if not importlib.util.find_spec(f"tree_sitter_{language}"):
                    self.skipTest(f"requires the {language} parser")
                target = f"thing.{suffix}"
                self.write(target, malformed)
                self.write(f"screen.{suffix}", consumer)
                self.write("policy.json", json.dumps({"movable": [target]}))
                report = self.cli("scan", language, "--policy", "policy.json")
                self.assertTrue(any(d["file"] == target for d in report["diagnostics"]))
                self.assertTrue(any(e["to"] == target and e["ownership"] for e in report["graph"]["edges"]))
                self.assertFalse(report["preview"]["moves"])

    def test_apply_rejects_mixed_and_unsupported_graphs_without_writes(self):
        self.write("feature/screen.py", "value = 42\n")
        self.write("feature/screen.ts", "export const value = 42;\n")
        self.write("feature/screen.rb", "VALUE = 42\n")
        graph = self.cli("scan", "python")["graph"]
        graph.pop("previewOnly")
        python_file = graph["files"][0]
        for paths in ((), ("feature/screen.py", "feature/screen.ts"), ("feature/screen.rb",),
                      ("feature/screen.js",), ("feature/screen.pyi",), ("feature/screen.mts",),
                      ("feature/screen.unknown",)):
            with self.subTest(paths=paths):
                graph["files"] = [{**python_file, "id": path, "path": path} for path in paths]
                self.write("graph.json", json.dumps(graph))
                before = self.files()
                self.run_cli("graph.json", "--apply", exit_code=2)
                self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
