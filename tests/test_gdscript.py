import argparse
import importlib.util
import unittest

from fractal.gdscript.adapter import LANGUAGE, discover, rewrite
from fractal.inventory import list_sources
from fractal.language import Rewrite, ScanContext
from tests.rewrite_case import RewriteCase


@unittest.skipUnless(importlib.util.find_spec("tree_sitter_gdscript"), "GDScript grammar is unavailable")
class GodotTests(RewriteCase):
    def context(self):
        files, _, _ = list_sources(self.root, self.root, LANGUAGE.extensions)
        return ScanContext(self.root, self.root, files, False, [], argparse.Namespace())

    def test_scene_assets_project_settings_and_display_strings(self):
        self.put("project.godot", '[application]\nrun/main_scene="res://scene.tscn"\nconfig/name="res://scene.tscn"\nconfig/icon="res://icon.svg"\n[autoload]\nService="*res://service.gd"\n')
        self.put("scene.tscn", '[gd_scene format=3]\n[ext_resource type="Texture2D" uid="uid://asset" path="res://image.png" id="1"]\n[ext_resource\ttype="Script" path="res://service.gd" id="2"]\n[node name="N" type="Node"]\nmetadata/title = "res://service.gd"\n')
        self.put("service.gd", 'extends Node\nvar title = "res://scene.tscn"\n')
        self.put(".godot/cache.gd", 'not valid gdscript (')
        self.put("other.godot", 'unrelated')
        context = self.context()
        result = discover(context)
        self.assertEqual(result.diagnostics, [])
        self.assertIn("project.godot", context.files)
        self.assertNotIn(".godot/cache.gd", result.roots_by_file)
        plan = Rewrite(context, result, {"service.gd": "new/service.gd", "scene.tscn": "new/scene.tscn"})
        rewrite(plan)
        project = plan.render("project.godot", (self.root / "project.godot").read_bytes()).decode()
        scene = plan.render("scene.tscn", (self.root / "scene.tscn").read_bytes()).decode()
        self.assertIn('run/main_scene="res://new/scene.tscn"', project)
        self.assertIn('config/name="res://scene.tscn"', project)
        self.assertIn('Service="*res://new/service.gd"', project)
        self.assertIn('path="res://image.png"', scene)
        self.assertIn('path="res://new/service.gd"', scene)
        self.assertIn('metadata/title = "res://service.gd"', scene)

    def test_scene_transition_tracks_the_scene_and_refuses_dynamic_paths(self):
        self.put("project.godot", "config_version=5\n")
        self.put("play.tscn", '[gd_scene format=3]\n[node name="Play" type="Node"]\n')
        script = 'extends Node\nfunc run():\n    get_tree().change_scene_to_file("res://play.tscn")\n'
        self.put("menu.gd", script)
        context = self.context()
        result = discover(context)
        self.assertEqual([(e["from"], e["to"]) for e in result.edges], [("menu.gd", "play.tscn")])
        plan = Rewrite(context, result, {"play.tscn": "menu/play.tscn"})
        rewrite(plan)
        self.assertIn(b'change_scene_to_file("res://menu/play.tscn")', plan.render("menu.gd", script.encode()))
        self.put("menu.gd", script.replace('"res://play.tscn"', 'path'))
        self.assertTrue(discover(context).diagnostics)

    def test_relative_preload_is_script_local_but_runtime_loads_are_not(self):
        self.put("project.godot", "config_version=5\n")
        for path in ("shared/item.tres", "src/shared/item.tres"):
            self.put(path, '[gd_resource type="Resource" format=3]\n')
        self.put("src/a.gd", 'extends Node\nconst Item = preload("shared/item.tres")\n')
        context = self.context()
        self.assertEqual([e["to"] for e in discover(context).edges], ["src/shared/item.tres"])
        for loader in ("load", "ResourceLoader.load"):
            with self.subTest(loader=loader):
                self.put("src/a.gd", f'extends Node\nfunc run():\n    {loader}("shared/item.tres")\n')
                with self.assertRaisesRegex(ValueError, "res://"):
                    rewrite(Rewrite(context, discover(context), {"shared/item.tres": "src/item.tres"}))

    def test_relative_asset_in_moved_scene_is_refused(self):
        self.put("project.godot", "config_version=5\n")
        self.put("scene.tscn", '[gd_scene format=3]\n[ext_resource type="Texture2D" path="image.png" id="1"]\n')
        context = self.context()
        result = discover(context)
        self.assertEqual(result.diagnostics, [])
        with self.assertRaisesRegex(ValueError, "relative asset"):
            rewrite(Rewrite(context, result, {"scene.tscn": "new/scene.tscn"}))
