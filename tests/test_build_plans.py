import hashlib
import json
import unittest

from mcp.build_plans import plan_build


class BuildPlanTests(unittest.TestCase):
    def test_returns_versioned_commands_without_executing_them(self):
        recipes = {"schema_version": 1, "recipes": [{
            "id": "rust-cli", "language": "Rust", "task_kind": "cli",
            "source_urls": ["https://doc.rust-lang.org/cargo/commands/cargo-test.html"],
            "checks": [{"id": "unit", "argv": ["cargo", "test", "--locked"]}],
            "files": {"Cargo.toml": "[package]\n", "src/main.rs": "fn main() {}\n"},
            "version_requirements": {"tested": {"Cargo": "1.100.0"}},
        }]}
        plan = plan_build("rust-cli", recipes)
        self.assertEqual(plan["execution_policy"], "caller_authorized_execution_required")
        self.assertEqual(plan["checks"], [{"id": "unit", "argv": ["cargo", "test", "--locked"]}])
        self.assertIn("digest", plan)
        self.assertTrue(plan["source_urls"])
        self.assertEqual(plan["files"], recipes["recipes"][0]["files"])
        self.assertEqual(plan["version_requirements"], recipes["recipes"][0]["version_requirements"])
        self.assertNotIn("tool_routes", plan)

    def test_digest_content_contains_full_recipe_and_verifies_hash(self):
        recipe = {
            "id": "test", "language": "Python", "language_id": "python",
            "description": "A café recipe", "task_kind": "api", "checks": [],
            "files": {}, "version_requirements": {}, "source_urls": [],
            "future_field": {"nested": ["value"]},
        }
        plan = plan_build("test", {"recipes": [recipe]})
        content = plan["digest_content"]
        self.assertEqual(json.loads(content), recipe)
        self.assertEqual(plan["digest"], "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest())
        self.assertEqual(content, json.dumps(recipe, sort_keys=True))

    def test_missing_field_error_does_not_echo_unbounded_id(self):
        recipe_id = "x" * 10000
        with self.assertRaises(ValueError) as raised:
            plan_build(recipe_id, {"recipes": [{"id": recipe_id}]})
        self.assertIn("language", str(raised.exception))
        self.assertLess(len(str(raised.exception)), 160)

    def test_invalid_recipe_ids_are_rejected_even_if_registry_matches(self):
        recipe = {"language": "Python", "task_kind": "api", "checks": [], "files": {},
                  "version_requirements": {}, "source_urls": []}
        for recipe_id in (None, "", 0, False, [], {}):
            with self.subTest(recipe_id=recipe_id):
                with self.assertRaisesRegex(ValueError, "recipe.*string"):
                    plan_build(recipe_id, {"recipes": [{**recipe, "id": recipe_id}]})

    def test_duplicate_recipe_ids_are_rejected_with_bounded_error(self):
        recipe_id = "x" * 10000
        recipe = {"id": recipe_id, "language": "Python", "task_kind": "api", "checks": [],
                  "files": {}, "version_requirements": {}, "source_urls": []}
        with self.assertRaisesRegex(ValueError, "duplicate") as raised:
            plan_build(recipe_id, {"recipes": [recipe, dict(recipe)]})
        self.assertLess(len(str(raised.exception)), 160)

    def test_rejects_malformed_registry_and_recipe_entries(self):
        valid_recipe = {
            "id": "rust-cli", "language": "Rust", "task_kind": "cli",
            "source_urls": ["https://doc.rust-lang.org/cargo/commands/cargo-test.html"],
            "checks": [{"id": "unit", "argv": ["cargo", "test", "--locked"]}],
            "files": {"Cargo.toml": "[package]\n"},
            "version_requirements": {"tested": {"Cargo": "1.100.0"}},
        }
        cases = [
            ({"recipes": [None, "rust-cli"]}, "unknown build recipe"),
            ({"recipes": {}}, "recipes"),
            ({"recipes": [{"id": "rust-cli"}]}, "language"),
        ]
        for registry, field in cases:
            with self.subTest(registry=registry):
                with self.assertRaisesRegex(ValueError, field) as raised:
                    plan_build("rust-cli", registry)
                self.assertLess(len(str(raised.exception)), 160)
        self.assertEqual(plan_build("rust-cli", {"recipes": [None, valid_recipe]})["language"], "Rust")


if __name__ == "__main__":
    unittest.main()
