import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path, PurePosixPath

from fractal.lua.adapter import classify, discover


HAS_LUA = (importlib.util.find_spec("tree_sitter") is not None
           and importlib.util.find_spec("tree_sitter_lua") is not None)


@unittest.skipUnless(HAS_LUA, "Lua discovery requires the optional lua extra")
class LuaTests(unittest.TestCase):
    root: Path = Path(".")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def scan(self, directory=".", reverse=False):
        from fractal.language import ScanContext
        scan_root = self.root / directory
        files = sorted((p.relative_to(self.root).as_posix() for p in scan_root.rglob("*.lua")), reverse=reverse)
        return discover(ScanContext(self.root, scan_root, files, False, [], argparse.Namespace()))

    def test_literal_forms_and_scan_root(self):
        self.put("app/main.lua", "require('a.b')\nrequire 'pkg'\n")
        self.put("app/a/b.lua", "return {}\n")
        self.put("app/pkg/init.lua", "return {}\n")
        self.put("a/b.lua", "return {}\n")
        result = self.scan("app")
        self.assertEqual([(e["from"], e["to"]) for e in result.edges],
                         [("app/main.lua", "app/a/b.lua"), ("app/main.lua", "app/pkg/init.lua")])
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.edges, self.scan("app", reverse=True).edges)

    def test_reading_require_does_not_rebind_it(self):
        self.put("alias.lua", "local load = require\nrequire 'lib'\n")
        self.put("reassigned.lua", "require = other\nrequire 'lib'\n")
        self.put("lib.lua", "return {}\n")
        result = self.scan()
        self.assertEqual([(e["from"], e["to"]) for e in result.edges], [("alias.lua", "lib.lua")])
        self.assertEqual([d["file"] for d in result.diagnostics], ["reassigned.lua"])

    def test_only_calls_inside_the_local_binding_are_shadowed(self):
        self.put("lib.lua", "return {}")
        self.put("other.lua", "return {}")
        self.put("main.lua", """function f(require)
  require 'other'
end
do
  local require = require 'lib'
  require 'other'
end
require 'lib'
""")
        result = self.scan()
        self.assertEqual([e["to"] for e in result.edges], ["lib.lua", "lib.lua"])
        self.assertEqual([d["line"] for d in result.diagnostics], [2, 6])

    def test_unsupported_ambiguous_and_shadowed_calls(self):
        self.put("main.lua", "require(x)\nrequire('../escape')\nrequire('missing')\nrequire('both')\nrequire('a\\n')\n")
        self.put("both.lua", "return {}\n")
        self.put("both/init.lua", "return {}\n")
        self.put("shadow.lua", "local require = other\nrequire('both')\n")
        self.put("parameter.lua", "function f(require) require('both') end\n")
        self.put("malformed.lua", "require(\n")
        result = self.scan()
        self.assertEqual(result.edges, [])
        self.assertEqual({d["file"] for d in result.diagnostics},
                         {"main.lua", "shadow.lua", "parameter.lua", "malformed.lua"})
        self.assertEqual(len([d for d in result.diagnostics if d["file"] == "main.lua"]), 5)

    def test_ambiguous_require_candidates_are_fixed_despite_another_consumer(self):
        from fractal.code_graph import build
        from fractal.lua.adapter import LANGUAGE
        from fractal.placement import plan

        self.put("main.lua", "require 'both'\n")
        self.put("other.lua", "require 'both.init'\n")
        self.put("both.lua", "return {}\n")
        self.put("both/init.lua", "return {}\n")
        result = self.scan()
        candidates = {"both.lua", "both/init.lua"}
        self.assertIn(("other.lua", "both/init.lua"), {(e["from"], e["to"]) for e in result.edges})
        self.assertTrue(candidates <= result.fixed)
        graph, _ = build(result, {"movable": ["."]}, LANGUAGE, False)
        self.assertFalse(candidates & {move["from"] for move in plan(graph)["moves"]})

    def test_observers_keep_references_but_do_not_own(self):
        self.put("lib.lua", "return {}\n")
        self.put("tests/lib_test.lua", "require 'lib'\n")
        self.put("spec/example.lua", "require 'lib'\n")
        result = self.scan()
        self.assertEqual({e["from"] for e in result.edges}, {"tests/lib_test.lua", "spec/example.lua"})
        for file in ("tests/lib_test.lua", "spec/example.lua", "lib_spec.lua", "lib_test.lua"):
            role = classify(PurePosixPath(file))
            self.assertFalse(role.owns)
            self.assertFalse(role.eligible)
        self.assertTrue(classify(PurePosixPath("lib.lua")).owns)


if __name__ == "__main__":
    unittest.main()
