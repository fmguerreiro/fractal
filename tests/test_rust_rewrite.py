import importlib.util
import json
import unittest

from fractal import scan
from tests.rewrite_case import RewriteCase


@unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                     importlib.util.find_spec("tree_sitter_rust"), "Rust parser unavailable")
class RustRewriteTests(RewriteCase):
    def apply(self):
        return scan.report(self.root, scan.parse_args(["rust", ".", "--policy", "policy.json", "--apply"]))

    def fixture(self, declaration="mod helper;", screen="use crate::helper::Thing;\n",
                helper="pub struct Thing;\n", observer="use crate::helper::Thing;\n"):
        self.put("policy.json", json.dumps({"movable": ["src/helper.rs"]}))
        self.put("src/lib.rs", "mod screen; " + declaration + " mod observer_test; mod other;\n")
        self.put("src/screen.rs", screen)
        self.put("src/helper.rs", helper)
        self.put("src/observer_test.rs", observer)
        self.put("src/other.rs", "pub struct Value;\n")

    def test_declaration_and_uses_move_with_relative_import_in_moved_module(self):
        self.fixture(screen="// consumer\nuse crate::helper::Thing;\n",
                     helper="use super::other::Value;\npub struct Thing(Value);\n")
        self.apply()
        self.assertFalse((self.root / "src/helper.rs").exists())
        self.assertEqual((self.root / "src/screen/helper.rs").read_text(),
                         "use crate::other::Value;\npub struct Thing(Value);\n")
        self.assertEqual((self.root / "src/screen.rs").read_text(),
                         "// consumer\nuse crate::screen::helper::Thing;\npub(super) mod helper;\n")
        self.assertEqual((self.root / "src/observer_test.rs").read_text(),
                         "use crate::screen::helper::Thing;\n")
        self.assertNotIn("mod helper;", (self.root / "src/lib.rs").read_text())

    def test_crate_visible_module_retains_visibility(self):
        self.fixture(declaration="pub(crate) mod helper;")
        self.put("src/lib.rs", "pub(crate) mod screen; pub(crate) mod helper; mod observer_test; mod other;\n")
        self.apply()
        self.assertIn("pub(crate) mod helper;", (self.root / "src/screen.rs").read_text())

    def test_private_module_under_private_sibling_keeps_parent_access(self):
        self.fixture()
        self.apply()
        self.assertIn("pub(super) mod helper;", (self.root / "src/screen.rs").read_text())
        self.assertIn("use crate::screen::helper::Thing;",
                      (self.root / "src/observer_test.rs").read_text())

    def test_nested_imports_resolve_the_module_despite_spacing(self):
        self.put("policy.json", json.dumps({"movable": ["src/feature/helper.rs"]}))
        self.put("src/lib.rs", "mod feature;\n")
        self.put("src/feature/mod.rs", "mod screen; mod helper; mod observer_test;\n")
        self.put("src/feature/helper.rs", "pub struct Thing;\n")
        self.put("src/feature/screen.rs", "use crate::feature::helper::Thing;\n")
        observer = "src/feature/observer_test.rs"
        self.put(observer, "use crate::feature:: helper::Thing;\n")
        self.apply()
        self.assertEqual((self.root / observer).read_text(), "use crate::feature::screen::helper::Thing;\n")

    def test_non_use_paths_with_whitespace_or_comments_are_refused_without_writes(self):
        for path in ("crate:: helper::Thing", "crate ::helper::Thing", "crate:: r#helper::Thing",
                     "crate::/* comment */helper::Thing", "crate::helper /* comment */ ::Thing"):
            for statement in (f"fn f(_: {path}) {{}}", f"fn f() {{ let _ = {path}; }}"):
                with self.subTest(statement=statement):
                    self.fixture(observer=statement + "\n")
                    before = self.files()
                    with self.assertRaisesRegex(ValueError, "paths outside use declarations"):
                        self.apply()
                    self.assertEqual(self.files(), before)

    def test_import_colliding_with_inserted_module_is_refused_without_writes(self):
        for statement in ("use crate::helper;", "use crate::helper as helper;",
                          "pub use crate::helper;"):
            with self.subTest(statement=statement):
                self.fixture(screen=statement + "\n")
                before = self.files()
                with self.assertRaisesRegex(ValueError, "use conflicts with relocated module"):
                    self.apply()
                self.assertEqual(self.files(), before)

    def test_renamed_module_import_does_not_collide(self):
        self.fixture(screen="use crate::helper as renamed;\n")
        self.apply()
        self.assertEqual((self.root / "src/screen.rs").read_text(),
                         "use crate::screen::helper as renamed;\npub(super) mod helper;\n")

    def test_crlf_destination_preserves_line_endings(self):
        self.fixture()
        (self.root / "src/screen.rs").write_bytes(b"use crate::helper::Thing;\r\n")
        self.apply()
        self.assertEqual((self.root / "src/screen.rs").read_bytes(),
                         b"use crate::screen::helper::Thing;\r\npub(super) mod helper;\r\n")

    def test_unsafe_cases_leave_all_files_unchanged(self):
        cases = (
            {"declaration": "pub mod helper;"},
            {"declaration": "pub(crate) mod helper;"},
            {"declaration": "pub(super) mod helper;"},
            {"declaration": "mod r#helper;"},
            {"declaration": "#[allow(dead_code)] mod helper;"},
            {"screen": "use crate::helper::{Thing};\n"},
            {"screen": "use crate:: r#helper::Thing;\n"},
            {"screen": "use crate:: helper ::{Thing};\n"},
            {"screen": "use crate::helper::Thing;\ncheck!(helper::Thing);\n"},
            {"helper": "pub(super) struct Thing;\n"},
            {"helper": "pub struct Thing;\nfn f() { super::other::f(); }\n"},
            {"helper": 'pub struct Thing;\ninclude!("extra.rs");\n'},
            {"helper": 'pub struct Thing;\nconst X: &str = include_str!("data.txt");\n'},
            {"helper": 'pub struct Thing;\nconst X: &[u8] = include_bytes!("data.bin");\n'},
            {"helper": 'pub struct Thing;\nconst X: &str = file!();\n'},
            {"helper": 'pub struct Thing;\nconst X: &str = module_path!();\n'},
            {"helper": '#[doc = include_str!("doc.txt")]\npub struct Thing;\n'},
        )
        for case in cases:
            with self.subTest(case=case):
                self.fixture(**case)
                before = self.files()
                with self.assertRaises(ValueError):
                    self.apply()
                self.assertEqual(self.files(), before)
