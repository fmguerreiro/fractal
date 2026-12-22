import copy
import json
import unittest
from pathlib import Path

from fractal.placement import plan


EXAMPLE = Path(__file__).resolve().parent / "fixtures/login-before.json"


def graph(files, edges, roots=None, case_sensitive=True):
    return {
        "schemaVersion": 1,
        "caseSensitive": case_sensitive,
        "roots": roots or [{"id": "app", "path": "src"}],
        "files": [
            {"id": id, "path": path, "root": root, "placement": placement}
            for id, path, root, placement in files
        ],
        "edges": [
            {
                "from": consumer,
                "to": dependency,
                "kind": "import",
                "resolved": resolved,
                "rewriteable": rewriteable,
            }
            for consumer, dependency, resolved, rewriteable in edges
        ],
    }


def moves(result):
    return {move["id"]: move["to"] for move in result["moves"]}


def pinned(result):
    return {entry["id"]: entry["reason"] for entry in result["pinned"]}


class PlacementTests(unittest.TestCase):
    def test_private_and_shared_follow_final_consumer_locations(self):
        sample = json.loads(EXAMPLE.read_text())
        result = plan(sample)
        self.assertEqual(
            moves(result),
            {
                "form": "src/login/Form.py",
                "modal": "src/login/form/Modal.py",
                "button": "src/shared/Button.py",
            },
        )
        self.assertEqual(set(pinned(result)), {"login", "home"})

        sample["files"].reverse()
        sample["edges"].reverse()
        self.assertEqual(plan(sample), result)

        updated = copy.deepcopy(sample)
        for file in updated["files"]:
            file["path"] = moves(result).get(file["id"], file["path"])
        self.assertEqual(plan(updated)["moves"], [])

    def test_feature_policy_separates_private_code_and_shared_roles(self):
        sample = graph(
            [
                ("route", "src/app/page.tsx", "app", "fixed"),
                ("login", "src/components/login/login-screen.tsx", "app", "fixed"),
                ("form", "src/components/login/form-field.tsx", "app", "private"),
                ("input", "src/components/login/input.tsx", "app", "private"),
                ("labels", "src/components/login/data/labels.ts", "app", "private"),
                ("home", "src/components/home/home-screen.tsx", "app", "fixed"),
                ("button", "src/components/login/button.tsx", "app", "shareable"),
                ("icon", "src/components/login/icon.tsx", "app", "private"),
                ("request", "src/lib/api/request.ts", "app", "shareable"),
                ("unknown", "src/components/login/unknown.ts", "app", "shareable"),
                ("unassigned", "src/components/login/unassigned.ts", "app", "shareable"),
                ("test", "src/tests/login.test.tsx", "app", "fixed"),
            ],
            [
                ("route", "login", True, True),
                ("login", "form", True, True),
                ("form", "input", True, True),
                ("form", "labels", True, True),
                ("input", "labels", True, True),
                ("login", "button", True, True),
                ("home", "button", True, True),
                ("button", "icon", True, True),
                ("login", "request", True, True),
                ("home", "request", True, True),
                ("login", "unknown", True, True),
                ("route", "unknown", True, True),
                ("login", "unassigned", True, True),
                ("home", "unassigned", True, True),
                ("test", "form", True, True),
            ],
        )
        sample["roots"][0]["features"] = ["src/components/login", "src/components/home"]
        homes = {"button": "src/components", "request": "src/lib/api", "unknown": "src/lib"}
        for file in sample["files"]:
            if file["id"] in homes:
                file["sharedHome"] = homes[file["id"]]
        sample["edges"][-1]["ownership"] = False

        result = plan(sample)
        self.assertEqual(
            moves(result),
            {
                "form": "src/components/login/login-screen/form-field.tsx",
                "input": "src/components/login/login-screen/form-field/input.tsx",
                "labels": "src/components/login/login-screen/labels.ts",
                "button": "src/components/button.tsx",
            },
        )
        self.assertEqual(pinned(result)["unassigned"], "no declared shared home")
        for file in sample["files"]:
            file["path"] = moves(result).get(file["id"], file["path"])
        self.assertEqual(moves(plan(sample)), {})

        sample["edges"][-1]["rewriteable"] = False
        self.assertEqual(pinned(plan(sample))["form"], "reference cannot be rewritten")

    def test_feature_and_shared_home_paths_respect_boundaries(self):
        sample = graph([("file", "src/lib/item.ts", "app", "shareable")], [], case_sensitive=False)
        sample["roots"][0]["features"] = ["src/Feature", "src/feature/nested"]
        with self.assertRaisesRegex(ValueError, "features overlap"):
            plan(sample)
        sample["roots"][0]["features"] = ["elsewhere/feature"]
        with self.assertRaisesRegex(ValueError, "strictly within"):
            plan(sample)
        sample["roots"][0]["features"] = ["src/Feature"]
        sample["files"][0]["sharedHome"] = "src/feature/shared"
        with self.assertRaisesRegex(ValueError, "outside feature directories"):
            plan(sample)

    def test_test_import_does_not_own_dependency_but_remains_a_reference(self):
        sample = graph(
            [
                ("screen", "src/Screen.py", "app", "fixed"),
                ("helper", "src/Helper.py", "app", "private"),
                ("test", "tests/test_helper.py", "tests", "fixed"),
            ],
            [
                ("screen", "helper", True, True),
                ("test", "helper", True, True),
            ],
            roots=[{"id": "app", "path": "src"}, {"id": "tests", "path": "tests"}],
        )
        sample["edges"][1]["ownership"] = False
        self.assertEqual(moves(plan(sample)), {"helper": "src/screen/Helper.py"})

        sample["edges"][1]["rewriteable"] = False
        self.assertEqual(pinned(plan(sample))["helper"], "reference cannot be rewritten")

    def test_lowercase_python_module_nests_helpers_in_underscored_folder(self):
        sample = graph(
            [
                ("login", "src/shop/login.py", "app", "fixed"),
                ("form", "src/shop/form.py", "app", "private"),
                ("modal", "src/shop/modal.py", "app", "private"),
                ("test", "tests/test_login.py", "tests", "fixed"),
            ],
            [("login", "form", True, True), ("test", "form", True, True), ("form", "modal", True, True)],
            roots=[{"id": "app", "path": "src"}, {"id": "tests", "path": "tests"}],
        )
        sample["edges"][1]["ownership"] = False
        self.assertEqual(moves(plan(sample)), {
            "form": "src/shop/_login/form.py",
            "modal": "src/shop/_login/_form/modal.py",
        })

    def test_python_helper_stays_put_without_an_importable_folder(self):
        for owner, occupied in [("my-script", "other"), ("login", "_login")]:
            with self.subTest(owner=owner):
                sample = graph(
                    [
                        ("owner", f"src/{owner}.py", "app", "fixed"),
                        ("occupied", f"src/{occupied}.py", "app", "fixed"),
                        ("helper", "src/helper.py", "app", "private"),
                    ],
                    [("owner", "helper", True, True)],
                )
                self.assertEqual(moves(plan(sample)), {})
                self.assertEqual(pinned(plan(sample))["helper"], "destination collision")

    def test_main_module_helper_goes_beside_it(self):
        sample = graph(
            [
                ("main", "src/tool/__main__.py", "app", "fixed"),
                ("beside", "src/tool/cli.py", "app", "private"),
                ("elsewhere", "src/options.py", "app", "private"),
            ],
            [("main", "beside", True, True), ("main", "elsewhere", True, True)],
        )
        self.assertEqual(moves(plan(sample)), {"elsewhere": "src/tool/options.py"})

    def test_shared_parent_uses_consumer_destinations_not_original_paths(self):
        sample = graph(
            [
                ("app", "src/App.py", "app", "fixed"),
                ("left", "src/Left.py", "app", "private"),
                ("right", "src/Right.py", "app", "private"),
                ("util", "src/Util.py", "app", "shareable"),
            ],
            [
                ("app", "left", True, True),
                ("app", "right", True, True),
                ("left", "util", True, True),
                ("right", "util", True, True),
            ],
        )
        self.assertEqual(
            moves(plan(sample)),
            {
                "left": "src/app/Left.py",
                "right": "src/app/Right.py",
                "util": "src/app/shared/Util.py",
            },
        )

    def test_cycle_members_pinned_but_their_dependencies_still_move(self):
        sample = graph(
            [
                ("entry", "src/Entry.py", "app", "fixed"),
                ("a", "src/A.py", "app", "private"),
                ("b", "src/B.py", "app", "private"),
                ("leaf", "src/Leaf.py", "app", "private"),
            ],
            [
                ("entry", "a", True, True),
                ("a", "b", True, True),
                ("b", "a", True, True),
                ("b", "leaf", True, True),
            ],
        )
        result = plan(sample)
        self.assertEqual(moves(result), {"leaf": "src/b/Leaf.py"})
        self.assertEqual(pinned(result)["a"], "dependency cycle")
        self.assertEqual(pinned(result)["b"], "dependency cycle")

    def test_self_loop_is_pinned_without_hiding_other_dependencies(self):
        sample = graph(
            [
                ("self", "src/Self.py", "app", "private"),
                ("child", "src/Child.py", "app", "private"),
            ],
            [("self", "self", True, True), ("self", "child", True, True)],
        )
        result = plan(sample)
        self.assertEqual(pinned(result)["self"], "dependency cycle")
        self.assertEqual(moves(result), {"child": "src/self/Child.py"})

    def test_collision_pins_candidate_and_recomputes_its_dependents(self):
        sample = graph(
            [
                ("entry", "src/Login.py", "app", "fixed"),
                ("a", "src/A.py", "app", "private"),
                ("occupied", "src/login/A.py", "app", "fixed"),
                ("leaf", "src/Leaf.py", "app", "private"),
            ],
            [("entry", "a", True, True), ("a", "leaf", True, True)],
        )
        result = plan(sample)
        self.assertEqual(moves(result), {"leaf": "src/a/Leaf.py"})
        self.assertEqual(pinned(result)["a"], "destination collision")

    def test_feature_collision_keeps_helpers_with_their_consumer(self):
        sample = graph(
            [
                ("login", "src/login/screen.tsx", "app", "fixed"),
                ("home", "src/home/screen.tsx", "app", "fixed"),
                ("button", "src/login/button.tsx", "app", "shareable"),
                ("occupied", "src/shared/button.tsx", "app", "fixed"),
                ("icon", "src/login/icon.tsx", "app", "private"),
            ],
            [("login", "button", True, True), ("home", "button", True, True), ("button", "icon", True, True)],
        )
        sample["roots"][0]["features"] = ["src/login", "src/home"]
        sample["files"][2]["sharedHome"] = "src/shared"
        result = plan(sample)
        self.assertEqual(pinned(result)["button"], "destination collision")
        self.assertEqual(moves(result), {"icon": "src/login/button/icon.tsx"})

    def test_two_candidates_for_same_destination_are_both_pinned(self):
        sample = graph(
            [
                ("entry", "src/Entry.py", "app", "fixed"),
                ("first", "src/one/Helper.py", "app", "private"),
                ("second", "src/two/Helper.py", "app", "private"),
            ],
            [("entry", "first", True, True), ("entry", "second", True, True)],
        )
        result = plan(sample)
        self.assertEqual(result["moves"], [])
        self.assertEqual(pinned(result)["first"], "destination collision")
        self.assertEqual(pinned(result)["second"], "destination collision")

    def test_file_cannot_become_a_directory(self):
        sample = graph(
            [
                ("entry", "src/Login.py", "app", "fixed"),
                ("occupied", "src/login", "app", "fixed"),
                ("child", "src/Child.py", "app", "private"),
            ],
            [("entry", "child", True, True)],
        )
        result = plan(sample)
        self.assertEqual(result["moves"], [])
        self.assertEqual(pinned(result)["child"], "destination collision")

    def test_unknown_target_blocks_all_moves(self):
        sample = graph(
            [
                ("entry", "src/Entry.py", "app", "fixed"),
                ("child", "src/Child.py", "app", "private"),
            ],
            [("entry", "child", True, True), ("entry", None, False, False)],
        )
        result = plan(sample)
        self.assertEqual(result["moves"], [])
        self.assertEqual(
            pinned(result)["child"], "unknown dependency target; cannot safely move files"
        )

    def test_known_unresolved_or_nonrewriteable_edge_pins_endpoints(self):
        for resolved, rewriteable in [(False, False), (True, False)]:
            with self.subTest(resolved=resolved):
                sample = graph(
                    [
                        ("entry", "src/Entry.py", "app", "fixed"),
                        ("unsafe", "src/Unsafe.py", "app", "private"),
                        ("other", "src/Other.py", "app", "private"),
                    ],
                    [
                        ("entry", "unsafe", resolved, rewriteable),
                        ("entry", "other", True, True),
                    ],
                )
                result = plan(sample)
                self.assertEqual(moves(result), {"other": "src/entry/Other.py"})
                self.assertIn("unsafe", pinned(result))

    def test_cross_root_dependency_cannot_hoist_into_another_root(self):
        sample = graph(
            [
                ("page", "src/pages/Page.py", "pages", "fixed"),
                ("lib", "src/lib/Lib.py", "lib", "fixed"),
                ("helper", "src/lib/Helper.py", "lib", "shareable"),
            ],
            [("page", "helper", True, True), ("lib", "helper", True, True)],
            roots=[
                {"id": "pages", "path": "src/pages"},
                {"id": "lib", "path": "src/lib"},
            ],
        )
        result = plan(sample)
        self.assertEqual(result["moves"], [])
        self.assertEqual(pinned(result)["helper"], "consumers cross root boundaries")

    def test_shared_mode_does_not_infer_shared_ownership_from_one_consumer(self):
        sample = graph(
            [
                ("entry", "src/Entry.py", "app", "fixed"),
                ("shared", "src/Shared.py", "app", "shareable"),
            ],
            [("entry", "shared", True, True)],
        )
        self.assertEqual(plan(sample)["moves"], [])

    def test_case_insensitive_collisions_pin_moves(self):
        sample = graph(
            [
                ("entry", "src/Login.py", "app", "fixed"),
                ("child", "src/Child.py", "app", "private"),
                ("occupied", "src/LOGIN/child.py", "app", "fixed"),
            ],
            [("entry", "child", True, True)],
            case_sensitive=False,
        )
        self.assertEqual(moves(plan(sample)), {})
        self.assertEqual(pinned(plan(sample))["child"], "destination collision")

    def test_invalid_paths_and_ambiguous_roots_are_rejected(self):
        sample = graph([("a", "src/../unsafe.py", "app", "fixed")], [])
        with self.assertRaisesRegex(ValueError, "normalized"):
            plan(sample)

        sample = graph([("a", "src/A.py", "app", "fixed")], [])
        sample["files"].append(dict(sample["files"][0], id="duplicate"))
        with self.assertRaisesRegex(ValueError, "duplicate file path"):
            plan(sample)

        sample = graph(
            [("a", "src/A.py", "app", "fixed")],
            [],
            roots=[{"id": "app", "path": "src"}, {"id": "nested", "path": "src/lib"}],
        )
        with self.assertRaisesRegex(ValueError, "roots overlap"):
            plan(sample)

        sample = graph(
            [("a", "src/A.py", "app", "fixed")],
            [("a", "a", True, True)],
        )
        sample["edges"][0]["kind"] = "unknown"
        with self.assertRaisesRegex(ValueError, "edge kind"):
            plan(sample)


if __name__ == "__main__":
    unittest.main()
