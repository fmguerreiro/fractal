import importlib.util
import unittest
from pathlib import PurePosixPath


KOTLIN_PARSER = (importlib.util.find_spec("tree_sitter") is not None
                 and importlib.util.find_spec("tree_sitter_kotlin") is not None)


@unittest.skipUnless(KOTLIN_PARSER, "Kotlin discovery requires the optional kotlin extra")
class KotlinTests(unittest.TestCase):
    def parse(self, source, file="src/Main.kt"):
        from fractal.kotlin.adapter import parse
        from fractal.treesitter import parser

        root = parser("kotlin").parse(source.encode()).root_node
        self.assertFalse(root.has_error, str(root))
        return parse(file, root)

    def test_packages_imports_and_top_level_symbols(self):
        result = self.parse('''\
package com.example
import other.library.Widget as W
import other.library.*
import other.library.build
class Main {
    class Nested {}
    fun inner() {}
}
interface Face
object Singleton
fun topLevel() = 1
val answer = 42
var count = 0
typealias Alias = Main
''')
        self.assertEqual(result.name, "com.example")
        self.assertFalse(result.fixed)
        self.assertEqual([(ref.name, ref.line, ref.kind) for ref in result.references], [
            ("other.library.Widget", 2, "symbol"),
            ("other.library", 3, "package"),
            ("other.library.build", 4, "symbol"),
        ])
        self.assertEqual(result.symbols, {"Main", "Face", "Singleton", "topLevel", "answer", "count", "Alias"})

    def test_unnamed_and_script_files_are_fixed_but_keep_imports(self):
        unnamed = self.parse("import app.lib.Helper\nfun main() {}\n")
        script = self.parse("package app\nimport app.lib.Helper\n", "build.gradle.kts")
        for result in (unnamed, script):
            self.assertTrue(result.fixed)
            self.assertEqual([(ref.name, ref.kind) for ref in result.references], [("app.lib.Helper", "symbol")])

    def test_observers_do_not_own_or_move(self):
        from fractal.kotlin.adapter import classify

        for path in ("src/test/kotlin/App.kt", "tests/Helper.kt", "src/AppTest.kt",
                     "src/AppSpec.kt", "src/build.gradle.kts"):
            role = classify(PurePosixPath(path))
            self.assertFalse(role.owns, path)
            self.assertFalse(role.eligible, path)
        role = classify(PurePosixPath("src/main/kotlin/App.kt"))
        self.assertTrue(role.owns)
        self.assertTrue(role.eligible)

    def test_escaped_identifiers_are_normalized_or_rejected(self):
        result = self.parse("package `app`.lib\nimport `other`.lib.`helper` as alias\nfun `helper`() {}\n")
        self.assertEqual(result.name, "app.lib")
        self.assertEqual(result.references[0].name, "other.lib.helper")
        self.assertEqual(result.symbols, {"helper"})
        with self.assertRaises(ValueError):
            self.parse("package `app.lib`\n")


if __name__ == "__main__":
    unittest.main()
