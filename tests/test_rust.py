import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from typing import final

from fractal.language import Discovery, ScanContext
from fractal.rust.adapter import LANGUAGE, classify, discover


PARSER = (importlib.util.find_spec("tree_sitter") is not None
          and importlib.util.find_spec("tree_sitter_rust") is not None)


@unittest.skipUnless(PARSER, "Rust discovery requires the optional rust extra")
@final
class RustTests(unittest.TestCase):
    root: Path = Path(".")
    files: list[str] = []

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.files = []

    def put(self, path: str, text: str) -> None:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        self.files.append(path)

    def scan(self) -> Discovery:
        return discover(ScanContext(self.root, self.root, self.files, False, [], argparse.Namespace()))

    def test_module_declarations_are_not_owners_and_uses_are(self):
        self.put("src/lib.rs", "mod feature; mod observer; mod helper;\n")
        self.put("src/feature/mod.rs", "mod child; use crate::{helper::{self, Thing as T}, observer::Value};\n")
        self.put("src/feature/child.rs", "use super::super::helper::Thing;\n")
        self.put("src/observer.rs", "pub use crate::helper::Thing;\n")
        self.put("src/helper.rs", "pub struct Thing;\n")
        result = self.scan()
        edges = {(e['from'], e['to'], e.get('ownership', True)) for e in result.edges}
        self.assertIn(("src/lib.rs", "src/feature/mod.rs", False), edges)
        self.assertIn(("src/feature/mod.rs", "src/feature/child.rs", False), edges)
        self.assertIn(("src/feature/mod.rs", "src/helper.rs", True), edges)
        self.assertIn(("src/feature/child.rs", "src/helper.rs", True), edges)
        self.assertIn(("src/observer.rs", "src/helper.rs", True), edges)
        self.assertIn("src/lib.rs", result.fixed)
        self.assertFalse(result.diagnostics)
        self.files.reverse()
        again = self.scan()
        self.assertEqual(edges, {(e['from'], e['to'], e.get('ownership', True)) for e in again.edges})
        self.assertEqual(result.fixed, again.fixed)

    def test_absolute_import_does_not_hide_local_group_members(self):
        self.put("src/lib.rs", "mod helper; mod screen;")
        self.put("src/helper.rs", "pub struct Thing;")
        self.put("src/screen.rs", "use {::std::fmt, crate::helper::Thing};")
        result = self.scan()
        self.assertEqual([e["to"] for e in result.edges if e["from"] == "src/screen.rs"], ["src/helper.rs"])
        self.assertEqual([d["file"] for d in result.diagnostics], ["src/screen.rs"])

    def test_raw_module_names_resolve_to_unescaped_filenames(self):
        self.put("src/lib.rs", "mod r#type; mod screen; mod r#match { pub struct Value; }")
        self.put("src/type.rs", "pub struct Thing;")
        self.put("src/screen.rs", "use crate::{r#type::Thing, r#match::Value};")
        result = self.scan()
        self.assertFalse(result.diagnostics)
        self.assertEqual({e["to"] for e in result.edges if e["from"] == "src/screen.rs"},
                         {"src/type.rs", "src/lib.rs"})

    def test_ambiguous_and_unsupported_modules_are_pinned_and_diagnosed(self):
        self.put("src/lib.rs", 'mod duplicate; #[path = "custom.rs"] mod custom;\n')
        self.put("src/duplicate.rs", "")
        self.put("src/duplicate/mod.rs", "")
        self.put("src/custom.rs", "")
        result = self.scan()
        self.assertTrue(set(self.files) <= result.fixed)
        self.assertTrue(any("ambiguous" in d['reason'] for d in result.diagnostics))
        self.assertTrue(any("path-attributed" in d['reason'] for d in result.diagnostics))
        self.assertFalse(result.edges)

    def test_test_context_imports_do_not_own_dependencies(self):
        self.put("src/lib.rs", """mod helper;
#[cfg(test)] /* test import */ use crate::helper::Thing;
#[test] fn checks() { use crate::helper::Thing; }
#[cfg(test)] // inline tests
mod tests { use crate::helper::Thing; }
""")
        self.put("src/helper.rs", "pub struct Thing;")
        result = self.scan()
        imports = [e for e in result.edges if e["to"] == "src/helper.rs"
                   and e.get("ownership", True)]
        self.assertEqual(imports, [])
        self.assertEqual(sum(e.get("ownership") is False for e in result.edges), 4)

    def test_external_test_modules_observe_directory_modules_without_moving_them(self):
        from fractal.code_graph import build
        from fractal.placement import plan

        self.put("src/lib.rs", "mod screen; mod helper; #[cfg(test)] mod checks;")
        self.put("src/screen.rs", "use crate::helper::Thing;")
        self.put("src/checks.rs", "use crate::helper::Thing;")
        self.put("src/helper/mod.rs", "pub struct Thing;")
        result = self.scan()
        self.assertFalse(result.diagnostics)
        graph, _ = build(result, {"movable": ["."]}, LANGUAGE, False)
        self.assertEqual({e["from"]: e["ownership"] for e in graph["edges"] if e["to"] == "src/helper/mod.rs"},
                         {"src/lib.rs": False, "src/checks.rs": False, "src/screen.rs": True})
        self.assertFalse(plan(graph)["moves"])

    def test_inner_test_attribute_applies_to_grouped_imports(self):
        self.put("src/lib.rs", "mod checks; mod helper; mod other;")
        self.put("src/checks.rs", "#![cfg(test)]\nuse crate::{helper, /* note */ other};")
        self.put("src/helper.rs", "")
        self.put("src/other.rs", "")
        result = self.scan()
        self.assertFalse(result.diagnostics)
        self.assertEqual({e["to"]: e["ownership"] for e in result.edges if e["from"] == "src/checks.rs"},
                         {"src/helper.rs": False, "src/other.rs": False})

    def test_production_and_test_imports_keep_distinct_ownership(self):
        self.put("src/lib.rs", """mod helper;
use crate::helper::Thing;
#[cfg(test)] #[allow(unused)] mod tests { use crate::helper::Thing; }
""")
        self.put("src/helper.rs", "pub struct Thing;")
        result = self.scan()
        imports = [e for e in result.edges if e["to"] == "src/helper.rs"]
        self.assertEqual(sum(e.get("ownership", True) for e in imports), 1)
        self.assertEqual(sum(not e.get("ownership", True) for e in imports), 2)

    def test_cfg_attr_path_pins_external_target_not_unrelated_crate(self):
        self.put("first/src/lib.rs", '''#[cfg_attr(feature = "x", path /* note */ = "../../shared/custom.rs")] mod custom;
#[cfg_attr(feature = "y", allow(dead_code))] mod extra;''')
        self.put("first/src/extra.rs", "")
        self.put("shared/custom.rs", "mod child;")
        self.put("shared/custom/child.rs", "")
        self.put("second/src/lib.rs", "mod feature;")
        self.put("second/src/feature.rs", "")
        result = self.scan()
        self.assertTrue({"shared/custom.rs", "shared/custom/child.rs"} <= result.fixed)
        self.assertNotIn("second/src/feature.rs", result.fixed)

    def test_private_directories_follow_rust_module_layout(self):
        for file, expected in [
            ("src/lib.rs", "src"), ("src/main.rs", "src"),
            ("src/feature/mod.rs", "src/feature"),
            ("src/feature.rs", "src/feature"),
        ]:
            with self.subTest(file=file):
                self.assertEqual(LANGUAGE.private_directory(PurePosixPath(file)), PurePosixPath(expected))

    def test_path_attribute_does_not_pin_other_crates(self):
        self.put("first/src/lib.rs", '#[path = "custom.rs"] mod custom;')
        self.put("first/src/custom.rs", "mod child;")
        self.put("first/src/custom/child.rs", "")
        self.put("second/src/lib.rs", "mod feature;")
        self.put("second/src/feature.rs", "")
        result = self.scan()
        self.assertTrue({"first/src/lib.rs", "first/src/custom.rs", "first/src/custom/child.rs"} <= result.fixed)
        self.assertNotIn("second/src/feature.rs", result.fixed)

    def test_test_files_are_observers(self):
        self.put("tests/observer/main.rs", "mod helper; use crate::helper::Thing;\n")
        self.put("tests/observer/helper.rs", "pub struct Thing;\n")
        result = self.scan()
        self.assertTrue(any(edge["from"] == "tests/observer/main.rs" and edge["to"] == "tests/observer/helper.rs"
                            and edge.get("ownership", True) for edge in result.edges))
        self.assertFalse(classify(PurePosixPath("tests/observer/main.rs")).owns)
        self.assertFalse(classify(PurePosixPath("src/example_test.rs")).eligible)
        self.assertTrue(classify(PurePosixPath("src/example.rs")).owns)


if __name__ == "__main__":
    unittest.main()
