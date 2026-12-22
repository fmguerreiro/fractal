import json
import tempfile
import unittest
from pathlib import Path

from hypothesis import example, given, strategies as st

from support import ROOT, command, names, preview_moves, snapshot, values, write_project
from fractal.typescript.apply import apply


class TypeScriptProperties(unittest.TestCase):
    @given(names, values, st.booleans(), st.booleans(), st.booleans())
    @example("a", 1, False, False, False)
    @example("b", 2, True, True, False)
    @example("c", 3, False, False, True)
    def test_move_preserves_compiled_output_or_refuses_without_writes(self, name, value, reexport, js_suffix, refuse):
        compiler = ROOT / "node_modules/typescript"
        helper = f"Helper{name}"
        source = "./" + helper + (".js" if js_suffix else "")
        entry = f"export {{ value }} from '{source}';\n" if reexport else (
            f'import {{ value as read }} from "{source}";\nexport const value = read;\n')
        if refuse:
            entry += 'export const load = (name: string) => import(name);\n'
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "project"
            root.mkdir()
            data, graph_path = write_project(root, "Entry.ts", entry, f"{helper}.ts", f"export const value = {value};\n")
            (root / "tsconfig.json").write_text(json.dumps({
                "compilerOptions": {"module": "commonjs", "target": "ES2020", "rootDir": "src"},
                "include": ["src"],
            }))
            (root / "node_modules").mkdir()
            (root / "node_modules/typescript").symlink_to(compiler, target_is_directory=True)

            before = snapshot(root)
            preview = preview_moves(root, graph_path)
            self.assertEqual([move["id"] for move in preview], ["helper"])
            self.assertEqual(snapshot(root), before)
            if refuse:
                with self.assertRaisesRegex(ValueError, "nonliteral import"):
                    apply(data, root, graph_path)
                self.assertEqual(snapshot(root), before)
                return

            def output(label):
                out = Path(scratch) / label
                command("node", compiler / "lib/tsc.js", "--project", "tsconfig.json", "--outDir", out, cwd=root)
                return command("node", "-p", "require(process.argv[1]).value", out / "Entry.js", cwd=root)

            expected = output("before")
            self.assertEqual(expected, f"{value}\n")
            self.assertEqual(apply(data, root, graph_path)["moves"], preview)
            self.assertEqual(output("after"), expected)
            after = snapshot(root)
            self.assertEqual(apply(json.loads(graph_path.read_text()), root, graph_path)["moves"], [])
            self.assertEqual(snapshot(root), after)
