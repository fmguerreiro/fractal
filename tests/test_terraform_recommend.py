import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "fractal_planner.py"


@unittest.skipUnless(shutil.which("go"), "Terraform mode requires Go")
class TerraformRecommendationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def put(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)

    def scan(self, *flags):
        result = subprocess.run([sys.executable, str(CLI), "scan", "terraform", "infra", *flags],
                                cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def fixture(self, environment, secret, lifecycle=""):
        self.put(f"infra/{environment}/feature.tf", f'''resource "example_identity" "ci" {{
  name = "{secret}"
}}
resource "example_credential" "apply" {{
  identity = example_identity.ci.id
  subject = "{secret}"
  {lifecycle}
}}
resource "example_role" "ci" {{
  identity = example_identity.ci.id
}}
output "identity" {{ value = example_identity.ci.id }}
''')
        self.put(f"infra/{environment}/other.tf", 'resource "example_registration" "all" {}\n')

    def test_opt_in_grouping_and_extraction_hide_values(self):
        self.fixture("dev", "never-print-dev-secret")
        self.fixture("prod", "never-print-prod-secret")
        self.assertNotIn("recommendations", self.scan())
        report = self.scan("--recommend")
        self.assertNotIn("never-print", json.dumps(report))
        advice = report["recommendations"]
        self.assertEqual([g["kind"] for g in advice["groups"]], ["already_grouped", "already_grouped"])
        self.assertEqual(len(advice["groups"][0]["blocks"]), 3)
        self.assertIn("example_registration.all", advice["groups"][0]["stays_out"])
        extraction = advice["extractions"][0]
        self.assertEqual(extraction["kind"], "review_extraction")
        self.assertIn({"address": "example_credential.apply", "attribute": "subject"}, extraction["candidate_inputs"])
        self.assertTrue(extraction["candidate_outputs"])
        self.assertTrue(extraction["address_patterns"])

    def test_diagnostics_follow_source_order(self):
        lines = [f'  v{index} = file("{index}.txt")\n' for index in range(40)]
        self.put("infra/dev/main.tf", "locals {\n" + "".join(lines) + "}\n")
        reported = [item["line"] for item in self.scan("--recommend")["recommendations"]["diagnostics"]]
        self.assertEqual(reported, list(range(2, 42)))

    def test_policy_drift_and_incomplete_roots_abstain(self):
        self.fixture("staging", "one", 'lifecycle { prevent_destroy = true }')
        self.fixture("prod", "two", 'lifecycle { prevent_destroy = false }')
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(advice["extractions"][0]["kind"], "abstain")
        self.assertIn({"address": "example_credential.apply", "attribute": "lifecycle.prevent_destroy"},
                      advice["extractions"][0]["differences"])
        self.put("infra/prod/override.tf", 'resource "example_identity" "ci" {}\n')
        self.put("infra/staging/unknown.tf", 'output "bad" { value = example_missing.no.id }\n')
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(advice["groups"], [])
        self.assertTrue(any("override" in item["reason"] for item in advice["diagnostics"]))
        self.assertTrue(any("unresolved" in item["reason"] for item in advice["diagnostics"]))

    def test_scattered_group_and_json_refusal(self):
        self.fixture("dev", "hidden")
        self.put("infra/dev/more.tf", 'resource "example_extra" "ci" { identity = example_identity.ci.id }\n')
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(advice["groups"][0]["kind"], "group")
        self.assertEqual(advice["groups"][0]["destination"], "infra/dev/feature.tf")
        self.put("infra/dev/more.tf.json", '{}')
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(advice["groups"], [])
        self.assertTrue(any("JSON" in item["reason"] for item in advice["diagnostics"]))

    def test_group_without_a_majority_file_has_no_destination(self):
        self.put("infra/dev/network.tf", '''resource "example_network" "main" {}
resource "example_subnet" "main" { network = example_network.main.id }
''')
        self.put("infra/dev/service.tf", 'resource "example_service" "web" { subnet = example_subnet.main.id }\n')
        self.put("infra/dev/schedule.tf", 'resource "example_schedule" "web" { service = example_service.web.id }\n')
        [group] = self.scan("--recommend")["recommendations"]["groups"]
        self.assertEqual(len(group["blocks"]), 4)
        self.assertEqual(group["kind"], "abstain")
        self.assertIsNone(group["destination"])

    def test_prefixed_siblings_and_shared_registration(self):
        self.fixture("api-dev", "dev")
        self.fixture("api-stg", "stage")
        for env in ("api-dev", "api-stg"):
            self.put(f"infra/{env}/shared.tf", '''resource "example_provider_registration" "shared" {}
resource "example_other" "unrelated" {
  dependency = example_provider_registration.shared.id
}
''')
            file = self.root / f"infra/{env}/feature.tf"
            file.write_text(file.read_text().replace('name = "', 'dependency = example_provider_registration.shared.id\n  name = "', 1))
        advice = self.scan("--recommend")["recommendations"]
        self.assertTrue(all(len(group["blocks"]) == 3 for group in advice["groups"]))
        self.assertTrue(all("example_provider_registration.shared" in group["stays_out"] for group in advice["groups"]))
        self.assertEqual(advice["extractions"][0]["kind"], "review_extraction")

    def test_resource_reference_through_locals_joins_the_group(self):
        for env in ("dev", "prod"):
            self.fixture(env, "hidden")
            self.put(f"infra/{env}/indirect.tf", '''locals {
  identity = example_identity.ci.id
  alias    = local.identity
}
resource "example_consumer" "indirect" { identity = local.alias }
''')
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(advice["diagnostics"], [])
        self.assertIn("example_consumer.indirect", {block["address"] for block in advice["groups"][0]["blocks"]})
        [extraction] = advice["extractions"]
        self.assertEqual(extraction["kind"], "review_extraction")
        self.assertEqual({ref["to"] for ref in extraction["external_inputs"]}, {"local.alias"})
        self.assertIn("local.identity", {ref["from"] for ref in extraction["candidate_outputs"]})

    def test_nested_policy_pairing_and_order_are_not_lost(self):
        for env, first, second in (("dev", "one", "two"), ("prod", "two", "one")):
            self.fixture(env, "same")
            file = self.root / f"infra/{env}/feature.tf"
            content = file.read_text().replace('  subject = "same"', f'''  subject = "same"
  rule {{
    label = "alpha"
    value = "{first}"
  }}
  rule {{
    label = "beta"
    value = "{second}"
  }}''')
            file.write_text(content)
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(advice["extractions"][0]["kind"], "abstain")
        self.assertIn({"address": "example_credential.apply", "attribute": "@block.rule"},
                      advice["extractions"][0]["differences"])

    def test_iteration_is_not_an_input_and_dependencies_are_separate(self):
        for env in ("dev", "prod"):
            self.fixture(env, "same")
            self.put(f"infra/{env}/registration.tf", 'resource "example_provider_registration" "shared" {}\n')
            file = self.root / f"infra/{env}/feature.tf"
            file.write_text(file.read_text().replace('  name = "same"', '''  for_each = {}
  name = each.key
  depends_on = [example_provider_registration.shared]''', 1))
        extraction = self.scan("--recommend")["recommendations"]["extractions"][0]
        self.assertEqual(extraction["kind"], "review_extraction")
        self.assertFalse(any(r["to"].startswith("each.") for r in extraction["external_inputs"]))
        self.assertTrue(any(r["to"] == "example_provider_registration.shared" for r in extraction["prerequisites"]))
        self.assertFalse(any(r["attribute"] == "depends_on" for r in extraction["external_inputs"]))

    def test_unresolved_module_source_blocks_root_advice(self):
        self.fixture("dev", "same")
        self.put("infra/dev/caller.tf", 'module "missing" { source = "../not-indexed" }\n')
        advice = self.scan("--recommend")["recommendations"]
        self.assertFalse(advice["groups"])
        self.assertTrue(any("does not resolve" in item["reason"] for item in advice["diagnostics"]))

    def test_internal_reference_attribute_difference_is_not_an_input(self):
        self.fixture("dev", "same")
        self.fixture("prod", "same")
        file = self.root / "infra/prod/feature.tf"
        file.write_text(file.read_text().replace("example_identity.ci.id", "example_identity.ci.name", 1))
        comparison = self.scan("--recommend")["recommendations"]["extractions"][0]
        self.assertEqual(comparison["kind"], "abstain")
        self.assertIn({"address": "example_credential.apply", "attribute": "identity"},
                      comparison["differences"])

    def test_provider_wiring_and_outside_ordering_are_not_inputs_or_outputs(self):
        for env in ("dev", "prod"):
            self.fixture(env, "same")
            self.put(f"infra/{env}/provider.tf", '''provider "example" { alias = "west" }
output "barrier" {
  value = "fixed"
  depends_on = [example_identity.ci]
}
check "ordering" {
  data "example_check" "this" {
    depends_on = [example_identity.ci]
  }
}
''')
            file = self.root / f"infra/{env}/feature.tf"
            file.write_text(file.read_text().replace('  name = "same"', '  provider = example.west\n  name = "same"', 1))
        comparison = self.scan("--recommend")["recommendations"]["extractions"][0]
        self.assertTrue(any(r["to"] == "example.west" for r in comparison["provider_wiring"]))
        self.assertFalse(any(r["to"] == "example.west" for r in comparison["external_inputs"]))
        self.assertTrue(any(r["from"] == "output.barrier" for r in comparison["prerequisites"]))
        self.assertTrue(any(r["from"] == "check.ordering" for r in comparison["prerequisites"]))
        self.assertFalse(any(r["from"] == "check.ordering" for r in comparison["candidate_outputs"]))
        self.assertFalse(any(r["from"] == "output.barrier" for r in comparison["candidate_outputs"]))

    def test_unindexed_standard_test_blocks_only_terraform_tests(self):
        self.fixture("dev", "same")
        self.put("infra/dev/tests/ordinary.txt", "unused")
        directory = self.root / "infra/dev/tests"
        (directory / "notes.txt").symlink_to("missing")
        self.assertTrue(self.scan("--recommend")["recommendations"]["groups"])
        (directory / "missing.tftest.hcl").symlink_to("missing")
        advice = self.scan("--recommend")["recommendations"]
        self.assertFalse(advice["groups"])
        self.assertTrue(any(item["file"].endswith("missing.tftest.hcl") for item in advice["diagnostics"]))

    def test_ordering_alone_does_not_join_components(self):
        self.fixture("dev", "same")
        self.put("infra/dev/order.tf", '''resource "example_ordered" "one" {
  depends_on = [example_identity.ci]
}
''')
        self.put("infra/dev/lifecycle.tf", '''resource "example_replaced" "one" {
  lifecycle {
    replace_triggered_by = [example_identity.ci]
  }
}
''')
        advice = self.scan("--recommend")["recommendations"]
        group = advice["groups"][0]
        self.assertEqual(len(group["blocks"]), 3)
        self.assertIn("example_ordered.one", group["stays_out"])
        self.assertIn("example_replaced.one", group["stays_out"])
        self.assertTrue(any(ref["kind"] == "ordering" and ref["from"] == "example_ordered.one"
                            for ref in group["references"]))
        self.assertTrue(any(ref["kind"] == "lifecycle" and ref["from"] == "example_replaced.one"
                            for ref in group["references"]))
        self.assertTrue(any(ref["kind"] == "value" for ref in group["references"]))

    def test_nested_depends_on_is_a_value_reference(self):
        self.fixture("dev", "same")
        self.put("infra/dev/container.tf", '''resource "example_container" "web" {
  container {
    depends_on = [example_identity.ci.name]
  }
}
''')
        [group] = self.scan("--recommend")["recommendations"]["groups"]
        self.assertIn("example_container.web", {block["address"] for block in group["blocks"]})
        self.assertIn(("container.depends_on", "value"),
                      {(ref["attribute"], ref["kind"]) for ref in group["references"]})

    def test_ignore_changes_paths_are_not_dependencies(self):
        self.fixture("dev", "same", 'lifecycle { ignore_changes = [web[0].redirect_uris] }')
        [group] = self.scan("--recommend")["recommendations"]["groups"]
        self.assertFalse(any(ref["attribute"] == "lifecycle.ignore_changes" for ref in group["references"]))

    def test_dynamic_iterator_does_not_create_a_resource_edge(self):
        self.fixture("dev", "same")
        self.put("infra/dev/iterator.tf", '''resource "example_identity" "value" {}
resource "example_container" "web" {
  dynamic "container" {
    for_each = ["web"]
    iterator = example_identity
    content {
      name = example_identity.value
    }
  }
}
''')
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(advice["diagnostics"], [])
        [group] = advice["groups"]
        self.assertIn("example_container.web", group["stays_out"])

    def test_dynamic_block_references_outside_the_iterator_are_dependencies(self):
        self.fixture("dev", "same")
        self.put("infra/dev/iterator.tf", '''resource "example_container" "web" {
  dynamic "example_identity" {
    for_each = example_identity.ci.names
    content {
      dynamic "port" {
        for_each = example_identity.value.ports
        content {
          name = "${example_identity.key}-${port.value}"
          role = example_role.ci.id
        }
      }
    }
  }
}
''')
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(advice["diagnostics"], [])
        [group] = advice["groups"]
        self.assertEqual({(ref["to"], ref["attribute"]) for ref in group["references"]
                          if ref["from"] == "example_container.web"},
                         {("example_identity.ci", "dynamic.example_identity.for_each"),
                          ("example_role.ci",
                           "dynamic.example_identity.content.dynamic.port.content.role")})

    def test_replacement_trigger_crossing_module_boundary_blocks_extraction(self):
        for env in ("dev", "prod"):
            self.fixture(env, "same")
            self.put(f"infra/{env}/outside.tf", '''resource "example_outside" "triggered" {
  lifecycle {
    replace_triggered_by = [example_identity.ci]
  }
}
''')
        [comparison] = self.scan("--recommend")["recommendations"]["extractions"]
        self.assertEqual(comparison["kind"], "abstain")
        self.assertIn("replacement trigger", comparison["reason"])
        self.assertNotIn("candidate_outputs", comparison)

    def test_provider_alias_must_be_declared_and_static(self):
        self.fixture("dev", "same")
        file = self.root / "infra/dev/feature.tf"
        file.write_text(file.read_text().replace('  name = "same"',
                                                '  provider = local.west\n  name = "same"', 1))
        self.put("infra/dev/provider.tf", 'provider "local" { alias = "east" }\nlocals { west = "not a provider" }\n')
        advice = self.scan("--recommend")["recommendations"]
        self.assertFalse(advice["groups"])
        self.assertTrue(any(item.get("address") == "local.west" for item in advice["diagnostics"]))
        self.put("infra/dev/provider.tf", 'provider "local" { alias = "west" }\n')
        advice = self.scan("--recommend")["recommendations"]
        self.assertTrue(any(ref["kind"] == "provider binding" for ref in advice["groups"][0]["references"]))
        self.put("infra/dev/provider.tf", 'provider "local" { alias = var.alias }\n')
        advice = self.scan("--recommend")["recommendations"]
        self.assertFalse(advice["groups"])
        self.assertTrue(any("unsupported provider alias" in item["reason"] for item in advice["diagnostics"]))
        self.put("infra/dev/provider.tf", 'provider "local" { alias = "west" }\n')
        file.write_text(file.read_text().replace("local.west", 'local["west"]'))
        advice = self.scan("--recommend")["recommendations"]
        self.assertFalse(advice["groups"])
        self.assertTrue(any("unsupported provider binding" in item["reason"] for item in advice["diagnostics"]))

    def test_three_compatible_callers_are_one_candidate(self):
        for env in ("dev", "staging", "prod"):
            self.fixture(env, env)
        advice = self.scan("--recommend")["recommendations"]
        self.assertEqual(len(advice["extractions"]), 1)
        candidate = advice["extractions"][0]
        self.assertEqual(candidate["kind"], "review_extraction")
        self.assertEqual(set(candidate["callers"]), {"infra/dev", "infra/staging", "infra/prod"})
        self.assertEqual(len(candidate["candidate_outputs"]), 3)

    def test_incompatible_caller_is_not_merged_transitively(self):
        self.fixture("dev", "same")
        self.fixture("staging", "same")
        self.fixture("prod", "same", 'lifecycle { prevent_destroy = true }')
        advice = self.scan("--recommend")["recommendations"]
        candidates = [item for item in advice["extractions"] if item["kind"] == "review_extraction"]
        conflicts = [item for item in advice["extractions"] if item["kind"] == "abstain"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(set(candidates[0]["callers"]), {"infra/dev", "infra/staging"})
        self.assertEqual(len(conflicts), 2)
