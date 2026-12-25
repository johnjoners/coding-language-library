import json
import unittest
from unittest.mock import patch

from mcp import server
from mcp.build_plans import plan_build


MEASUREMENTS = {"schema_version": 1, "measurements": [{
    "recipe_id": "rust-cli", "recipe_digest": None, "measurement_status": "measured",
    "environment": {"architecture": "linux/arm64"},
    "toolchain_versions": {}, "limitations": [],
    "version_scope": "Not a compatibility claim.",
    "workloads": [{"id": "application", "process_scope": "compiled_cli_process",
                   "metrics": [{"name": "observed_max_rss", "value": 1564672, "unit": "bytes",
                                "repeat_values": [1564672, 1564672]}]}],
}]}


class PlanMeasurementTests(unittest.TestCase):
    def setUp(self):
        self.registry = server.load_build_recipes()
        MEASUREMENTS["measurements"][0]["recipe_digest"] = plan_build("rust-cli", self.registry)["digest"]

    def test_plan_returns_scoped_memory_evidence_for_the_exact_recipe_digest(self):
        with patch.object(server, "load_recipe_measurements", return_value=MEASUREMENTS):
            plan = json.loads(server.tool_plan_build({"recipe_id": "rust-cli"}))
        reference = plan["measurement_references"][0]
        self.assertEqual(reference["recipe_digest"], plan["digest"])
        self.assertEqual(reference["workloads"][0]["metrics"][0]["value"], 1564672)
        self.assertEqual(reference["measurement_status"], "measured")
        self.assertIn("not", reference["version_scope"].lower())
        self.assertNotIn("native_dependencies", reference)
        self.assertNotIn("repeatability", reference)

    def test_plan_omits_measurement_when_digest_drifted(self):
        drifted = json.loads(json.dumps(MEASUREMENTS))
        drifted["measurements"][0]["recipe_digest"] = "sha256:" + "0" * 64
        with patch.object(server, "load_recipe_measurements", return_value=MEASUREMENTS) as loader, \
             patch.object(server, "load_build_recipes", return_value=self.registry):
            loader.return_value = drifted
            plan = json.loads(server.tool_plan_build({"recipe_id": "rust-cli"}))
        self.assertEqual(plan["measurement_references"], [])

    def test_stale_measurement_is_reported_in_the_plan(self):
        stale = json.loads(json.dumps(MEASUREMENTS))
        stale["measurements"][0]["recipe_digest"] = "sha256:wrong"
        with patch.object(server, "load_recipe_measurements", return_value=stale):
            plan = json.loads(server.tool_plan_build({"recipe_id": "rust-cli"}))
        self.assertEqual(plan["measurement_references"], [])
        self.assertIn("digest", plan["stale_measurement_note"])


if __name__ == "__main__":
    unittest.main()
