import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def load_module():
    from scripts import measure_recipes

    return measure_recipes


class RecipeDigestTests(unittest.TestCase):
    def test_digest_uses_canonical_build_plan_serialization(self):
        recipe = {"id": "example", "description": "A café", "nested": {"b": 2, "a": 1}}
        expected = "sha256:7650bed33358db40123674275892f9d580205096b3204766ab6e2d251b56e0f4"

        self.assertEqual(load_module().recipe_digest(recipe), expected)


class MaterializeRecipeTests(unittest.TestCase):
    def test_materializes_exact_files_in_a_disposable_directory(self):
        import tempfile

        recipe = {"files": {"one.txt": "first\n", "nested/two.txt": "second\n"}}
        with tempfile.TemporaryDirectory() as directory:
            load_module().materialize_recipe(recipe, Path(directory))

            self.assertEqual((Path(directory) / "one.txt").read_bytes(), b"first\n")
            self.assertEqual((Path(directory) / "nested/two.txt").read_bytes(), b"second\n")

    def test_rejects_files_outside_the_disposable_directory(self):
        import tempfile

        for relative in ("../escape", "/absolute", "nested/../../escape"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                with self.assertRaisesRegex(ValueError, "unsafe recipe path"):
                    load_module().materialize_recipe({"files": {relative: "bad\n"}}, Path(directory))


class RegistryValidationTests(unittest.TestCase):
    def test_rejects_browser_build_memory_conflation(self):
        measurement = {
            "recipe_id": "typescript-web", "recipe_digest": "sha256:" + "a" * 64,
            "measurement_status": "measured", "environment": {"architecture": "linux/arm64"},
            "workloads": [{"id": "build", "process_scope": "browser",
                           "metrics": [{"name": "observed_peak_rss", "value": 10, "unit": "bytes", "scope_note": "test", "repeat_values": [10]}]}],
        }

        self.assertTrue(load_module().validate_registry({"schema_version": 1, "measurements": [measurement]}))

    def test_accepts_completed_measurement_with_scoped_metrics(self):
        measurement = {
            "recipe_id": "python-api",
            "recipe_digest": "sha256:" + "a" * 64,
            "measurement_status": "measured",
            "environment": {"architecture": "linux/arm64"},
            "workloads": [{"id": "test", "process_scope": "test_process_tree",
                           "metrics": [{"name": "observed_peak_rss", "value": 10, "unit": "bytes", "scope_note": "test", "repeat_values": [10]}]}],
        }

        self.assertEqual(load_module().validate_registry({"schema_version": 1, "measurements": [measurement]}), [])

    def test_rejects_test_tree_label_on_browser_render(self):
        measurement = {
            "recipe_id": "typescript-web", "recipe_digest": "sha256:" + "a" * 64,
            "measurement_status": "measured", "environment": {"architecture": "linux/arm64"},
            "workloads": [{"id": "browser_render", "process_scope": "test_process_tree", "metrics": [{"name": "sampled_rss", "value": 10, "unit": "bytes", "scope_note": "test", "repeat_values": [10]}]}],
        }
        self.assertTrue(load_module().validate_registry({"schema_version": 1, "measurements": [measurement]}))

    def test_rejects_nonpositive_or_unitless_memory_values(self):
        measurement = {
            "recipe_id": "python-api", "recipe_digest": "sha256:" + "a" * 64,
            "measurement_status": "measured", "environment": {"architecture": "linux/arm64"},
            "workloads": [{"id": "test", "process_scope": "test_process_tree",
                           "metrics": [{"name": "observed_peak_rss", "value": -1, "unit": "MiB"}]}],
        }

        self.assertIn("workloads[0].metrics[0]", load_module().validate_registry({"schema_version": 1, "measurements": [measurement]})[0])


class CommittedMeasurementTests(unittest.TestCase):
    def test_completed_runs_join_to_exact_recipe_digests(self):
        registry = json.loads((ROOT / "data" / "recipe_measurements.json").read_text(encoding="utf-8"))
        recipes = json.loads((ROOT / "data" / "build_recipes.json").read_text(encoding="utf-8"))["recipes"]

        self.assertEqual(load_module().validate_registry(registry), [])
        for measurement in registry["measurements"]:
            with self.subTest(recipe=measurement["recipe_id"]):
                recipe = next(item for item in recipes if item["id"] == measurement["recipe_id"])
                from mcp.build_plans import plan_build
                self.assertEqual(measurement["recipe_digest"], plan_build(recipe["id"], {"recipes": recipes})["digest"])
                self.assertEqual(measurement["recipe_digest"], load_module().recipe_digest(recipe))
                self.assertEqual(measurement["measurement_status"], "measured")

    def test_every_measurement_has_environment_workload_and_native_provenance(self):
        registry = json.loads((ROOT / "data" / "recipe_measurements.json").read_text(encoding="utf-8"))
        for measurement in registry["measurements"]:
            with self.subTest(recipe=measurement["recipe_id"]):
                self.assertTrue(measurement["environment"]["image"]["digest"].startswith("sha256:"))
                self.assertTrue(measurement["environment"]["memory_limit_bytes"] > 0)
                self.assertTrue(measurement["native_dependencies"]["provenance_command"])
                self.assertTrue(measurement["limitations"])
                self.assertTrue(measurement["repeatability"]["command"])
                for workload in measurement["workloads"]:
                    self.assertTrue(workload["command"])
                    self.assertTrue(workload["assertion"])
                    self.assertTrue(workload["method"])
    def test_separates_actual_toolchains_from_recipe_tested_versions_and_pins(self):
        registry = json.loads((ROOT / "data" / "recipe_measurements.json").read_text(encoding="utf-8"))
        recipes = json.loads((ROOT / "data" / "build_recipes.json").read_text(encoding="utf-8"))["recipes"]
        for measurement in registry["measurements"]:
            with self.subTest(recipe=measurement["recipe_id"]):
                recipe = next(item for item in recipes if item["id"] == measurement["recipe_id"])
                tested = recipe["version_requirements"]["tested"]
                for name, version in measurement["toolchain_versions"].items():
                    if name == "Chromium":
                        continue
                    self.assertEqual(version["recipe_tested"], tested.get(name))
                    self.assertEqual(version["exact_recipe_toolchain"], version["actual"] == tested.get(name))
                for name, pin in measurement["dependency_pins"]["exact"].items():
                    self.assertEqual(measurement["toolchain_versions"][name]["actual"], pin)
                if measurement["recipe_id"] == "python-api":
                    import re
                    pins = dict(re.findall(r'^  "([a-z0-9]+)==([^"]+)",$', recipe["files"]["pyproject.toml"], re.MULTILINE))
                    self.assertEqual(measurement["dependency_pins"]["exact"], pins)
                elif measurement["recipe_id"] == "typescript-web":
                    pins = json.loads(recipe["files"]["package.json"])["devDependencies"]
                    self.assertEqual(measurement["dependency_pins"]["exact"], {"TypeScript": pins["typescript"], "Vite": pins["vite"], "Vitest": pins["vitest"]})
                else:
                    self.assertEqual(measurement["dependency_pins"]["exact"], {})
                self.assertEqual(measurement["dependency_pins"]["source"], "recipe manifest")
                self.assertFalse(measurement["dependency_pins"]["transitive_versions_frozen_by_measurement"])
                self.assertNotEqual(measurement["toolchain_versions"]["Python" if measurement["recipe_id"] == "python-api" else "Node.js" if measurement["recipe_id"] == "typescript-web" else "rustc"]["actual"], tested["Python" if measurement["recipe_id"] == "python-api" else "Node.js" if measurement["recipe_id"] == "typescript-web" else "rustc"])


class RegistryValidationTests(unittest.TestCase):
    def test_rejects_false_exact_toolchain_claim(self):
        measurement = {
            "recipe_id": "python-api", "recipe_digest": "sha256:" + "a" * 64,
            "measurement_status": "measured", "environment": {"architecture": "linux/arm64"},
            "toolchain_versions": {"Python": {"actual": "3.11.18", "recipe_tested": "3.11.16", "exact_recipe_toolchain": True}},
            "workloads": [{"id": "test", "process_scope": "test_process_tree", "metrics": [{"name": "observed_peak_rss", "value": 10, "unit": "bytes", "scope_note": "test", "repeat_values": [10]}]}],
        }
        errors = load_module().validate_registry({"schema_version": 1, "measurements": [measurement]})
        self.assertIn("toolchain_versions.Python.exact_recipe_toolchain", errors[0])


class MeasurementRecordTests(unittest.TestCase):
    def test_merges_only_successful_repeats_and_preserves_workload_scope(self):
        recipe = next(recipe for recipe in json.loads((ROOT / "data" / "build_recipes.json").read_text(encoding="utf-8"))["recipes"] if recipe["id"] == "rust-cli")
        logs = ["cold_build_peak_rss_bytes=100\npeak_process_count=2\ntest_max_rss_bytes=10\napplication_max_rss_bytes=20", "cold_build_peak_rss_bytes=110\npeak_process_count=2\ntest_max_rss_bytes=11\napplication_max_rss_bytes=22"]
        record = load_module().build_measurement(recipe, logs, ("rust:1.100-bookworm", "sha256:" + "a" * 64))

        self.assertEqual(record["recipe_digest"], load_module().recipe_digest(recipe))
        workloads = {workload["id"]: workload for workload in record["workloads"]}
        self.assertEqual(workloads["application"]["metrics"][0]["repeat_values"], [20, 22])
        self.assertEqual(workloads["application"]["process_scope"], "compiled_cli_process")
        self.assertNotIn("cargo_run", workloads)


class RunMeasurementTests(unittest.TestCase):
    def test_main_does_not_write_output_when_a_recipe_fails(self):
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory) / "scratch"
            output = Path(directory) / "registry.json"
            with patch.object(load_module(), "run_measurement", side_effect=RuntimeError("container failed")):
                with self.assertRaisesRegex(RuntimeError, "container failed"):
                    load_module().main(["--scratch", str(scratch), "--output", str(output), "--repeat", "1"])
            self.assertFalse(output.exists())

    def test_docker_failure_does_not_create_a_completed_log(self):
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory, patch("subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stdout = "failed"
            run.return_value.stderr = "container error"
            with self.assertRaisesRegex(RuntimeError, "container error"):
                load_module().run_measurement("rust-cli", Path(directory))


if __name__ == "__main__":
    unittest.main()
