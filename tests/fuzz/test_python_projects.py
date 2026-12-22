import json
import sys
import tempfile
import unittest
from pathlib import Path

from hypothesis import example, given, strategies as st

from fractal.placement import plan
from fractal.python.apply import apply
from support import command, graph, names, preview_moves, snapshot, values, write_project


class PlannerProperties(unittest.TestCase):
    @given(names, st.integers(2, 7))
    def test_dependency_cycles_do_not_move(self, name, size):
        ids = [f"{name}{i}" for i in range(size)]
        data = graph([(id_, f"src/Node{id_}.py", "private") for id_ in ids],
                     list(zip(ids, ids[1:] + ids[:1])))
        result = plan(data)
        self.assertEqual(result["moves"], [])
        self.assertEqual({pin["id"]: pin["reason"] for pin in result["pinned"]},
                         dict.fromkeys(ids, "dependency cycle"))

    @given(names)
    def test_case_insensitive_collisions_do_not_move(self, name):
        data = graph([
            ("entry", f"src/Entry{name}.py", "fixed"),
            ("helper", f"src/Helper{name}.py", "private"),
            ("occupied", f"src/ENTRY{name.upper()}/helper{name}.py", "fixed"),
        ], [("entry", "helper")], case_sensitive=False)
        result = plan(data)
        self.assertEqual(result["moves"], [])
        self.assertIn({"id": "helper", "reason": "destination collision"}, result["pinned"])


class PythonProperties(unittest.TestCase):
    @given(st.sampled_from(("Entry.py", "entry.py")), names, values, st.booleans(), st.booleans())
    @example("Entry.py", "a", 1, False, False)
    @example("entry.py", "a", 1, False, False)
    @example("entry.py", "b", 2, True, False)
    @example("Entry.py", "c", 3, False, True)
    def test_move_preserves_output_or_refuses_without_writes(self, owner, name, value, from_import, refuse):
        helper = f"Helper{name}"
        entry = f"from {helper} import value as read\nprint(read)\n" if from_import else (
            f"import {helper} as dep\nprint(dep.value)\n")
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            data, graph_path = write_project(root, owner, entry, f"{helper}.py", f"value = {value}\n")
            if refuse:
                (root / "src/Unindexed.py").touch()
            before = snapshot(root)
            preview = preview_moves(root, graph_path)
            self.assertEqual([move["id"] for move in preview], ["helper"])
            self.assertEqual(snapshot(root), before)
            if refuse:
                with self.assertRaisesRegex(ValueError, "missing from the graph"):
                    apply(data, root, graph_path)
                self.assertEqual(snapshot(root), before)
                return

            def output():
                return command(sys.executable, "-B", f"src/{owner}", cwd=root)

            expected = output()
            self.assertEqual(expected, f"{value}\n")
            self.assertEqual(apply(data, root, graph_path)["moves"], preview)
            self.assertEqual(output(), expected)
            after = snapshot(root)
            self.assertEqual(apply(json.loads(graph_path.read_text()), root, graph_path)["moves"], [])
            self.assertEqual(snapshot(root), after)
