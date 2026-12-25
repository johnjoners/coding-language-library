"""Evaluation set for task matching: jobs, acceptable choices, and expected explanations."""

import json
import unittest
from pathlib import Path

from mcp.task_matching import compare_candidates, get_suitability_evidence, recommend_stack

ROOT = Path(__file__).resolve().parents[1]
PROFILES = json.loads((ROOT / "data/suitability_profiles.json").read_text(encoding="utf-8"))

WEBHOOK_SERVICE = {
    "task": "Build a webhook-processing service",
    "task_kind": "api",
    "existing_project": {"languages": [], "frameworks": []},
    "target": {"platform": "linux", "deployment": "container"},
    "requirements": {"required_integrations": ["HTTP", "PostgreSQL"]},
    "priorities": ["delivery_speed"],
    "team_experience": [],
    "unknowns": ["expected_request_volume"],
}

INCUMBENT_JAVA = {
    **WEBHOOK_SERVICE,
    "task": "Extend a Java order service with a webhook endpoint",
    "existing_project": {"languages": ["Java"], "frameworks": ["Spring Boot"]},
}

INCUMBENT_GO = {
    **WEBHOOK_SERVICE,
    "task": "Extend a Go order service with a webhook endpoint",
    "existing_project": {"languages": ["Go"], "frameworks": ["net/http"]},
}

DISQUALIFIED_MEMORY = {
    **WEBHOOK_SERVICE,
    "requirements": {"required_integrations": ["HTTP"], "memory_limit_mb": 64},
}


class TaskMatchingEvaluationTests(unittest.TestCase):
    def test_original_api_exemplars_are_scoped_and_rejected_for_cli(self):
        ids = ["python-fastapi-psycopg", "go-net-http-pgx", "typescript-node-http-pg",
               "rust-axum-sqlx", "java-spring-boot-pgjdbc"]
        api = compare_candidates(ids, {"task": "HTTP endpoint", "task_kind": "api"}, PROFILES)
        cli = compare_candidates(ids, {"task": "Command line tool", "task_kind": "cli"}, PROFILES)
        self.assertTrue(all("task_kind=api" in row["hard_constraints"]["passed"] for row in api))
        self.assertTrue(all("task_kind=cli" in row["hard_constraints"]["failed"] for row in cli))
        self.assertTrue(all(any("exemplar" in reason.lower() for reason in row["reasons"]) for row in cli))

    def test_exemplar_kinds_select_distinct_candidates(self):
        expected = {"cli": "rust-clap-cli", "batch": "python-pandas-batch", "web": "typescript-vite-static"}
        for kind, candidate in expected.items():
            with self.subTest(kind=kind):
                task = {"task": "Build an exemplar", "task_kind": kind}
                rows = recommend_stack(task, PROFILES, limit=20)
                self.assertEqual([row["candidate"]["stack_id"] for row in rows], [candidate])
                self.assertIn(f"task_kind={kind}", rows[0]["hard_constraints"]["passed"])
                self.assertTrue(any("exemplar" in reason.lower() for reason in rows[0]["reasons"]))
                other = compare_candidates([candidate], {**task, "task_kind": "api"}, PROFILES)[0]
                self.assertIn("task_kind=api", other["hard_constraints"]["failed"])

    def test_api_platform_claims_show_documented_scope_without_promoting_conditions(self):
        for stack in PROFILES["stacks"][:5]:
            with self.subTest(stack=stack["id"]):
                for key in ("platform.linux", "deployment.container"):
                    claim = stack["capabilities"][key]
                    self.assertIn(claim["status"], {"supported", "supported_with_conditions"})
                    self.assertTrue(claim["evidence"])
                    if claim["status"] == "supported_with_conditions":
                        self.assertTrue(claim["conditions"])

    def test_linux_and_container_pass_only_for_stacks_exercised_in_a_linux_container(self):
        task = {"task": "HTTP endpoint", "task_kind": "api", "target": {"platform": "linux", "deployment": "container"}}
        rows = {row["candidate"]["stack_id"]: row["hard_constraints"] for row in recommend_stack(task, PROFILES, limit=20)}
        for stack_id in ("go-net-http-pgx", "java-spring-boot-pgjdbc"):
            with self.subTest(stack=stack_id):
                self.assertIn("target.platform=linux", rows[stack_id]["passed"])
                self.assertIn("target.deployment=container", rows[stack_id]["passed"])
        for stack_id in ("python-fastapi-psycopg", "typescript-node-http-pg", "rust-axum-sqlx"):
            with self.subTest(stack=stack_id):
                self.assertIn("target.platform=linux", rows[stack_id]["unknown"])
                self.assertIn("target.deployment=container", rows[stack_id]["unknown"])

    def test_measured_platform_claims_cite_the_recipe_that_was_run(self):
        recipes = json.loads((ROOT / "data" / "build_recipes.json").read_text(encoding="utf-8"))["recipes"]
        by_id = {recipe["id"]: recipe for recipe in recipes}
        for stack_id, recipe_id in (("go-net-http-pgx", "go-api"), ("java-spring-boot-pgjdbc", "java-api")):
            stack = next(row for row in PROFILES["stacks"] if row["id"] == stack_id)
            recipe = by_id[recipe_id]
            with self.subTest(stack=stack_id):
                self.assertEqual(recipe["stack_id"], stack_id)
                self.assertEqual(recipe["task_kind"], "api")
                self.assertIn("linux", recipe["version_requirements"]["compatibility_scope"].lower())
                for key in ("platform.linux", "deployment.container"):
                    claim = stack["capabilities"][key]
                    self.assertEqual(claim["status"], "supported")
                    self.assertIn(recipe_id, claim["evidence"][0]["applies_to"])

    def test_webhook_service_keeps_all_stacks_and_exposes_unmeasured_constraints(self):
        """All curated API stacks stay eligible; nothing is guessed as passed."""
        result = recommend_stack(WEBHOOK_SERVICE, PROFILES, limit=20)
        self.assertEqual(len(result), 5)
        for row in result:
            self.assertEqual(row["hard_constraints"]["failed"], [])
            self.assertNotIn("integration.http", row["hard_constraints"]["failed"])
            self.assertIn("integration.postgresql", row["hard_constraints"]["unknown"],
                          "conditional PostgreSQL support must stay unknown until its conditions are checked")
            if row["candidate"]["stack_id"] in {"go-net-http-pgx", "java-spring-boot-pgjdbc"}:
                # These two ran in a Linux container; a pass there is measured, not documented.
                self.assertIn("target.platform=linux", row["hard_constraints"]["passed"])
                self.assertIn("target.deployment=container", row["hard_constraints"]["passed"])
                self.assertEqual(row["verification_status"], "environment_checked")
            else:
                self.assertIn("target.platform=linux", row["hard_constraints"]["unknown"])
                self.assertIn("target.deployment=container", row["hard_constraints"]["unknown"])
                self.assertEqual(row["verification_status"], "source_documented")
            self.assertEqual(row["open_questions"], ["expected_request_volume"])
            self.assertTrue(row["tradeoffs"], "each stack must state a tradeoff")
            self.assertTrue(row["next_validation"], "each stack must state a validation step")

    def test_memory_limit_stays_unknown_when_no_profile_measures_it(self):
        result = recommend_stack(DISQUALIFIED_MEMORY, PROFILES, limit=20)
        self.assertEqual(len(result), 5)
        for row in result:
            self.assertTrue(any(value.startswith("requirements.memory_limit_mb")
                                for value in row["hard_constraints"]["unknown"]))

    def test_incumbent_java_project_ranks_the_java_stack_first(self):
        result = recommend_stack(INCUMBENT_JAVA, PROFILES, limit=5)
        self.assertEqual(result[0]["candidate"]["stack_id"], "java-spring-boot-pgjdbc")
        self.assertTrue(any("existing project language" in reason for reason in result[0]["reasons"]))
        self.assertTrue(any("framework already used" in reason for reason in result[0]["reasons"]))
        self.assertGreater(result[0]["rank_score"], result[1]["rank_score"])

    def test_incumbent_go_project_ranks_the_go_stack_first(self):
        result = recommend_stack(INCUMBENT_GO, PROFILES, limit=5)
        self.assertEqual(result[0]["candidate"]["stack_id"], "go-net-http-pgx")
        self.assertGreater(result[0]["rank_score"], result[1]["rank_score"])

    def test_unevidenced_priority_is_reported_not_scored(self):
        result = recommend_stack(WEBHOOK_SERVICE, PROFILES, limit=5)
        for row in result:
            self.assertEqual(row["rank_score"], 0)
            self.assertTrue(any("No profile evidence ranks these priorities" in reason
                                for reason in row["reasons"]))

    def test_duplicated_or_missing_candidates_fail_closed(self):
        with self.assertRaises(ValueError):
            compare_candidates(["go-net-http-pgx", "go-net-http-pgx"], WEBHOOK_SERVICE, PROFILES)
        with self.assertRaises(ValueError):
            compare_candidates(["no-such-stack"], WEBHOOK_SERVICE, PROFILES)

    def test_evidence_lookup_returns_https_sources_for_every_claim_with_evidence(self):
        for stack in PROFILES["stacks"]:
            result = get_suitability_evidence(stack["language_id"], None, PROFILES)
            self.assertTrue(result["claims"])
            for claim in result["claims"]:
                for source in claim.get("evidence", []):
                    self.assertTrue(source["source_url"].startswith("https://"))
                    self.assertTrue(source["checked_at"])
                    self.assertTrue(source["applies_to"])


if __name__ == "__main__":
    unittest.main()