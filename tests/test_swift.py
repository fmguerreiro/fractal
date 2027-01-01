import argparse
import importlib.util
import shutil
import unittest
from pathlib import PurePosixPath
from unittest.mock import patch

from fractal.code_graph import build
from fractal.language import Rewrite, ScanContext
from fractal.placement import plan
from fractal.swift.adapter import LANGUAGE, classify, discover, rewrite
from tests.rewrite_case import RewriteCase


HAS_SWIFT = shutil.which('swiftc') and importlib.util.find_spec('tree_sitter_swift')


@unittest.skipUnless(HAS_SWIFT, 'Swift compiler and Swift Tree-sitter grammar are required')
class SwiftTests(RewriteCase):
    def context(self):
        files = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*.swift'))
        return ScanContext(self.root, self.root, files, False, [], argparse.Namespace())

    def sources(self):
        self.put('Helper.swift', 'struct Helper { let value: Int; func add(_ n: Int) -> Int { value + n } }\n')
        self.put('Main.swift', 'func run(_ h: Helper) -> Int { h.add(2) }\n')
        self.put('tests/Observer.swift', 'func observe(_ h: Helper) -> Int { h.add(3) }\n')

    def test_compiler_resolves_types_and_methods_and_allows_placement(self):
        self.sources()
        context = self.context()
        found = discover(context)
        self.assertEqual(found.diagnostics, [])
        self.assertEqual({(edge['from'], edge['to']) for edge in found.edges},
                         {('Main.swift', 'Helper.swift'), ('tests/Observer.swift', 'Helper.swift')})
        self.assertFalse(classify(PurePosixPath('tests/Observer.swift')).owns)
        graph, _ = build(found, {'movable': ['Helper.swift']}, LANGUAGE, False)
        self.assertEqual([(move['from'], move['to']) for move in plan(graph)['moves']],
                         [('Helper.swift', 'main/Helper.swift')])
        move = Rewrite(context, found, {'Helper.swift': 'main/Helper.swift'})
        rewrite(move)
        self.assertEqual(move.edits, {})

    def test_rejects_unsupported_forms_before_compilation(self):
        for source in ('func helper() -> Int { #line }', 'import Foundation\n',
                       '@freestanding(expression) macro foo() -> Int = #externalMacro(module: "X", type: "X")',
                       'class Helper { }', 'private func helper() -> Int { 1 }'):
            self.put('Helper.swift', source)
            with patch('fractal.swift.adapter._compile', side_effect=AssertionError('compiled')):
                self.assertTrue(discover(self.context()).diagnostics)

    def test_rejects_build_boundaries_and_compiler_collisions(self):
        self.put('Helper.swift', 'func helper() -> Int { 1 }')
        self.put('Package.swift', 'func package() -> Int { 1 }')
        self.assertTrue(discover(self.context()).diagnostics)
        (self.root / 'Package.swift').unlink()
        self.put('other/Helper.swift', 'func another() -> Int { 1 }')
        self.assertTrue(discover(self.context()).diagnostics)

    def test_rewrite_rejects_changed_declaration_identity(self):
        self.sources()
        context = self.context()
        found = discover(context)
        self.assertFalse(found.diagnostics)
        move = Rewrite(context, found, {'Helper.swift': 'main/Helper.swift'})
        changed = [(move.destination(file), row, column, 'different-symbol', roles)
                   for file, row, column, _, roles in found.occurrences]
        with patch('fractal.swift.adapter._compile', return_value=([], sorted(changed))):
            with self.assertRaisesRegex(ValueError, 'identities changed'):
                rewrite(move)
