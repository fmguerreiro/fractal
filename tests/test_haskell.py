import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path

from fractal.haskell.adapter import LANGUAGE, rewrite
from fractal.language import Rewrite, ScanContext


@unittest.skipUnless(importlib.util.find_spec("tree_sitter_haskell"), "Haskell grammar not installed")
class HaskellTests(unittest.TestCase):
    def test_rewrite_preserves_import_qualifiers(self):
        files = {
            "src/App.hs": "module App where\nimport Shared\nrun = Shared.value\n",
            "src/Shared.hs": "module Shared where\nvalue = 1\nself = Shared.value\n",
            "tests/Observer.hs": "module Observer where\nimport qualified Shared as S\nrun = S.value\n",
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
            plan = Rewrite(context, discovery, {"src/Shared.hs": "src/App/Shared.hs"})
            rewrite(plan)
            self.assertIn(b"import App.Shared as Shared", plan.render("src/App.hs", files["src/App.hs"].encode()))
            rewritten = plan.render("src/Shared.hs", files["src/Shared.hs"].encode())
            self.assertIn(b"module App.Shared where", rewritten)
            self.assertIn(b"self = App.Shared.value", rewritten)
            self.assertIn(b"import qualified App.Shared as S", plan.render("tests/Observer.hs", files["tests/Observer.hs"].encode()))

    def test_rewrites_self_reexport_on_move(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = b"module Shared (module Shared) where\nvalue = 1\n"
            (root / "Shared.hs").write_bytes(source)
            context = ScanContext(root, root, ["Shared.hs"], False, [], argparse.Namespace())
            discovery = LANGUAGE.discover(context)
            self.assertEqual(discovery.diagnostics, [])
            plan = Rewrite(context, discovery, {"Shared.hs": "App/Shared.hs"})
            rewrite(plan)
            self.assertEqual(plan.render("Shared.hs", source),
                             b"module App.Shared (module App.Shared) where\nvalue = 1\n")

    def test_import_alias_cannot_be_rewritten_as_a_self_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            context = ScanContext(root, root, ["Shared.hs"], False, [], argparse.Namespace())
            for alias in ("Shared", "App.Shared"):
                source = f"module Shared where\nimport qualified Data.List as {alias}\nrun = {alias}.sort [2,1]\n"
                (root / "Shared.hs").write_text(source)
                plan = Rewrite(context, LANGUAGE.discover(context), {"Shared.hs": "App/Shared.hs"})
                with self.assertRaisesRegex(ValueError, "qualifier"):
                    rewrite(plan)

    def test_cabal_manifest_blocks_move(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Shared.hs").write_text("module Shared where\nvalue = 1\n")
            (root / "project.cabal").write_text("other-modules: Shared\n")
            context = ScanContext(root, root, ["Shared.hs", "project.cabal"], False, [], argparse.Namespace())
            discovery = LANGUAGE.discover(context)
            self.assertEqual(discovery.diagnostics, [])
            plan = Rewrite(context, discovery, {"Shared.hs": "App/Shared.hs"})
            with self.assertRaisesRegex(ValueError, "Cabal"):
                rewrite(plan)

    def test_metaprogramming_is_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Main.hs").write_text("{-# LANGUAGE TemplateHaskell #-}\nmodule Main where\nx = 1\n")
            context = ScanContext(root, root, ["Main.hs"], False, [], argparse.Namespace())
            self.assertTrue(LANGUAGE.discover(context).diagnostics)
