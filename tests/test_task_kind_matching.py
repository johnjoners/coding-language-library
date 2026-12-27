import json
import unittest
from pathlib import Path

from mcp.task_matching import recommend_stack, TASK_KINDS

ROOT = Path(__file__).resolve().parents[1]


PROFILES = {
    "schema_version": 1,
    "stacks": [
        {"id": "api", "language_id": "python", "language_name": "Python", "task_kinds": ["api"]},
        {"id": "cli", "language_id": "rust", "language_name": "Rust", "task_kinds": ["cli"]},
        {"id": "unknown", "language_id": "other", "language_name": "Other"},
    ],
}


class TaskKindMatchingTests(unittest.TestCase):
    def test_batch_is_accepted_by_schema_and_runtime(self):
        schema = json.loads((ROOT / "data/task_profile.schema.json").read_text())
        self.assertIn("batch", schema["properties"]["task_kind"]["enum"])
        self.assertEqual(set(schema["properties"]["task_kind"]["enum"]), TASK_KINDS)
        profiles = {"schema_version": 1, "stacks": [
            {"id": "batch", "language_id": "python", "language_name": "Python", "task_kinds": ["batch"]}
        ]}
        rows = recommend_stack({"task": "Process a CSV", "task_kind": "batch"}, profiles)
        self.assertIn("task_kind=batch", rows[0]["hard_constraints"]["passed"])

    def test_cli_excludes_known_api_but_keeps_unknown(self):
        rows = recommend_stack({"task": "Build a CLI", "task_kind": "cli"}, PROFILES)
        self.assertEqual([row["candidate"]["stack_id"] for row in rows], ["cli", "unknown"])
        self.assertIn("task_kind=cli", rows[0]["hard_constraints"]["passed"])
        self.assertIn("task_kind=cli", rows[1]["hard_constraints"]["unknown"])

    def test_rejects_unrecognized_task_kind(self):
        with self.assertRaisesRegex(ValueError, "task_kind"):
            recommend_stack({"task": "Build something", "task_kind": "typo"}, PROFILES)

    def test_rejects_non_string_task_kinds(self):
        for task_kind in ([], {}, None, ["cli"]):
            with self.subTest(task_kind=task_kind):
                with self.assertRaisesRegex(ValueError, "task_kind"):
                    recommend_stack({"task": "Build something", "task_kind": task_kind}, PROFILES)

    def test_rejects_malformed_recorded_task_kinds(self):
        profiles = {"schema_version": 1, "stacks": [{**PROFILES["stacks"][0], "task_kinds": "cli"}]}
        with self.assertRaisesRegex(ValueError, "task_kinds"):
            recommend_stack({"task": "Build something", "task_kind": "cli"}, profiles)


if __name__ == "__main__":
    unittest.main()
