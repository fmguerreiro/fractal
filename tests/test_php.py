import argparse
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path, PurePosixPath

from fractal.language import ScanContext

PHP_PARSER = (importlib.util.find_spec("tree_sitter") is not None
              and importlib.util.find_spec("tree_sitter_php") is not None)


@unittest.skipUnless(PHP_PARSER, "PHP discovery requires the optional php extra")
class PhpTests(unittest.TestCase):
    root: Path = Path(".")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def put(self, name, source="<?php\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def discover(self, reverse=False):
        from fractal.php.adapter import discover
        files = sorted((p.relative_to(self.root).as_posix() for p in self.root.rglob("*.php")), reverse=reverse)
        return discover(ScanContext(self.root, self.root, files, False, [], argparse.Namespace()))

    def test_psr4_aliases_groups_and_observers(self):
        from fractal.php.adapter import classify
        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}},
                                             "autoload-dev": {"psr-4": {"Tests\\": "tests/"}}}))
        self.put("src/Consumer.php", "<?php use Acme\\Thing as Alias; use Acme\\Group\\{One, Two as Other};\n")
        for name in ("src/Thing.php", "src/Group/One.php", "src/Group/Two.php"):
            self.put(name)
        self.put("tests/ThingTest.php", "<?php use Acme\\Thing;\n")
        self.put("vendor/dependency/Client.php", "<?php use Acme\\Thing;\n")
        result = self.discover()
        self.assertEqual({(e["from"], e["to"]) for e in result.edges}, {
            ("src/Consumer.php", "src/Thing.php"), ("src/Consumer.php", "src/Group/One.php"),
            ("src/Consumer.php", "src/Group/Two.php"), ("tests/ThingTest.php", "src/Thing.php"),
            ("vendor/dependency/Client.php", "src/Thing.php"),
        })
        for path in ("tests/ThingTest.php", "vendor/dependency/Client.php", "src/ThingTest.php"):
            role = classify(PurePosixPath(path))
            self.assertFalse(role.owns)
            self.assertFalse(role.eligible)
        self.assertTrue(classify(PurePosixPath("src/Consumer.php")).owns)
        for path in ("src/Contest.php", "src/Latest.php"):
            self.assertTrue(classify(PurePosixPath(path)).owns)
        self.assertFalse(classify(PurePosixPath("src/thing_test.php")).owns)
        self.assertEqual(sorted((e["from"], e["to"]) for e in result.edges),
                         sorted((e["from"], e["to"]) for e in self.discover(reverse=True).edges))

    def test_include_variants_ambiguity_and_dynamic_paths(self):
        self.put("app/User.php", '''<?php
include 'one.php';
include_once("two.php");
require __DIR__ . '/three.php';
require_once(__DIR__ . "/four.php");
include 'ambiguous.php';
include $dynamic;
include "interpolated/$dynamic.php";
include __DIR__ . '/../../outside.php';
''')
        for name in ("app/one.php", "app/two.php", "app/three.php", "app/four.php",
                     "app/ambiguous.php", "ambiguous.php"):
            self.put(name)
        result = self.discover()
        self.assertEqual({e["to"] for e in result.edges}, {
            "app/one.php", "app/two.php", "app/three.php", "app/four.php"})
        self.assertEqual(len([d for d in result.diagnostics if d["file"] == "app/User.php"]), 4)

    def test_observer_does_not_create_an_owner_or_block_preview(self):
        from fractal.code_graph import build
        from fractal.php.adapter import LANGUAGE
        from fractal.placement import plan

        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Acme\\": "src/"}}}))
        self.put("src/Consumer.php", "<?php use Acme\\Thing;\n")
        self.put("src/Thing.php")
        self.put("tests/ThingTest.php", "<?php use Acme\\Thing;\n")
        graph, _ = build(self.discover(), {"movable": ["."]}, LANGUAGE, False)
        observer = next(edge for edge in graph["edges"] if edge["from"] == "tests/ThingTest.php")
        self.assertFalse(observer["ownership"])
        moves = plan(graph)["moves"]
        self.assertTrue(any(move["from"] == "src/Thing.php" and move["to"] == "src/consumer/Thing.php"
                            for move in moves))

    def test_ambiguous_mappings_and_nearest_manifest(self):
        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Pkg\\": ["a/", "b/"]}}}))
        self.put("Consumer.php", "<?php use Pkg\\Widget;\n")
        self.put("a/Widget.php")
        self.put("b/Widget.php")
        self.put("nested/composer.json", json.dumps({"autoload": {"psr-4": {"Pkg\\": "local/"}}}))
        self.put("nested/Consumer.php", "<?php use Pkg\\Widget;\n")
        self.put("nested/local/Widget.php")
        result = self.discover()
        self.assertEqual([(e["from"], e["to"]) for e in result.edges],
                         [("nested/Consumer.php", "nested/local/Widget.php")])
        self.assertTrue(any(d["file"] == "Consumer.php" and "ambiguous" in d["reason"]
                            for d in result.diagnostics))

    def test_ambiguous_candidates_are_fixed_despite_another_consumer(self):
        from fractal.code_graph import build
        from fractal.php.adapter import LANGUAGE
        from fractal.placement import plan

        self.put("composer.json", json.dumps({"autoload": {"psr-4": {"Pkg\\": ["a/", "b/"]}}}))
        self.put("Ambiguous.php", "<?php use Pkg\\Widget;\n")
        self.put("app/Ambiguous.php", "<?php include 'shared.php';\n")
        self.put("Other.php", "<?php require 'a/Widget.php'; require 'b/Widget.php'; "
                              "require 'shared.php'; require 'app/shared.php';\n")
        for path in ("a/Widget.php", "b/Widget.php", "shared.php", "app/shared.php"):
            self.put(path)
        result = self.discover()
        candidates = {"a/Widget.php", "b/Widget.php", "shared.php", "app/shared.php"}
        self.assertEqual({e["to"] for e in result.edges if e["from"] == "Other.php"}, candidates)
        self.assertTrue(candidates <= result.fixed)
        graph, _ = build(result, {"movable": ["."]}, LANGUAGE, False)
        self.assertFalse(candidates & {move["from"] for move in plan(graph)["moves"]})

    def test_symlink_and_syntax_are_not_followed(self):
        self.put("app/User.php", "<?php require __DIR__ . '/link.php';\n")
        self.put("target.php")
        (self.root / "app/link.php").symlink_to(self.root / "target.php")
        self.put("bad.php", "<?php require(\n")
        result = self.discover()
        self.assertFalse(result.edges)
        self.assertTrue(any(d["file"] == "bad.php" for d in result.diagnostics))
        self.assertTrue(any(d["file"] == "app/User.php" for d in result.diagnostics))


if __name__ == "__main__":
    unittest.main()
