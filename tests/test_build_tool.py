import json
import unittest

from mcp import server


class BuildToolTests(unittest.TestCase):
    def test_plan_tool_describes_digest_verification(self):
        description = server.TOOLS["plan_build"][1]["description"]
        self.assertIn("digest_content", description)
        self.assertIn("SHA-256", description)
        self.assertIn("UTF-8", description)

    def test_plan_build_returns_recipe_and_authorization_boundary(self):
        result = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "plan_build", "arguments": {"recipe_id": "rust-cli"}}})
        self.assertFalse(result["result"]["isError"])
        self.assertIn("caller_authorized_execution_required", result["result"]["content"][0]["text"])

    def test_plan_build_returns_complete_materializable_rust_recipe(self):
        recipe = next(
            row for row in json.loads((server.DATA / "build_recipes.json").read_text(encoding="utf-8"))["recipes"]
            if row["id"] == "rust-cli"
        )
        result = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "plan_build", "arguments": {"recipe_id": "rust-cli"}}})
        plan = json.loads(result["result"]["content"][0]["text"])
        self.assertFalse(result["result"]["isError"])
        self.assertEqual(plan["files"], recipe["files"])
        self.assertEqual(plan["version_requirements"], recipe["version_requirements"])
        self.assertEqual(plan["tool_routes"], recipe["tool_routes"])
        self.assertEqual(set(plan["files"]), {"Cargo.toml", "src/main.rs"})
        self.assertEqual(plan["files"]["Cargo.toml"], recipe["files"]["Cargo.toml"])
        self.assertEqual(plan["files"]["src/main.rs"], recipe["files"]["src/main.rs"])
        self.assertEqual(plan["version_requirements"]["tested"]["Cargo"], "1.100.0")
        self.assertEqual(plan["tool_routes"]["language_server"]["name"], "rust-analyzer")
        self.assertEqual(plan["execution_policy"], "caller_authorized_execution_required")

    def test_rejects_unknown_recipe(self):
        with self.assertRaisesRegex(ValueError, "unknown build recipe"):
            server.tool_plan_build({"recipe_id": "missing"})


if __name__ == "__main__":
    unittest.main()
