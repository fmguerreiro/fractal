import json
import os
import tempfile
import unittest
from pathlib import Path

from hypothesis import example, given, strategies as st

from support import command, names, snapshot, values
from fractal.terraform.run import run


def terraform_plan(root, work, label):
    plan_path = work / f"{label}.tfplan"
    config = work / "terraform.rc"
    config.touch()
    env = {key: value for key, value in os.environ.items() if not key.startswith("TF_")}
    env.update(TF_DATA_DIR=str(work / f"data-{label}"), TF_CLI_CONFIG_FILE=str(config),
               TF_IN_AUTOMATION="1", CHECKPOINT_DISABLE="1")
    command("terraform", "init", "-backend=false", "-lockfile=readonly", "-input=false", "-no-color", cwd=root, env=env)
    command("terraform", "plan", "-refresh=false", "-input=false", "-no-color", f"-out={plan_path}", cwd=root, env=env)
    plan = json.loads(command("terraform", "show", "-json", plan_path, cwd=root, env=env))
    return ({resource["address"]: resource["change"]["actions"] for resource in plan["resource_changes"]},
            plan["planned_values"]["outputs"]["answer"]["value"])


class TerraformProperties(unittest.TestCase):
    @given(names, values, st.sampled_from(["native", "backslash", "json"]), st.booleans())
    @example("a", 1, "native", False)
    @example("b", 2, "json", False)
    @example("c", 3, "backslash", False)
    @example("d", 4, "backslash", True)
    def test_module_move_preserves_plan_or_refuses_without_writes(self, name, value, syntax, shared):
        helper = f"helper-{name}"
        source = f"..\\{helper}" if syntax == "backslash" else f"../{helper}"
        with tempfile.TemporaryDirectory() as path:
            scratch = Path(path).resolve()
            root = scratch / "project"
            app = root / "infra/app"
            module = f"infra/{helper}"
            app.mkdir(parents=True)
            (root / module).mkdir()
            (root / module / "main.tf").write_text(
                f'resource "terraform_data" "marker" {{ input = {value} }}\n'
                f'output "answer" {{ value = {value} }}\n')
            if syntax == "json":
                (app / "main.tf.json").write_text(json.dumps({"module": {"worker": {"source": source}}}))
            else:
                (app / "main.tf").write_text(f'module "worker" {{ source = {json.dumps(source)} }}\n')
            (app / "output.tf").write_text('output "answer" { value = module.worker.answer }\n')
            if shared:
                (root / "other").mkdir()
                (root / "other/main.tf").write_text(f'module "worker" {{ source = "../{module}" }}\n')

            before = snapshot(root)
            preview = run(root, Path("infra"), [module], False)
            self.assertEqual(snapshot(root), before)
            if shared:
                result = run(root, Path("infra"), [module], True)
                self.assertEqual(preview["moves"], [])
                self.assertEqual(result["moves"], [])
                self.assertIn({"id": module, "reason": "multiple production callers"}, result["pinned"])
                self.assertEqual(snapshot(root), before)
                return

            self.assertEqual([move["id"] for move in preview["moves"]], [module])
            expected = terraform_plan(app, scratch, "before")
            self.assertEqual(expected, ({"module.worker.terraform_data.marker": ["create"]}, value))
            result = run(root, Path("infra"), [module], True)
            self.assertEqual(result["moves"], preview["moves"])
            self.assertEqual(terraform_plan(app, scratch, "after"), expected)
            after = snapshot(root)
            self.assertEqual(run(root, Path("infra"), [result["moves"][0]["to"]], True)["moves"], [])
            self.assertEqual(snapshot(root), after)
