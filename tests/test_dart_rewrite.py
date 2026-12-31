import importlib.util
import json
import unittest

from fractal import scan
from tests.rewrite_case import RewriteCase


@unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                     importlib.util.find_spec("tree_sitter_dart"), "Dart parser unavailable")
class DartRewriteTests(RewriteCase):
    def apply(self):
        return scan.report(self.root, scan.parse_args(["dart", ".", "--policy", "policy.json", "--apply"]))

    def test_relative_package_exports_and_moved_importer(self):
        self.put("pubspec.yaml", "name: example\n")
        self.put("policy.json", json.dumps({"movable": ["lib/helper.dart"]}))
        self.put("lib/screen.dart", "import 'helper.dart'; // keep\n")
        self.put("lib/helper.dart", "export 'shared.dart'; // keep\n")
        self.put("lib/shared.dart", "class Shared {}\n")
        self.put("test/screen_test.dart", 'import "package:example/helper.dart";\n')
        self.apply()
        self.assertEqual((self.root / "lib/screen.dart").read_text(),
                         "import 'screen/helper.dart'; // keep\n")
        self.assertEqual((self.root / "lib/screen/helper.dart").read_text(),
                         "export '../shared.dart'; // keep\n")
        self.assertEqual((self.root / "test/screen_test.dart").read_text(),
                         'import "package:example/screen/helper.dart";\n')

    def test_relative_import_cannot_move_file_across_packages(self):
        self.put("pubspec.yaml", "name: root\n")
        self.put("lib/nested/pubspec.yaml", "name: nested\n")
        self.put("policy.json", json.dumps({"movable": ["lib/helper.dart"]}))
        self.put("lib/helper.dart", "class Helper {}\n")
        self.put("lib/nested/screen.dart", "import '../helper.dart';\n")
        before = self.files()
        with self.assertRaisesRegex(ValueError, "crosses package boundary"):
            self.apply()
        self.assertEqual(self.files(), before)

    def test_parts_and_conditionals_are_refused_without_changes(self):
        for directive in ("part 'piece.dart';\n", "import 'helper.dart' if (dart.library.io) 'piece.dart';\n"):
            with self.subTest(directive=directive):
                self.put("pubspec.yaml", "name: example\n")
                self.put("policy.json", json.dumps({"movable": ["lib/helper.dart"]}))
                self.put("lib/screen.dart", "import 'helper.dart';\n" + directive)
                self.put("lib/helper.dart", "class Helper {}\n")
                self.put("lib/piece.dart", "part of 'screen.dart';\n" if directive.startswith("part ") else "class Piece {}\n")
                before = self.files()
                with self.assertRaises(ValueError):
                    self.apply()
                self.assertEqual(self.files(), before)
