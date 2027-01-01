import argparse
import tempfile
import unittest
from pathlib import Path

from fractal.gleam.adapter import LANGUAGE, rewrite
from fractal.language import Rewrite, ScanContext


class GleamTests(unittest.TestCase):
    def test_rewrite_preserves_qualified_names_and_ignores_comments(self):
        files = {
            "src/app.gleam": 'import shared.{value as v}\n// import missing\npub fn run() { shared.value() }\n',
            "src/shared.gleam": 'pub fn value() { "import missing" }\n',
            "tests/observer.gleam": 'import shared.{value} as s\npub fn run() { s.value() }\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            context = ScanContext(root, root, list(files), False, [], argparse.Namespace())
            discovery = LANGUAGE.discover(context)
            self.assertEqual(discovery.diagnostics, [])
            self.assertEqual(len(discovery.edges), 2)
            plan = Rewrite(context, discovery, {"src/shared.gleam": "src/app/shared.gleam"})
            rewrite(plan)
            self.assertIn(b'import app/shared.{value as v}\n',
                          plan.render("src/app.gleam", files["src/app.gleam"].encode()))
            self.assertIn(b'import app/shared.{value} as s',
                          plan.render("tests/observer.gleam", files["tests/observer.gleam"].encode()))

    def test_external_binding_is_diagnostic_and_blocks_rewrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.gleam").write_text(
                '@external(javascript, "./impl.mjs", "run")\npub fn run()\n'
            )
            context = ScanContext(root, root, ["main.gleam"], False, [], argparse.Namespace())
            discovery = LANGUAGE.discover(context)
            self.assertIn("external bindings", discovery.diagnostics[0]["reason"])
            with self.assertRaisesRegex(ValueError, "external bindings"):
                rewrite(Rewrite(context, discovery, {"main.gleam": "app/main.gleam"}))

    def test_external_in_comment_or_string_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.gleam").write_text('// @external(javascript, "x", "y")\npub fn run() { "@external" }\n')
            context = ScanContext(root, root, ["main.gleam"], False, [], argparse.Namespace())
            self.assertEqual(LANGUAGE.discover(context).diagnostics, [])

    def test_unsupported_import_is_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.gleam").write_text("import dynamic/\n")
            context = ScanContext(root, root, ["main.gleam"], False, [], argparse.Namespace())
            self.assertTrue(LANGUAGE.discover(context).diagnostics)
