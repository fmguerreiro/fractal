import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "fractal_planner.py"


class ScanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, source):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source)

    def cli(self, *args, success=True, script=CLI):
        result = subprocess.run([sys.executable, "-B", str(script), *args], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0 if success else 2, result.stderr)
        return json.loads(result.stdout) if success else result.stderr

    def test_python_finds_src_packages_and_test_references_without_executing_code(self):
        self.write("pyproject.toml", "[project]\nname = 'example'\n")
        self.write("src/pkg/__init__.py", "raise RuntimeError('must not execute')\n")
        self.write("src/pkg/screen.py", "from .support.helper import value\n")
        self.write("src/pkg/other.py", "from .support.helper import value\n")
        self.write("src/pkg/support/helper.py", "value = 42\n")
        self.write("tests/test_screen.py", "import pkg.screen\n")
        self.write("src/pkg/typo.py", "from .missing import name\n")
        self.write("policy.json", json.dumps({"features": {"src": ["src/pkg"]}, "fixed": ["src/pkg/screen.py"]}))
        result = self.cli("scan", "python", "--policy", "policy.json")
        edges = {(e["from"], e["to"]): e for e in result["graph"]["edges"]}
        self.assertTrue(edges["src/pkg/screen.py", "src/pkg/support/helper.py"]["ownership"])
        self.assertFalse(edges["tests/test_screen.py", "src/pkg/screen.py"]["ownership"])
        self.assertTrue(any(d["file"] == "src/pkg/typo.py" and "missing" in d["reason"] for d in result["diagnostics"]))
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]],
                         [("src/pkg/support/helper.py", "src/pkg/helper.py")])
        self.assertEqual(self.cli("scan", "python")["preview"]["moves"], [])

    def test_python_explicit_source_root_resolves_nonstandard_layout(self):
        self.write("modules/acme/service.py", "from acme.helper import value\n")
        self.write("modules/acme/helper.py", "value = 42\n")
        self.write("scripts/import_service.py", "import acme.service\n")
        result = self.cli("scan", "python", "--source-root", "modules")
        edges = {(e["from"], e["to"]) for e in result["graph"]["edges"]}
        self.assertIn(("modules/acme/service.py", "modules/acme/helper.py"), edges)
        self.assertIn(("scripts/import_service.py", "modules/acme/service.py"), edges)

    def test_python_reports_ambiguous_workspace_modules_without_guessing(self):
        self.write("one/pkg/helper.py", "value = 1\n")
        self.write("two/pkg/helper.py", "value = 2\n")
        self.write("entry.py", "from pkg.helper import value\n")
        result = self.cli("scan", "python", "--source-root", "one", "--source-root", "two")
        self.assertTrue(any(d["file"] == "entry.py" and "pkg.helper" in d["reason"]
                            for d in result["diagnostics"]))
        self.assertFalse(any(e["from"] == "entry.py" for e in result["graph"]["edges"]))

    def test_typescript_scans_alias_and_keeps_layout_policy_separate(self):
        self.write("tsconfig.json", '{"compilerOptions":{"baseUrl":".","paths":{"@/*":["src/*"]}}}')
        self.write("src/feature/screen.ts", 'export { value } from "@/feature/helper";\n')
        self.write("src/feature/helper.ts", "export const value = 42;\n")
        self.write("src/feature/screen.test.ts", 'import { value } from "./helper";\n')
        self.write("src/loader.mjs", "export const load = name => import(name);\n")
        self.write("policy.json", json.dumps({"features": {".": ["src/feature"]}, "fixed": ["src/feature/screen.ts"]}))
        result = self.cli("scan", "typescript", "--policy", "policy.json")
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]],
                         [("src/feature/helper.ts", "src/feature/screen/helper.ts")])
        self.assertTrue(any(e["from"] == "src/feature/screen.test.ts" and
                            e["to"] == "src/feature/helper.ts" and not e["ownership"]
                            for e in result["graph"]["edges"]))
        self.assertTrue(any(d["file"] == "src/loader.mjs" for d in result["diagnostics"]))
        self.assertTrue((self.root / "src/feature/helper.ts").is_file())
        self.write("graph.json", json.dumps(result["graph"]))
        self.assertIn("preview only", self.cli("graph.json", "--apply", success=False))
        self.assertEqual(self.cli("graph.json"), result["preview"])

    def test_typescript_infers_route_features_without_splitting_existing_groups(self):
        sources = {
            "app/login/page.tsx": 'export { screen } from "../../components/login/screen";',
            "app/docs/page.tsx": 'export { screen } from "../../components/docs/screen";',
            "components/login/screen.tsx": (
                'import { form } from "./form"; import { change } from "./diff/change"; '
                'import { banner } from "./banner"; export const screen = [form, change, banner];'
            ),
            "components/login/form.tsx": "export const form = 1;",
            "components/login/banner.tsx": "export const banner = 2;",
            "components/login/diff/change.tsx": 'export { row as change } from "./row";',
            "components/login/diff/row.tsx": "export const row = 3;",
            "components/docs/screen.tsx": (
                'import { banner } from "../login/banner"; import { panel } from "./panel"; '
                'export const screen = [banner, panel];'
            ),
            "components/docs/panel.tsx": "export const panel = 4;",
        }
        self.write("tsconfig.json", "{}")
        for name, source in sources.items():
            self.write(name, source)
        result = self.cli("scan", "typescript", "--infer-features")
        self.assertEqual(result["graph"]["roots"][0]["features"], ["components/docs", "components/login"])
        self.assertEqual({m["from"]: m["to"] for m in result["preview"]["moves"]}, {
            "components/docs/panel.tsx": "components/docs/screen/panel.tsx",
            "components/login/form.tsx": "components/login/screen/form.tsx",
        })
        self.assertEqual(result["inference"]["externalConsumers"]["components/login/banner.tsx"],
                         ["components/docs/screen.tsx"])
        self.assertEqual(result["inference"]["preservedDirectories"], ["components/login/diff"])
        self.assertEqual(self.cli("scan", "typescript")["preview"]["moves"], [])

    def test_typescript_infers_features_with_already_colocated_helpers(self):
        self.write("tsconfig.json", "{}")
        self.write("app/onboarding/page.tsx", 'export { default } from "../../features/onboarding/Snapshot";')
        self.write("features/onboarding/Snapshot.tsx", 'export { request as default } from "./snapshot/request";')
        self.write("features/onboarding/snapshot/request.ts", "export const request = 1;")
        self.write("app/tools/page.tsx", 'export { default } from "../../features/tools/tools";')
        self.write("features/tools/tools.tsx", (
            'export { request as default } from "./shared/request"; '
            'export { helper } from "./tools/nested/helper";'
        ))
        self.write("features/tools/shared/request.ts", "export const request = 1;")
        self.write("features/tools/tools/nested/helper.ts", "export const helper = 1;")

        result = self.cli("scan", "typescript", "--infer-features")
        self.assertEqual(set(result["inference"]["features"]), {"features/onboarding"})
        self.assertEqual(result["preview"]["moves"], [])

    def test_typescript_prefers_route_screen_over_component_shared_by_route_local_code(self):
        sources = {
            "app/account/page.tsx": (
                'export { screen } from "../../components/account/screen"; '
                'export { button } from "../../components/button/button";'
            ),
            "components/account/screen.tsx": 'export { form as screen } from "./form";',
            "components/account/form.tsx": "export const form = 1;",
            "components/button/button.tsx": (
                'import { label } from "./label"; import { icon } from "./icon"; '
                'export const button = [label, icon];'
            ),
            "components/button/label.tsx": "export const label = 2;",
            "components/button/icon.tsx": "export const icon = 3;",
            "app/billing/components/checkout.tsx": 'export { button } from "../../../components/button/button";',
            "app/profile/_components/page.tsx": 'export { button } from "../../../components/button/button";',
            "components/profile/account.tsx": 'export { screen } from "../account/screen";',
            "components/profile/details.tsx": 'export { screen } from "../account/screen";',
        }
        self.write("tsconfig.json", "{}")
        for name, source in sources.items():
            self.write(name, source)
        result = self.cli("scan", "typescript", "--infer-features")
        self.assertEqual(set(result["inference"]["features"]), {"components/account"})
        self.assertEqual([(move["from"], move["to"]) for move in result["preview"]["moves"]],
                         [("components/account/form.tsx", "components/account/screen/form.tsx")])

    def test_typescript_does_not_count_loading_and_error_files_as_shared_consumers(self):
        self.write("tsconfig.json", "{}")
        for route in ("account/page", "billing/loading", "profile/error"):
            self.write(f"app/{route}.tsx", 'export { screen } from "../../components/account/screen";')
        self.write("components/account/screen.tsx", 'export { form as screen } from "./form";')
        self.write("components/account/form.tsx", "export const form = 1;")

        result = self.cli("scan", "typescript", "--infer-features")
        self.assertEqual(result["inference"]["features"], {
            "components/account": [{"route": "app/account/page.tsx", "screen": "components/account/screen.tsx"}],
        })

    def test_typescript_counts_nested_but_not_root_global_handlers_as_consumers(self):
        self.write("tsconfig.json", "{}")
        screen_import = 'export { screen } from "../../components/account/screen";'
        self.write("app/account/page.tsx", screen_import)
        self.write("app/profile/preview.tsx", screen_import)
        self.write("components/account/screen.tsx", 'export { form as screen } from "./form";')
        self.write("components/account/form.tsx", "export const form = 1;")
        for name in ("global-error", "global-not-found"):
            self.write(f"app/{name}.tsx", 'export { screen } from "../components/account/screen";')

        result = self.cli("scan", "typescript", "--infer-features")
        self.assertIn("components/account", result["inference"]["features"])
        for name in ("global-error", "global-not-found"):
            with self.subTest(name=name):
                file = f"app/billing/{name}.tsx"
                self.write(file, screen_import)
                result = self.cli("scan", "typescript", "--infer-features")
                (self.root / file).unlink()
                self.assertNotIn("components/account", result["inference"]["features"])

    def test_typescript_does_not_pick_between_equally_supported_route_features(self):
        self.write("tsconfig.json", "{}")
        self.write("src/app/page.tsx",
                   'import { a } from "../panels/a/a"; import { b } from "../panels/b/b"; export { a, b };')
        for name in ("a", "b"):
            self.write(f"src/panels/{name}/{name}.tsx", f'export {{ value as {name} }} from "./helper";')
            self.write(f"src/panels/{name}/helper.ts", "export const value = 1;")
        result = self.cli("scan", "typescript", "--infer-features")
        self.assertNotIn("features", result["graph"]["roots"][0])
        self.assertEqual(result["preview"]["moves"], [])
        self.write("src/app/page.tsx", 'export { a } from "../panels/a/a";')
        result = self.cli("scan", "typescript", "--infer-features")
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]],
                         [("src/panels/a/helper.ts", "src/panels/a/a/helper.ts")])

    def test_typescript_inference_keeps_routes_inside_an_inferred_folder_fixed(self):
        self.write("tsconfig.json", "{}")
        self.write("src/app/page.tsx", 'export { screen } from "../screen";')
        self.write("src/app/other/page.tsx", 'export { value as otherPage } from "../../route-helper";')
        self.write("src/route-helper.ts", "export const value = 2;")
        self.write("src/screen.tsx", (
            'import { otherPage } from "./app/other/page"; import { form } from "./form"; '
            'export const screen = [otherPage, form];'
        ))
        self.write("src/form.tsx", "export const form = 1;")
        result = self.cli("scan", "typescript", "--infer-features")
        self.assertEqual([(m["from"], m["to"]) for m in result["preview"]["moves"]],
                         [("src/form.tsx", "src/screen/form.tsx")])

    def test_typescript_infers_single_entry_features_one_import_past_the_screen(self):
        self.write("tsconfig.json", "{}")
        self.write("app/knowledge/page.tsx", 'export { screen } from "../../components/knowledge/screen";')
        self.write("components/knowledge/screen.tsx", (
            'import { value } from "./helper"; import { chat } from "../chat/launcher"; '
            'import { button } from "../ui/button"; export const screen = [value, chat, button];'
        ))
        self.write("components/knowledge/helper.ts", "export const value = 1;")
        self.write("components/chat/launcher.tsx", (
            'import { button } from "../ui/button"; import { panel } from "./panel"; '
            'export const chat = [panel, button];'
        ))
        self.write("components/chat/panel.tsx", 'export { format as panel } from "../format/output";')
        self.write("components/format/output.tsx", 'export { value as format } from "./helper";')
        self.write("components/format/helper.ts", "export const value = 2;")
        self.write("components/ui/button.tsx", 'export { value as button } from "./theme";')
        self.write("components/ui/theme.ts", "export const value = 3;")

        result = self.cli("scan", "typescript", "--infer-features")
        self.assertEqual(set(result["inference"]["features"]), {"components/chat", "components/knowledge"})
        self.assertEqual({move["from"]: move["to"] for move in result["preview"]["moves"]}, {
            "components/chat/panel.tsx": "components/chat/launcher/panel.tsx",
            "components/knowledge/helper.ts": "components/knowledge/screen/helper.ts",
        })

    def test_typescript_recognizes_a_shared_not_found_screen_without_local_helpers(self):
        sources = {
            "app/not-found.tsx": 'export { screen } from "../components/not-found/screen";',
            "app/[locale]/not-found.tsx": 'export { screen } from "../../components/not-found/screen";',
            "app/other/not-found.tsx": (
                'export { first } from "../../components/first/screen"; '
                'export { second } from "../../components/second/screen";'
            ),
            "app/root-component/not-found.tsx": (
                'export { root } from "../../root-component"; '
                'export { screen } from "../../components/ambiguous/screen";'
            ),
            "app/shared/not-found.tsx": 'export { art } from "../../components/login/art";',
            "app/login/page.tsx": 'export { login } from "../../components/login/screen";',
            "components/not-found/screen.tsx": 'export { art as screen } from "../login/art";',
            "components/login/screen.tsx": 'export { art as login } from "./art";',
            "components/login/art.tsx": "export const art = 1;",
            "components/first/screen.tsx": "export const first = 1;",
            "components/second/screen.tsx": "export const second = 2;",
            "root-component.tsx": "export const root = 3;",
            "components/ambiguous/screen.tsx": "export const screen = 4;",
        }
        self.write("tsconfig.json", "{}")
        for name, source in sources.items():
            self.write(name, source)
        result = self.cli("scan", "typescript", "--infer-features")
        boundaries = result["inference"]["features"]
        self.assertEqual(set(boundaries), {"components/login", "components/not-found"})
        self.assertEqual({entry["route"] for entry in boundaries["components/not-found"]},
                         {"app/not-found.tsx", "app/[locale]/not-found.tsx"})
        self.assertEqual({entry["route"] for entry in boundaries["components/login"]}, {"app/login/page.tsx"})
        self.assertEqual(result["inference"]["externalConsumers"]["components/login/art.tsx"],
                         ["components/not-found/screen.tsx"])
        self.assertEqual(result["preview"]["moves"], [])

    def test_typescript_not_found_fallback_does_not_replace_enclosing_feature(self):
        sources = {
            "app/account/page.tsx": 'export { screen } from "../../components/account/screen";',
            "app/account/not-found.tsx": 'export { screen } from "../../components/account/not-found/screen";',
            "components/account/screen.tsx": 'export { form as screen } from "./form";',
            "components/account/form.tsx": "export const form = 1;",
            "components/account/not-found/screen.tsx": "export const screen = 2;",
        }
        self.write("tsconfig.json", "{}")
        for name, source in sources.items():
            self.write(name, source)
        result = self.cli("scan", "typescript", "--infer-features")
        self.assertEqual(set(result["inference"]["features"]), {"components/account"})
        self.assertEqual([(move["from"], move["to"]) for move in result["preview"]["moves"]],
                         [("components/account/form.tsx", "components/account/screen/form.tsx")])

    def test_typescript_scan_requires_compiler_in_fractal_not_in_checkout(self):
        self.write("tsconfig.json", "{}")
        self.write("entry.ts", "export const value = 1;\n")
        dependency = self.root / "node_modules/typescript"
        dependency.parent.mkdir()
        dependency.symlink_to(CLI.parent / "node_modules/typescript", target_is_directory=True)
        with tempfile.TemporaryDirectory() as directory:
            scanner = Path(directory)
            for name in (CLI.name, "dependency_scan.py", "typescript_scan.js"):
                shutil.copyfile(CLI.with_name(name), scanner / name)
            error = self.cli("scan", "typescript", success=False, script=scanner / CLI.name)
        self.assertIn("run npm ci --ignore-scripts in the Fractal checkout", error)

    @unittest.skipUnless(shutil.which("go"), "Go is required for Terraform discovery")
    def test_terraform_scans_calls_without_running_terraform(self):
        self.write("infra/main.tf", 'module "child" { source = "./child" }\n')
        self.write("infra/child/main.tf", 'output "value" { value = 42 }\n')
        result = self.cli("scan", "terraform", "infra")
        self.assertEqual(result["graph"]["modules"], ["infra", "infra/child"])
        self.assertEqual([(e["from"], e["to"]) for e in result["graph"]["calls"]], [("infra", "infra/child")])
        self.assertEqual(result["preview"]["moves"], [])
        self.assertFalse((self.root / "infra/.terraform").exists())
