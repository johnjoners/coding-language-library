import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def recipe(recipe_id):
    registry = json.loads((ROOT / "data" / "build_recipes.json").read_text(encoding="utf-8"))
    return next(row for row in registry["recipes"] if row["id"] == recipe_id)


class GoApiRecipeTests(unittest.TestCase):
    def test_go_recipe_links_the_exact_inventory_and_stack_profile(self):
        inventory = json.loads((ROOT / "data" / "inventory.json").read_text(encoding="utf-8"))
        profiles = json.loads((ROOT / "data" / "suitability_profiles.json").read_text(encoding="utf-8"))
        selected = recipe("go-api")
        profile = next(row for row in profiles["stacks"] if row["id"] == "go-net-http-pgx")

        self.assertEqual(selected["language"], "Go")
        self.assertEqual(selected["language_id"], "pldb:go")
        self.assertEqual(selected["task_kind"], "api")
        self.assertEqual(selected["stack_id"], profile["id"])
        self.assertEqual(selected["language_id"], profile["language_id"])
        self.assertIn(selected["language_id"], {row["id"] for row in inventory["languages"]})

    def test_go_install_resolves_checksums_for_the_exact_readonly_test(self):
        selected = recipe("go-api")

        self.assertEqual(selected["checks"][0]["argv"], ["go", "mod", "tidy"])
        self.assertEqual(selected["checks"][1]["argv"], ["go", "test", "-mod=readonly", "./..."])

    def test_go_uses_real_http_and_postgresql_driver_boundaries(self):
        selected = recipe("go-api")
        source = selected["files"]["main_test.go"]

        self.assertIn("httptest.NewServer", source)
        self.assertIn("http.Get", source)
        self.assertIn("pgxpool.New", source)
        self.assertIn('QueryRow(ctx, "SELECT 1")', source)
        self.assertNotIn("sqlmock", source)
        for check in selected["checks"]:
            self.assertIn("offline", check["purpose"].lower())
            self.assertIn("network", check["purpose"].lower())


class JavaApiRecipeTests(unittest.TestCase):
    def test_java_recipe_links_the_exact_inventory_and_stack_profile(self):
        inventory = json.loads((ROOT / "data" / "inventory.json").read_text(encoding="utf-8"))
        profiles = json.loads((ROOT / "data" / "suitability_profiles.json").read_text(encoding="utf-8"))
        selected = recipe("java-api")
        profile = next(row for row in profiles["stacks"] if row["id"] == "java-spring-boot-pgjdbc")

        self.assertEqual(selected["language"], "Java")
        self.assertEqual(selected["language_id"], "wikidata:Q251")
        self.assertEqual(selected["task_kind"], "api")
        self.assertEqual(selected["stack_id"], profile["id"])
        self.assertEqual(selected["language_id"], profile["language_id"])
        self.assertIn(selected["language_id"], {row["id"] for row in inventory["languages"]})

    def test_java_install_resolves_the_actual_offline_test_lifecycle(self):
        selected = recipe("java-api")

        self.assertEqual(selected["checks"][0]["argv"], ["mvn", "--batch-mode", "test"])
        self.assertEqual(selected["checks"][1]["argv"], ["mvn", "--batch-mode", "--offline", "test"])

    def test_java_uses_real_http_and_postgresql_driver_boundaries(self):
        selected = recipe("java-api")
        source = selected["files"]["src/test/java/dev/recipe/api/ApiApplicationTests.java"]

        self.assertIn("WebEnvironment.RANDOM_PORT", source)
        self.assertIn("TestRestTemplate", source)
        self.assertIn("DriverManager.getConnection", source)
        self.assertIn('executeQuery("SELECT 1")', source)
        self.assertNotIn("MockMvc", source)
        self.assertNotIn("H2", selected["files"]["pom.xml"])
        for check in selected["checks"]:
            self.assertIn("offline", check["purpose"].lower())
            self.assertIn("network", check["purpose"].lower())


if __name__ == "__main__":
    unittest.main()
