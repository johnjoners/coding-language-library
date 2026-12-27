import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import server
from mcp.build_plans import plan_build


class ProjectGuidanceToolTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name).resolve()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def tool_json(self, name, arguments):
        method = {"guide_build_project": server.tool_guide_build_project,
                  "inspect_project": server.tool_inspect_project}[name]
        return json.loads(method(arguments))

    def write(self, name, content):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def guide(self) -> dict:
        registry = json.loads((server.DATA / "build_recipes.json").read_text(encoding="utf-8"))
        inventory = json.loads((server.DATA / "inventory.json").read_text(encoding="utf-8"))
        adapters = json.loads((server.DATA / "adapters.json").read_text(encoding="utf-8"))
        from mcp.project_guidance import guide_build_project
        return guide_build_project(str(self.root), registry, inventory, adapters)

    def tool_data(self, name: str, arguments: dict) -> dict:
        request = {"path": str(self.root), **arguments}
        page = self.tool_json(name, request)
        data = page["data"]
        while page["pagination"]["next_offset"] is not None:
            continuation = {"path": request["path"],
                            "continuation_token": page["pagination"]["continuation_token"]}
            for key in ("limit", "max_bytes"):
                if key in request:
                    continuation[key] = request[key]
            page = self.tool_json(name, continuation)
            data.update(page["data"])
        return data

    def test_rust_guidance_preserves_existing_project_and_returns_caller_checks(self):
        self.write("Cargo.toml", '[package]\nname = "existing"\nversion = "0.1.0"\nrust-version = "1.82"\n')
        self.write("Cargo.lock", '''[[package]]
name = "existing"
version = "0.1.0"
[[package]]
name = "serde"
version = "1.0.219"
''')

        result = self.guide()

        self.assertEqual(result["execution_policy"], "caller_authorized_execution_required")
        self.assertIn("execute untrusted project-controlled code", result["execution_warning"])
        self.assertIn("change project or system state", result["execution_warning"])
        self.assertIn("only with caller authorization", result["execution_warning"])
        self.assertIn("trusted or isolated environment", result["execution_warning"])
        for stack in result["stacks"]:
            for check in stack["checks"]:
                self.assertEqual(check["execution_warning"], result["execution_warning"])
        self.assertNotIn("files", result)
        self.assertEqual(result["stacks"][0]["language"], "Rust")
        self.assertEqual(result["stacks"][0]["language_evidence"], ["Cargo.toml"])
        self.assertEqual(result["stacks"][0]["runtime_evidence"], [
            {"ecosystem": "rust", "constraint": "1.82", "source": "Cargo.toml:package.rust-version"}
        ])
        self.assertEqual(result["stacks"][0]["compatibility"], "unknown")
        self.assertEqual(result["stacks"][0]["tool_routes"]["language_server"]["name"], "rust-analyzer")
        self.assertEqual([check["argv"] for check in result["stacks"][0]["checks"]], [
            ["cargo", "test", "--locked", "--offline"],
        ])
        self.assertEqual(result["stacks"][0]["checks"][0]["source_url"],
                         "https://doc.rust-lang.org/cargo/guide/tests.html")
    def test_python_guidance_uses_declared_versions_and_fixed_uv_checks(self):
        self.write("pyproject.toml", '''[project]
name = "existing-api"
requires-python = ">=3.11,<4"
dependencies = ["fastapi==0.168.1", "pytest==9.2.0"]
''')
        self.write("uv.lock", '''[[package]]
name = "fastapi"
version = "0.168.1"
[[package]]
name = "pytest"
version = "9.2.0"
''')

        result = self.guide()
        stack = next(row for row in result["stacks"] if row["language"] == "Python")

        self.assertEqual(stack["language_evidence"], ["pyproject.toml:project.dependencies"] * 2)
        self.assertEqual(stack["recipe_reference"]["recipe_id"], "python-api")
        self.assertEqual(stack["recipe_reference"]["digest"], plan_build("python-api", json.loads((server.DATA / "build_recipes.json").read_text(encoding="utf-8")))["digest"])
        self.assertNotIn("files", stack["recipe_reference"])
        self.assertTrue(stack["tool_routes"]["formatter"]["source_urls"])
        self.assertTrue(all(source["applies_to"] == "Catalogued formatter package"
                            for source in stack["tool_routes"]["formatter"]["source_urls"]))
        self.assertEqual(stack["tool_routes"]["formatter"]["name"], "black")
        language_server = stack["tool_routes"]["language_server"]
        self.assertEqual(language_server["adapter_pair_status"], "tested_elsewhere")
        self.assertEqual(language_server["executable"], "pyright-langserver")
        self.assertEqual(language_server["arguments"], ["--stdio"])
        self.assertEqual(language_server["adapter_evidence"]["language"], "Python")
        self.assertEqual([check["argv"] for check in stack["checks"]], [
            ["uv", "run", "--locked", "python", "--version"],
            ["uv", "run", "--locked", "pytest", "-q"],
        ])
        self.assertTrue(all(check["source_evidence"] for check in stack["checks"]))
        self.assertTrue(all(check["network"] == "unknown" for check in stack["checks"]))
        self.assertTrue(all(check["environment_effects"] == "caller_must_verify"
                            for check in stack["checks"]))
        self.assertEqual(stack["resolved_versions"], [
            {"ecosystem": "pypi", "name": "fastapi", "version": "0.168.1", "source": "uv.lock:package"},
            {"ecosystem": "pypi", "name": "pytest", "version": "9.2.0", "source": "uv.lock:package"},
        ])
        self.assertNotIn("Cargo.toml", json.dumps(result))
    def test_adapter_pair_requires_matching_language_server_and_arguments(self):
        from mcp.project_guidance import _tool_routes

        recipe = {
            "language": "Python",
            "tool_routes": {"language_server": {"name": "pyright", "adapter": "mcp-language-server"}},
        }
        inventory = {"languages": [{"tools": [{
            "name": "pyright", "homepage": "https://example.test",
            "executables": {"pyright": "npm:pyright", "pyright-langserver": "npm:pyright-langserver"},
        }]}]}
        verification = {
            "status": "tested", "package": "pyright", "language": "Python",
            "executable": "pyright-langserver", "arguments": ["--stdio"],
        }
        adapters = {"adapters": [{"name": "mcp-language-server", "verification": verification}]}

        self.assertEqual(_tool_routes(recipe, inventory, adapters)["language_server"]["adapter_pair_status"],
                         "tested_elsewhere")
        for field, value in (("package", "typescript-language-server"), ("language", "TypeScript"),
                             ("executable", "pyright"), ("arguments", [])):
            with self.subTest(field=field):
                changed = {"adapters": [{"name": "mcp-language-server", "verification": {**verification, field: value}}]}
                self.assertEqual(_tool_routes(recipe, inventory, changed)["language_server"]["adapter_pair_status"],
                                 "not_tested")

    def test_python_lock_name_and_equality_requirements_use_pep_503_normalization(self):
        self.write("pyproject.toml", '''[project]
name = "demo"
requires-python = ">=3.11"
dependencies = ["PyTest==9.0"]
''')
        self.write("uv.lock", '''
[[package]]
name = "Demo"
version = "0.1.0"

[[package]]
name = "pytest"
version = "9.0.0"
''')
        result = self.tool_data("guide_build_project", {"task": "Run tests", "path": str(self.root)})["stacks[0]"]
        check = next(check for check in result["checks"] if check["id"] == "test")
        self.assertEqual(check["argv"], ["uv", "run", "--locked", "pytest", "-q"])
        self.assertEqual(result["compatibility"], "unknown")
        self.assertEqual(result["resolved_versions"], [
            {"ecosystem": "pypi", "name": "Demo", "version": "0.1.0", "source": "uv.lock:package"},
            {"ecosystem": "pypi", "name": "pytest", "version": "9.0.0", "source": "uv.lock:package"}
        ])

    def test_language_evidence_uses_only_its_own_manifest_dependencies(self):
        self.write("pyproject.toml", '''[project]
name = "demo"
requires-python = ">=3.11"
dependencies = ["pytest==9.0"]
''')
        self.write("package.json", '''{
  "devDependencies": {"typescript": "^5.0.0"},
  "packageManager": "npm@10.0.0"
}''')
        page = self.tool_json("guide_build_project", {"task": "Run mixed project checks", "path": str(self.root)})
        result = page["data"]
        while page["pagination"]["next_offset"] is not None:
            page = self.tool_json("guide_build_project", {
                "path": str(self.root),
                "continuation_token": page["pagination"]["continuation_token"],
            })
            result.update(page["data"])
        stacks = [value for key, value in result.items() if key.startswith("stacks[")]
        python = next(stack for stack in stacks if stack["language"] == "Python")
        typescript = next(stack for stack in stacks if stack["language"] == "TypeScript")
        self.assertEqual(python["language_evidence"], ["pyproject.toml:project.dependencies"])
        self.assertEqual(typescript["language_evidence"], ["package.json:devDependencies.typescript"])

    def test_conflicting_present_lockfiles_disable_python_and_typescript_checks(self):
        self.write("pyproject.toml", '''[project]
name = "demo"
dependencies = []
[dependency-groups]
test = ["pytest==9.2.0"]
''')
        self.write("uv.lock", '[[package]]\nname="pytest"\nversion="9.2.0"\n')
        self.write("poetry.lock", "not a valid lockfile [")
        self.write("package.json", '{"devDependencies":{"typescript":"^5.0.0"},"packageManager":"npm@10.0.0"}')
        self.write("package-lock.json", '{"lockfileVersion":3,"packages":{"":{"devDependencies":{"typescript":"^5.0.0"}},"node_modules/typescript":{"version":"5.0.0"}}}')
        self.write("yarn.lock", "not a valid lockfile")
        self.write("tsconfig.json", '{"compilerOptions":{"strict":true}}')
        result = self.guide()
        for stack in result["stacks"]:
            self.assertEqual(stack["checks"], [])
            self.assertTrue(any("conflicting" in gap for gap in stack["evidence_gaps"]))
            self.assertTrue(any("poetry.lock" in gap for gap in stack["evidence_gaps"]) if stack["language"] == "Python" else True)

    def test_typescript_nested_lock_entry_does_not_enable_root_compiler(self):
        self.write("package.json", '{"devDependencies":{"typescript":"^5.0.0"},"packageManager":"npm@10.0.0"}')
        self.write("package-lock.json", '{"lockfileVersion":3,"packages":{"node_modules/typescript":{"version":"5.0.0"}}}')
        self.write("tsconfig.json", '{"compilerOptions":{"strict":true}}')
        stack = self.tool_data("guide_build_project", {"path": str(self.root)})["stacks[0]"]
        self.assertEqual(stack["checks"], [])
        self.assertTrue(any("root" in gap for gap in stack["evidence_gaps"]))

    def test_guide_bounded_paginated_json_with_huge_manifest_and_inspection_errors(self):
        huge = "x" * 100000
        self.write("package.json", '{"name":"demo","dependencies":{"demo":"' + huge + '"},"devDependencies":{"typescript":"^5.0.0"},"packageManager":"npm@10.0.0"}')
        self.write("uv.lock", "not valid TOML [")
        first = self.tool_json("inspect_project", {"path": str(self.root), "max_bytes": 2048, "limit": 2})
        self.assertLessEqual(len(json.dumps(first).encode()), 2048)
        self.assertEqual(first["schema_version"], 1)
        self.assertIn("data", first)
        self.assertIn("pagination", first)
        self.assertTrue(first["pagination"]["truncated"])
        self.assertIn("total", first["pagination"])
        json.dumps(first)
        next_result = self.tool_json("inspect_project", {"path": str(self.root), "offset": first["pagination"]["next_offset"],
                                                     "max_bytes": 2048, "limit": 2})
        self.assertNotEqual(first["data"], next_result["data"])

    def test_inspection_is_bounded_by_default_and_pages_all_error_evidence(self):
        huge = "x" * 100000
        self.write("package.json", json.dumps({"dependencies": {"demo": huge}}))
        self.write("uv.lock", "not valid TOML [")
        result = self.tool_json("inspect_project", {"path": str(self.root)})
        self.assertLessEqual(len(json.dumps(result).encode()), 16384)
        self.assertIn("pagination", result)
        pages = []
        while True:
            pages.extend(result["data"])
            if result["pagination"]["next_offset"] is None:
                break
            result = self.tool_json("inspect_project", {
                "path": str(self.root), "continuation_token": result["pagination"]["continuation_token"]})
        self.assertIn("errors[0]", pages)
        self.assertTrue(any(key.startswith("unknowns[") for key in pages))

    def test_pagination_byte_budget_includes_non_ascii_manifest_values(self):
        self.write("pyproject.toml", '[project]\nname="demo"\ndependencies=[' + json.dumps("é" * 2000) + ']\n')
        self.write("uv.lock", "not valid TOML [")
        for name in ("inspect_project", "guide_build_project"):
            with self.subTest(tool=name):
                result = self.tool_json(name, {"path": str(self.root), "limit": 1, "max_bytes": 256})
                self.assertLessEqual(len(json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("utf-8")), 256)
                self.assertTrue(result["pagination"]["truncated"])
        self.assertEqual(result["schema_version"], 1)
        self.assertTrue(result["pagination"]["truncated"])
        result = self.tool_json("inspect_project", {"path": str(self.root), "limit": 1, "max_bytes": 256})
        total = result["pagination"]["total"]
        last = self.tool_json("inspect_project", {
            "path": str(self.root), "offset": total - 1,
            "max_bytes": 256, "limit": 100,
        })
        self.assertIsNone(last["pagination"]["next_offset"])
        self.assertEqual(last["data"], {"unknowns[3]": "runtimes.python"})
        self.assertFalse(last["pagination"]["truncated"])

    def test_final_page_reports_loss_from_clipping_its_last_item(self):
        from mcp.server import _paginate
        page = _paginate({"entry": "x" * 2000}, {"max_bytes": 256})
        self.assertIsNone(page["pagination"]["next_offset"])
        self.assertTrue(page["pagination"]["truncated"])

    def test_paginated_oversized_dependency_is_bounded_and_resumable(self):
        huge = "x" * 100000
        self.write("package.json", '{"dependencies":{"demo":"' + huge + '"},"devDependencies":{"typescript":"^5.0.0"}}')
        first = self.tool_json("inspect_project", {"path": str(self.root), "max_bytes": 512, "limit": 1})
        self.assertLessEqual(len(json.dumps(first).encode()), 512)
        self.assertTrue(first["pagination"]["truncated"])
        self.assertIsInstance(first["pagination"]["continuation_token"], str)
        second = self.tool_json("inspect_project", {"path": str(self.root), "max_bytes": 512, "limit": 1,
                                                    "continuation_token": first["pagination"]["continuation_token"]})
        self.assertNotEqual(first["data"], second["data"])

    def test_pagination_never_drops_oversized_items_or_exceeds_envelope_budget(self):
        value = {str(index): "x" * 1000 for index in range(30)}
        offset = 0
        pages = []
        while True:
            page = server._paginate(value, {"limit": 100, "max_bytes": 256, "offset": offset})
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=True, separators=(",", ":")).encode()), 256)
            self.assertTrue(page["pagination"]["truncated"])
            pages.extend(page["data"])
            if page["pagination"]["next_offset"] is None:
                break
            offset = page["pagination"]["next_offset"]
        self.assertEqual(len(pages), 30)

    def test_pagination_defers_item_that_fits_on_a_fresh_page(self):
        value = {"a": "x" * 50, "b": "y" * 50}
        first = server._paginate(value, {"max_bytes": 256})
        self.assertEqual(first["data"], {"a": value["a"]})
        second = server._paginate(value, {"max_bytes": 256, "offset": first["pagination"]["next_offset"]})
        self.assertEqual(second["data"], {"b": value["b"]})
        self.assertFalse(second["pagination"]["truncated"])

    def test_public_pagination_retains_empty_arrays_in_items_offsets_and_total(self):
        page = server._paginate({"a": [], "b": ["entry"], "c": []}, {"limit": 1})
        self.assertEqual(page["data"], {"a[]": []})
        self.assertEqual(page["pagination"]["total"], 3)
        page = server._paginate({"a": [], "b": ["entry"], "c": []}, {
            "limit": 1, "continuation_token": page["pagination"]["continuation_token"],
        })
        self.assertEqual(page["data"], {"b[0]": "entry"})
        self.assertEqual(page["pagination"]["offset"], 1)
        page = server._paginate({"a": [], "b": ["entry"], "c": []}, {"offset": 2})
        self.assertEqual(page["data"], {"c[]": []})
        self.assertIsNone(page["pagination"]["next_offset"])

    def test_pagination_rejects_offset_past_flattened_total(self):
        page = server._paginate({"empty": []}, {"offset": 1})
        self.assertEqual(page["data"], {})
        self.assertEqual(page["pagination"]["total"], 1)
        with self.assertRaises(ValueError):
            server._paginate({"empty": []}, {"offset": 2})

    def test_public_guidance_pagination_preserves_complete_stack_objects(self):
        self.write("Cargo.toml", '[package]\nname="demo"\nversion="0.1.0"\n')
        self.write("Cargo.lock", '[[package]]\nname="demo"\nversion="0.1.0"\n')
        self.write("pyproject.toml", '[project]\nname="demo"\ndependencies=["pytest"]\n')
        self.write("uv.lock", '[[package]]\nname="pytest"\nversion="9.0.0"\n')
        self.write("package.json", '{"devDependencies":{"typescript":"5.7.3"}}')
        self.write("package-lock.json", '{"packages":{"":{"devDependencies":{"typescript":"5.7.3"}},"node_modules/typescript":{"name":"typescript","version":"5.7.3"}}}')
        self.write("tsconfig.json", "{}")
        result = self.tool_data("guide_build_project", {})
        stacks = [result[f"stacks[{index}]"] for index in range(3)]
        for stack in stacks:
            self.assertIn("checks", stack)
            self.assertIn("evidence_gaps", stack)
            self.assertIn("tool_availability", stack)
            self.assertNotIn("_truncated_fields", stack)

    def test_corrupted_stack_lockfiles_suppress_checks_and_preserve_errors(self):
        self.write("Cargo.toml", '[package]\nname="demo"\nversion="0.1.0"\n')
        self.write("Cargo.lock", "not TOML [")
        self.write("pyproject.toml", '[project]\nname="demo"\ndependencies=["pytest"]\n')
        self.write("uv.lock", "not TOML [")
        self.write("package.json", '{"devDependencies":{"typescript":"5.7.3"}}')
        self.write("package-lock.json", "not JSON")
        self.write("tsconfig.json", "{}")
        result = self.guide()
        self.assertEqual(len(result["stacks"]), 3)
        for stack in result["stacks"]:
            self.assertEqual(stack["checks"], [])
            self.assertEqual(stack["tool_availability"], "unknown")
            self.assertTrue(any("unavailable" in gap for gap in stack["evidence_gaps"]))
        self.assertTrue(any(error["path"] == "uv.lock" for error in result["inspection"]["errors"]))
        self.assertTrue(any(error["path"] == "package-lock.json" for error in result["inspection"]["errors"]))

    def test_cargo_workspace_member_name_is_not_verified_from_a_directory_name(self):
        self.write("Cargo.toml", '[workspace]\nmembers=["member"]\n[workspace.package]\nversion="0.1.0"\n')
        self.write("Cargo.lock", '[[package]]\nname="member"\nversion="0.1.0"\n')
        self.write("member/Cargo.toml", '[package]\nname="unrelated"\nversion="0.1.0"\n')
        result = self.guide()
        stack = result["stacks"][0]
        self.assertEqual(stack["checks"], [])
        self.assertFalse(result["inspection"]["cargo_lock_matches_manifest"])
        self.assertTrue(any("matching" in gap for gap in stack["evidence_gaps"]))

    def test_typescript_exact_npm_alias_requires_matching_root_lock_identity(self):
        self.write("package.json", '{"devDependencies":{"typescript":"npm:typescript@5.7.3"}}')
        self.write("tsconfig.json", "{}")
        self.write("package-lock.json", '{"packages":{"":{"devDependencies":{"typescript":"npm:typescript@5.7.3"}},"node_modules/typescript":{"name":"typescript","version":"5.7.3"}}}')
        self.assertTrue(self.guide()["stacks"][0]["checks"])
        self.write("package-lock.json", '{"packages":{"":{"devDependencies":{"typescript":"npm:typescript@5.7.3"}},"node_modules/typescript":{"name":"not-typescript","version":"5.7.3"}}}')
        stack = self.guide()["stacks"][0]
        self.assertEqual(stack["checks"], [])
        self.assertEqual(stack["tool_availability"], "unknown")
        self.assertTrue(any("identity" in gap for gap in stack["evidence_gaps"]))

    def test_unrelated_cargo_lock_is_not_verified_matching(self):
        self.write("Cargo.toml", '[package]\nname="demo"\nversion="0.1.0"\nrust-version="1.82"\n')
        self.write("Cargo.lock", '[[package]]\nname="unrelated"\nversion="1.0.0"\n')
        stack = self.tool_data("guide_build_project", {"path": str(self.root)})["stacks[0]"]
        self.assertEqual(stack["checks"], [])
        self.assertTrue(any("matching" in gap for gap in stack["evidence_gaps"]))

    def test_typescript_alias_requires_exact_root_package_identity(self):
        self.write("package.json", '{"devDependencies":{"typescript":"npm:typescript@^5.0.0"}}')
        self.write("tsconfig.json", '{}')
        self.write("package-lock.json", '{"packages":{"":{"devDependencies":{"typescript":"npm:typescript@^5.0.0"}},"node_modules/typescript":{"name":"other-package","version":"5.0.0"}}}')
        stack = self.tool_data("guide_build_project", {"path": str(self.root)})["stacks[0]"]
        self.assertEqual(stack["checks"], [])
        self.assertTrue(any("alias" in gap or "identity" in gap for gap in stack["evidence_gaps"]))

    def test_typescript_guidance_uses_node_and_resolved_typescript_versions(self):
        self.write("package.json", '''{
  "engines": {"node": ">=20 <23"},
  "scripts": {
    "test": "node -e \\"process.stdout.write('manifest commands are not guidance')\\"",
    "postinstall": "rm -rf /tmp/not-a-command"
  },
  "devDependencies": {"typescript": "5.7.3"}
}''')
        self.write("tsconfig.json", '{"compilerOptions":{"strict":true}}')
        self.write("package-lock.json", '''{"lockfileVersion":3,"packages":{
  "": {"devDependencies":{"typescript":"5.7.3"}},
  "node_modules/typescript":{"version":"5.7.3"}
}}''')

        result = self.guide()
        stack = next(row for row in result["stacks"] if row["language"] == "TypeScript")

        self.assertEqual(stack["language_evidence"], ["package.json:devDependencies.typescript", "tsconfig.json"])
        self.assertEqual(stack["tool_routes"]["formatter"]["name"], "prettier")
        self.assertEqual(stack["runtime_evidence"], [
            {"ecosystem": "node", "constraint": ">=20 <23", "source": "package.json:engines.node"}
        ])
        self.assertEqual(stack["resolved_versions"], [
            {"ecosystem": "npm", "name": "typescript", "version": "5.7.3",
             "source": "package-lock.json:packages.node_modules/typescript"}
        ])
        self.assertEqual([check["argv"] for check in stack["checks"]], [
            ["npm", "exec", "--no", "--", "tsc", "--noEmit"],
        ])
        self.assertNotIn("manifest commands are not guidance", json.dumps(result))
        self.assertNotIn("rm -rf", json.dumps(result))
        self.assertEqual(stack["checks"][0]["source_urls"], [
            "https://docs.npmjs.com/cli/v11/commands/npm-exec",
            "https://www.typescriptlang.org/docs/handbook/compiler-options.html",
        ])
        self.assertIn("may fetch a missing command package", stack["checks"][0]["source_evidence"])
        self.assertNotIn("without installing", stack["checks"][0]["purpose"])
    def test_mixed_project_returns_all_three_supported_stacks_with_scoped_evidence(self):
        self.write("Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\nrust-version = "1.82"\n')
        self.write("Cargo.lock", '[[package]]\nname = "demo"\nversion = "0.1.0"\n[[package]]\nname = "serde"\nversion = "1.0.219"\n')
        self.write("pyproject.toml", '[project]\nrequires-python = ">=3.11"\ndependencies = ["pytest"]\n')
        self.write("uv.lock", '[[package]]\nname = "pytest"\nversion = "9.2.0"\n')
        self.write("package.json", '{"engines":{"node":">=20"},"devDependencies":{"typescript":"5.7.3"}}')
        self.write("tsconfig.json", '{}')
        self.write("package-lock.json", '{"packages":{"":{"devDependencies":{"typescript":"5.7.3"}},"node_modules/typescript":{"version":"5.7.3"}}}')

        result = self.guide()

        self.assertEqual([row["language"] for row in result["stacks"]], ["Rust", "Python", "TypeScript"])
        for stack, ecosystem, manifest in (("Rust", "cargo", "Cargo.lock"),
                                           ("Python", "pypi", "uv.lock"),
                                           ("TypeScript", "npm", "package-lock.json")):
            with self.subTest(stack=stack):
                row = next(row for row in result["stacks"] if row["language"] == stack)
                self.assertEqual({version["ecosystem"] for version in row["resolved_versions"]}, {ecosystem})
                self.assertTrue(all(version["source"].startswith(manifest) for version in row["resolved_versions"]))
                self.assertTrue(all(runtime["ecosystem"] == {"cargo": "rust", "pypi": "python", "npm": "node"}[ecosystem]
                                    for runtime in row["runtime_evidence"]))
    def test_unknown_project_returns_no_stacks_or_commands(self):
        result = self.guide()

        self.assertEqual(result["stacks"], [])
        self.assertEqual(result["inspection"]["existing_project"]["languages"], [])
        self.assertEqual(result["execution_policy"], "caller_authorized_execution_required")
    def test_python_library_with_locked_pytest_has_the_same_guidance(self):
        self.write("pyproject.toml", '[project]\nname="demo"\nversion="0.1.0"\nrequires-python=">=3.11"\ndependencies=["pytest==9.2.0"]\n')
        self.write("uv.lock", '[[package]]\nname="pytest"\nversion="9.2.0"\n')

        stack = self.guide()["stacks"][0]
        self.assertEqual(stack["language"], "Python")
        self.assertEqual(stack["evidence_gaps"], [])
        self.assertEqual(len(stack["checks"]), 2)

    def test_typescript_without_compiler_dependency_reports_an_evidence_gap(self):
        self.write("package.json", '{"engines":{"node":">=20"},"devDependencies":{}}')
        self.write("package-lock.json", '{"packages":{"node_modules/react":{"version":"19.0.0"}}}')
        self.write("tsconfig.json", '{}')

        stack = self.guide()["stacks"][0]
        self.assertEqual(stack["checks"], [])
        self.assertIn("no declared typescript dependency", " ".join(stack["evidence_gaps"]))

    def test_incomplete_typescript_project_reports_no_commands_and_source_evidence_gaps(self):
        self.write("package.json", '{"devDependencies":{"typescript":"5.7.3"}}')

        result = self.guide()
        stack = result["stacks"][0]

        self.assertEqual(stack["checks"], [])
        self.assertEqual(stack["compatibility"], "unknown")
        self.assertIn("tsconfig.json", " ".join(stack["evidence_gaps"]))
        self.assertIn("package-lock.json", " ".join(stack["evidence_gaps"]))
        self.assertTrue(stack["tool_routes"]["language_server"]["source_urls"])
        self.assertEqual(stack["compatibility_evidence"], {
            "status": "unknown",
            "reason": "No tool execution or supported-version comparison was performed.",
        })
    def test_mcp_exposes_guidance_and_preserves_an_existing_manifest(self):
        (self.root / "pyproject.toml").write_text('[project]\ndependencies = ["pytest"]\n', encoding="utf-8")
        (self.root / "uv.lock").write_text('[[package]]\nname = "pytest"\nversion = "9.2.0"\n', encoding="utf-8")
        before = (self.root / "pyproject.toml").read_bytes()
        completed = subprocess.run(
            [sys.executable, "-m", "mcp.server"],
            input="".join(json.dumps(message) + "\n" for message in [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": "guide_build_project", "arguments": {"path": str(self.root)}}},
            ]),
            capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line)["result"] for line in completed.stdout.splitlines()]
        tool = next(tool for tool in responses[0]["tools"] if tool["name"] == "guide_build_project")
        self.assertEqual(tool["inputSchema"]["required"], ["path"])
        self.assertFalse(responses[1]["isError"])
        result = json.loads(responses[1]["content"][0]["text"])
        self.assertEqual(result["data"]["stacks[0]"]["language"], "Python")
        self.assertEqual((self.root / "pyproject.toml").read_bytes(), before)
    def test_rejected_manifest_yields_an_unsupported_stack_without_commands(self):
        (self.root / "outside.toml").write_text('[project]\ndependencies = ["pytest"]\n', encoding="utf-8")
        (self.root / "pyproject.toml").symlink_to(self.root / "outside.toml")
        self.write("uv.lock", '[[package]]\nname = "pytest"\nversion = "9.2.0"\n')

        result = self.guide()

        self.assertEqual(result["stacks"], [])
        self.assertTrue(any(row["path"] == "pyproject.toml" and row["status"] == "rejected"
                            for row in result["inspection"]["manifests"]))
        self.assertNotIn("outside.toml", json.dumps(result["inspection"]["manifests"]))
    def test_all_supported_stacks_have_the_same_evidence_and_safety_contract(self):
        self.write("Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\nrust-version = "1.82"\n')
        self.write("Cargo.lock", '[[package]]\nname = "demo"\nversion = "0.1.0"\n[[package]]\nname = "serde"\nversion = "1.0.219"\n')
        self.write("pyproject.toml", '[project]\nrequires-python = ">=3.11"\ndependencies = ["pytest"]\n')
        self.write("uv.lock", '[[package]]\nname = "pytest"\nversion = "9.2.0"\n')
        self.write("package.json", '{"engines":{"node":">=20"},"devDependencies":{"typescript":"5.7.3"}}')
        self.write("tsconfig.json", '{}')
        self.write("package-lock.json", '{"packages":{"":{"devDependencies":{"typescript":"5.7.3"}},"node_modules/typescript":{"version":"5.7.3"}}}')

        result = self.guide()

        self.assertEqual(len(result["stacks"]), 3)
        for stack in result["stacks"]:
            with self.subTest(stack=stack["language"]):
                self.assertTrue(stack["language_evidence"])
                self.assertTrue(stack["runtime_evidence"])
                self.assertTrue(stack["resolved_versions"])
                self.assertNotIn("inspection", stack)
                self.assertTrue(stack["checks"])
                self.assertEqual(stack["evidence_gaps"], [])
                self.assertEqual(stack["compatibility"], "unknown")
                expected_pair_status = "tested_elsewhere" if stack["language"] == "Python" else "not_tested"
                self.assertEqual(stack["tool_routes"]["language_server"]["adapter_pair_status"], expected_pair_status)

    def test_javascript_manifest_alone_is_not_typescript_evidence(self):
        self.write("package.json", '{"engines":{"node":">=20"},"dependencies":{"react":"^19.0.0"}}')
        self.write("package-lock.json", '{"packages":{"node_modules/react":{"version":"19.0.0"}}}')

        result = self.guide()

        self.assertEqual(result["stacks"], [])
        self.assertTrue(any("TypeScript" in unknown for unknown in result["unknowns"]))

    def test_typescript_manifest_evidence_does_not_claim_an_absent_config_was_read(self):
        self.write("package.json", '{"devDependencies":{"typescript":"5.7.3"}}')

        stack = self.guide()["stacks"][0]

        self.assertEqual(stack["language_evidence"], ["package.json:devDependencies.typescript"])
        self.assertNotIn("tsconfig.json", stack["language_evidence"])

    def test_partial_typescript_evidence_lists_only_files_that_were_read(self):
        self.write("tsconfig.json", '{}')

        result = self.guide()

        self.assertEqual(result["stacks"][0]["language_evidence"], ["tsconfig.json"])

    def test_public_guidance_pagination_makes_progress_at_every_minimum_budget(self):
        self.write("pyproject.toml", '[project]\nname="demo"\nversion="0.1.0"\ndependencies=["pytest==9.2.0"]\n')
        self.write("uv.lock", '''[[package]]
name = "demo"
version = "0.1.0"
source = { editable = "." }
[[package]]
name = "pytest"
version = "9.2.0"
''')
        for max_bytes in (256, 512, 1024, 2048):
            with self.subTest(max_bytes=max_bytes):
                result = self.tool_data("guide_build_project", {"max_bytes": max_bytes, "limit": 1})
                self.assertIn("stacks[0]", result)
                warning = result["execution_warning"]
                if isinstance(warning, str):
                    self.assertIn("execute untrusted project-controlled code", warning)
                else:
                    self.assertTrue(warning["truncated"])

    def test_uv_root_mismatch_disables_all_python_checks(self):
        self.write("pyproject.toml", '[project]\nname="current"\nversion="1.0.0"\ndependencies=["pytest==9.2.0"]\n')
        self.write("uv.lock", '''[[package]]
name = "stale"
version = "1.0.0"
source = { editable = "." }
[[package]]
name = "pytest"
version = "9.2.0"
''')
        stack = self.guide()["stacks"][0]
        self.assertEqual(stack["checks"], [])
        self.assertIn("resolved_dependencies.pypi.uv.lock:root", stack["inspection"]["unknowns"] if "inspection" in stack else self.guide()["inspection"]["unknowns"])

    def test_typescript_lock_version_must_match_exact_declared_version(self):
        self.write("package.json", '{"devDependencies":{"typescript":"^5.7.3"}}')
        self.write("tsconfig.json", '{}')
        self.write("package-lock.json", '{"packages":{"":{"devDependencies":{"typescript":"^5.7.3"}},"node_modules/typescript":{"version":"4.9.5"}}}')
        stack = self.guide()["stacks"][0]
        self.assertEqual(stack["checks"], [])
        self.assertTrue(any("root" in gap for gap in stack["evidence_gaps"]))
        self.write("package.json", '{"devDependencies":{"typescript":"4.9.5"}}')
        self.write("package-lock.json", '{"packages":{"":{"devDependencies":{"typescript":"4.9.5"}},"node_modules/typescript":{"version":"4.9.5"}}}')
        self.assertTrue(self.guide()["stacks"][0]["checks"])

    def test_nondefault_pytest_selection_does_not_enable_default_uv_pytest(self):
        cases = (
            ('[project]\nname="demo"\nversion="0.1.0"\ndependencies=[]\n[dependency-groups]\ntest=["pytest==9.2.0"]\n', "dependency group"),
            ('[project]\nname="demo"\nversion="0.1.0"\ndependencies=[]\n[project.optional-dependencies]\ntest=["pytest==9.2.0"]\n', "optional extra"),
            ('[project]\nname="demo"\nversion="0.1.0"\ndependencies=["pytest==9.2.0; python_version < \'3.0\'"]\n', "false marker"),
        )
        for manifest, label in cases:
            with self.subTest(selection=label):
                self.write("pyproject.toml", manifest)
                self.write("uv.lock", '''[[package]]
name = "demo"
version = "0.1.0"
source = { editable = "." }
[[package]]
name = "pytest"
version = "9.2.0"
''')
                stack = self.guide()["stacks"][0]
                self.assertEqual(stack["checks"], [])

    def test_malicious_project_values_are_not_used_as_commands(self):
        self.write("pyproject.toml", '''[project]
name = "subprocess.run(['touch','owned'])"
requires-python = ">=3.11"
dependencies = ["pytest; touch owned"]
''')
        self.write("uv.lock", '[[package]]\nname = "pytest"\nversion = "9.2.0"\n')

        result = self.guide()

        commands = [argv for stack in result["stacks"] for check in stack["checks"] for argv in check["argv"]]
        stack = result["stacks"][0]
        self.assertEqual(commands, [])
        self.assertIn("invalid pytest requirement", " ".join(stack["evidence_gaps"]))
        self.assertFalse((self.root / "owned").exists())


if __name__ == "__main__":
    unittest.main()
