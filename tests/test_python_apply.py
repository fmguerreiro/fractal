import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fractal.python.apply import apply


class PythonApplyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "src").mkdir()
        (self.root / "examples").mkdir()
        (self.root / "src/Entry.py").write_text(
            "from Helper import value\nimport Leaf\n\ndef output():\n"
            "    return value() + '-' + Leaf.value()\n"
        )
        (self.root / "src/Helper.py").write_text("def value():\n    return 'helper'\n")
        (self.root / "src/Leaf.py").write_text("def value():\n    return 'leaf'\n")
        self.data = {
            "schemaVersion": 1,
            "caseSensitive": True,
            "roots": [{"id": "app", "path": "src"}],
            "files": [
                {"id": "entry", "path": "src/Entry.py", "root": "app", "placement": "fixed"},
                {"id": "helper", "path": "src/Helper.py", "root": "app", "placement": "private"},
                {"id": "leaf", "path": "src/Leaf.py", "root": "app", "placement": "private"},
            ],
            "edges": [
                {"from": "entry", "to": "helper", "kind": "import", "resolved": True, "rewriteable": True},
                {"from": "entry", "to": "leaf", "kind": "import", "resolved": True, "rewriteable": True},
            ],
        }
        self.graph_path = self.root / "examples/graph.json"
        self.save_graph()

    def save_graph(self):
        self.graph_path.write_text(json.dumps(self.data))

    def run_entry(self):
        run = subprocess.run(
            [sys.executable, "-B", "-c", "from Entry import output; print(output())"],
            cwd=self.root,
            env={**os.environ, "PYTHONPATH": str(self.root / "src")},
            capture_output=True,
            text=True,
            check=True,
        )
        return run.stdout.strip()

    def test_move_updates_absolute_from_and_bare_imports_without_changing_behavior(self):
        self.assertEqual(self.run_entry(), "helper-leaf")
        result = apply(self.data, self.root, self.graph_path)
        self.assertEqual(
            {move["id"]: move["to"] for move in result["moves"]},
            {"helper": "src/entry/Helper.py", "leaf": "src/entry/Leaf.py"},
        )
        self.assertEqual(result["rewritten"], ["entry"])
        self.assertFalse((self.root / "src/Helper.py").exists())
        self.assertFalse((self.root / "src/Leaf.py").exists())
        self.assertEqual(self.run_entry(), "helper-leaf")
        self.assertEqual(apply(json.loads(self.graph_path.read_text()), self.root, self.graph_path)["moves"], [])

    def test_missing_or_extra_graph_import_fails_without_writes(self):
        self.data["edges"].pop()
        self.save_graph()
        original = self.graph_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "import mismatch"):
            apply(self.data, self.root, self.graph_path)
        self.assertEqual(self.graph_path.read_bytes(), original)
        self.assertTrue((self.root / "src/Helper.py").exists())
        self.assertTrue((self.root / "src/Leaf.py").exists())
        self.assertFalse((self.root / "src/entry").exists())

    def test_unindexed_python_file_blocks_moves_without_overwriting_it(self):
        (self.root / "src/entry").mkdir()
        (self.root / "src/entry/Helper.py").write_text("not graph content\n")
        original = (self.root / "src/Entry.py").read_bytes()
        with self.assertRaisesRegex(ValueError, "missing from the graph"):
            apply(self.data, self.root, self.graph_path)
        self.assertEqual((self.root / "src/Entry.py").read_bytes(), original)
        self.assertTrue((self.root / "src/Helper.py").exists())
        self.assertEqual((self.root / "src/entry/Helper.py").read_text(), "not graph content\n")

    def test_package_and_tests_rewrite_when_helper_moves_under_sole_runtime_owner(self):
        (self.root / "src/pkg/service").mkdir(parents=True)
        (self.root / "tests").mkdir()
        (self.root / "src/pkg/__init__.py").write_text("")
        (self.root / "src/pkg/service/__init__.py").write_text(
            "from ..helper import value\n\ndef output():\n    return value()\n"
        )
        (self.root / "src/pkg/helper.py").write_text("def value():\n    return 'helper'\n")
        (self.root / "tests/test_helper.py").write_text(
            "from pkg.helper import value\nassert value() == 'helper'\n"
        )
        (self.root / "src/Entry.py").unlink()
        (self.root / "src/Helper.py").unlink()
        (self.root / "src/Leaf.py").unlink()
        self.data["roots"] = [
            {"id": "app", "path": "src"},
            {"id": "tests", "path": "tests"},
        ]
        self.data["files"] = [
            {"id": "pkg", "path": "src/pkg/__init__.py", "root": "app", "placement": "fixed"},
            {"id": "service", "path": "src/pkg/service/__init__.py", "root": "app", "placement": "fixed"},
            {"id": "helper", "path": "src/pkg/helper.py", "root": "app", "placement": "private"},
            {"id": "test", "path": "tests/test_helper.py", "root": "tests", "placement": "fixed"},
        ]
        self.data["edges"] = [
            {"from": "service", "to": "helper", "kind": "import", "resolved": True, "rewriteable": True},
            {"from": "test", "to": "helper", "kind": "import", "resolved": True, "rewriteable": True, "ownership": False},
        ]
        self.save_graph()
        before = subprocess.run(
            [sys.executable, "-B", "-c", "from pkg.service import output; print(output())"],
            cwd=self.root, env={**os.environ, "PYTHONPATH": str(self.root / "src")},
            text=True, capture_output=True, check=True,
        ).stdout.strip()
        self.assertEqual(before, "helper")
        result = apply(self.data, self.root, self.graph_path)
        self.assertEqual(result["moves"][0]["to"], "src/pkg/service/helper.py")
        self.assertFalse((self.root / "src/pkg/helper.py").exists())
        after = subprocess.run(
            [sys.executable, "-B", "-c", "from pkg.service import output; print(output()); exec(open('tests/test_helper.py').read())"],
            cwd=self.root, env={**os.environ, "PYTHONPATH": str(self.root / "src")},
            text=True, capture_output=True, check=True,
        ).stdout.strip()
        self.assertEqual(after, "helper")

    def test_moving_a_helper_keeps_its_lowercase_owner_importable(self):
        (self.root / "src/Entry.py").unlink()
        (self.root / "src/Helper.py").unlink()
        (self.root / "src/Leaf.py").unlink()
        (self.root / "src/shop").mkdir()
        (self.root / "src/shop/__init__.py").write_text("")
        (self.root / "src/shop/login.py").write_text("from shop.form import value\n")
        (self.root / "src/shop/form.py").write_text("value = 1\n")
        self.data["files"] = [
            {"id": "pkg", "path": "src/shop/__init__.py", "root": "app", "placement": "fixed"},
            {"id": "login", "path": "src/shop/login.py", "root": "app", "placement": "fixed"},
            {"id": "form", "path": "src/shop/form.py", "root": "app", "placement": "private"},
        ]
        self.data["edges"] = [
            {"from": "login", "to": "form", "kind": "import", "resolved": True, "rewriteable": True}
        ]
        self.save_graph()
        apply(self.data, self.root, self.graph_path)
        self.assertFalse((self.root / "src/shop/form.py").exists())
        self.assertTrue((self.root / "src/shop/_login/form.py").exists())
        output = subprocess.run(
            [sys.executable, "-B", "-c", "from shop.login import value; print(value)"],
            cwd=self.root, env={**os.environ, "PYTHONPATH": str(self.root / "src")},
            text=True, capture_output=True, check=True,
        ).stdout.strip()
        self.assertEqual(output, "1")

    def test_from_package_importing_moved_submodule_fails_before_writes(self):
        (self.root / "src/Helper.py").unlink()
        (self.root / "src/Leaf.py").unlink()
        (self.root / "src/pkg").mkdir()
        (self.root / "src/pkg/__init__.py").write_text("")
        (self.root / "src/pkg/helper.py").write_text("def value():\n    return 'helper'\n")
        (self.root / "src/Entry.py").write_text(
            "from pkg import helper\n\ndef output():\n    return helper.value()\n"
        )
        self.data["files"] = [
            {"id": "entry", "path": "src/Entry.py", "root": "app", "placement": "fixed"},
            {"id": "pkg", "path": "src/pkg/__init__.py", "root": "app", "placement": "fixed"},
            {"id": "helper", "path": "src/pkg/helper.py", "root": "app", "placement": "private"},
        ]
        self.data["edges"] = [
            {"from": "entry", "to": "pkg", "kind": "import", "resolved": True, "rewriteable": True},
            {"from": "entry", "to": "helper", "kind": "import", "resolved": True, "rewriteable": True},
        ]
        self.save_graph()
        self.assertEqual(self.run_entry(), "helper")
        original = self.graph_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "cannot rewrite imported submodule"):
            apply(self.data, self.root, self.graph_path)
        self.assertEqual(self.graph_path.read_bytes(), original)
        self.assertTrue((self.root / "src/pkg/helper.py").exists())
        self.assertFalse((self.root / "src/entry/helper.py").exists())

    def test_relative_import_rejected_before_moving_files(self):
        (self.root / "src/Entry.py").write_text("from .Helper import value\n")
        with self.assertRaisesRegex(ValueError, "relative import"):
            apply(self.data, self.root, self.graph_path)
        self.assertTrue((self.root / "src/Helper.py").exists())


if __name__ == "__main__":
    unittest.main()
