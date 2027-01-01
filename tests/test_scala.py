import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path

from fractal.language import Rewrite, ScanContext


AVAILABLE = (importlib.util.find_spec('tree_sitter') is not None
             and importlib.util.find_spec('tree_sitter_scala') is not None)


@unittest.skipUnless(AVAILABLE, 'Scala parser is not installed')
class ScalaTests(unittest.TestCase):
    def test_resolves_imports_and_qualified_types(self):
        from fractal.scala.adapter import discover

        files = {
            'src/main/scala/app/lib/Helper.scala': 'package app.lib\nclass Helper\n',
            'src/main/scala/app/use/Consumer.scala': 'package app.use\nimport app.lib.{Helper => H}\nclass Consumer extends H\n',
            'tests/Observer.scala': 'package checks\nclass Observer extends app.lib.Helper\n',
            'tests/Wildcard.scala': 'package checks\nimport app.lib._\nclass Wildcard extends Helper\n',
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
            edges = {(edge['from'], edge['to']) for edge in discovery.edges}
            helper = 'src/main/scala/app/lib/Helper.scala'
            for source in set(files) - {helper}:
                self.assertIn((source, helper), edges)

    def test_versioned_source_roots(self):
        from fractal.language import Discovery
        from fractal.scala.adapter import rewrite

        context = ScanContext(Path('/'), Path('/'), [], False, [], argparse.Namespace())
        discovery = Discovery({}, [], [])
        for version in ('3', '2.13'):
            source = f'core/src/main/scala-{version}/app/Helper.scala'
            for destination in (f'app/src/main/scala-{version}/app/Helper.scala',
                                f'core/src/test/scala-{version}/app/Helper.scala'):
                with self.subTest(source=source, destination=destination):
                    with self.assertRaisesRegex(ValueError, 'crosses source roots'):
                        rewrite(Rewrite(context, discovery, {source: destination}))
            rewrite(Rewrite(context, discovery, {
                source: f'core/src/main/scala-{version}/app/private/Helper.scala'
            }))

    def test_rejects_crossing_source_root(self):
        from fractal.language import Discovery
        from fractal.scala.adapter import rewrite

        context = ScanContext(Path('/'), Path('/'), [], False, [], argparse.Namespace())
        plan = Rewrite(context, Discovery({}, [], []), {
            'src/main/scala/app/Helper.scala': 'src/test/scala/app/Helper.scala',
        })
        with self.assertRaises(ValueError):
            rewrite(plan)
