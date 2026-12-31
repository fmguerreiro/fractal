import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "fractal_planner.py"
RUBY_PARSER = (importlib.util.find_spec("tree_sitter") is not None
               and importlib.util.find_spec("tree_sitter_ruby") is not None)


@unittest.skipUnless(RUBY_PARSER, "Ruby discovery requires the optional ruby extra")
class RubyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def put(self, name, source):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def scan(self, *args):
        result = subprocess.run([sys.executable, "-B", str(CLI), "scan", "ruby", *args], cwd=self.root,
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def test_literal_calls_resolve_and_non_calls_are_ignored(self):
        self.put("app/nested/screen.rb", '''\
require_relative "helper"
require_relative('explicit.rb')
Kernel.require_relative "../shared"
Kernel.require_relative('../other.rb')
# require_relative 'comment'
text = "require_relative 'string'"
text = <<~TEXT
  require_relative 'heredoc'
TEXT
object.require_relative 'receiver'
Other.require_relative 'constant_receiver'
require 'unrelated'
''')
        for path in ("app/nested/helper.rb", "app/nested/explicit.rb", "app/shared.rb", "app/other.rb"):
            self.put(path, "VALUE = 1\n")
        result = self.scan()
        edges = {(edge["from"], edge["to"]) for edge in result["graph"]["edges"]}
        self.assertEqual(edges, {
            ("app/nested/screen.rb", "app/nested/helper.rb"),
            ("app/nested/screen.rb", "app/nested/explicit.rb"),
            ("app/nested/screen.rb", "app/shared.rb"),
            ("app/nested/screen.rb", "app/other.rb"),
        })
        self.assertFalse([d for d in result["diagnostics"] if d["file"] == "app/nested/screen.rb"])

    def test_unresolvable_and_malformed_calls_are_diagnosed(self):
        self.put("app/dynamic.rb", 'require_relative path\n')
        self.put("app/interpolated.rb", 'require_relative "#{name}"\n')
        self.put("app/missing.rb", "require_relative 'absent'\n")
        self.put("app/malformed.rb", "require_relative(\n")
        result = self.scan()
        diagnosed = {d["file"] for d in result["diagnostics"]}
        self.assertTrue({"app/dynamic.rb", "app/interpolated.rb", "app/missing.rb", "app/malformed.rb"} <= diagnosed)
        self.assertFalse(result["graph"]["edges"])

    def test_reference_outside_inventory_and_symlink_are_not_followed(self):
        self.put("app/outside.rb", "require_relative '../outside'\n")
        self.put("outside.rb", "VALUE = 1\n")
        self.put("app/link_user.rb", "require_relative 'link'\n")
        (self.root / "app/link.rb").symlink_to(self.root / "outside.rb")
        result = self.scan("app")
        self.assertFalse(result["graph"]["edges"])
        diagnosed = {d["file"] for d in result["diagnostics"]}
        self.assertIn("app/outside.rb", diagnosed)
        self.assertIn("app/link_user.rb", diagnosed)
        self.assertIn("app/link.rb", diagnosed)

    def test_spec_and_test_files_neither_own_nor_move(self):
        self.put("app/helper.rb", "VALUE = 1\n")
        self.put("app/helper_spec.rb", "require_relative 'helper'\n")
        self.put("spec/support.rb", "require_relative '../app/helper'\n")
        self.put("app/helper_test.rb", "require_relative 'helper'\n")
        self.put("policy.json", '{"movable": ["."]}')
        result = self.scan("--policy", "policy.json")
        self.assertEqual([edge["ownership"] for edge in result["graph"]["edges"]], [False] * 3)
        self.assertEqual([f["path"] for f in result["graph"]["files"] if f["placement"] != "fixed"],
                         ["app/helper.rb"])
        self.assertEqual(result["preview"]["moves"], [])


if __name__ == "__main__":
    unittest.main()
