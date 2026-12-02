import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "fractal_planner.py"
FORM = "web/components/account/form.tsx"
LABEL = "web/components/account/label.tsx"
SCREEN = "web/components/account/screen.tsx"


@unittest.skipUnless(shutil.which("git"), "commit advice requires Git")
class CommitAdviceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        local_vars = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True).splitlines()
        self.env = {name: value for name, value in os.environ.items() if name not in local_vars}
        self.git("init", "--quiet", "--template=")
        self.git("config", "core.hooksPath", str(self.root / ".git" / "hooks"))
        self.git("config", "user.name", "Fractal Test")
        self.git("config", "user.email", "fractal@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def put(self, name, source):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def run_cli(self, args, **kwargs):
        result = subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, text=True, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def git(self, *args):
        return self.run_cli(["git", *args]).stdout

    def baseline(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", "Initial layout")

    def check(self, *args, patch=None):
        status = self.git("status", "--porcelain")
        command = [sys.executable, "-B", str(CLI), "check-commit", *args]
        if patch is not None:
            command.append("--patch")
        advice = self.run_cli(command, input=patch).stderr
        self.assertEqual(self.git("status", "--porcelain"), status)
        return advice

    @unittest.skipUnless(shutil.which("node"), "TypeScript advice requires Node.js")
    def test_selected_typescript_patch_ignores_other_staged_files(self):
        self.put("tsconfig.base.json", "{}")
        self.put("web/tsconfig.json", '{"extends": "../tsconfig.base.json"}')
        self.put("web/app/page.tsx", 'export { screen } from "../components/account/screen";')
        self.put(SCREEN, 'import { form } from "./form"; import { label } from "./label"; export const screen = [form, label];')
        for name, file in (("form", FORM), ("label", LABEL)):
            self.put(file, f'export const {name} = "old";')
        self.baseline()
        self.put(SCREEN, 'export { label as screen } from "./label";')
        self.git("add", "--", SCREEN)
        self.put(FORM, 'export const form = "selected";')
        patch = self.git("diff", "--no-ext-diff", "--no-color", "HEAD", "--", FORM)
        advice = self.check("typescript", "web", patch=patch)
        self.assertIn(f"{FORM} -> web/components/account/screen/form.tsx", advice)
        oid = subprocess.check_output(["git", "hash-object", "--path", FORM, "--", FORM],
                                      cwd=self.root, env=self.env, text=True).strip()
        self.assertNotIn(oid, self.git("cat-file", "--batch-all-objects", "--batch-check=%(objectname)"))
        self.assertNotIn(LABEL, advice)
        self.assertEqual(self.check("typescript", "web"), "")
        omitted = patch + "diff --git a/logo.png b/logo.png\n(whole-file change committed as in the worktree)\n"
        self.assertIn("omits whole-file changes", self.check("typescript", "web", patch=omitted))

    @unittest.skipUnless(shutil.which("node"), "TypeScript advice requires Node.js")
    def test_typescript_does_not_load_unstaged_absolute_config(self):
        self.put("unstaged.json", "{}")
        outside = self.root / "unstaged.json"
        self.put("web/tsconfig.json", '{"extends": "' + outside.as_posix() + '"}')
        self.put("web/entry.ts", "export const value = 1;")
        self.git("add", "--", "web")
        self.assertIn("unstaged.json", self.check("typescript", "web"))

    @unittest.skipUnless(shutil.which("node"), "JavaScript advice requires Node.js")
    def test_next_jsx_does_not_require_a_typescript_config(self):
        self.put("web/next.config.mjs", "export default {};")
        self.put("web/app/page.jsx", 'export { screen as default } from "../components/account/screen";')
        screen = SCREEN.replace(".tsx", ".jsx")
        form = FORM.replace(".tsx", ".jsx")
        self.put(screen, 'export { form as screen } from "./form";')
        self.put(form, "export const form = () => <form />;")
        self.git("add", "--", "web")
        self.assertIn(f"{form} -> web/components/account/screen/form.jsx", self.check("typescript", "web"))

    def test_python_uses_staged_policy_and_imports(self):
        self.put("app/__init__.py", "")
        self.put("app/screen.py", "from .support.form import form\n")
        self.put("app/other.py", "from .support.form import form\n")
        self.put("app/support/form.py", "form = 1\n")
        self.baseline()
        self.put("layout.json", '{"features": {".": ["app"]}}')
        self.put("app/support/form.py", "form = 2\n")
        self.git("add", "--", "layout.json", "app/support/form.py")
        self.put("layout.json", "not JSON")
        self.put("app/screen.py", "")
        advice = self.check("python", "app", "--policy", "layout.json", "--source-root", ".")
        expected = "app/support/form.py -> app/form.py"
        self.assertIn(expected, advice)
        staged = self.git("rev-parse", ":app/screen.py").strip()
        self.put("app/replace.txt", "")
        self.git("replace", staged, self.git("hash-object", "-w", "--", "app/replace.txt").strip())
        self.assertIn(expected, self.check("python", "app", "--policy", "layout.json", "--source-root", "."))

    @unittest.skipUnless(shutil.which("go"), "Terraform advice requires Go")
    def test_terraform_groups_touched_blocks_and_compares_untouched_sibling(self):
        for env in ("dev", "prod", "untouched"):
            root = f"infra/{env}"
            self.put(f"{root}/feature.tf", 'resource "example_identity" "ci" {}\n'
                     'resource "example_role" "ci" { identity = example_identity.ci.id }\n')
            self.put(f"{root}/extra.tf", 'resource "example_credential" "ci" { identity = example_identity.ci.id }\n')
        self.baseline()
        changed = "infra/dev/extra.tf"
        self.put(changed, 'resource "example_credential" "ci" { identity = example_identity.ci.id }\n# changed\n')
        self.git("add", "--", changed)
        self.put(changed, 'output "bad" { value = missing_resource.bad.id }\n')
        advice = self.check("terraform", "infra")
        self.assertIn("consider grouping", advice)
        self.assertIn("in infra/dev/feature.tf", advice)
        self.assertIn("across infra/dev, infra/prod", advice)
        self.assertNotIn("infra/prod/feature.tf", advice)
        self.assertNotIn("infra/untouched", advice)
        self.assertNotIn("incomplete", advice)
        self.put("infra/dev/tests/check.tftest.hcl", "")
        self.git("add", "--", "infra/dev/tests/check.tftest.hcl")
        advice = self.check("terraform", "infra")
        self.assertIn("incomplete", advice)
        self.assertNotIn("consider grouping", advice)
        self.assertNotIn("review shared module", advice)
