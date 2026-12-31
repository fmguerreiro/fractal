import importlib.util
import json
import unittest

from fractal import scan
from tests.rewrite_case import RewriteCase


@unittest.skipUnless(importlib.util.find_spec("tree_sitter_php"), "PHP parser is optional")
class PhpRewriteTests(RewriteCase):
    def apply(self, movable):
        self.put("policy.json", json.dumps({"movable": movable}))
        return scan.report(self.root, scan.parse_args(["php", ".", "--policy", "policy.json", "--apply"]))

    def test_composer_imports_and_qualified_references(self):
        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}))
        self.put("src/Thing.php", "<?php namespace Acme; class Thing {}\n")
        self.put("src/Other.php", "<?php namespace Acme; class Other {}\n")
        self.put("src/Consumer.php", "<?php namespace Acme; use Acme\\{Thing, Other}; class Consumer { function f(): Thing { return new \\Acme\\Thing(); } }\n")
        self.put("tests/ThingTest.php", "<?php use Acme\\Thing as Subject; new Subject();\n")
        self.apply(["src/Thing.php"])
        self.assertIn("namespace Acme\\consumer; class Thing", (self.root / "src/consumer/Thing.php").read_text())
        self.assertIn("use Acme\\{consumer\\Thing, Other}", (self.root / "src/Consumer.php").read_text())
        self.assertIn("new \\Acme\\consumer\\Thing()", (self.root / "src/Consumer.php").read_text())
        self.assertIn("use Acme\\consumer\\Thing as Subject", (self.root / "tests/ThingTest.php").read_text())

    def test_attribute_class_references_follow_move(self):
        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}))
        self.put("src/Thing.php", "<?php namespace Acme; class Thing {}\n")
        self.put("src/Consumer.php", "<?php namespace Acme; use Acme\\Thing; class Consumer { function f(): Thing { return new \\Acme\\Thing(); } }\n")
        self.put("src/AttributesTest.php", """<?php namespace Acme;
use Acme\\Thing as Subject;
#[\\Acme\\Thing(value: "unchanged"), Thing, Subject]
class AttributesTest {}
""")
        self.apply(["src/Thing.php"])
        self.assertTrue((self.root / "src/consumer/Thing.php").exists())
        self.assertEqual((self.root / "src/AttributesTest.php").read_text(), """<?php namespace Acme;
use Acme\\consumer\\Thing as Subject;
#[\\Acme\\consumer\\Thing(value: "unchanged"), \\Acme\\consumer\\Thing, Subject]
class AttributesTest {}
""")

    def test_moved_class_with_unresolved_attribute_refuses(self):
        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}))
        self.put("src/Thing.php", "<?php namespace Acme; #[Missing(value: 1)] class Thing {}\n")
        self.put("src/Consumer.php", "<?php use Acme\\Thing;\n")
        self.put("policy.json", json.dumps({"movable": ["src/Thing.php"]}))
        before = self.files()
        with self.assertRaisesRegex(ValueError, "unresolved or ambiguous class reference"):
            scan.report(self.root, scan.parse_args(["php", ".", "--policy", "policy.json", "--apply"]))
        self.assertEqual(self.files(), before)

    def test_literal_includes_and_observer(self):
        self.put("src/Thing.php", "<?php function thing_value() { return 42; }\n")
        self.put("src/Consumer.php", "<?php include_once __DIR__ . '/Thing.php';\n")
        self.put("tests/ThingTest.php", "<?php require __DIR__ . '/../src/Thing.php';\n")
        self.apply(["src/Thing.php"])
        self.assertIn("__DIR__ . '/consumer/Thing.php'", (self.root / "src/Consumer.php").read_text())
        self.assertIn("__DIR__ . '/../src/consumer/Thing.php'", (self.root / "tests/ThingTest.php").read_text())

    def test_include_in_moved_consumer(self):
        self.put("src/Main.php", "<?php require __DIR__ . '/Consumer.php';\n")
        self.put("src/Consumer.php", "<?php require __DIR__ . '/Thing.php';\n")
        self.put("src/Thing.php", "<?php function thing_value() { return 42; }\n")
        self.apply(["src/Consumer.php"])
        self.assertIn("__DIR__ . '/../Thing.php'", (self.root / "src/main/Consumer.php").read_text())
        self.assertIn("__DIR__ . '/main/Consumer.php'", (self.root / "src/Main.php").read_text())

    def test_moved_class_with_unresolved_same_namespace_reference_refuses(self):
        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}))
        self.put("src/Thing.php", "<?php namespace Acme; class Thing extends Missing {}\n")
        self.put("src/Consumer.php", "<?php use Acme\\Thing;\n")
        self.put("policy.json", json.dumps({"movable": ["src/Thing.php"]}))
        before = self.files()
        with self.assertRaises(ValueError):
            scan.report(self.root, scan.parse_args(["php", ".", "--policy", "policy.json", "--apply"]))
        self.assertEqual(self.files(), before)

    def test_mixed_namespace_declarations_refuse_without_changes(self):
        for declaration in ("function helper() {}", "const VALUE = 1;"):
            with self.subTest(declaration=declaration):
                self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}))
                self.put("src/Thing.php", f"<?php namespace Acme; class Thing {{}} {declaration}\n")
                self.put("src/Consumer.php", "<?php use Acme\\Thing; \\Acme\\helper(); echo \\Acme\\VALUE;\n")
                self.put("policy.json", json.dumps({"movable": ["src/Thing.php"]}))
                before = self.files()
                with self.assertRaisesRegex(ValueError, "functions or constants"):
                    scan.report(self.root, scan.parse_args(["php", ".", "--policy", "policy.json", "--apply"]))
                self.assertEqual(self.files(), before)

    def test_grouped_import_ignores_functions_and_constants(self):
        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}))
        self.put("src/Thing.php", "<?php namespace Acme; class Thing { const VALUE = 1; function method() {} }\n")
        self.put("src/Consumer.php", "<?php use Acme\\{Thing as Subject, function helper, const VALUE}; new Subject();\n")
        self.put("src/helper.php", "<?php function helper() {}\n")
        self.put("src/VALUE.php", "<?php const VALUE = 1;\n")
        self.apply(["src/Thing.php"])
        self.assertIn("use Acme\\{consumer\\Thing as Subject, function helper, const VALUE}", (self.root / "src/Consumer.php").read_text())

    def test_dynamic_class_reference_refuses_without_changes(self):
        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}))
        self.put("src/Thing.php", "<?php namespace Acme; class Thing {}\n")
        self.put("src/Consumer.php", "<?php use Acme\\Thing; new $class();\n")
        self.put("policy.json", json.dumps({"movable": ["src/Thing.php"]}))
        before = self.files()
        with self.assertRaises(ValueError):
            scan.report(self.root, scan.parse_args(["php", ".", "--policy", "policy.json", "--apply"]))
        self.assertEqual(self.files(), before)
