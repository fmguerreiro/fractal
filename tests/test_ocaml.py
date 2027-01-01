import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path

from fractal.language import Rewrite, ScanContext


AVAILABLE = (importlib.util.find_spec('tree_sitter') is not None
             and importlib.util.find_spec('tree_sitter_ocaml') is not None)


@unittest.skipUnless(AVAILABLE, 'OCaml parser is not installed')
class OcamlTests(unittest.TestCase):
    def context(self, root, files):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return ScanContext(root, root, sorted(files), False, [], argparse.Namespace())

    def test_use_is_root_relative_and_ignores_comments_and_strings(self):
        from fractal.ocaml.adapter import discover, rewrite

        files = {'dep.ml': 'let value = 1\n',
                 'tests/check.ml': '(*\n#use "missing.ml";;\n*)\n'
                                   'let text = "\n#use \\\"missing.ml\\\";;\n"\n'
                                   '#use "dep.ml";;\n#use "dep.ml";;\nlet x = value\n'}
        with tempfile.TemporaryDirectory() as tmp:
            context = self.context(Path(tmp), files)
            result = discover(context)
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(sum(e.get('path_kind') == 'use' for e in result.edges), 2)
            plan = Rewrite(context, result, {'dep.ml': 'app/dep.ml'})
            rewrite(plan)
            self.assertEqual(plan.render('tests/check.ml', files['tests/check.ml'].encode()),
                             files['tests/check.ml'].replace('"dep.ml"', '"app/dep.ml"').encode())

    def test_quoted_comment_cannot_expose_a_use_directive(self):
        from fractal.ocaml.adapter import discover

        files = {'dep.ml': 'let value = 1\n', 'app.ml': '(* {| *)\n#use "dep.ml";;\n(* |} *)\n'}
        with tempfile.TemporaryDirectory() as tmp:
            result = discover(self.context(Path(tmp), files))
            self.assertTrue(result.diagnostics)
            self.assertFalse(any(edge.get('path_kind') == 'use' for edge in result.edges))

    def test_dune_move_is_refused(self):
        from fractal.ocaml.adapter import discover, rewrite

        files = {'dep.ml': 'let value = 1\n', 'app.ml': '#use "dep.ml";;\n'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            context = self.context(root, files)
            (root / 'dune').write_text('(library (name example))\n')
            result = discover(context)
            self.assertEqual(result.diagnostics, [])
            with self.assertRaisesRegex(ValueError, 'Dune'):
                rewrite(Rewrite(context, result, {'dep.ml': 'app/dep.ml'}))

    def test_compilation_unit_move_is_refused(self):
        from fractal.ocaml.adapter import discover, rewrite

        files = {'dep.ml': 'let value = 1\n', 'app.ml': 'let x = Dep.value\n'}
        with tempfile.TemporaryDirectory() as tmp:
            context = self.context(Path(tmp), files)
            result = discover(context)
            self.assertEqual(result.diagnostics, [])
            self.assertTrue(any(e.get('unit_reference') and e['to'] == 'dep.ml'
                                for e in result.edges))
            with self.assertRaisesRegex(ValueError, 'compilation units'):
                rewrite(Rewrite(context, result, {'dep.ml': 'app/dep.ml'}))
