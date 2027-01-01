import argparse
import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from fractal.fortran.adapter import discover, rewrite
from fractal.language import Rewrite, ScanContext


@unittest.skipUnless(importlib.util.find_spec("tree_sitter_fortran"), "Fortran grammar is unavailable")
class FortranIncludeTests(unittest.TestCase):
    def test_rewrites_include_fragment_and_compiles(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            main = "program main\n  include 'values.inc'\n  print *, value\nend program main\n"
            (root / "main.f90").write_text(main)
            (root / "values.inc").write_text("integer, parameter :: value = 42\n")
            compiler = shutil.which("gfortran")
            if compiler:
                subprocess.run([compiler, "-fsyntax-only", "main.f90"], cwd=root, check=True)
            context = ScanContext(root, root, ["main.f90", "values.inc"], True, [], argparse.Namespace())
            result = discover(context)
            self.assertEqual(result.diagnostics, [])
            self.assertEqual([(e["from"], e["to"]) for e in result.edges], [("main.f90", "values.inc")])
            plan = Rewrite(context, result, {"values.inc": "main/values.inc"})
            rewrite(plan)
            (root / "main.f90").write_bytes(plan.render("main.f90", main.encode()))
            (root / "main").mkdir()
            (root / "values.inc").rename(root / "main/values.inc")
            self.assertIn("include 'main/values.inc'", (root / "main.f90").read_text())
            after = ScanContext(root, root, ["main.f90", "main/values.inc"], True, [], argparse.Namespace())
            self.assertEqual(discover(after).diagnostics, [])
            if compiler:
                subprocess.run([compiler, "-fsyntax-only", "main.f90"], cwd=root, check=True)

    def test_nested_source_include_base_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "sub").mkdir()
            (root / "sub/main.f90").write_text("program main\ninclude 'values.inc'\nend program\n")
            (root / "sub/values.inc").write_text("integer :: value\n")
            context = ScanContext(root, root, ["sub/main.f90", "sub/values.inc"], True, [], argparse.Namespace())
            self.assertTrue(discover(context).diagnostics)
