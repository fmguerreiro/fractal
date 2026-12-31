import argparse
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
        self.put("app/helper.rb", "VALUE = 1\n")
        self.put("app/malformed.rb", "require_relative 'helper'\nclass Bad\n")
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

    def test_rails_autoloads_conventional_and_qualified_constants(self):
        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/controllers/admin/users_controller.rb", """\
module Admin
  class UsersController < ApplicationController
    def index
      User.new
      ::User.new
      Billing::Invoice.new
      ::User::ROLE
      Trackable.call
    end
  end
end
""")
        self.put("app/controllers/application_controller.rb", "class ApplicationController; end\n")
        self.put("app/models/admin/user.rb", "module Admin; class User; end; end\n")
        self.put("app/models/user.rb", "class User; end\n")
        self.put("app/models/billing/invoice.rb", "class Billing::Invoice; end\n")
        self.put("app/models/concerns/trackable.rb", "module Trackable; end\n")
        self.put("spec/user_spec.rb", "User.new\n")
        result = self.scan()
        edges = {(e["from"], e["to"]): e for e in result["graph"]["edges"]}
        source = "app/controllers/admin/users_controller.rb"
        for target in ("app/controllers/application_controller.rb", "app/models/admin/user.rb",
                       "app/models/user.rb", "app/models/billing/invoice.rb",
                       "app/models/concerns/trackable.rb"):
            self.assertIn((source, target), edges)
            self.assertTrue(edges[source, target]["rewriteable"])
        self.assertFalse(edges["spec/user_spec.rb", "app/models/user.rb"]["ownership"])
        self.assertNotIn(("app/models/admin/user.rb", "app/models/user.rb"), edges)

    def test_rails_assignments_read_receivers_and_indices_but_do_not_read_definitions(self):
        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/models/user.rb", "class User; end\n")
        self.put("app/models/key.rb", "class Key; end\n")
        self.put("app/models/flag.rb", "class Flag; end\n")
        self.put("app/models/other.rb", "class Other; end\n")
        self.put("app/controllers/page.rb", "User.enabled = true\nregistry[Key] = value\nFlag, Other = values\n")
        self.assertEqual({e["to"] for e in self.scan()["graph"]["edges"]},
                         {"app/models/user.rb", "app/models/key.rb"})

    def test_rails_ambiguous_autoload_and_constant_declarations(self):
        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/models/user.rb", "class User; end\n")
        self.put("app/services/user.rb", "class User; end\n")
        self.put("app/models/admin.rb", "module Admin; end\n")
        self.put("app/controllers/consumer.rb", """\
class Admin::Consumer
  User.new
  Admin = 1
end
""")
        self.put("policy.json", '{"movable": ["."]}')
        result = self.scan("--policy", "policy.json")
        edges = {(e["from"], e["to"]) for e in result["graph"]["edges"]}
        self.assertFalse(edges)
        files = {f["path"]: f for f in result["graph"]["files"]}
        self.assertEqual(files["app/models/user.rb"]["placement"], "fixed")
        self.assertEqual(files["app/services/user.rb"]["placement"], "fixed")
        self.assertTrue(any(d["file"] == "app/controllers/consumer.rb"
                            and "ambiguous Rails autoload constant: User" in d["reason"]
                            for d in result["diagnostics"]))

    def test_rails_autoload_preview_respects_policy(self):
        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/controllers/users_controller.rb", "User.new\n")
        self.put("app/models/user.rb", "class User; end\n")
        self.put("policy.json", '{"movable": ["app/models/user.rb"]}')
        result = self.scan("--policy", "policy.json")
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]],
                         [("app/models/user.rb", "app/controllers/users_controller/user.rb")])
        self.assertTrue((self.root / "app/models/user.rb").exists())

    def test_autoload_is_independent_of_inventory_order(self):
        from fractal.language import ScanContext
        from fractal.ruby.adapter import discover

        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/controllers/consumer.rb", "User.new\n")
        self.put("app/models/user.rb", "class User; end\n")
        self.put("app/services/user.rb", "class User; end\n")
        files = ["config/application.rb", "app/controllers/consumer.rb",
                 "app/models/user.rb", "app/services/user.rb"]
        def scan(files):
            return discover(ScanContext(self.root, self.root, files, False, [], argparse.Namespace()))
        self.assertEqual(scan(files), scan(list(reversed(files))))

    def test_autoload_is_not_enabled_outside_rails(self):
        self.put("app/models/user.rb", "class User; end\n")
        self.put("app/controllers/users_controller.rb", "User.new\n")
        self.put("config/application.rb", "module Example; end\n")
        self.assertFalse(self.scan()["graph"]["edges"])

    def test_symlinked_rails_marker_does_not_enable_autoload(self):
        self.put("elsewhere/application.rb", "class Application < Rails::Application; end\n")
        (self.root / "config").mkdir()
        (self.root / "config/application.rb").symlink_to(self.root / "elsewhere/application.rb")
        self.put("app/models/user.rb", "class User; end\n")
        self.put("app/controllers/users_controller.rb", "User.new\n")
        self.assertFalse(self.scan()["graph"]["edges"])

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
