import hashlib
import json
import unittest
from unittest.mock import patch

from mcp import server
from mcp.build_plans import plan_build


RECIPES = {"schema_version": 1, "recipes": [
    {"id": "go-api", "stack_id": "go-net-http-pgx", "language": "Go", "task_kind": "api",
     "checks": [], "files": {}, "version_requirements": {}, "source_urls": []},
    {"id": "unrelated", "stack_id": "some-other-stack", "language": "Go", "task_kind": "api",
     "checks": [], "files": {}, "version_requirements": {}, "source_urls": []},
]}


class RecommendationRecipeLinkTests(unittest.TestCase):
    def test_plan_schema_enumerates_new_recipe_ids(self):
        ids = server.TOOLS["plan_build"][1]["inputSchema"]["properties"]["recipe_id"]["enum"]
        self.assertIn("go-api", ids)
        self.assertIn("java-api", ids)

    def test_recommendation_exposes_only_exact_stack_recipe_reference(self):
        with patch.object(server, "load_build_recipes", return_value=RECIPES):
            rows = json.loads(server.tool_recommend_stack({"task_profile": {"task": "API"}, "limit": 20}))["recommendations"]
        go = next(row for row in rows if row["candidate"]["stack_id"] == "go-net-http-pgx")
        plan = plan_build("go-api", RECIPES)
        self.assertEqual(go["recipe_references"], [{"recipe_id": "go-api", "digest": plan["digest"]}])
        self.assertTrue(all(not row["recipe_references"] for row in rows if row is not go))

    def test_comparison_exposes_the_same_reference(self):
        with patch.object(server, "load_build_recipes", return_value=RECIPES):
            rows = json.loads(server.tool_compare_candidates({"candidate_ids": ["go-net-http-pgx"], "task_profile": {"task": "API"}}))["comparisons"]
        self.assertEqual(rows[0]["recipe_references"][0]["recipe_id"], "go-api")

    def test_build_plan_discloses_exact_stack_identity(self):
        result = plan_build("go-api", RECIPES)
        self.assertEqual(result["stack_id"], "go-net-http-pgx")
        self.assertEqual(result["digest"], "sha256:" + hashlib.sha256(result["digest_content"].encode()).hexdigest())


if __name__ == "__main__":
    unittest.main()
