import importlib.util
import unittest
from pathlib import PurePosixPath

JAVA_PARSER = (importlib.util.find_spec("tree_sitter") is not None
               and importlib.util.find_spec("tree_sitter_java") is not None)


@unittest.skipUnless(JAVA_PARSER, "Java discovery requires the optional java extra")
class JavaTests(unittest.TestCase):
    def parse(self, source):
        from fractal.java.adapter import parse
        from fractal.treesitter import parser

        tree = parser("java").parse(source.encode())
        self.assertFalse(tree.root_node.has_error)
        return parse("Example.java", tree.root_node)

    def test_package_imports_and_top_level_types(self):
        result = self.parse("""\
@Deprecated package app /* comment */ . core;
import lib.models.User;
import lib.util.*;
import static lib.models.User.NAME;
import static lib.models.User.*;
class Example { class Nested {} }
interface Contract {}
enum Status { OK }
record Data(int value) {}
@interface Marker {}
""")
        self.assertEqual(result.name, "app.core")
        self.assertFalse(result.fixed)
        self.assertEqual(result.symbols, {"Example", "Contract", "Status", "Data", "Marker"})
        self.assertEqual([(r.name, r.line, r.kind) for r in result.references], [
            ("lib.models.User", 2, "symbol"),
            ("lib.util", 3, "package"),
            ("lib.models.User.NAME", 4, "symbol"),
            ("lib.models.User", 5, "symbol"),
        ])

    def test_unnamed_package_is_fixed(self):
        result = self.parse("class Example {}")
        self.assertEqual(result.name, "")
        self.assertTrue(result.fixed)
        self.assertEqual(result.symbols, {"Example"})

    def test_test_files_are_observers(self):
        from fractal.java.adapter import LANGUAGE, classify

        self.assertEqual(LANGUAGE.extensions, (".java",))
        for path in ("src/test/java/app/Helper.java", "app/ExampleTest.java",
                     "app/ExampleTests.java", "app/TestExample.java", "app/ExampleIT.java"):
            with self.subTest(path=path):
                role = classify(PurePosixPath(path))
                self.assertFalse(role.owns)
                self.assertFalse(role.eligible)
        role = classify(PurePosixPath("src/main/java/app/Example.java"))
        self.assertTrue(role.owns)
        self.assertTrue(role.eligible)


if __name__ == "__main__":
    unittest.main()
