import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path

from fractal.language import Rewrite, ScanContext


AVAILABLE = (importlib.util.find_spec('tree_sitter') is not None
             and importlib.util.find_spec('tree_sitter_fsharp') is not None)


@unittest.skipUnless(AVAILABLE, 'F# parser is not installed')
class FsharpTests(unittest.TestCase):
    def context(self, root, files):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return ScanContext(root, root, sorted(files), False, [], argparse.Namespace())

    def test_repeated_loads_are_rewritten_from_each_script(self):
        from fractal.fsharp.adapter import discover, rewrite

        files = {'dep.fsx': 'let value = 1\n',
                 'src/app.fsx': '#load "../dep.fsx"\n#load "../dep.fsx"\nlet x = 1\n'}
        with tempfile.TemporaryDirectory() as tmp:
            context = self.context(Path(tmp), files)
            result = discover(context)
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(sum(e.get('path_kind') == 'load' for e in result.edges), 2)
            plan = Rewrite(context, result, {'dep.fsx': 'src/app/dep.fsx'})
            rewrite(plan)
            self.assertEqual(plan.render('src/app.fsx', files['src/app.fsx'].encode()),
                             b'#load "app/dep.fsx"\n#load "app/dep.fsx"\nlet x = 1\n')

    def test_project_includes_are_non_owning_and_keep_compile_order(self):
        from fractal.fsharp.adapter import discover, rewrite

        files = {'p.fsproj': '<Project><ItemGroup><Compile Include="dep.fs" />'
                             '<Compile Include="app.fs" /></ItemGroup></Project>',
                 'dep.fs': 'module Dep\nlet x = 1\n',
                 'app.fs': 'module App\nopen Dep\nlet x = Dep.x\n'}
        with tempfile.TemporaryDirectory() as tmp:
            context = self.context(Path(tmp), files)
            result = discover(context)
            self.assertEqual(result.diagnostics, [])
            project = [e for e in result.edges if e.get('path_kind') == 'project']
            self.assertEqual(len(project), 2)
            self.assertTrue(all(e['ownership'] is False for e in project))
            plan = Rewrite(context, result, {'dep.fs': 'app/dep.fs'})
            rewrite(plan)
            self.assertEqual(plan.render('p.fsproj', files['p.fsproj'].encode()),
                             files['p.fsproj'].replace('Include="dep.fs"', 'Include="app/dep.fs"').encode())

    def test_source_location_and_unlisted_units_are_rejected(self):
        from fractal.fsharp.adapter import discover

        files = {'p.fsproj': '<Project><ItemGroup><Compile Include="app.fs" /></ItemGroup></Project>',
                 'app.fs': 'module App\nlet d = __SOURCE_DIRECTORY__\n',
                 'other.fs': 'module Other\nlet x = 1\n'}
        with tempfile.TemporaryDirectory() as tmp:
            result = discover(self.context(Path(tmp), files))
            self.assertEqual({d['file'] for d in result.diagnostics}, {'app.fs', 'other.fs'})
