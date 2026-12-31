import importlib.util
import json
import unittest
from unittest import mock

from fractal import rewrite, scan
from tests.rewrite_case import RewriteCase


@unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                     importlib.util.find_spec("tree_sitter_ruby"),
                     "Ruby scans require the optional Ruby dependencies")
class RubyRewriteTests(RewriteCase):
    def apply(self, movable):
        self.put("policy.json", json.dumps({"movable": movable}))
        return scan.report(self.root, scan.parse_args(["ruby", ".", "--policy", "policy.json", "--apply"]))

    def test_diff_matches_apply_and_repeat_is_empty(self):
        self.put("helper.rb", "VALUE = 42")
        self.put("screen.rb", "require_relative 'helper'")
        self.put("policy.json", '{"movable":["helper.rb"]}')
        args = ["ruby", "--policy", "policy.json"]
        before = self.files()
        diff = scan.report(self.root, scan.parse_args([*args, "--diff"]))["diff"]
        self.assertEqual(self.files(), before)
        self.assertIn("+require_relative 'screen/helper'", diff)
        self.assertIn("rename to screen/helper.rb", diff)
        apply = scan.parse_args([*args, "--apply"])
        self.assertEqual(scan.report(self.root, apply)["diff"], diff)
        after = self.files()
        self.assertEqual(after["screen.rb"], b"require_relative 'screen/helper'")
        self.assertEqual(scan.report(self.root, apply)["diff"], "")
        self.assertEqual(self.files(), after)

    def test_partial_checkout_cannot_omit_consumers(self):
        self.put(".git", "gitdir: elsewhere")
        self.put("other.rb", "require_relative 'feature/helper'")
        self.put("feature/helper.rb", "VALUE = 42")
        self.put("feature/screen.rb", "require_relative 'helper'")
        self.put("feature/policy.json", '{"movable":["helper.rb"]}')
        before = self.files()
        args = scan.parse_args(["ruby", "--apply", "--policy", "policy.json"])
        with self.assertRaisesRegex(ValueError, "checkout root"):
            scan.report(self.root / "feature", args)
        self.assertEqual(self.files(), before)

    def test_new_consumer_during_validation_blocks_publication(self):
        self.put("helper.rb", "VALUE = 42")
        self.put("screen.rb", "require_relative 'helper'")
        self.put("policy.json", '{"movable":["helper.rb"]}')
        before = self.files()
        validate = rewrite._validate

        def add_consumer(*args):
            validate(*args)
            self.put("other.rb", "require_relative 'helper'")

        with mock.patch.object(rewrite, "_validate", add_consumer):
            with self.assertRaisesRegex(ValueError, "inventory"):
                scan.report(self.root, scan.parse_args(["ruby", "--policy", "policy.json", "--apply"]))
        self.assertEqual(self.files(), {**before, "other.rb": before["screen.rb"]})

    def test_requires_preserve_quotes_suffixes_and_comments(self):
        self.put("feature/helper.rb", "VALUE = 42\n")
        self.put("feature/screen.rb", "require_relative 'helper' # owned\n")
        self.put("feature/tests/screen_test.rb", 'require_relative "../helper.rb" # test\n')
        self.apply(["feature/helper.rb"])
        self.assertEqual((self.root / "feature/screen.rb").read_text(),
                         "require_relative 'screen/helper' # owned\n")
        self.assertEqual((self.root / "feature/tests/screen_test.rb").read_text(),
                         'require_relative "../screen/helper.rb" # test\n')
        self.assertEqual((self.root / "feature/screen/helper.rb").read_text(), "VALUE = 42\n")

    def test_absolute_kernel_require_updates_test_consumer(self):
        self.put("feature/helper.rb", "VALUE = 42\n")
        self.put("feature/screen.rb", "require_relative 'helper'\n")
        self.put("feature/tests/screen_test.rb",
                 "::Kernel.require_relative '../helper'\n(::Kernel).require_relative '../helper'\n"
                 "(Other::Kernel).require_relative '../helper'\n")
        self.apply(["feature/helper.rb"])
        self.assertEqual((self.root / "feature/screen.rb").read_text(),
                         "require_relative 'screen/helper'\n")
        self.assertEqual((self.root / "feature/tests/screen_test.rb").read_text(),
                         "::Kernel.require_relative '../screen/helper'\n(::Kernel).require_relative '../screen/helper'\n"
                         "(Other::Kernel).require_relative '../helper'\n")

    def test_absolute_kernel_require_discovers_owner(self):
        self.put("feature/helper.rb", "VALUE = 42\n")
        self.put("feature/screen.rb", "::Kernel.require_relative 'helper'\n")
        self.apply(["feature/helper.rb"])
        self.assertEqual((self.root / "feature/screen.rb").read_text(),
                         "::Kernel.require_relative 'screen/helper'\n")
        self.assertEqual((self.root / "feature/screen/helper.rb").read_text(), "VALUE = 42\n")

    def test_moved_consumer_keeps_require_target(self):
        self.put("feature/helper.rb", "VALUE = 42\n")
        self.put("feature/widget.rb", "require_relative './helper.rb'\n")
        self.put("feature/screen.rb", "require_relative 'widget'\n")
        self.put("feature/tests/widget_test.rb", "require_relative '../widget'\n")
        self.apply(["feature/widget.rb"])
        self.assertEqual((self.root / "feature/screen/widget.rb").read_text(),
                         "require_relative '../helper.rb'\n")
        self.assertEqual((self.root / "feature/tests/widget_test.rb").read_text(),
                         "require_relative '../screen/widget'\n")

    def test_rails_names_and_test_references(self):
        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/models/user.rb", "class User\n  def self.value; 42; end\nend\n")
        self.put("app/controllers/users_controller.rb", "class UsersController\n  def self.value; User.value; end\nend\n")
        self.put("spec/user_spec.rb", "# observer\nraise unless ::User.value == 42\n")
        self.apply(["app/models/user.rb"])
        self.assertEqual((self.root / "app/controllers/users_controller/user.rb").read_text(),
                         "class ::UsersController::User\n  def self.value; 42; end\nend\n")
        self.assertIn("::UsersController::User.value", (self.root / "app/controllers/users_controller.rb").read_text())
        self.assertEqual((self.root / "spec/user_spec.rb").read_text(),
                         "# observer\nraise unless ::UsersController::User.value == 42\n")

    def test_rails_nested_namespace_declaration(self):
        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/models/billing/user.rb", "module Billing\n  class User; end\nend\n")
        self.put("app/controllers/users_controller.rb", "class UsersController; Billing::User; end\n")
        self.put("spec/user_spec.rb", "Billing::User.new\n")
        self.apply(["app/models/billing/user.rb"])
        self.assertEqual((self.root / "app/controllers/users_controller/user.rb").read_text(),
                         "module Billing\n  class ::UsersController::User; end\nend\n")
        self.assertEqual((self.root / "spec/user_spec.rb").read_text(),
                         "::UsersController::User.new\n")

    def test_dynamic_rails_lookup_refused_without_changes(self):
        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/models/user.rb", "class User; end\n")
        self.put("app/controllers/users_controller.rb", "class UsersController; User; Object.const_get('User'); end\n")
        self.put("policy.json", json.dumps({"movable": ["app/models/user.rb"]}))
        before = self.files()
        with self.assertRaises(ValueError):
            scan.report(self.root, scan.parse_args(["ruby", ".", "--policy", "policy.json", "--apply"]))
        self.assertEqual(self.files(), before)

    def test_rails_lexical_constant_shadows_top_level(self):
        self.put("config/application.rb", "class Application < Rails::Application; end\n")
        self.put("app/models/helper/value.rb", "class Helper::Value; end\n")
        self.put("app/models/screen/helper.rb", "class Screen::Helper; end\n")
        self.put("app/controllers/screen.rb", "class Screen; Helper::Value; end\n")
        self.put("app/controllers/other.rb", "class Other; ::Helper::Value; end\n")
        report = scan.report(self.root, scan.parse_args(["ruby", "."]))
        edges = {(edge["from"], edge["to"]) for edge in report["graph"]["edges"]}
        self.assertIn(("app/controllers/screen.rb", "app/models/screen/helper.rb"), edges)
        self.assertNotIn(("app/controllers/screen.rb", "app/models/helper/value.rb"), edges)
        self.apply(["app/models/helper/value.rb"])
        self.assertEqual((self.root / "app/controllers/screen.rb").read_text(),
                         "class Screen; Helper::Value; end\n")
        self.assertEqual((self.root / "app/controllers/other.rb").read_text(),
                         "class Other; ::Other::Value; end\n")

    def test_indirect_require_refused_without_changes(self):
        for indirect in ("send(:require_relative, 'helper')", "method('require_relative').call('helper')",
                         "alias load_file require_relative"):
            with self.subTest(indirect=indirect):
                self.put("feature/helper.rb", "VALUE = 42\n")
                self.put("feature/screen.rb", "require_relative 'helper'\n" + indirect + "\n")
                self.put("policy.json", json.dumps({"movable": ["feature/helper.rb"]}))
                before = self.files()
                with self.assertRaises(ValueError):
                    scan.report(self.root, scan.parse_args(["ruby", ".", "--policy", "policy.json", "--apply"]))
                self.assertEqual(self.files(), before)

    def test_dynamic_require_refused_without_changes(self):
        self.put("feature/helper.rb", "VALUE = 42\n")
        self.put("feature/screen.rb", "require_relative 'helper'\nrequire_relative name\n")
        self.put("policy.json", json.dumps({"movable": ["feature/helper.rb"]}))
        before = self.files()
        with self.assertRaises(ValueError):
            scan.report(self.root, scan.parse_args(["ruby", ".", "--policy", "policy.json", "--apply"]))
        self.assertEqual(self.files(), before)
