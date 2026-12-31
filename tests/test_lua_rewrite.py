import importlib.util
import json
import unittest

from fractal import scan
from tests.rewrite_case import RewriteCase


@unittest.skipUnless(importlib.util.find_spec("tree_sitter") and
                     importlib.util.find_spec("tree_sitter_lua"), "Lua parser unavailable")
class LuaRewriteTests(RewriteCase):
    def apply(self):
        return scan.report(self.root, scan.parse_args(["lua", ".", "--policy", "policy.json", "--apply"]))

    def test_rewrites_literal_requires_and_observer(self):
        self.put("policy.json", json.dumps({"movable": ["feature/helper.lua"]}))
        self.put("feature/screen.lua", "local h = require 'feature.helper' -- keep\n")
        self.put("feature/helper.lua", "return {}\n")
        self.put("tests/screen_test.lua", 'local h = require("feature.helper")\n')
        self.apply()
        self.assertEqual((self.root / "feature/screen.lua").read_text(),
                         "local h = require 'feature.screen.helper' -- keep\n")
        self.assertEqual((self.root / "tests/screen_test.lua").read_text(),
                         'local h = require("feature.screen.helper")\n')
        self.assertEqual((self.root / "feature/screen/helper.lua").read_text(), "return {}\n")

    def test_init_module(self):
        self.put("policy.json", json.dumps({"movable": ["feature/helper/init.lua"]}))
        self.put("feature/screen.lua", "return require 'feature.helper'\n")
        self.put("feature/helper/init.lua", "return {}\n")
        self.put("tests/screen_test.lua", "return require 'feature.helper'\n")
        self.apply()
        self.assertEqual((self.root / "feature/screen.lua").read_text(),
                         "return require 'feature.screen.init'\n")
        self.assertEqual((self.root / "tests/screen_test.lua").read_text(),
                         "return require 'feature.screen.init'\n")
        self.assertTrue((self.root / "feature/screen/init.lua").is_file())

    def test_aliased_requires_refuse_without_changes(self):
        for alias in ("local load = require; load('feature.helper')",
                      "local load = _G.require; load('feature.helper')",
                      "local load = _ENV['require']; load('feature.helper')"):
            with self.subTest(alias=alias):
                self.put("policy.json", json.dumps({"movable": ["feature/helper.lua"]}))
                self.put("feature/screen.lua", "require 'feature.helper'\n")
                self.put("feature/helper.lua", "return {}\n")
                self.put("tests/observer.lua", alias + "\n")
                before = self.files()
                with self.assertRaisesRegex(ValueError, "unsupported use of require"):
                    self.apply()
                self.assertEqual(self.files(), before)

    def test_unsupported_requires_leave_files_unchanged(self):
        cases = ("local x = require(name)\n", "local require = function() end\nrequire 'feature.helper'\n",
                 "require 'feature.helper'\n")
        for index, source in enumerate(cases):
            with self.subTest(source=source):
                self.put("policy.json", json.dumps({"movable": ["feature/helper.lua"]}))
                self.put("feature/screen.lua", source)
                self.put("feature/helper.lua", "return {}\n")
                if index == 2:
                    self.put("feature/helper/init.lua", "return {}\n")
                before = self.files()
                with self.assertRaises(ValueError):
                    self.apply()
                self.assertEqual(self.files(), before)
