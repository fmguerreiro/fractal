import importlib.util
import unittest
from pathlib import PurePosixPath


AVAILABLE = (importlib.util.find_spec("tree_sitter") is not None
             and importlib.util.find_spec("tree_sitter_c_sharp") is not None)


@unittest.skipUnless(AVAILABLE, "C# discovery requires the optional csharp extra")
class CSharpTests(unittest.TestCase):
    def parse(self, source):
        from tree_sitter import Language, Parser
        import tree_sitter_c_sharp
        from fractal.csharp.adapter import parse

        root = Parser(Language(tree_sitter_c_sharp.language())).parse(source.encode()).root_node
        self.assertFalse(root.has_error)
        return parse("fixture.cs", root)

    def test_file_namespace_usings_and_partial_types(self):
        result = self.parse("""\
global using Company.Core;
using Alias = global::Company.Models.Widget;
using static Company.Tools.Helpers;
namespace Company.Web;
using Company.Web.Shared;
public partial class Page { class Nested {} }
public record View(int Value);
""")
        self.assertEqual(result.name, "Company.Web")
        self.assertEqual(result.symbols, {"Page", "View"})
        self.assertEqual([(r.name, r.line, r.kind) for r in result.references], [
            ("Company.Core", 1, "package"),
            ("Company.Models.Widget", 2, "either"),
            ("Company.Tools.Helpers", 3, "symbol"),
            ("Company.Web.Shared", 5, "package"),
        ])
        self.assertFalse(result.fixed)

    def test_nested_and_repeated_block_namespaces(self):
        result = self.parse("""\
namespace Company { namespace Web { partial class Page {} } }
namespace Company.Web { interface IPage {} struct Value {} enum Kind {} delegate void Handler(); }
""")
        self.assertEqual(result.name, "Company.Web")
        self.assertEqual(result.symbols, {"Page", "IPage", "Value", "Kind", "Handler"})

    def test_multiple_namespaces_cannot_be_represented(self):
        with self.assertRaises(ValueError):
            self.parse("namespace A { class X {} } namespace B { class Y {} }")
        with self.assertRaises(ValueError):
            self.parse("class X {} namespace B { class Y {} }")

    def test_unnamed_namespace_is_fixed_and_escaped_identifiers_normalized(self):
        self.assertTrue(self.parse("class Global {}").fixed)
        result = self.parse("namespace @class.@namespace { class @event {} }")
        self.assertEqual(result.name, "class.namespace")
        self.assertEqual(result.symbols, {"event"})

    def test_observers_do_not_own_or_move(self):
        from fractal.csharp.adapter import classify

        for path in ("tests/Helper.cs", "App.Tests/Helper.cs", "src/WidgetTests.cs", "src/WidgetTest.cs"):
            role = classify(PurePosixPath(path))
            self.assertFalse(role.owns, path)
            self.assertFalse(role.eligible, path)
        for path in ("src/Widget.cs", "src/Contest.cs", "src/Latest.cs"):
            role = classify(PurePosixPath(path))
            self.assertTrue(role.owns, path)
            self.assertTrue(role.eligible, path)


if __name__ == "__main__":
    unittest.main()
