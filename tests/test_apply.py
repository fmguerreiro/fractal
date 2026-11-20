import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from python_apply import apply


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

    def test_relative_import_rejected_before_moving_files(self):
        (self.root / "src/Entry.py").write_text("from .Helper import value\n")
        with self.assertRaisesRegex(ValueError, "relative import"):
            apply(self.data, self.root, self.graph_path)
        self.assertTrue((self.root / "src/Helper.py").exists())


if __name__ == "__main__":
    unittest.main()
