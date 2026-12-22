import json
import shutil
import tempfile
import unittest
from pathlib import Path

from fractal.typescript.apply import apply


def compiler_directory():
    local = Path(__file__).resolve().parents[1] / "node_modules/typescript"
    if (local / "lib/typescript.js").is_file():
        return local
    executable = shutil.which("tsc")
    if not executable:
        return None
    candidate = Path(executable).resolve().parent.parent
    return candidate if (candidate / "lib/typescript.js").is_file() else None


class TypeScriptApplyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "src").mkdir()
        (self.root / "node_modules").mkdir()
        (self.root / "tsconfig.json").write_text(json.dumps({
            "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}, "jsx": "preserve"}
        }))
        (self.root / "src/Entry.ts").write_text('export { value } from "@/Screen";\n')
        (self.root / "src/Observer.ts").write_text('export const load = () => import("./Screen");\n')
        (self.root / "src/Screen.tsx").write_text('export const value = "ok";\n')
        self.data = {
            "schemaVersion": 1,
            "caseSensitive": True,
            "roots": [{"id": "app", "path": "src"}],
            "files": [
                {"id": "entry", "path": "src/Entry.ts", "root": "app", "placement": "fixed"},
                {"id": "observer", "path": "src/Observer.ts", "root": "app", "placement": "fixed"},
                {"id": "screen", "path": "src/Screen.tsx", "root": "app", "placement": "private"},
            ],
            "edges": [
                {"from": "entry", "to": "screen", "kind": "import", "resolved": True, "rewriteable": True},
                {"from": "observer", "to": "screen", "kind": "import", "resolved": True, "rewriteable": True, "ownership": False},
            ],
        }
        self.graph = self.root / "graph.json"
        self.save()

    def save(self):
        self.graph.write_text(json.dumps(self.data))

    def install_compiler(self):
        compiler = compiler_directory()
        if not compiler:
            self.skipTest("TypeScript compiler not installed")
        (self.root / "node_modules/typescript").symlink_to(compiler, target_is_directory=True)

    def assert_unchanged_on_error(self, message):
        before = {p: p.read_bytes() for p in (self.root / "src").rglob("*") if p.is_file()}
        graph = self.graph.read_bytes()
        with self.assertRaisesRegex(ValueError, message):
            apply(self.data, self.root, self.graph)
        self.assertEqual(graph, self.graph.read_bytes())
        self.assertEqual(before, {p: p.read_bytes() for p in (self.root / "src").rglob("*") if p.is_file()})

    def test_alias_export_and_nonownership_dynamic_import_rewritten(self):
        self.install_compiler()
        result = apply(self.data, self.root, self.graph)
        self.assertEqual({m["id"]: m["to"] for m in result["moves"]}, {"screen": "src/entry/Screen.tsx"})
        self.assertEqual(result["rewritten"], ["entry", "observer"])
        self.assertEqual((self.root / "src/Entry.ts").read_text(), 'export { value } from "./entry/Screen";\n')
        self.assertEqual((self.root / "src/Observer.ts").read_text(), 'export const load = () => import("./entry/Screen");\n')
        self.assertEqual((self.root / "src/entry/Screen.tsx").read_text(), 'export const value = "ok";\n')
        self.assertFalse((self.root / "src/Screen.tsx").exists())
        self.assertEqual(apply(json.loads(self.graph.read_text()), self.root, self.graph)["moves"], [])

    def test_missing_graph_edge_fails_before_writes(self):
        self.install_compiler()
        self.data["edges"].pop()
        self.save()
        self.assert_unchanged_on_error("import mismatch")

    def test_nonliteral_dynamic_import_fails_before_writes(self):
        self.install_compiler()
        (self.root / "src/Observer.ts").write_text('export const load = (name: string) => import(name);\n')
        self.assert_unchanged_on_error("nonliteral import")

    def test_unindexed_javascript_source_blocks_move(self):
        self.install_compiler()
        (self.root / "src/Legacy.js").write_text('import "./Screen";\n')
        self.assert_unchanged_on_error("JavaScript source files")

    def test_unresolved_import_fails_before_writes(self):
        self.install_compiler()
        (self.root / "src/Observer.ts").write_text('export * from "./missing";\n')
        self.assert_unchanged_on_error("unindexed or unresolved")

    def test_invalid_syntax_fails_before_writes(self):
        self.install_compiler()
        (self.root / "src/Screen.tsx").write_text('export const value = <div>;\n')
        self.assert_unchanged_on_error("invalid TypeScript syntax")

    def test_ambiguous_import_fails_before_writes(self):
        self.install_compiler()
        (self.root / "src/Screen.ts").write_text('export const value = "other";\n')
        self.data["files"].append({"id": "other", "path": "src/Screen.ts", "root": "app", "placement": "fixed"})
        self.save()
        self.assert_unchanged_on_error("ambiguous import")

    def test_compiler_missing_fails_closed(self):
        self.assert_unchanged_on_error("TypeScript preflight failed")


if __name__ == "__main__":
    unittest.main()
