import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import unittest
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "data" / "build_recipes.json"
EXPECTED_IDS = {"python-api", "typescript-web", "rust-cli", "go-api", "java-api"}
REQUIRED_RECIPE_FIELDS = {
    "id",
    "language",
    "language_id",
    "task_kind",
    "description",
    "version_requirements",
    "source_urls",
    "files",
    "checks",
    "tool_routes",
}


def load_registry():
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


class BuildRecipeRegistryTests(unittest.TestCase):
    def test_exact_recipe_identities_and_required_fields(self):
        registry = load_registry()
        self.assertEqual(registry["schema_version"], 1)
        self.assertEqual(set(registry), {"schema_version", "recipes"})
        self.assertEqual({recipe["id"] for recipe in registry["recipes"]}, EXPECTED_IDS)
        self.assertEqual(len(registry["recipes"]), 5)
        for recipe in registry["recipes"]:
            self.assertTrue(REQUIRED_RECIPE_FIELDS <= set(recipe))

    def test_languages_join_to_the_canonical_inventory(self):
        inventory = json.loads((ROOT / "data" / "inventory.json").read_text(encoding="utf-8"))
        languages = {row["id"]: row["name"] for row in inventory["languages"]}
        expected = {
            "python-api": "Python",
            "typescript-web": "TypeScript",
            "rust-cli": "Rust",
            "go-api": "Go",
            "java-api": "Java",
        }
        for recipe in load_registry()["recipes"]:
            self.assertIn(recipe["language_id"], languages)
            self.assertEqual(recipe["language"], expected[recipe["id"]])
            self.assertEqual(languages[recipe["language_id"]], recipe["language"])
            self.assertTrue(recipe["description"])

    def test_files_form_complete_projects_at_safe_relative_paths(self):
        expected_files = {
            "python-api": {"pyproject.toml", "app/main.py", "tests/test_main.py"},
            "typescript-web": {
                "package.json", "tsconfig.json", "index.html",
                "src/main.ts", "src/message.ts", "src/message.test.ts",
            },
            "rust-cli": {"Cargo.toml", "src/main.rs"},
            "go-api": {"go.mod", "main.go", "main_test.go"},
            "java-api": {
                "pom.xml", "src/main/java/dev/recipe/api/ApiApplication.java",
                "src/main/java/dev/recipe/api/HealthController.java",
                "src/test/java/dev/recipe/api/ApiApplicationTests.java",
            },
        }
        for recipe in load_registry()["recipes"]:
            self.assertEqual(set(recipe["files"]), expected_files[recipe["id"]])
            for filename, text in recipe["files"].items():
                path = PurePosixPath(filename)
                self.assertFalse(path.is_absolute())
                self.assertNotIn("..", path.parts)
                self.assertIsInstance(text, str)
                self.assertTrue(text.endswith("\n"))

    def test_checks_have_stable_commands_and_explicit_execution_requirements(self):
        expected_checks = {
            "python-api": ["install", "test"],
            "typescript-web": ["install", "typecheck", "test", "build"],
            "rust-cli": ["build", "test", "run"],
            "go-api": ["install", "test"],
            "java-api": ["install", "test"],
        }
        for recipe in load_registry()["recipes"]:
            self.assertEqual([check["id"] for check in recipe["checks"]], expected_checks[recipe["id"]])
            for check in recipe["checks"]:
                self.assertEqual(set(check), {
                    "id", "argv", "purpose", "network", "prerequisites",
                })
                self.assertIsInstance(check["argv"], list)
                self.assertTrue(all(isinstance(arg, str) and arg for arg in check["argv"]))
                self.assertNotIn(check["argv"][0], {"sh", "bash", "zsh"})
                self.assertIsInstance(check["network"], bool)
                self.assertIsInstance(check["prerequisites"], list)
                self.assertTrue(check["prerequisites"])
                self.assertTrue(check["purpose"])

    def test_version_requirements_are_exact_and_scoped_to_validation(self):
        expected = {
            "python-api": {
                "Python": "3.11.16",
                "uv": "0.11.28",
                "fastapi": "0.168.1",
                "httpx2": "2.18.1",
                "pytest": "9.2.0",
            },
            "typescript-web": {
                "Node.js": "26.8.1",
                "npm": "11.19.0",
                "TypeScript": "7.0.2",
                "Vite": "8.4.4",
                "Vitest": "5.1.2",
            },
            "rust-cli": {"Cargo": "1.100.0", "rustc": "1.100.0", "rust-version": ">=1.85"},
            "go-api": {"Go": "1.27.5", "pgx": "v5.13.0"},
            "java-api": {
                "Java": "Temurin 21.0.13.1+2", "Maven": "3.9.16",
                "Spring Boot": "3.5.16", "pgJDBC": "42.7.15",
            },
        }
        for recipe in load_registry()["recipes"]:
            requirements = recipe["version_requirements"]
            self.assertEqual(set(requirements), {"tested", "compatibility_scope"})
            self.assertEqual(requirements["tested"], expected[recipe["id"]])
            self.assertIn("only", requirements["compatibility_scope"].lower())
            self.assertNotIn("all", requirements["compatibility_scope"].lower())

    def test_sources_are_https_documents_with_applicable_scopes(self):
        expected_hosts = {
            "python-api": "fastapi.tiangolo.com",
            "typescript-web": {"vite.dev", "vitest.dev", "www.typescriptlang.org"},
            "rust-cli": "doc.rust-lang.org",
            "go-api": "pkg.go.dev",
            "java-api": {"docs.spring.io", "jdbc.postgresql.org"},
        }
        for recipe in load_registry()["recipes"]:
            self.assertGreaterEqual(len(recipe["source_urls"]), 2)
            for source in recipe["source_urls"]:
                self.assertEqual(set(source), {"url", "applies_to"})
                parsed = urlsplit(source["url"])
                self.assertEqual(parsed.scheme, "https")
                if isinstance(expected_hosts[recipe["id"]], set):
                    self.assertIn(parsed.netloc, expected_hosts[recipe["id"]])
                else:
                    self.assertEqual(parsed.netloc, expected_hosts[recipe["id"]])
                self.assertTrue(source["applies_to"])

    def test_tool_routes_match_inventory_and_do_not_overclaim_adapter_testing(self):
        inventory = json.loads((ROOT / "data" / "inventory.json").read_text(encoding="utf-8"))
        adapters = json.loads((ROOT / "data" / "adapters.json").read_text(encoding="utf-8"))
        tools = {
            language["id"]: {tool["name"] for tool in language["tools"]}
            for language in inventory["languages"]
        }
        expected_tools = {
            "python-api": {"language_server": "pyright", "formatter": "black"},
            "typescript-web": {"language_server": "typescript-language-server", "formatter": "prettier"},
            "rust-cli": {"language_server": "rust-analyzer", "formatter": "rustfmt"},
            "go-api": {"language_server": "gopls", "formatter": "gofmt"},
            "java-api": {"language_server": "jdtls", "formatter": "google-java-format"},
        }
        tested_pairs = {
            (adapter["name"], adapter["verification"]["package"])
            for adapter in adapters["adapters"]
            if adapter["verification"]["status"] == "tested"
        }
        self.assertEqual(tested_pairs, {("mcp-language-server", "pyright")})
        for recipe in load_registry()["recipes"]:
            routes = recipe["tool_routes"]
            self.assertEqual(set(routes), {"language_server", "formatter"})
            for role, expected_name in expected_tools[recipe["id"]].items():
                route = routes[role]
                self.assertEqual(route["name"], expected_name)
                self.assertEqual(set(route), {"name", "adapter", "adapter_pair_status", "evidence"})
                if role == "language_server":
                    self.assertEqual(route["adapter"], "mcp-language-server")
                    self.assertEqual(route["adapter_pair_status"], "not_tested")
                    self.assertIn("not recorded", route["evidence"])
                else:
                    self.assertIsNone(route["adapter"])
                    self.assertEqual(route["adapter_pair_status"], "not_applicable")
                    self.assertIn("not recorded", route["evidence"])
                self.assertTrue(expected_name in tools[recipe["language_id"]] or expected_name in {"rustfmt", "gopls", "gofmt"})

    @unittest.skipUnless(shutil.which("uv"), "uv is required for the opt-in execution test")
    @unittest.skipUnless(os.environ.get("RECIPE_RUN_NETWORK_CHECKS") == "1", "network execution is opt-in")
    def test_python_api_registry_checks_execute_in_a_generated_project(self):
        recipe = next(recipe for recipe in load_registry()["recipes"] if recipe["id"] == "python-api")
        scratch = Path(os.environ.get("TMPDIR", ".")) / "recipe-python-api-execution-test"
        if scratch.exists():
            shutil.rmtree(scratch)
        scratch.mkdir()
        try:
            for relative, text in recipe["files"].items():
                target = scratch / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            for check in recipe["checks"]:
                completed = subprocess.run(
                    [*check["argv"], "-W", "error"] if check["id"] == "test" else check["argv"],
                    cwd=scratch, capture_output=True, text=True, timeout=180,
                )
                self.assertEqual(
                    completed.returncode, 0,
                    f"{check['id']} failed:\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
                )
        finally:
            shutil.rmtree(scratch)


if __name__ == "__main__":
    unittest.main()
