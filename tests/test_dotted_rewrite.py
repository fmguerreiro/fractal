import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from fractal import scan


CASES = {
    "java": ("java", ".java", "app.helper", "app.screen.helper", {
        "src/screen/Screen.java": "package app.screen;\nimport app.helper.Helper;\nclass Screen { app.helper.Helper value; }\n",
        "src/helper/Helper.java": "package app.helper;\npublic class Helper { public static int value() { return 42; } }\n",
        "tests/ScreenTest.java": "package app.tests;\nimport static app.helper.Helper.value;\nclass ScreenTest { int result = value(); }\n",
    }),
    "kotlin": ("kotlin", ".kt", "app.helper", "app.screen.helper", {
        "src/screen/Screen.kt": "package app.screen\nimport app.helper.value as answer\nfun screen() = app.helper.value() + answer()\n",
        "src/helper/Helper.kt": "package app.helper\nfun value() = 42\n",
        "tests/ScreenTest.kt": "package app.tests\nimport app.helper.value as answer\nfun test() = answer()\n",
    }),
    "csharp": ("c_sharp", ".cs", "App.Helper", "App.Screen.Helper", {
        "src/screen/Screen.cs": "using App.Helper;\nnamespace App.Screen { class Screen { App.Helper.Thing value; } }\n",
        "src/helper/Thing.cs": "namespace App.Helper { public partial class Thing {} }\n",
        "src/helper/Thing.More.cs": "namespace App.Helper { public partial class Thing {} }\n",
        "tests/ScreenTest.cs": "using Alias = App.Helper.Thing;\nnamespace App.Tests { class ScreenTest { Alias value; } }\n",
    }),
}


class DottedRewriteTests(unittest.TestCase):
    def exercise(self, language, *, extra=None, unchanged=None, refusal=False, reason=None):
        grammar, _, old, new, files = CASES[language]
        if not importlib.util.find_spec("tree_sitter") or not importlib.util.find_spec("tree_sitter_" + grammar):
            self.skipTest(f"optional {language} parser is not installed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {**files, **(extra or {})}
            for path, content in {**files, **(unchanged or {})}.items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            (root / "policy.json").write_text(json.dumps({"movable": ["src/helper"]}))
            before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            args = scan.parse_args([language, ".", "--policy", "policy.json", "--apply"])
            if refusal:
                with self.assertRaisesRegex(ValueError, reason or "."):
                    scan.report(root, args)
                self.assertEqual(before, {p.relative_to(root): p.read_bytes()
                                          for p in root.rglob("*") if p.is_file()})
                return
            scan.report(root, args)
            for path, content in (unchanged or {}).items():
                self.assertEqual((root / path).read_text(), content)
            for path, content in files.items():
                destination = path.replace("src/helper/", "src/screen/helper/")
                actual = (root / destination).read_text()
                self.assertEqual(actual, content.replace(old, new))
                if destination != path:
                    self.assertFalse((root / path).exists())

    def test_rewrite_declarations_imports_qualified_and_test_references(self):
        for language in CASES:
            with self.subTest(language=language):
                self.exercise(language)

    def test_reject_java_package_private(self):
        self.exercise("java", extra={"src/helper/Helper.java":
                      "package app.helper; class Helper {}\n"}, refusal=True)

    def test_reject_dynamic_namespace_reference(self):
        self.exercise("kotlin", extra={"src/helper/Dynamic.kt":
                      'package app.helper\nfun dynamic() = "app.helper.value"\n'}, refusal=True)

    def test_reject_mixed_language_reference(self):
        self.exercise("java", extra={"other/Consumer.kt":
                      "import app.helper.Helper\n"}, refusal=True)

    def test_reject_cross_project_references(self):
        self.exercise("csharp", extra={
            "src/helper/Helper.csproj": "<Project />",
            "src/screen/Screen.csproj": "<Project />",
        }, refusal=True)

    def test_reject_ambiguous_directory_layout(self):
        self.exercise("java", extra={
            "src/helper/Helper.java": "package app.unrelated; public class Helper {}\n",
            "src/screen/Screen.java": "package app.screen; import app.unrelated.Helper; class Screen {}\n",
            "tests/ScreenTest.java": "package app.tests; import app.unrelated.Helper; class ScreenTest {}\n",
        }, refusal=True)

    def test_reject_shadowed_qualification(self):
        self.exercise("java", extra={"src/screen/Screen.java":
                      "package app.screen; import app.helper.Helper; "
                      "class Screen { void f() { Object app = null; app.helper.Helper.value(); } }\n"},
                      refusal=True)

    def test_reject_comment_separated_references(self):
        examples = {
            "java": ("src/screen/Screen.java",
                     "package app.screen; import app.helper.Helper; "
                     "class Screen { app./* comment */helper.Helper value; }\n"),
            "kotlin": ("src/screen/Screen.kt",
                       "package app.screen\nimport app.helper.value\n"
                       "fun screen() = app./* comment */helper.value()\n"),
            "csharp": ("src/screen/Screen.cs",
                       "using App.Helper; namespace App.Screen { "
                       "class Screen { App./* comment */Helper.Thing value; } }\n"),
        }
        for language, (path, content) in examples.items():
            with self.subTest(language=language):
                self.exercise(language, extra={path: content}, refusal=True)

    def test_reject_comment_separated_cross_language_reference(self):
        self.exercise("java", extra={"other/Consumer.kt":
                      "import app./* comment */helper.Helper\n"}, refusal=True)

    def test_reject_csharp_new_enclosing_type_binding(self):
        self.exercise("csharp", extra={
            "src/helper/Thing.cs": "namespace App.Helper { public partial class Thing : Base {} }\n",
            "src/Base.cs": "namespace App { public class Base {} }\n",
            "src/screen/Base.cs": "namespace App.Screen { public class Base {} }\n",
        }, refusal=True, reason="enclosing namespace may change binding")

    def test_reject_csharp_new_enclosing_namespace_binding(self):
        self.exercise("csharp", extra={
            "src/helper/Thing.cs": "namespace App.Helper { public partial class Thing { Tools.Item value; } }\n",
            "src/Tools/Item.cs": "namespace App.Tools { public class Item {} }\n",
            "src/screen/Tools/Item.cs": "namespace App.Screen.Tools { public class Item {} }\n",
        }, refusal=True, reason="enclosing namespace may change binding")

    def test_allow_csharp_qualified_reference_with_enclosing_shadow(self):
        self.exercise("csharp", extra={
            "src/helper/Thing.cs": "namespace App.Helper { public partial class Thing : global::App.Base {} }\n",
            "src/Base.cs": "namespace App { public class Base {} }\n",
            "src/screen/Base.cs": "namespace App.Screen { public class Base {} }\n",
        })

    def test_reject_csharp_relative_namespace_reference(self):
        self.exercise("csharp", extra={"src/screen/Screen.cs":
                      "using App.Helper; namespace App.Screen { "
                      "class Screen { Helper.Thing value; } }\n"}, refusal=True)

    def test_reject_csharp_relative_namespace_through_using(self):
        self.exercise("csharp", extra={"src/screen/Screen.cs":
                      "using App; using App.Helper; namespace Other { "
                      "class Screen { Helper.Thing value; } }\n"}, refusal=True)

    def test_do_not_replace_member_after_a_receiver(self):
        for language, (path, content) in {
            "java": ("tests/Other.java",
                     "package app.tests; class Other { void f() { "
                     "object().app.helper.Helper.value(); } }\n"),
            "kotlin": ("tests/Other.kt",
                       "package app.tests\nfun f() = objectFactory().app.helper.value()\n"),
            "csharp": ("tests/Other.cs",
                       "namespace App.Tests { class Other { void F() { "
                       "ObjectFactory().App.Helper.Thing(); } } }\n"),
        }.items():
            with self.subTest(language=language):
                self.exercise(language, unchanged={path: content})


if __name__ == "__main__":
    unittest.main()
