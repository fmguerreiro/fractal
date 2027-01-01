import argparse
import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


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

    def run_cli(self, args, exit_code=0, **kwargs):
        result = subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, text=True, **kwargs)
        self.assertEqual(result.returncode, exit_code, result.stderr)
        return result

    def git(self, *args):
        return self.run_cli(["git", *args]).stdout

    def baseline(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", "Initial layout")

    def check(self, *args, patch=None, exit_code=0):
        status = self.git("status", "--porcelain")
        command = [sys.executable, "-B", str(CLI), "check-commit", *args]
        if patch is not None:
            command.append("--patch")
        advice = self.run_cli(command, exit_code, input=patch).stderr
        self.assertEqual(self.git("status", "--porcelain"), status)
        return advice

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and importlib.util.find_spec("tree_sitter_go"),
                         "Go scans require the optional Go dependencies")
    def test_deleting_a_member_reviews_the_surviving_package(self):
        self.put("go.mod", "module example.org/app\n")
        self.put("screen/screen.go", 'package screen\nimport "example.org/app/helper"\n')
        self.put("helper/util.go", "package helper\n")
        self.put("helper/util_test.go", "package helper_test\n")
        self.put("policy.json", '{"movable":["helper"]}')
        self.baseline()
        self.git("rm", "helper/util_test.go")
        self.put("go.mod", "module unstaged.example\n")
        self.assertIn("helper -> screen/helper", self.check("go", "--policy", "policy.json"))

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
        self.assertIn("no suggestions", self.check("typescript", "web"))
        omitted = patch + "diff --git a/logo.png b/logo.png\n(whole-file change committed as in the worktree)\n"
        self.assertIn("omits whole-file changes", self.check("typescript", "web", patch=omitted, exit_code=1))

    @unittest.skipUnless(shutil.which("node"), "TypeScript advice requires Node.js")
    def test_typescript_does_not_load_unstaged_absolute_config(self):
        self.put("unstaged.json", "{}")
        outside = self.root / "unstaged.json"
        self.put("web/tsconfig.json", '{"extends": "' + outside.as_posix() + '"}')
        self.put("web/entry.ts", "export const value = 1;")
        self.git("add", "--", "web")
        self.assertIn("unstaged.json", self.check("typescript", "web", exit_code=1))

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

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and importlib.util.find_spec("tree_sitter_ruby"),
                         "Ruby scans require the optional Ruby dependencies")
    def test_ruby_uses_staged_policy_and_imports(self):
        self.put("app/screen.rb", "require_relative 'form'\n")
        self.put("app/form.rb", "FORM = 1\n")
        self.baseline()
        self.put("layout.json", '{"movable": ["app/form.rb"]}')
        self.put("app/form.rb", "FORM = 2\n")
        self.git("add", "--", "layout.json", "app/form.rb")
        self.put("layout.json", "not JSON")
        self.put("app/screen.rb", "")
        self.assertIn("app/form.rb -> app/screen/form.rb", self.check("ruby", "app", "--policy", "layout.json"))

    def test_python_without_policy_uses_selected_snapshot(self):
        self.put("app/__init__.py", "")
        self.put("app/screen.py", "from .form import form\n")
        self.put("app/form.py", "form = 1\n")
        self.baseline()
        self.put("app/form.py", "form = 2\n")
        self.git("add", "--", "app/form.py")
        self.put("app/screen.py", "")
        suggestion = "app/form.py -> app/_screen/form.py"
        self.assertIn(suggestion, self.check("python", "app", "--source-root", "."))
        self.assertIn(suggestion, self.check("auto", "app", "--source-root", "."))
        self.assertNotIn(suggestion, self.check("python", "app", "--source-root", ".", "--base", "HEAD"))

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
        self.assertNotIn("no advice", advice)
        self.put("infra/dev/tests/check.tftest.hcl", "")
        self.git("add", "--", "infra/dev/tests/check.tftest.hcl")
        advice = self.check("terraform", "infra")
        self.assertIn("no advice for Terraform module infra/dev; ", advice)
        self.assertIn("infra/dev/tests/check.tftest.hcl:1 Terraform test references are not indexed", advice)
        self.assertNotIn("consider grouping", advice)
        self.assertNotIn("review shared module", advice)
        self.assertNotIn("no suggestions", advice)

    @unittest.skipUnless(shutil.which("go"), "Terraform advice requires Go")
    def test_base_covers_committed_unstaged_and_untracked_files(self):
        self.git("config", "diff.external", "false")
        self.put("infra/feature.tf", 'resource "example_identity" "ci" {}\n'
                 'resource "example_role" "ci" { identity = example_identity.ci.id }\n')
        self.baseline()
        base = self.git("rev-parse", "HEAD").strip()
        self.put("infra/new.tf", 'resource "example_key" "ci" { identity = example_identity.ci.id }\n')
        suggestion = "consider grouping example_identity.ci, example_key.ci, example_role.ci in infra/feature.tf"
        self.assertIn("nothing to check", self.check("terraform", "infra"))
        self.assertIn(suggestion, self.check("terraform", "infra", "--base", "HEAD"))
        self.baseline()
        self.assertIn("nothing to check", self.check("terraform", "infra", "--base", "HEAD"))
        self.assertIn(suggestion, self.check("terraform", "infra", "--base", base))
        self.put("infra/feature.tf", 'resource "example_identity" "ci" {}\n')
        self.assertIn("no suggestions for Terraform module(s) infra",
                      self.check("terraform", "infra", "--base", "HEAD"))

    def test_base_ignores_changes_made_only_upstream(self):
        self.put("infra/main.tf", "")
        self.baseline()
        branch = self.git("rev-parse", "HEAD").strip()
        self.put("infra/upstream.tf", "")
        self.baseline()
        upstream = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "--quiet", "--detach", branch)
        self.assertIn("nothing to check", self.check("terraform", "infra", "--base", upstream))

    def test_auto_uses_staged_sources_policy_and_directory(self):
        self.put("app/__init__.py", "")
        self.put("app/screen.py", "from .support.form import form\n")
        self.put("app/other.py", "from .support.form import form\n")
        self.put("app/support/form.py", "form = 1\n")
        self.put("other/ignored.rb", "VALUE = 1\n")
        self.put("layout.json", '{"features": {".": ["app"]}}')
        self.baseline()
        self.put("app/support/form.py", "form = 2\n")
        self.git("add", "--", "app/support/form.py")
        self.put("app/screen.py", "")
        self.put("layout.json", "not JSON")
        self.put("other/ignored.rb", "VALUE = 2\n")
        advice = self.check("app", "--policy", "layout.json", "--source-root", ".")
        self.assertIn("python:", advice)
        self.assertIn("app/support/form.py -> app/form.py", advice)
        self.assertNotIn("ruby:", advice)
        self.assertIn("python:", self.check("auto", "app", "--policy", "layout.json", "--source-root", "."))

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter") and importlib.util.find_spec("tree_sitter_ruby"),
                         "Ruby scans require optional Ruby dependencies")
    def test_auto_without_policy_ignores_excluded_files(self):
        self.put("app/main.py", "value = 1\n")
        self.put("app/file.rb", "VALUE = 1\n")
        self.put("app/node_modules/ignored.py", "value = 1\n")
        self.baseline()
        self.put("app/main.py", "value = 2\n")
        self.put("app/file.rb", "VALUE = 2\n")
        self.put("app/node_modules/ignored.py", "value = 2\n")
        self.git("add", "-f", "--", "app")
        advice = self.check()
        self.assertIn("python:", advice)
        self.assertIn("ruby:", advice)
        self.assertEqual(advice.count("no suggestions for"), 2)
        self.assertNotIn("ignored.py", advice)
        self.assertIn("nothing to check", self.check("app/node_modules"))

    def test_auto_deletion_and_base_use_proposed_tree(self):
        self.put("app/one.py", "value = 1\n")
        self.put("app/two.py", "value = 2\n")
        self.baseline()
        self.git("rm", "--", "app/one.py")
        advice = self.check("auto", "app")
        self.assertIn("python:", advice)
        self.assertIn("no suggestions", advice)
        self.git("reset", "--quiet", "HEAD", "--", "app/one.py")
        self.assertIn("nothing to check", self.check("auto", "app"))
        self.assertIn("no suggestions", self.check("auto", "app", "--base", "HEAD"))

    @unittest.skipUnless(shutil.which("node"), "TypeScript advice requires Node.js")
    def test_auto_patch_uses_selected_snapshot_and_infers_typescript(self):
        self.put("web/tsconfig.json", "{}")
        self.put("web/app/page.tsx", 'export { screen } from "../components/account/screen";')
        self.put(SCREEN, 'export { form as screen } from "./form";')
        self.put(FORM, 'export const form = "old";')
        self.put("app/main.py", "value = 1\n")
        self.baseline()
        self.put("app/main.py", "value = 2\n")
        self.git("add", "--", "app/main.py")
        self.put(FORM, 'export const form = "selected";')
        patch = self.git("diff", "--no-ext-diff", "--no-color", "HEAD", "--", FORM)
        advice = self.check("auto", patch=patch)
        self.assertIn("typescript:", advice)
        self.assertIn(f"{FORM} -> web/components/account/screen/form.tsx", advice)
        self.assertNotIn("python:", advice)
        self.assertIn("python:", self.check())

    @unittest.skipUnless(shutil.which("go"), "Terraform advice requires Go")
    def test_auto_terraform_runs_with_code_policy_and_source_root(self):
        self.put("infra/feature.tf", 'resource "example_identity" "ci" {}\n'
                 'resource "example_role" "ci" { identity = example_identity.ci.id }\n')
        self.put("infra/new.tf", 'resource "example_key" "ci" { identity = example_identity.ci.id }\n')
        self.put("layout.json", "{}")
        self.baseline()
        self.put("infra/new.tf", 'resource "example_key" "ci" { identity = example_identity.ci.id }\n# changed\n')
        self.git("add", "--", "infra/new.tf")
        advice = self.check("auto", "--policy", "layout.json", "--source-root", ".")
        self.assertIn("terraform:", advice)
        self.assertIn("consider grouping", advice)

    @unittest.skipUnless(shutil.which("node"), "TypeScript advice requires Node.js")
    def test_auto_reports_scanner_failure_and_continues_other_languages(self):
        self.put("web/tsconfig.json", '{"extends": "./missing.json"}')
        self.put("web/main.ts", "export const value = 1;")
        self.put("app/main.py", "value = 1\n")
        self.git("add", "--", "web", "app")
        advice = self.check(exit_code=1)
        self.assertIn("python:", advice)
        self.assertIn("no suggestions", advice)
        self.assertIn("typescript:", advice)
        self.assertIn("check did not run", advice)
        self.assertIn("missing.json", advice)

    @unittest.skipUnless(shutil.which("node"), "TypeScript advice requires Node.js")
    def test_auto_component_scanner_detects_changed_auxiliary_typescript(self):
        self.put("app/view.vue", '<script setup>import "./helper";</script>\n')
        self.put("app/helper.ts", "export const value = 1;")
        self.baseline()
        self.put("app/helper.ts", "export const value = 2;")
        self.git("add", "--", "app/helper.ts")
        advice = self.check()
        self.assertIn("vue:", advice)
        self.assertIn("typescript:", advice)

    def test_auto_missing_dependency_does_not_stop_other_scanners(self):
        from fractal import commit_advice

        self.put("app/main.py", "value = 1\n")
        self.put("app/main.ts", "export const value = 1;\n")
        args = argparse.Namespace(policy=None, source_root=[], automatic=True,
                                  language="auto", base=None, patch=False)
        output = io.StringIO()
        with (patch.object(commit_advice.detect, "missing",
                           side_effect=lambda name: ["Node.js"] if name == "typescript" else []),
              contextlib.redirect_stderr(output)):
            result = commit_advice._auto_advice(args, ".", self.root.resolve(), None,
                                                {"app/main.py", "app/main.ts"})
        self.assertEqual(result, 1)
        self.assertIn("missing typescript: Node.js", output.getvalue())
        self.assertIn("python:", output.getvalue())
        self.assertIn("no suggestions", output.getvalue())

    def test_auto_source_replaced_by_directory_counts_as_deletion(self):
        self.put("helper.py", "value = 1\n")
        self.baseline()
        self.git("rm", "helper.py")
        self.put("helper.py/README.md", "notes\n")
        self.git("add", "--all")
        self.assertIn("no source files remain to scan", self.check())

    @unittest.skipUnless(shutil.which("clang"), "C scans require Clang")
    def test_auto_removing_last_cpp_source_needs_only_c_compiler(self):
        self.put("app.cpp", "int a;\n")
        self.put("lib.c", "int b;\n")
        self.put("layout.json", "{}")
        self.baseline()
        self.git("rm", "app.cpp")
        for tool in ("git", "clang"):
            (self.root / tool).symlink_to(shutil.which(tool))
        self.env["PATH"] = str(self.root)
        self.assertIn("no suggestions", self.check("--policy", "layout.json"))

    def test_auto_reports_removed_last_source_without_failure(self):
        self.put("app/main.py", "value = 1\n")
        self.baseline()
        self.git("rm", "--", "app/main.py")
        advice = self.check()
        self.assertIn("python:", advice)
        self.assertIn("no source files remain to scan", advice)

    @unittest.skipUnless(shutil.which("node"), "Component scans require Node.js")
    def test_auto_shared_scanner_with_policy_runs_once(self):
        self.put("app/first.vue", "<template><div /></template>\n")
        self.put("app/second.svelte", "<div />\n")
        self.put("layout.json", "{}")
        self.git("add", "--", "app", "layout.json")
        advice = self.check("auto", "--policy", "layout.json")
        self.assertEqual(advice.count("no suggestions for"), 1)

    @unittest.skipUnless(shutil.which("node"), "Component scans require Node.js")
    def test_auto_shared_scanner_is_reported_once(self):
        self.put("app/first.vue", "<template><div /></template>\n")
        self.put("app/second.svelte", "<div />\n")
        self.baseline()
        self.put("app/first.vue", "<template><span /></template>\n")
        self.put("app/second.svelte", "<span />\n")
        self.git("add", "--", "app")
        advice = self.check()
        self.assertIn("svelte, vue:", advice)
        self.assertEqual(advice.count("no suggestions for"), 1)

    def test_unusable_patches_fail_and_name_the_fix(self):
        self.put("infra/main.tf", "one\n")
        self.baseline()
        self.put("infra/main.tf", "two\n")
        patch = self.git("diff", "--no-ext-diff", "--no-color")
        for unusable, fix in (("infra/main.tf --- HCL\n1 one    1 two\n", "--no-ext-diff"),
                              (self.git("diff", "--no-ext-diff", "--color=always"), "--no-color"),
                              ("", "untracked files"),
                              (patch.replace("-one", "-other"), "does not apply to HEAD")):
            with self.subTest(fix=fix):
                advice = self.check("terraform", "infra", patch=unusable, exit_code=1)
                self.assertIn("did not run", advice)
                self.assertIn(fix, advice)
                self.assertIn("--base", advice)
