import importlib.util
import json
import unittest

from fractal import scan
from tests.rewrite_case import RewriteCase


@unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                     importlib.util.find_spec("tree_sitter_go"),
                     "Go scans require the optional Go dependencies")
class GoRewriteTests(RewriteCase):
    def setUp(self):
        self.put("go.mod", "module example.com/app\n\ngo 1.21\n")
        self.put("policy.json", json.dumps({"movable": ["helper"]}))
        self.put("helper/helper.go", "package helper\n\nfunc Value() int { return 42 }\n")
        self.put("screen/screen.go", 'package screen\nimport h "example.com/app/helper" // retained\nvar Value = h.Value\n')
        self.put("tests/screen_test.go", 'package tests\nimport . `example.com/app/helper`\nvar _ = Value\n')

    def apply(self):
        return scan.report(self.root, scan.parse_args(["go", ".", "--policy", "policy.json", "--apply"]))

    def test_rewrites_aliases_and_observer_without_changing_other_text(self):
        self.apply()
        self.assertFalse((self.root / "helper/helper.go").exists())
        self.assertEqual((self.root / "screen/helper/helper.go").read_text(),
                         "package helper\n\nfunc Value() int { return 42 }\n")
        self.assertEqual((self.root / "screen/screen.go").read_text(),
                         'package screen\nimport h "example.com/app/screen/helper" // retained\nvar Value = h.Value\n')
        self.assertEqual((self.root / "tests/screen_test.go").read_text(),
                         'package tests\nimport . `example.com/app/screen/helper`\nvar _ = Value\n')

    def test_refuses_to_strand_an_excluded_importer(self):
        self.put("build/tool.go", 'package tool\nimport "example.com/app/helper"\nvar V = helper.Value\n')
        before = self.files()
        with self.assertRaisesRegex(ValueError, "build/tool.go"):
            self.apply()
        self.assertEqual(self.files(), before)

    def test_refuses_to_leave_package_resources_behind(self):
        self.put("helper/testdata/input.txt", "42")
        before = self.files()
        with self.assertRaisesRegex(ValueError, "package resource"):
            self.apply()
        self.assertEqual(self.files(), before)

    def test_refuses_unsafe_contexts_without_writing(self):
        cases = {
            "workspace": ("go.work", "go 1.21\nuse .\n", "workspace"),
            "vendor": ("vendor/modules.txt", "", "vendor"),
            "sidecar": ("helper/data.txt", "data", ""),
            "embed": ("helper/embed.go", 'package helper\nimport _ "embed"\n//go:embed data.txt\nvar data string\n', "embed"),
            "cgo": ("helper/cgo.go", 'package helper\nimport "C"\n', "cgo"),
            "linkname": ("helper/link.go", "package helper\n//go:linkname symbol other.symbol\nfunc symbol()\n", "linkname"),
            "nested module": ("other/go.mod", "module example.com/other\n", "single module"),
        }
        for name, (path, contents, reason) in cases.items():
            with self.subTest(name=name):
                self.put(path, contents)
                before = self.files()
                with self.assertRaisesRegex(ValueError, reason):
                    self.apply()
                self.assertEqual(self.files(), before)
                (self.root / path).unlink()
                if name == "vendor":
                    (self.root / "vendor").rmdir()

    def test_refuses_to_make_internal_package_public(self):
        self.put("helper/internal/secret/secret.go", "package secret\nconst Value = 42\n")
        self.put("helper/helper.go", 'package helper\nimport "example.com/app/helper/internal/secret"\nvar Value = secret.Value\n')
        before = self.files()
        with self.assertRaisesRegex(ValueError, "internal import"):
            self.apply()
        self.assertEqual(self.files(), before)

    def test_refuses_newly_inaccessible_internal_import(self):
        self.put("policy.json", json.dumps({"movable": ["helper/helper.go"]}))
        self.put("helper/internal/secret/secret.go", "package secret\nconst Value = 42\n")
        self.put("helper/helper.go", 'package helper\nimport "example.com/app/helper/internal/secret"\nvar Value = secret.Value\n')
        before = self.files()
        with self.assertRaisesRegex(ValueError, "internal import"):
            self.apply()
        self.assertEqual(self.files(), before)
