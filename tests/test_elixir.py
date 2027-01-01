import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path

from fractal.language import Rewrite, ScanContext


AVAILABLE = (importlib.util.find_spec('tree_sitter') is not None
             and importlib.util.find_spec('tree_sitter_elixir') is not None)


@unittest.skipUnless(AVAILABLE, 'Elixir parser is not installed')
class ElixirTests(unittest.TestCase):
    def test_multiple_literal_references_and_unaffected_files(self):
        from fractal.elixir.adapter import discover, rewrite

        files = {
            'app/consumer.ex': 'Code.require_file("lib/helper.ex", __DIR__)\nCode.load_file("lib/helper.ex", __DIR__)\n',
            'app/lib/helper.ex': 'defmodule App.Helper do\nend\n',
            'app/other.ex': 'Code.require_file("lib/other.ex", __DIR__)\n',
            'app/lib/other.ex': 'defmodule App.Other do\nend\n',
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, data in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)
            context = ScanContext(root, root, list(files), False, [], argparse.Namespace())
            discovery = discover(context)
            self.assertEqual(discovery.diagnostics, [])
            plan = Rewrite(context, discovery, {'app/lib/helper.ex': 'app/consumer/helper.ex'})
            rewrite(plan)
            self.assertEqual(set(plan.edits), {'app/consumer.ex'})
            rendered = plan.render('app/consumer.ex', files['app/consumer.ex'].encode()).decode()
            self.assertEqual(rendered.count('"consumer/helper.ex"'), 2)

    def test_reject_indirect_code_file_access(self):
        from fractal.elixir.adapter import _analyze
        from fractal.treesitter import parser

        for code in ('alias Code, as: C\nC.require_file("a.ex", __DIR__)\n',
                     'import Code\nrequire_file("a.ex", __DIR__)\n',
                     'apply(Code, :require_file, ["a.ex"])\n'):
            root = parser('elixir').parse(code.encode()).root_node
            with self.subTest(code=code), self.assertRaises(ValueError):
                _analyze('a.ex', root, {'a.ex'})
