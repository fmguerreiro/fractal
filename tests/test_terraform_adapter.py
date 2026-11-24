import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PLANNER = Path(__file__).resolve().parents[1] / "fractal_planner.py"


@unittest.skipUnless(shutil.which("go"), "Terraform adapter requires Go")
class TerraformAdapterTests(unittest.TestCase):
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
        return subprocess.run([sys.executable, "-B", str(PLANNER), "infra", "--terraform", *flags],
                              cwd=self.root, text=True, capture_output=True)

    def result(self, *flags):
        response = self.invoke(*flags)
        self.assertEqual(response.returncode, 0, response.stderr)
        return json.loads(response.stdout)

    def test_private_bundle_moves_and_preserves_module_and_test_references(self):
        self.assertEqual(self.result()["moves"], [])
        allow = ("--allow-move", "infra/helper")
        preview = self.result(*allow)
        destination = "infra/stage/modules/helper"
        self.assertEqual([(m["from"], m["to"]) for m in preview["moves"]], [("infra/helper", destination)])
        self.assertTrue((self.root / "infra/helper/main.tf").exists())

        self.result(*allow, "--apply")
        self.assertFalse((self.root / "infra/helper").exists())
        for path in ("infra/stage/main.tf", "infra/stage/tests/helper.tftest.hcl"):
            self.assertIn('source = "./modules/helper"', (self.root / path).read_text())
        self.assertIn('module "helper"', (self.root / "infra/stage/main.tf").read_text())
        self.assertIn('source = "../../../public"', (self.root / destination / "main.tf").read_text())
        self.assertEqual((self.root / destination / "assets/value.txt").read_text(), "hello\n")
        self.assertEqual(self.result("--allow-move", destination)["moves"], [])

    def test_backslash_source_outside_scan_scope_counts_as_second_owner(self):
        self.put("other/main.tf", r'module "helper" { source = "..\\infra\\helper" }' + "\n")
        result = self.result("--allow-move", "infra/helper", "--apply")
        self.assertEqual(result["moves"], [])
        self.assertIn("multiple", next(m["reason"] for m in result["pinned"] if m["id"] == "infra/helper"))
        self.assertTrue((self.root / "infra/helper/main.tf").exists())

    def test_documented_path_and_unverified_file_access_block_moves(self):
        allow = ("--allow-move", "infra/helper", "--apply")
        self.put("README.md", "Use `infra/helper` directly as a module source.\n")
        documented = self.result(*allow)
        self.assertEqual(documented["moves"], [])
        self.assertIn("README.md", next(m["reason"] for m in documented["pinned"] if m["id"] == "infra/helper"))
        (self.root / "README.md").unlink()
        self.put("infra/helper/path.tf", 'output "cwd" { value = path.module }\n')
        unsafe = self.result(*allow)
        self.assertEqual(unsafe["moves"], [])
        self.assertIn("path.module", str(unsafe["diagnostics"]))
        self.assertTrue((self.root / "infra/helper/main.tf").exists())
        self.assertIn('source = "../helper"', (self.root / "infra/stage/main.tf").read_text())

    def test_json_source_and_terraform_test_references_keep_their_targets(self):
        (self.root / "infra/stage/main.tf").unlink()
        self.put("infra/stage/main.tf.json", '{"module": {"helper": {"source": "../helper"}}}\n')
        result = self.result("--allow-move", "infra/helper", "--apply")
        self.assertEqual(len(result["moves"]), 1)
        self.assertEqual(json.loads((self.root / "infra/stage/main.tf.json").read_text()),
                         {"module": {"helper": {"source": "./modules/helper"}}})

    def test_existing_asset_path_into_bundle_blocks_move(self):
        self.put("infra/stage/path.tf",
                 'output "asset" { value = file("${path.module}/../helper/assets/value.txt") }\n')
        result = self.result("--allow-move", "infra/helper", "--apply")
        self.assertEqual(result["moves"], [])
        self.assertIn("infra/stage/path.tf", next(m["reason"] for m in result["pinned"] if m["id"] == "infra/helper"))
        self.assertTrue((self.root / "infra/helper/assets/value.txt").exists())

    def test_destination_collision_preserves_existing_directory(self):
        self.put("infra/stage/modules/helper/notice.txt", "keep me\n")
        result = self.result("--allow-move", "infra/helper", "--apply")
        self.assertEqual(result["moves"], [])
        self.assertIn("collision", next(m["reason"] for m in result["pinned"] if m["id"] == "infra/helper"))
        self.assertEqual((self.root / "infra/stage/modules/helper/notice.txt").read_text(), "keep me\n")
