import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from fractal import scan


def project(language: str, sources: dict[str, str], **policy: Any) -> dict[str, Any]:
    grammar = "c_sharp" if language == "csharp" else language
    if not importlib.util.find_spec("tree_sitter") or not importlib.util.find_spec(f"tree_sitter_{grammar}"):
        raise unittest.SkipTest(f"requires the optional {language} extra")
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        for name, source in sources.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source)
        (root / "policy.json").write_text(json.dumps(policy))
        return scan.report(root, scan.parse_args([language, "--policy", "policy.json"]))


class PackageTests(unittest.TestCase):
    def test_go_aliases_external_tests_and_whole_package_selection(self):
        sources = {
            "go.mod": "module example.org/app\n",
            "screen/a_test.go": 'package screen_test\nimport (\n _ "example.org/app/lib"\n . "example.org/app/mock"\n)\n',
            "screen/b.go": 'package screen\nimport util "example.org/app/lib"\n',
            "lib/a.go": "package lib\n",
            "lib/b_test.go": "package lib_test\n",
            "mock/helper.go": "package mock\n",
        }
        result = project("go", sources, movable=["."])
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual([(e["to"], e["ownership"]) for e in result["graph"]["edges"]],
                         [("lib", True), ("mock", False)])
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]], [("lib", "screen/lib")])
        package = next(f for f in result["graph"]["files"] if f["path"] == "lib")
        self.assertEqual(package["members"], ["lib/a.go", "lib/b_test.go"])
        self.assertFalse(project("go", sources, movable=["lib/a.go"])["preview"]["moves"])
        self.assertFalse(project("go", sources, movable=["."], fixed=["lib/b_test.go"])["preview"]["moves"])

    def test_go_module_boundaries_and_conflicting_declarations(self):
        result = project("go", {
            "go.mod": "module example.org/app\n",
            "main.go": 'package main\nimport (\n "fmt"\n "example.org/app/nested/pkg"\n "example.org/app/lib"\n)\n',
            "nested/go.mod": "module example.org/app/nested\n",
            "nested/pkg/a.go": "package pkg\n",
            "lib/a.go": "package a\n",
            "lib/b.go": "package b\n",
        }, movable=["."])
        self.assertEqual([(e["from"], e["to"]) for e in result["graph"]["edges"]], [(".", "lib")])
        self.assertEqual({d["file"] for d in result["diagnostics"]}, {"main.go", "lib/b.go"})
        self.assertFalse(result["preview"]["moves"])

    def test_java_static_imports_collision_and_cycle(self):
        result = project("java", {
            "app/Screen.java": "package app; import static a.Util.*; import b.*; class Screen {}",
            "a/lib/Util.java": "package a; public class Util {}",
            "b/lib/B.java": "package b; public class B {}",
            "c/C.java": "package c; import d.D; public class C {}",
            "d/D.java": "package d; import c.C; public class D {}",
        }, movable=["."])
        self.assertFalse(result["preview"]["moves"])
        pinned = {p["id"]: p["reason"] for p in result["preview"]["pinned"]}
        self.assertEqual({p for p in pinned if pinned[p] == "destination collision"}, {"a/lib", "b/lib"})
        self.assertEqual({p for p in pinned if pinned[p] == "dependency cycle"}, {"c", "d"})

    def test_kotlin_ambiguous_wildcard_and_external_imports(self):
        result = project("kotlin", {
            "app/Main.kt": "package app\nimport split.*\nimport external.X\nimport helpers.run as start\n",
            "one/A.kt": "package split\nclass A\n",
            "two/B.kt": "package split\nclass B\n",
            "lib/Run.kt": "package helpers\nfun run() {}\n",
        }, movable=["."])
        self.assertEqual([e["to"] for e in result["graph"]["edges"]], ["lib"])
        self.assertEqual([d["line"] for d in result["diagnostics"] if d["file"] == "app/Main.kt"], [2])

    def test_observer_only_directories_do_not_split_production_packages(self):
        for language, extension in (("java", "java"), ("kotlin", "kt"), ("csharp", "cs")):
            with self.subTest(language=language):
                if language == "java":
                    main = "package app; import prod.*; class Main {}"
                    prod = "package prod; class Prod {}"
                    test = "package prod; import helper.Helper; class ProdTest {}"
                    helper = "package helper; class Helper {}"
                elif language == "csharp":
                    main = "using prod; namespace app; class Main {}"
                    prod = "namespace prod; class Prod {}"
                    test = "using helper; namespace prod; class ProdTest {}"
                    helper = "namespace helper; class Helper {}"
                else:
                    main = "package app\nimport prod.*\nclass Main {}"
                    prod = "package prod\nclass Prod {}"
                    test = "package prod\nimport helper.Helper\nclass ProdTest {}"
                    helper = "package helper\nclass Helper {}"
                result = project(language, {
                    f"app/Main.{extension}": main,
                    f"src/Prod.{extension}": prod,
                    f"tests/ProdTest.{extension}": test,
                    f"helper/Helper.{extension}": helper,
                }, movable=["."])
                self.assertFalse(result["diagnostics"])
                edges = {(e["from"], e["to"]): e["ownership"] for e in result["graph"]["edges"]}
                self.assertEqual(edges, {("app", "src"): True, ("tests", "helper"): False})

    def test_colocated_test_does_not_redeclare_another_namespace(self):
        result = project("csharp", {
            "app/Main.cs": "using Helpers; namespace App; class Main {}",
            "app/HelperTests.cs": "namespace Helpers; class HelperTests {}",
            "lib/Helper.cs": "namespace Helpers; class Helper {}",
        }, movable=["."])
        self.assertFalse(result["diagnostics"])
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]], [("lib", "app/lib")])

    def test_only_tests_can_resolve_test_helpers(self):
        result = project("csharp", {
            "app/Main.cs": "using Support; using static Helpers.HelperTests; namespace App; class Main {}",
            "tests/MainTests.cs": "using Support; using static Helpers.HelperTests; class MainTests {}",
            "fixtures/FixturesTests.cs": "namespace Support; class FixturesTests {}",
            "lib/Helper.cs": "namespace Helpers; class Helper {}",
            "lib/HelperTests.cs": "namespace Helpers; class HelperTests {}",
        }, movable=["."])
        self.assertEqual([d["file"] for d in result["diagnostics"]], ["app/Main.cs"])
        self.assertCountEqual([(e["from"], e["to"], e["ownership"]) for e in result["graph"]["edges"]],
                              [("tests", "lib", False), ("tests", "fixtures", False)])

    def test_csharp_namespace_relative_usings_and_global_qualifier(self):
        result = project("csharp", {
            "app/Main.cs": """namespace A.B {
                using Tools;
                using Widget = Models.Widget;
                using static Helpers.Util;
                using Root = global::Models.Widget;
                using External = ExternalLibrary.Widget;
                class Main {}
            }""",
            "inner/Tool.cs": "namespace A.B.Tools { class Tool {} }",
            "outer/Widget.cs": "namespace A.Models { partial class Widget {} }",
            "outer/WidgetPart.cs": "namespace A.Models { partial class Widget {} }",
            "outerhelper/Util.cs": "namespace A.Helpers { class Util {} }",
            "root/Widget.cs": "namespace Models { class Widget {} }",
            "outertool/Tool.cs": "namespace A.Tools { class Tool {} }",
        }, movable=["."])
        self.assertFalse(result["diagnostics"])
        self.assertEqual({e["to"] for e in result["graph"]["edges"]},
                         {"inner", "outer", "outerhelper", "root"})

    def test_csharp_conflicting_relative_symbols_remain_ambiguous(self):
        result = project("csharp", {
            "app/Main.cs": "namespace A.B { using W = Models.Widget; class Main {} }",
            "one/Widget.cs": "namespace A.Models { class Widget {} }",
            "two/Widget.cs": "namespace A.Models { class Widget {} }",
        }, movable=["."])
        self.assertTrue(any(d["reason"].startswith("ambiguous or unresolved import")
                            for d in result["diagnostics"]))
        self.assertFalse(result["graph"]["edges"])

    def test_csharp_missing_inner_symbol_does_not_resolve_outer_symbol(self):
        result = project("csharp", {
            "app/Main.cs": "namespace A.B { using W = Models.Widget; class Main {} }",
            "inner/Other.cs": "namespace A.B.Models { class Other {} }",
            "outer/Widget.cs": "namespace A.Models { class Widget {} }",
        }, movable=["."])
        self.assertTrue(any(d["reason"].startswith("ambiguous or unresolved import")
                            for d in result["diagnostics"]))
        self.assertFalse(result["graph"]["edges"])

    def test_csharp_partial_type_and_feature_placement(self):
        result = project("csharp", {
            "ui/app/Page.cs": "using W = App.Controls.Widget; namespace UI; class Page {}",
            "ui/controls/Widget.cs": "namespace App.Controls; partial class Widget {}",
            "ui/controls/Render.cs": "namespace App.Controls { partial class Widget {} }",
        }, features={".": ["ui"]})
        self.assertFalse(result["diagnostics"])
        self.assertEqual([m["to"] for m in result["preview"]["moves"]], ["ui/app/controls"])
