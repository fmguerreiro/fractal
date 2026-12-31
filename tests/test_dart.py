import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path, PurePosixPath


DART_PARSER = (importlib.util.find_spec("tree_sitter") is not None
               and importlib.util.find_spec("tree_sitter_dart") is not None)


@unittest.skipUnless(DART_PARSER, "Dart discovery requires the optional dart extra")
class DartTests(unittest.TestCase):
    root: Path = Path(".")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def discover(self, reverse=False):
        from fractal.dart.adapter import discover
        from fractal.language import ScanContext

        files = sorted((path.relative_to(self.root).as_posix() for path in self.root.rglob("*.dart")),
                       reverse=reverse)
        context = ScanContext(self.root, self.root, files, False, [], argparse.Namespace())
        return discover(context)

    def test_relative_package_imports_and_exports(self):
        self.put("pubspec.yaml", "name: my_app\n")
        self.put("lib/main.dart", "import 'src/helper.dart';\nexport 'package:my_app/src/helper.dart';\n")
        self.put("lib/src/helper.dart", "class Helper {}\n")
        result = self.discover()
        self.assertEqual([(e["from"], e["to"]) for e in result.edges],
                         [("lib/main.dart", "lib/src/helper.dart")] * 2)
        self.assertFalse(result.diagnostics)

    def test_parts_are_fixed_and_do_not_own(self):
        self.put("lib/library.dart", "library example;\npart 'piece.dart';\n")
        self.put("lib/piece.dart", "part of 'library.dart';\n")
        result = self.discover()
        self.assertEqual(result.fixed, {"lib/library.dart", "lib/piece.dart"})
        self.assertTrue(all(not e["ownership"] and not e["rewriteable"] for e in result.edges))
        self.assertEqual(len(result.edges), 2)

    def test_conditional_is_not_guessed_and_targets_are_fixed(self):
        self.put("lib/main.dart", "import 'base.dart' if (dart.library.io) 'io.dart';\n")
        self.put("lib/base.dart", "class Base {}\n")
        self.put("lib/io.dart", "class IO {}\n")
        result = self.discover()
        self.assertFalse(result.edges)
        self.assertEqual(result.fixed, {"lib/main.dart", "lib/base.dart", "lib/io.dart"})
        self.assertTrue(any("conditional" in d["reason"] for d in result.diagnostics))
        reversed_result = self.discover(reverse=True)
        self.assertEqual(result.fixed, reversed_result.fixed)
        self.assertEqual(result.edges, reversed_result.edges)
        self.assertEqual(result.diagnostics, reversed_result.diagnostics)

    def test_missing_external_unsupported_and_invalid_files_diagnosed(self):
        self.put("pubspec.yaml", "name: app\n")
        self.put("lib/main.dart", "import 'missing.dart';\nimport 'package:other/a.dart';\nimport 'dart:io';\n")
        self.put("lib/broken.dart", "import ;\n")
        result = self.discover()
        reasons = [d["reason"] for d in result.diagnostics]
        self.assertTrue(any("unresolved" in reason for reason in reasons))
        self.assertTrue(any("external" in reason for reason in reasons))
        self.assertTrue(any("unsupported" in reason for reason in reasons))
        self.assertTrue(any(d["file"] == "lib/broken.dart" for d in result.diagnostics))
        self.assertFalse(result.edges)

    def test_nested_manifest_and_observers(self):
        from fractal.code_graph import build
        from fractal.dart.adapter import LANGUAGE, classify

        self.put("pubspec.yaml", "name: outer\n")
        self.put("nested/pubspec.yaml", "name: inner\n")
        self.put("nested/test/helper_test.dart", "import 'package:inner/helper.dart';\n")
        self.put("nested/lib/helper.dart", "class Helper {}\n")
        result = self.discover()
        self.assertEqual([(e["from"], e["to"]) for e in result.edges],
                         [("nested/test/helper_test.dart", "nested/lib/helper.dart")])
        self.assertFalse(classify(PurePosixPath("nested/test/helper_test.dart")).owns)
        self.assertFalse(classify(PurePosixPath("nested/lib/helper_test.dart")).eligible)
        self.assertTrue(classify(PurePosixPath("nested/lib/helper.dart")).owns)
        graph, _ = build(result, {"movable": ["."]}, LANGUAGE, False)
        self.assertFalse(graph["edges"][0]["ownership"])
        placements = {file["path"]: file["placement"] for file in graph["files"]}
        self.assertEqual(placements["nested/test/helper_test.dart"], "fixed")
        self.assertEqual(placements["nested/lib/helper.dart"], "private")


if __name__ == "__main__":
    unittest.main()
