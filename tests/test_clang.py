import argparse
import shutil
import subprocess
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from fractal.clang.adapter import C, CPP, classify, rewrite
from fractal.language import Rewrite, ScanContext
from tests.rewrite_case import RewriteCase


@unittest.skipUnless(shutil.which('clang') and shutil.which('clang++'), 'clang and clang++ are required')
class ClangTests(RewriteCase):
    def scan(self, language=C):
        files = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file())
        context = ScanContext(self.root, self.root, files, False, [], argparse.Namespace())
        return context, language.discover(context)

    def test_sanitized_guards_system_includes_and_cross_language_rewrite(self):
        self.put('src/main.c', '#include <stdio.h>\n#include "dep.h"\nint secret = 123;\n')
        self.put('src/dep.h', '#ifndef DEP_H\n#define DEP_H\n#include "inner.h"\n#endif\n')
        self.put('src/inner.h', '#pragma once\nint inner(void);\n')
        self.put('tests/test.cpp', '#include "../src/dep.h"\n')
        real_run = subprocess.run
        invocations = []

        def run(*args, **kwargs):
            command = args[0]
            sanitized = Path(command[-1]).read_text()
            self.assertNotIn('int secret', sanitized)
            self.assertNotIn('stdio.h', sanitized)
            invocations.append(command)
            return real_run(*args, **kwargs)

        with patch('fractal.clang.adapter.subprocess.run', side_effect=run):
            context, discovery = self.scan(CPP)
        self.assertEqual(discovery.diagnostics, [])
        self.assertEqual(len(invocations), 3)
        self.assertFalse(classify(PurePosixPath('src/main.c')).eligible)
        self.assertTrue(classify(PurePosixPath('src/dep.h')).eligible)
        plan = Rewrite(context, discovery, {'src/dep.h': 'src/main/dep.h'})
        with patch('fractal.clang.adapter.subprocess.run', side_effect=AssertionError('compiler rerun')):
            rewrite(plan)
        self.assertIn(b'"main/dep.h"', plan.render('src/main.c', (self.root / 'src/main.c').read_bytes()))
        self.assertIn(b'"../inner.h"', plan.render('src/dep.h', (self.root / 'src/dep.h').read_bytes()))
        self.assertIn(b'"../src/main/dep.h"', plan.render('tests/test.cpp', (self.root / 'tests/test.cpp').read_bytes()))

    def test_refuses_dynamic_conditionals_outside_paths_and_shadowed_system(self):
        for source in ('#include MACRO\n', '#if X\n#include "dep.h"\n#endif\n',
                       '#include "../../etc/passwd"\n', '%:include "/etc/passwd"\n',
                       '#include <stdio.h>\n', '_Pragma("once")\n'):
            with self.subTest(source=source):
                self.put('main.c', source)
                self.put('dep.h', '#pragma once\n')
                self.put('other/stdio.h', '#pragma once\n')
                _, discovery = self.scan()
                self.assertTrue(discovery.diagnostics)

    def test_carriage_return_ends_a_line_comment(self):
        source = '// comment\r#include "dep.h"\r'
        self.put('main.c', source)
        self.put('dep.h', '#pragma once\r')
        context, discovery = self.scan()
        self.assertFalse(discovery.diagnostics)
        plan = Rewrite(context, discovery, {'dep.h': 'main/dep.h'})
        rewrite(plan)
        self.assertEqual(plan.render('main.c', source.encode()), b'// comment\r#include "main/dep.h"\r')

    def test_refuses_utf8_bom_before_include(self):
        self.put('main.c', '\ufeff#include "dep.h"\n')
        self.put('dep.h', '#pragma once\n')
        _, discovery = self.scan()
        self.assertTrue(discovery.diagnostics)

    def test_duplicate_header_guards_are_ambiguous(self):
        self.put('a.h', '#ifndef COMMON_H\n#define COMMON_H\n#endif\n')
        self.put('b.h', '#ifndef COMMON_H\n#define COMMON_H\n#endif\n')
        _, discovery = self.scan()
        self.assertTrue(discovery.diagnostics)

    def test_repeated_and_cyclic_guarded_includes(self):
        self.put('main.c', '#include "a.h"\n#include "a.h"\n')
        self.put('a.h', '#ifndef A_H\n#define A_H\n#include "b.h"\n#endif\n')
        self.put('b.h', '#ifndef B_H\n#define B_H\n#include "a.h"\n#endif\n')
        _, discovery = self.scan()
        self.assertEqual(discovery.diagnostics, [])
        self.assertEqual(len(discovery.edges), 4)


if __name__ == '__main__':
    unittest.main()
