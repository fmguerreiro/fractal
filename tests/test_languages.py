import importlib.util
import json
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

    def cli(self, *args, success=True):
        result = subprocess.run([sys.executable, "-B", str(CLI), *args], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0 if success else 2, result.stderr)
        return json.loads(result.stdout) if success else result.stderr

    def files(self):
        return {path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in self.root.rglob("*") if path.is_file()}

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
        self.assertEqual(default["preview"]["moves"], [])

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
        self.cli("graph.json", "--apply", success=False)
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
                self.cli("graph.json", "--apply", success=False)
                self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
