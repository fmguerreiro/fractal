import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PLANNER = Path(__file__).resolve().parents[1] / "fractal_planner.py"


@unittest.skipUnless(shutil.which("go"), "Terraform mode requires Go")
class TerraformApplyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.put("infra/stage/main.tf", 'module "helper" { source = "../helper" }\n')
        self.put("infra/helper/main.tf", 'module "public" { source = "../public" }\n'
                 'output "value" { value = file("${path.module}/assets/value.txt") }\n')
        self.put("infra/helper/assets/value.txt", "hello\n")
        self.put("infra/public/main.tf", 'output "value" { value = "public" }\n')
        self.put("infra/stage/tests/helper.tftest.hcl", 'run "helper" {\n'
                 '  module { source = "../helper" }\n  command = plan\n}\n')

    def put(self, path, contents):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents, encoding="utf-8")

    def invoke(self, *flags):
        return subprocess.run([sys.executable, "-B", str(PLANNER), "scan", "terraform", "infra", *flags],
                              cwd=self.root, text=True, capture_output=True)

    def result(self, *flags):
        response = self.invoke(*flags)
        self.assertEqual(response.returncode, 0, response.stderr)
        return json.loads(response.stdout)

    def test_private_bundle_moves_and_preserves_module_and_test_references(self):
        self.assertEqual(self.result()["preview"]["moves"], [])
        allow = ("--allow-move", "infra/helper")
        preview = self.result(*allow)
        destination = "infra/stage/modules/helper"
        self.assertEqual([(m["from"], m["to"]) for m in preview["preview"]["moves"]], [("infra/helper", destination)])
        self.assertTrue((self.root / "infra/helper/main.tf").exists())

        applied = self.result(*allow, "--apply")
        self.assertEqual(applied["rewritten"], [
            "infra/stage/main.tf",
            "infra/stage/modules/helper/main.tf",
            "infra/stage/tests/helper.tftest.hcl",
        ])
        self.assertFalse((self.root / "infra/helper").exists())
        for path in ("infra/stage/main.tf", "infra/stage/tests/helper.tftest.hcl"):
            self.assertIn('source = "./modules/helper"', (self.root / path).read_text())
        self.assertIn('module "helper"', (self.root / "infra/stage/main.tf").read_text())
        self.assertIn('source = "../../../public"', (self.root / destination / "main.tf").read_text())
        self.assertEqual((self.root / destination / "assets/value.txt").read_text(), "hello\n")
        self.assertEqual(self.result("--allow-move", destination)["preview"]["moves"], [])

    def test_apply_without_allow_list_does_not_move_or_rewrite_files(self):
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.result("--apply")
        self.assertEqual(result["preview"]["moves"], [])
        self.assertEqual(result["rewritten"], [])
        self.assertEqual({p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_invalid_apply_options_leave_files_unchanged(self):
        self.put("policy.json", '{"movable": ["infra/helper"]}\n')
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        allow = ("--allow-move", "infra/helper")
        for flags in (
            (*allow, "--recommend", "--apply"),
            (*allow, "--diff", "--apply"),
            (*allow, "--diff"),
            (*allow, "--policy", "policy.json", "--apply"),
            (*allow, "--source-root", "infra", "--apply"),
        ):
            with self.subTest(flags=flags):
                response = self.invoke(*flags)
                self.assertNotEqual(response.returncode, 0)
                self.assertEqual({p.relative_to(self.root): p.read_bytes()
                                  for p in self.root.rglob("*") if p.is_file()}, before)

    def test_automatic_scan_cannot_apply_terraform_moves(self):
        self.put("policy.json", '{"movable": ["infra/helper"]}\n')
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        response = subprocess.run(
            [sys.executable, "-B", str(PLANNER), "scan", "--policy", "policy.json",
             "--allow-move", "infra/helper", "--apply"],
            cwd=self.root, text=True, capture_output=True,
        )
        self.assertEqual(response.returncode, 2)
        self.assertIn("Terraform", response.stderr)
        self.assertEqual({p.relative_to(self.root): p.read_bytes()
                          for p in self.root.rglob("*") if p.is_file()}, before)

    def test_backslash_source_outside_scan_scope_counts_as_second_owner(self):
        self.put("other/main.tf", r'module "helper" { source = "..\\infra\\helper" }' + "\n")
        result = self.result("--allow-move", "infra/helper", "--apply")
        self.assertEqual(result["preview"]["moves"], [])
        self.assertEqual(result["rewritten"], [])
        self.assertIn("multiple", next(m["reason"] for m in result["preview"]["pinned"] if m["id"] == "infra/helper"))
        self.assertTrue((self.root / "infra/helper/main.tf").exists())

    def test_documented_path_and_unverified_file_access_block_moves(self):
        allow = ("--allow-move", "infra/helper", "--apply")
        self.put("README.md", "Use `infra/helper` directly as a module source.\n")
        documented = self.result(*allow)
        self.assertEqual(documented["preview"]["moves"], [])
        self.assertIn("README.md", next(m["reason"] for m in documented["preview"]["pinned"] if m["id"] == "infra/helper"))
        (self.root / "README.md").unlink()
        self.put("infra/helper/path.tf", 'output "cwd" { value = path.module }\n')
        unsafe = self.result(*allow)
        self.assertEqual(unsafe["preview"]["moves"], [])
        self.assertIn("path.module", str(unsafe["diagnostics"]))
        self.assertTrue((self.root / "infra/helper/main.tf").exists())
        self.assertIn('source = "../helper"', (self.root / "infra/stage/main.tf").read_text())

    def test_json_source_and_terraform_test_references_keep_their_targets(self):
        (self.root / "infra/stage/main.tf").unlink()
        self.put("infra/stage/main.tf.json", '{"module": {"helper": {"source": "../helper"}}}\n')
        result = self.result("--allow-move", "infra/helper", "--apply")
        self.assertEqual(len(result["preview"]["moves"]), 1)
        self.assertEqual(result["rewritten"], [
            "infra/stage/main.tf.json",
            "infra/stage/modules/helper/main.tf",
            "infra/stage/tests/helper.tftest.hcl",
        ])
        self.assertEqual(json.loads((self.root / "infra/stage/main.tf.json").read_text()),
                         {"module": {"helper": {"source": "./modules/helper"}}})

    def test_existing_asset_path_into_bundle_blocks_move(self):
        self.put("infra/stage/path.tf",
                 'output "asset" { value = file("${path.module}/../helper/assets/value.txt") }\n')
        result = self.result("--allow-move", "infra/helper", "--apply")
        self.assertEqual(result["preview"]["moves"], [])
        self.assertIn("infra/stage/path.tf", next(m["reason"] for m in result["preview"]["pinned"] if m["id"] == "infra/helper"))
        self.assertTrue((self.root / "infra/helper/assets/value.txt").exists())

    def test_destination_collision_preserves_existing_directory(self):
        self.put("infra/stage/modules/helper/notice.txt", "keep me\n")
        result = self.result("--allow-move", "infra/helper", "--apply")
        self.assertEqual(result["preview"]["moves"], [])
        self.assertIn("collision", next(m["reason"] for m in result["preview"]["pinned"] if m["id"] == "infra/helper"))
        self.assertEqual((self.root / "infra/stage/modules/helper/notice.txt").read_text(), "keep me\n")
