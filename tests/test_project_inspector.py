import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from mcp.project_inspector import _read_root_file, inspect_project


def run_stdio(requests):
    return subprocess.run([sys.executable, "-m", "mcp.server"],
        input="".join(json.dumps(request) + "\n" for request in requests),
        capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False)


class ProjectInspectorTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name).resolve()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def write(self, name, content):
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_malformed_cargo_package_table_does_not_crash_or_hide_lock_packages(self):
        self.write("Cargo.toml", "package = []")
        self.write("Cargo.lock", '''[[package]]
name = "serde"
version = "1.0.219"
''')

        result = inspect_project(self.root)

        self.assertEqual(result["existing_project"]["languages"], ["rust"])
        self.assertEqual(result["declared_runtimes"], [])
        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "cargo", "name": "serde", "version": "1.0.219", "source": "Cargo.lock:package"}
        ])

    def test_detects_coexisting_rust_python_and_typescript_manifests(self):
        self.write("Cargo.toml", '[package]\nname = "api"\nversion = "0.1.0"\n')
        self.write("pyproject.toml", '[project]\nname = "api"\nversion = "0.1.0"\n')
        self.write("package.json", '{"name":"web","version":"1.0.0"}')
        self.write("tsconfig.json", '{"compilerOptions":{"strict":true}}')

        result = inspect_project(self.root)

        self.assertEqual(result["existing_project"]["languages"], ["javascript", "python", "rust", "typescript"])
        self.assertEqual(
            [row["path"] for row in result["manifests"]],
            ["Cargo.toml", "package.json", "pyproject.toml", "tsconfig.json"],
        )
        json.dumps(result)

    def test_returns_declared_runtimes_and_capped_dependency_ranges(self):
        self.write("Cargo.toml", '''[package]
name = "api"
rust-version = "1.82"
edition = "2021"
[dependencies]
serde = "1.0"
''')
        self.write("pyproject.toml", '''[project]
name = "api"
requires-python = ">=3.11,<4"
dependencies = ["httpx>=0.27,<1"]
''')
        self.write("package.json", '{"engines":{"node":">=20 <23"},"dependencies":{"react":"^19.0.0"},"devDependencies":{"typescript":"~5.7.2"}}')

        result = inspect_project(self.root)

        self.assertEqual(
            result["declared_runtimes"],
            [
                {"ecosystem": "node", "constraint": ">=20 <23", "source": "package.json:engines.node"},
                {"ecosystem": "python", "constraint": ">=3.11,<4", "source": "pyproject.toml:project.requires-python"},
                {"ecosystem": "rust", "constraint": "1.82", "source": "Cargo.toml:package.rust-version"},
            ],
        )
        self.assertEqual(
            result["dependencies"][0],
            {"ecosystem": "cargo", "name": "serde", "group": "runtime", "requirement": "1.0", "source": "Cargo.toml:dependencies.serde"},
        )
        self.assertEqual(
            result["dependencies"][1],
            {"ecosystem": "npm", "name": "react", "group": "runtime", "requirement": "^19.0.0", "source": "package.json:dependencies.react"},
        )
        self.assertEqual(
            result["dependencies"][2],
            {"ecosystem": "npm", "name": "typescript", "group": "development", "requirement": "~5.7.2", "source": "package.json:devDependencies.typescript"},
        )
        self.assertEqual(
            result["dependencies"][3],
            {"ecosystem": "pypi", "name": "httpx", "group": "runtime", "requirement": ">=0.27,<1", "source": "pyproject.toml:project.dependencies"},
        )
        self.assertEqual(result["framework_evidence"], [{"name": "react", "source": "package.json:dependencies.react"}])

    def test_blank_runtime_constraints_are_unknown(self):
        for value in ("", "   ", "\t"):
            with self.subTest(value=value):
                encoded = json.dumps(value)
                self.write("Cargo.toml", f'[package]\nrust-version = {encoded}\n')
                self.write("pyproject.toml", f'[project]\nrequires-python = {encoded}\n')
                self.write("package.json", json.dumps({"engines": {"node": value}}))
                result = inspect_project(self.root)
                self.assertEqual(result["declared_runtimes"], [])
                for ecosystem in ("rust", "python", "node"):
                    self.assertIn(f"runtimes.{ecosystem}", result["unknowns"])

    def test_lockfiles_provide_resolved_versions_and_package_managers(self):
        self.write("Cargo.toml", '[package]\nname = "api"\nversion = "0.1.0"\n')
        self.write("Cargo.lock", '''version = 4
[[package]]
name = "serde"
version = "1.0.219"
''')
        self.write("pyproject.toml", '[project]\nname = "api"\ndependencies = ["httpx>=0.27"]\n')
        self.write("uv.lock", '''version = 1
[[package]]
name = "httpx"
version = "0.28.1"
''')
        self.write("package.json", '{"dependencies":{"react":"^19.0.0"}}')
        self.write("package-lock.json", '{"lockfileVersion":3,"packages":{"":{"dependencies":{"react":"^19.0.0"}},"node_modules/react":{"version":"19.0.0"}}}')

        result = inspect_project(self.root)

        self.assertEqual(result["package_managers"], ["cargo", "npm", "uv"])
        self.assertEqual([row["path"] for row in result["lockfiles"] if row["present"]],
                         ["Cargo.lock", "package-lock.json", "uv.lock"])
        self.assertEqual(
            result["resolved_dependencies"],
            [
                {"ecosystem": "cargo", "name": "serde", "version": "1.0.219", "source": "Cargo.lock:package"},
                {"ecosystem": "npm", "name": "react", "version": "19.0.0", "source": "package-lock.json:packages.node_modules/react"},
                {"ecosystem": "pypi", "name": "httpx", "version": "0.28.1", "source": "uv.lock:package"},
            ],
        )
        self.assertNotIn("frameworks", result["unknowns"])

    def test_typescript_package_is_language_evidence_without_tsconfig(self):
        self.write("package.json", '{"dependencies":{"typescript":"^5.0.0"}}')

        result = inspect_project(self.root)

        self.assertEqual(result["existing_project"]["languages"], ["javascript", "typescript"])

    def test_tsconfig_jsonc_comments_and_trailing_commas_are_valid_evidence(self):
        self.write("tsconfig.json", '''{
  // comment with a quote " and bracket }
  "compilerOptions": {
    "baseUrl": "https://example.test/path/*literal*/,//literal",
    "strict": true, /* comment */
  },
  "include": ["src/**/*.ts",],
}''')

        result = inspect_project(self.root)

        self.assertEqual(result["existing_project"]["languages"], ["typescript"])
        self.assertEqual(result["manifests"][0]["status"], "read")
        self.assertEqual(result["errors"], [])

    def test_tsconfig_with_utf8_bom_is_parsed(self):
        (self.root / "tsconfig.json").write_bytes(b'\xef\xbb\xbf{"compilerOptions":{},}')

        result = inspect_project(self.root)

        self.assertEqual(result["existing_project"]["languages"], ["typescript"])
        self.assertEqual(result["manifests"][0]["status"], "read")

    def test_tsconfig_malformed_jsonc_does_not_create_evidence(self):
        for content in ('{,}', '{"x": [,]}', '{"x": 1,,}', '{"x": 1/*unfinished',
                        '{"x": 1/*comment*/2}', '{"x": "unterminated // }'):
            with self.subTest(content=content):
                self.write("tsconfig.json", content)
                result = inspect_project(self.root)
                self.assertEqual(result["manifests"][0]["status"], "invalid")
                self.assertEqual(result["existing_project"]["languages"], [])

    def test_tsconfig_non_json_numeric_constants_are_invalid(self):
        self.write("tsconfig.json", '{"compilerOptions":{"value": NaN}}')

        result = inspect_project(self.root)

        self.assertEqual(result["manifests"][0]["status"], "invalid")
        self.assertEqual(result["existing_project"]["languages"], [])

    def test_npm_json_nonstandard_constants_are_invalid(self):
        for name, section in (("package.json", "manifests"), ("package-lock.json", "lockfiles")):
            for constant in ("NaN", "Infinity", "-Infinity"):
                with self.subTest(name=name, constant=constant):
                    self.write(name, '{"value": ' + constant + '}')
                    result = inspect_project(self.root)
                    row = next(row for row in result[section] if row["path"] == name)
                    self.assertEqual(row["status"], "invalid")
                    self.assertTrue(any(error["path"] == name for error in result["errors"]))
                    (self.root / name).unlink()

    def test_detected_lockfiles_without_parsers_are_not_labeled_read(self):
        for name in ("pnpm-lock.yaml", "yarn.lock", "poetry.lock"):
            self.write(name, "lockfile contents are detected but not parsed\n")

        result = inspect_project(self.root)

        present = {row["path"]: row for row in result["lockfiles"] if row["present"]}
        self.assertEqual(set(present), {"pnpm-lock.yaml", "yarn.lock", "poetry.lock"})
        self.assertTrue(all(row["status"] == "detected" for row in present.values()))
        self.assertEqual(result["package_managers"], [])

    def test_framework_evidence_does_not_claim_a_selected_framework(self):
        self.write("package.json", '{"dependencies":{"express":"^5.0.0","react":"^19.0.0"}}')

        result = inspect_project(self.root)

        self.assertEqual(result["existing_project"]["frameworks"], [])
        self.assertEqual(
            result["framework_evidence"],
            [{"name": "express", "source": "package.json:dependencies.express"},
             {"name": "react", "source": "package.json:dependencies.react"}],
        )
        self.assertEqual(result["unknowns"], ["frameworks.additional", "runtimes.node"])

    def test_framework_detection_is_ecosystem_specific_and_partial(self):
        self.write("Cargo.toml", '[dependencies]\nreact = "1"\n')
        self.write("package.json", '{"dependencies":{"fastapi":"1","next":"15"}}')
        self.write("pyproject.toml", '[project]\ndependencies = ["Flask>=3", "next>=1"]\n')

        result = inspect_project(self.root)

        self.assertEqual(result["framework_evidence"], [
            {"name": "next", "source": "package.json:dependencies.next"},
            {"name": "Flask", "source": "pyproject.toml:project.dependencies"},
        ])
        self.assertIn("frameworks.additional", result["unknowns"])

    def test_next_dependency_is_named_framework_evidence(self):
        self.write("package.json", '{"dependencies":{"next":"15.1.0"}}')

        result = inspect_project(self.root)

        self.assertEqual(result["framework_evidence"], [
            {"name": "next", "source": "package.json:dependencies.next"}
        ])
        self.assertEqual(result["existing_project"]["frameworks"], [])

    def test_explicit_unknowns_and_tsconfig_presence(self):
        self.write("package.json", '{"dependencies":{"typescript":"^5.0.0"}}')
        self.write("tsconfig.json", '{}')

        result = inspect_project(self.root)

        self.assertEqual(result["declared_runtimes"], [])
        self.assertIn("runtimes.node", result["unknowns"])
        self.assertEqual([row["path"] for row in result["manifests"]], ["package.json", "tsconfig.json"])
        self.assertEqual(result["existing_project"]["languages"], ["javascript", "typescript"])

    def test_rejects_a_symlinked_manifest_without_reading_its_target(self):
        outside = self.root.parent / "outside-project-inspector-secret.json"
        outside.write_text('{"dependencies":{"secret-package":"1.0.0"}}', encoding="utf-8")
        self.addCleanup(outside.unlink)
        (self.root / "package.json").symlink_to(outside)

        result = inspect_project(self.root)

        self.assertEqual(result["existing_project"]["languages"], [])
        self.assertEqual(result["manifests"], [{"path": "package.json", "status": "rejected", "error": "not a single-link regular file"}])
        self.assertNotIn("secret-package", json.dumps(result))
        self.assertEqual(result["errors"], [{"path": "package.json", "message": "not a single-link regular file"}])

    def test_rejects_hardlinks_special_files_and_symlinked_roots(self):
        source = self.write("source.json", '{}')
        os.link(source, self.root / "package.json")
        os.mkfifo(self.root / "Cargo.toml")
        result = inspect_project(self.root)
        self.assertEqual(len(result["errors"]), 2)
        self.assertNotIn("source.json", json.dumps(result))
        link = self.root.parent / "project-inspector-root-link"
        link.symlink_to(self.root, target_is_directory=True)
        self.addCleanup(link.unlink)
        with self.assertRaisesRegex(ValueError, "non-symlink directory"):
            inspect_project(link)

    def test_rejects_symlink_in_project_root_ancestry_and_trailing_slash(self):
        (self.root / "actual").mkdir()
        (self.root / "actual" / "project").mkdir()
        (self.root / "link").symlink_to(self.root / "actual", target_is_directory=True)
        for path in (self.root / "link" / "project", str(self.root / "link") + "/"):
            with self.subTest(path=path):
                with self.assertRaisesRegex(ValueError, "non-symlink directory"):
                    inspect_project(path)

    def test_large_nonregular_file_is_rejected_before_byte_limit(self):
        (self.root / "package.json").mkdir()
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, descriptor)
        info = os.stat(self.root / "package.json")
        fake_info = mock.Mock(st_mode=info.st_mode, st_nlink=1, st_size=1024)
        with mock.patch("mcp.project_inspector.os.fstat", return_value=fake_info):
            with self.assertRaisesRegex(ValueError, "not a single-link regular file"):
                _read_root_file(descriptor, "package.json", 10)

    def test_bounds_file_reads_and_ignores_recursive_or_unlisted_files(self):
        self.write("package.json", '{"name":"' + ('x' * 270000) + '"}')
        nested = self.root / "nested"
        nested.mkdir()
        (nested / "package.json").write_text('{"dependencies":{"nested-secret":"1.0.0"}}')
        self.write("unlisted.env", "TOKEN=do-not-return")

        result = inspect_project(self.root)

        self.assertEqual(result["manifests"][0]["status"], "rejected")
        self.assertNotIn("nested-secret", json.dumps(result))
        self.assertNotIn("do-not-return", json.dumps(result))

    def test_unreadable_manifests_disclose_unknown_dependency_evidence(self):
        self.write("Cargo.toml", "not valid = [")
        self.write("pyproject.toml", "invalid = [")
        self.write("package.json", "[]")

        result = inspect_project(self.root)

        for ecosystem, manifest in (("cargo", "Cargo.toml"), ("pypi", "pyproject.toml"),
                                    ("npm", "package.json")):
            self.assertIn(f"dependencies.{ecosystem}.{manifest}", result["unknowns"])

    def test_array_manifest_is_invalid_instead_of_crashing(self):
        self.write("package.json", "[]")

        result = inspect_project(self.root)

        self.assertEqual(result["manifests"], [
            {"path": "package.json", "status": "invalid", "error": "manifest root must be an object"}
        ])
        self.assertEqual(result["errors"], [
            {"path": "package.json", "message": "manifest root must be an object"}
        ])
        self.assertEqual(result["existing_project"]["languages"], [])

    def test_deep_json_manifest_is_invalid_and_stdio_continues(self):
        self.write("package.json", "[" * 1200 + "]" * 1200)
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "inspect_project", "arguments": {"path": str(self.root)}}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
        completed = subprocess.run(
            [sys.executable, "-m", "mcp.server"],
            input="".join(json.dumps(request) + "\n" for request in requests),
            capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(len(responses), 2)
        inspection = json.loads(responses[0]["result"]["content"][0]["text"])["data"]
        self.assertEqual(responses[0]["result"]["isError"], False)
        message = inspection["manifests[0]"]["error"]
        self.assertIn(message, {"invalid manifest syntax or encoding", "manifest root must be an object"})
        self.assertEqual(inspection["manifests[0]"], {
            "path": "package.json", "status": "invalid", "error": message}
        )
        self.assertEqual(inspection["errors[0]"], {
            "path": "package.json", "message": message}
        )
        self.assertEqual(responses[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_deep_toml_manifest_is_invalid_and_stdio_continues(self):
        self.write("pyproject.toml", "value = " + "[" * 1200 + "]" * 1200)
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "inspect_project", "arguments": {"path": str(self.root)}}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
        completed = subprocess.run(
            [sys.executable, "-m", "mcp.server"],
            input="".join(json.dumps(request) + "\n" for request in requests),
            capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(len(responses), 2)
        inspection = json.loads(responses[0]["result"]["content"][0]["text"])["data"]
        self.assertEqual(responses[0]["result"]["isError"], False)
        self.assertEqual(inspection["manifests[0]"], {
            "path": "pyproject.toml", "status": "invalid", "error": "invalid manifest syntax or encoding"}
        )
        self.assertEqual(inspection["errors[0]"], {
            "path": "pyproject.toml", "message": "invalid manifest syntax or encoding"}
        )
        self.assertEqual(responses[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_scalar_lockfile_is_invalid_instead_of_crashing(self):
        self.write("package-lock.json", "null")

        result = inspect_project(self.root)

        self.assertEqual([row for row in result["lockfiles"] if row["present"]], [
            {"path": "package-lock.json", "present": True, "status": "invalid", "bytes": 4, "error": "lockfile root must be an object"}
        ])
        self.assertEqual(result["errors"], [
            {"path": "package-lock.json", "message": "lockfile root must be an object"}
        ])

    def test_non_object_npm_packages_reports_invalid_lockfile(self):
        self.write("package-lock.json", '{"packages": []}')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [])
        self.assertEqual(result["errors"], [
            {"path": "package-lock.json", "message": "lockfile packages must be an object"}
        ])
        self.assertEqual(next(row for row in result["lockfiles"] if row["present"])["status"], "invalid")

    def test_non_array_toml_lock_packages_reports_invalid_lockfile(self):
        self.write("Cargo.lock", "package = {}")

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [])
        self.assertEqual(result["errors"], [
            {"path": "Cargo.lock", "message": "lockfile package must be an array"}
        ])
        self.assertEqual(next(row for row in result["lockfiles"] if row["present"])["status"], "invalid")

    def test_malformed_npm_lock_entries_are_unknown_without_losing_valid_entries(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "node_modules/valid": {"version": "1.0.0"},
            "node_modules/invalid": [],
            "node_modules/missing-version": {"name": "missing-version"},
            "node_modules/nested": {"version": {"number": "1.0.0"}},
            "node_modules/unnamed": {"version": "2.0.0", "name": []},
        }}))

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "npm", "name": "valid", "version": "1.0.0",
             "source": "package-lock.json:packages.node_modules/valid"},
        ])
        self.assertIn("resolved_dependencies.npm.node_modules/unnamed.name", result["unknowns"])
        for path in ("node_modules/invalid", "node_modules/missing-version", "node_modules/nested"):
            self.assertIn(f"resolved_dependencies.npm.{path}", result["unknowns"])

    def test_npm_lock_uses_package_metadata_identity_and_preserves_alias(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "node_modules/alias": {"name": "real-package", "version": "1.0.0"},
            "node_modules/app/node_modules/@alias/thing": {"name": "@real/thing", "version": "2.0.0"},
        }}))

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "npm", "name": "@real/thing", "alias": "@alias/thing", "version": "2.0.0",
             "source": "package-lock.json:packages.node_modules/app/node_modules/@alias/thing"},
            {"ecosystem": "npm", "name": "real-package", "alias": "alias", "version": "1.0.0",
             "source": "package-lock.json:packages.node_modules/alias"},
        ])

    def test_npm_alias_without_lock_identity_is_unknown_not_a_package_name(self):
        self.write("package.json", '{"dependencies":{"alias":"npm:real-package@^1"}}')
        self.write("package-lock.json", '{"packages":{"node_modules/alias":{"version":"1.2.0"}}}')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [])
        self.assertIn("resolved_dependencies.npm.node_modules/alias.name", result["unknowns"])

    def test_npm_lock_root_alias_declaration_without_metadata_remains_unknown(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "": {"dependencies": {"alias": "npm:real-package@1"}},
            "node_modules/alias": {"version": "1.0.0"},
        }}))

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [])
        self.assertIn("resolved_dependencies.npm.node_modules/alias.name", result["unknowns"])

    def test_npm_lock_nested_alias_declaration_without_metadata_remains_unknown(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "node_modules/parent": {
                "version": "1.0.0",
                "dependencies": {"alias": "npm:real-package@1"},
            },
            "node_modules/parent/node_modules/alias": {"version": "1.0.0"},
        }}))

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "npm", "name": "parent", "version": "1.0.0",
             "source": "package-lock.json:packages.node_modules/parent"},
        ])
        self.assertIn(
            "resolved_dependencies.npm.node_modules/parent/node_modules/alias.name",
            result["unknowns"],
        )

    def test_npm_lock_scoped_nested_alias_without_metadata_remains_unknown(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "node_modules/parent": {
                "version": "1.0.0",
                "dependencies": {"@alias/thing": "npm:@real/thing@2"},
            },
            "node_modules/parent/node_modules/@alias/thing": {"version": "2.0.0"},
        }}))

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "npm", "name": "parent", "version": "1.0.0",
             "source": "package-lock.json:packages.node_modules/parent"},
        ])
        self.assertIn(
            "resolved_dependencies.npm.node_modules/parent/node_modules/@alias/thing.name",
            result["unknowns"],
        )

    def test_npm_lock_nested_alias_metadata_preserves_real_identity(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "node_modules/parent": {
                "version": "1.0.0",
                "dependencies": {"alias": "npm:real-package@1"},
            },
            "node_modules/parent/node_modules/alias": {
                "name": "real-package",
                "version": "1.0.0",
            },
        }}))

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "npm", "name": "parent", "version": "1.0.0",
             "source": "package-lock.json:packages.node_modules/parent"},
            {"ecosystem": "npm", "name": "real-package", "alias": "alias", "version": "1.0.0",
             "source": "package-lock.json:packages.node_modules/parent/node_modules/alias"},
        ])

    def test_npm_lock_unrelated_nested_package_keeps_path_identity(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "node_modules/parent": {
                "version": "1.0.0",
                "dependencies": {"alias": "npm:real-package@1"},
            },
            "node_modules/parent/node_modules/ordinary": {"version": "2.0.0"},
        }}))

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "npm", "name": "ordinary", "version": "2.0.0",
             "source": "package-lock.json:packages.node_modules/parent/node_modules/ordinary"},
            {"ecosystem": "npm", "name": "parent", "version": "1.0.0",
             "source": "package-lock.json:packages.node_modules/parent"},
        ])

    def test_npm_lock_hoisted_nested_alias_without_metadata_remains_unknown(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "node_modules/parent": {
                "version": "1.0.0",
                "dependencies": {"alias": "npm:real-package@1"},
            },
            "node_modules/alias": {"version": "1.0.0"},
        }}))

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "npm", "name": "parent", "version": "1.0.0",
             "source": "package-lock.json:packages.node_modules/parent"},
        ])
        self.assertIn("resolved_dependencies.npm.node_modules/alias.name", result["unknowns"])

    def test_npm_partially_hoisted_alias_is_unknown_but_unrelated_path_is_preserved(self):
        self.write("package-lock.json", json.dumps({"packages": {
            "node_modules/a": {"version": "1"},
            "node_modules/a/node_modules/b": {
                "version": "1", "dependencies": {"alias": "npm:real@1.0.0"},
            },
            "node_modules/a/node_modules/alias": {"version": "1.0.0"},
            "node_modules/other/node_modules/alias": {"version": "2.0.0"},
        }}))
        result = inspect_project(self.root)
        self.assertIn("resolved_dependencies.npm.node_modules/a/node_modules/alias.name", result["unknowns"])
        alias_rows = [row for row in result["resolved_dependencies"] if row["name"] == "alias"]
        self.assertEqual(alias_rows, [{"ecosystem": "npm", "name": "alias", "version": "2.0.0",
                                      "source": "package-lock.json:packages.node_modules/other/node_modules/alias"}])

    def test_npm_root_optional_and_peer_aliases_without_lock_root_are_unknown(self):
        for group in ("optionalDependencies", "peerDependencies"):
            with self.subTest(group=group):
                self.write("package.json", json.dumps({group: {"alias": "npm:real@1"}}))
                self.write("package-lock.json", json.dumps({"packages": {
                    "node_modules/alias": {"version": "1.0.0"},
                }}))
                result = inspect_project(self.root)
                self.assertEqual(result["resolved_dependencies"], [])
                self.assertIn("resolved_dependencies.npm.node_modules/alias.name", result["unknowns"])

    def test_npm_lock_invalid_name_metadata_is_not_assumed_to_be_path_name(self):
        self.write("package-lock.json", '{"packages":{"node_modules/alias":{"name":[],"version":"1.0.0"}}}')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [])
        self.assertIn("resolved_dependencies.npm.node_modules/alias.name", result["unknowns"])

    def test_npm_workspace_path_uses_metadata_name(self):
        self.write("package-lock.json", '{"packages":{"packages/app":{"name":"app","version":"1.0.0"}}}')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "npm", "name": "app", "version": "1.0.0", "source": "package-lock.json:packages.packages/app"}
        ])

    def test_npm_workspace_path_without_metadata_name_remains_unknown(self):
        self.write("package-lock.json", '{"packages":{"packages/app":{"version":"1.0.0"}}}')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [])
        self.assertIn("resolved_dependencies.npm.packages/app.name", result["unknowns"])

    def test_unsupported_npm_dependency_groups_are_disclosed(self):
        self.write("package.json", json.dumps({
            "peerDependencies": {"react": "^19"},
            "optionalDependencies": {"typescript": "^5"},
            "bundledDependencies": ["other"],
        }))

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [])
        self.assertNotIn("typescript", result["existing_project"]["languages"])
        for group in ("peerDependencies", "optionalDependencies", "bundledDependencies"):
            self.assertIn(f"dependencies.npm.package.json:{group}", result["unknowns"])

    def test_unsupported_declarations_and_detected_lockfiles_are_unknown(self):
        self.write("Cargo.toml", '''[build-dependencies]
cc = "1"
[target.'cfg(unix)'.dependencies]
libc = "1"
''')
        self.write("pyproject.toml", '''[project]
dynamic = ["dependencies", "optional-dependencies"]
[tool.poetry.dependencies]
requests = "^2"
''')
        self.write("pnpm-lock.yaml", "lockfileVersion: '9.0'\n")
        self.write("package-lock.json", '{"lockfileVersion":1,"dependencies":{"x":{"version":"1.0"}}}')

        result = inspect_project(self.root)

        for unknown in (
            "dependencies.cargo.Cargo.toml:build-dependencies",
            "dependencies.cargo.Cargo.toml:target",
            "dependencies.pypi.pyproject.toml:project.dynamic.dependencies",
            "dependencies.pypi.pyproject.toml:project.dynamic.optional-dependencies",
            "dependencies.pypi.pyproject.toml:tool.poetry.dependencies",
            "resolved_dependencies.pnpm.pnpm-lock.yaml",
            "resolved_dependencies.npm.package-lock.json:dependencies",
        ):
            self.assertIn(unknown, result["unknowns"])

    def test_malformed_dependency_declarations_are_explicitly_unknown(self):
        self.write("Cargo.toml", '''dependencies = []
dev-dependencies = "invalid"
[workspace]
dependencies = ["invalid"]
''')
        self.write("package.json", '{"dependencies":[],"devDependencies":"invalid"}')
        self.write("pyproject.toml", '''project = "invalid"
dependency-groups = "invalid"
''')

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [])
        self.assertEqual(result["unknowns"], [
            "dependencies.cargo.Cargo.toml:dependencies",
            "dependencies.cargo.Cargo.toml:dev-dependencies",
            "dependencies.cargo.Cargo.toml:workspace.dependencies",
            "dependencies.npm.package.json:dependencies",
            "dependencies.npm.package.json:devDependencies",
            "dependencies.pypi.pyproject.toml:dependency-groups",
            "dependencies.pypi.pyproject.toml:project",
            "frameworks",
            "runtimes.node",
            "runtimes.python",
            "runtimes.rust",
        ])

    def test_malformed_dependency_entries_keep_valid_siblings(self):
        self.write("Cargo.toml", '''[dependencies]
serde = "1.0"
invalid = []
version-shape = { version = [] }
''')
        self.write("package.json", '{"dependencies":{"valid":"1.0.0","invalid":[]},"devDependencies":{"typescript":[]}}')
        self.write("pyproject.toml", '''[project]
dependencies = ["httpx>=0.27", 42, "not a valid requirement!"]
[project.optional-dependencies]
test = "invalid"
[dependency-groups]
dev = ["pytest>=8", {include-group = 42}]
''')

        result = inspect_project(self.root)

        self.assertEqual([row["name"] for row in result["dependencies"]], ["serde", "valid", "httpx", "pytest"])
        self.assertEqual(result["existing_project"]["languages"], ["javascript", "python", "rust"])
        for unknown in (
            "dependencies.cargo.Cargo.toml:dependencies.invalid",
            "dependencies.cargo.Cargo.toml:dependencies.version-shape",
            "dependencies.npm.package.json:dependencies.invalid",
            "dependencies.npm.package.json:devDependencies.typescript",
            "dependencies.pypi.pyproject.toml:project.dependencies",
            "dependencies.pypi.pyproject.toml:project.optional-dependencies.test",
            "dependencies.pypi.pyproject.toml:dependency-groups.dev",
        ):
            self.assertIn(unknown, result["unknowns"])

    def test_conditional_python_and_npm_aliases_do_not_claim_unconditional_evidence(self):
        self.write("pyproject.toml", '[project]\ndependencies = ["Flask>=3; python_version < \\\"3.12\\\""]\n')
        self.write("package.json", '{"dependencies":{"react":"npm:other@1","typescript":"npm:other@1"}}')

        result = inspect_project(self.root)

        python_row = next(row for row in result["dependencies"] if row["ecosystem"] == "pypi")
        self.assertEqual(python_row["marker"], 'python_version < "3.12"')
        self.assertNotIn("typescript", result["existing_project"]["languages"])
        self.assertEqual(result["framework_evidence"], [
            {"name": "Flask", "source": "pyproject.toml:project.dependencies"}
        ])
        self.assertIn("dependencies.npm.package.json:dependencies.react.alias", result["unknowns"])
        self.assertIn("dependencies.npm.package.json:dependencies.typescript.alias", result["unknowns"])

    def test_pep508_extras_are_separate_from_version_constraint(self):
        self.write("pyproject.toml", '[project]\ndependencies = ["uvicorn[standard]>=0.30"]\n')

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [
            {"ecosystem": "pypi", "name": "uvicorn", "group": "runtime", "extras": ["standard"],
             "requirement": ">=0.30", "source": "pyproject.toml:project.dependencies"}
        ])

    def test_python_optional_dependency_group_is_reported(self):
        self.write("pyproject.toml", '''[project]
dependencies = ["httpx>=0.27"]
[project.optional-dependencies]
test = ["pytest>=8", "coverage[toml]>=7"]
''')

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [
            {"ecosystem": "pypi", "name": "coverage", "group": "optional:test", "extras": ["toml"],
             "requirement": ">=7", "source": "pyproject.toml:project.optional-dependencies.test"},
            {"ecosystem": "pypi", "name": "httpx", "group": "runtime", "requirement": ">=0.27",
             "source": "pyproject.toml:project.dependencies"},
            {"ecosystem": "pypi", "name": "pytest", "group": "optional:test", "requirement": ">=8",
             "source": "pyproject.toml:project.optional-dependencies.test"},
        ])

    def test_python_dependency_groups_are_reported_separately(self):
        self.write("pyproject.toml", '''[dependency-groups]
test = ["pytest>=8", {include-group = "lint"}]
lint = ["ruff>=0.8"]
''')

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [
            {"ecosystem": "pypi", "name": "pytest", "group": "dependency-group:test", "requirement": ">=8",
             "source": "pyproject.toml:dependency-groups.test"},
            {"ecosystem": "pypi", "name": "ruff", "group": "dependency-group:lint", "requirement": ">=0.8",
             "source": "pyproject.toml:dependency-groups.lint"},
        ])
        self.assertIn("dependencies.pypi.pyproject.toml:dependency-groups.test.include-group", result["unknowns"])

    def test_cargo_workspace_dependencies_are_reported_separately(self):
        self.write("Cargo.toml", '''[workspace]
members = ["crates/api"]
[workspace.dependencies]
serde = "1.0"
local = { path = "crates/local" }
''')

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [
            {"ecosystem": "cargo", "name": "local", "group": "workspace", "requirement": "",
             "source": "Cargo.toml:workspace.dependencies.local"},
            {"ecosystem": "cargo", "name": "serde", "group": "workspace", "requirement": "1.0",
             "source": "Cargo.toml:workspace.dependencies.serde"},
        ])

    def test_cargo_renamed_dependency_preserves_package_identity_and_alias(self):
        self.write("Cargo.toml", '''[dependencies]
json = { package = "serde_json", version = "1" }
''')

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [
            {"ecosystem": "cargo", "name": "serde_json", "alias": "json", "group": "runtime",
             "requirement": "1", "source": "Cargo.toml:dependencies.json"}
        ])

    def test_cargo_inline_dependency_table_keeps_the_requirement(self):
        self.write("Cargo.toml", '[dependencies]\nserde = { version = "1.0", features = ["derive"] }\n')

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [
            {"ecosystem": "cargo", "name": "serde", "group": "runtime", "requirement": "1.0",
             "source": "Cargo.toml:dependencies.serde"}
        ])

    def test_cargo_workspace_inheritance_is_not_a_resolved_requirement(self):
        self.write("Cargo.toml", '[dependencies]\nserde = { workspace = true }\n')

        result = inspect_project(self.root)

        self.assertIn("dependencies.cargo.Cargo.toml:dependencies.serde.workspace", result["unknowns"])
        self.assertEqual(result["dependencies"][0]["requirement"], "")

    def test_cargo_inline_dependency_without_version_is_not_omitted(self):
        self.write("Cargo.toml", '[dependencies]\nlocal = { path = "../local" }\n')

        result = inspect_project(self.root)

        self.assertEqual(result["dependencies"], [
            {"ecosystem": "cargo", "name": "local", "group": "runtime", "requirement": "",
             "source": "Cargo.toml:dependencies.local"}
        ])

    def test_uv_lock_normalizes_root_project_names(self):
        for source in ("virtual", "editable"):
            with self.subTest(source=source):
                self.write("pyproject.toml", '[project]\nname = "My_App"\nversion = "0.1.0"\n')
                self.write("uv.lock", '[[package]]\nname = "my-app"\nversion = "0.1.0"\n'
                           + f'source = {{ {source} = "." }}\n')
                result = inspect_project(self.root)
                self.assertEqual(result["resolved_dependencies"], [])
                self.assertNotIn("resolved_dependencies.pypi.uv.lock:root", result["unknowns"])

    def test_uv_lock_blank_project_identity_is_not_excluded(self):
        for name, version in (("", "1"), ("project", ""), (" ", "1"), ("project", " ")):
            with self.subTest(name=name, version=version):
                self.write("pyproject.toml", f'[project]\nname = "{name}"\nversion = "{version}"\n')
                self.write("uv.lock", f'[[package]]\nname = "{name}"\nversion = "{version}"\n'
                           'source = { editable = "." }\n')
                result = inspect_project(self.root)
                self.assertEqual(len(result["resolved_dependencies"]), 1)
                self.assertIn("resolved_dependencies.pypi.uv.lock:root", result["unknowns"])

    def test_uv_lock_omits_root_project_with_matching_identity_and_local_source(self):
        self.write("pyproject.toml", '[project]\nname = "my-app"\nversion = "0.1.0"\n')
        self.write("uv.lock", '''[[package]]
name = "my-app"
version = "0.1.0"
source = { virtual = "." }
[[package]]
name = "httpx"
version = "0.28.1"
source = { registry = "https://pypi.org/simple" }
''')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "pypi", "name": "httpx", "version": "0.28.1", "source": "uv.lock:package"}
        ])

    def test_uv_lock_local_root_with_incomplete_project_identity_is_unknown(self):
        self.write("pyproject.toml", '[project]\nname = "my-app"\ndynamic = ["version"]\n')
        self.write("uv.lock", '[[package]]\nname = "my-app"\nversion = "0.1.0"\nsource = { editable = "." }\n')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"][0]["name"], "my-app")
        self.assertIn("resolved_dependencies.pypi.uv.lock:root", result["unknowns"])

    def test_uv_lock_retains_same_name_external_and_different_local_version(self):
        self.write("pyproject.toml", '[project]\nname = "my-app"\nversion = "0.1.0"\n')
        self.write("uv.lock", '''[[package]]
name = "my-app"
version = "0.1.0"
source = { registry = "https://pypi.org/simple" }
[[package]]
name = "my-app"
version = "0.2.0"
source = { editable = "." }
''')

        result = inspect_project(self.root)

        self.assertEqual([row["version"] for row in result["resolved_dependencies"]], ["0.1.0", "0.2.0"])
        self.assertIn("resolved_dependencies.pypi.uv.lock:root", result["unknowns"])

    def test_uv_lock_omits_matching_editable_root(self):
        self.write("pyproject.toml", '[project]\nname = "my-app"\nversion = "0.1.0"\n')
        self.write("uv.lock", '[[package]]\nname = "my-app"\nversion = "0.1.0"\nsource = { editable = "." }\n')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [])

    def test_cargo_lock_omits_the_root_project_package(self):
        self.write("Cargo.toml", '[package]\nname = "api"\nversion = "0.1.0"\n')
        self.write("Cargo.lock", '''version = 4
[[package]]
name = "api"
version = "0.1.0"
[[package]]
name = "serde"
version = "1.0.219"
''')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "cargo", "name": "serde", "version": "1.0.219", "source": "Cargo.lock:package"}
        ])

    def test_cargo_lock_keeps_external_package_sharing_root_name_and_version(self):
        self.write("Cargo.toml", '[package]\nname = "api"\nversion = "0.1.0"\n')
        self.write("Cargo.lock", '''version = 4
[[package]]
name = "api"
version = "0.1.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
''')

        result = inspect_project(self.root)

        self.assertEqual(result["resolved_dependencies"], [
            {"ecosystem": "cargo", "name": "api", "version": "0.1.0", "source": "Cargo.lock:package"}
        ])

    def test_malformed_nested_values_report_unknown_and_stdio_survives_ping(self):
        self.write("Cargo.toml", 'package = []\n[dependencies]\ninvalid = { version = [] }\n')
        self.write("Cargo.lock", '[[package]]\nname = "valid"\nversion = "1"\n[[package]]\nname = []\nversion = "2"\n')
        self.write("uv.lock", 'package = [42, {name = "invalid", version = []}]')
        self.write("package.json", '{"dependencies":[],"engines":{"node":[]}}')
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "inspect_project", "arguments": {"path": str(self.root)}}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
        completed = subprocess.run([sys.executable, "-m", "mcp.server"],
            input="".join(json.dumps(request) + "\n" for request in requests),
            capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(len(responses), 2)
        self.assertFalse(responses[0]["result"]["isError"])
        inspection = json.loads(responses[0]["result"]["content"][0]["text"])["data"]
        self.assertEqual(inspection["resolved_dependencies[0]"],
            {"ecosystem": "cargo", "name": "valid", "version": "1", "source": "Cargo.lock:package"}
        )
        unknowns = [value for key, value in inspection.items() if key.startswith("unknowns[")]
        offset = json.loads(responses[0]["result"]["content"][0]["text"])["pagination"]["next_offset"]
        while offset is not None:
            follow_up = run_stdio([{"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "inspect_project", "arguments": {"path": str(self.root), "offset": offset,
                    "limit": 25, "max_bytes": 16384}}}])
            page = json.loads(json.loads(follow_up.stdout)["result"]["content"][0]["text"])
            unknowns.extend(value for key, value in page["data"].items() if key.startswith("unknowns["))
            offset = page["pagination"]["next_offset"]
        for unknown in ("runtimes.rust", "runtimes.node", "resolved_dependencies.cargo.Cargo.lock:package",
                        "resolved_dependencies.pypi.uv.lock:package"):
            self.assertIn(unknown, unknowns)
        self.assertEqual(responses[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_stdio_process_reports_invalid_documents_and_continues(self):
        self.write("package.json", "[]")
        self.write("Cargo.lock", "package = {}")
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "inspect_project", "arguments": {"path": str(self.root)}}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
        completed = subprocess.run(
            [sys.executable, "-m", "mcp.server"],
            input="".join(json.dumps(request) + "\n" for request in requests),
            capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(len(responses), 2)
        inspection = json.loads(responses[0]["result"]["content"][0]["text"])["data"]
        self.assertEqual(responses[0]["result"]["isError"], False)
        self.assertEqual([inspection[f"errors[{index}]"]["path"] for index in range(2)], ["package.json", "Cargo.lock"])
        self.assertEqual(responses[1], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_cli_escapes_unpaired_surrogates_and_roundtrips_unicode(self):
        self.write("package.json", '{"dependencies":{"\\ud800":"1.0.0","café":"2.0.0"}}')
        environment = os.environ.copy()
        environment["PYTHONIOENCODING"] = "utf-8"
        completed = subprocess.run(
            [sys.executable, "-m", "mcp.project_inspector", str(self.root)],
            capture_output=True, cwd=Path(__file__).parents[1], env=environment, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", errors="replace"))
        result = json.loads(completed.stdout.decode("ascii"))
        self.assertEqual({row["name"] for row in result["dependencies"]}, {"\ud800", "café"})

    def test_cli_prints_json_and_reports_invalid_roots_without_local_paths(self):
        self.write("package.json", '{"name":"web"}')
        command = [sys.executable, "-m", "mcp.project_inspector", str(self.root)]
        completed = subprocess.run(command, capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["existing_project"]["languages"], ["javascript"])
        completed = subprocess.run([sys.executable, "-m", "mcp.project_inspector", str(self.root / "missing")],
                                   capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False)
        self.assertEqual(completed.returncode, 2)
        self.assertNotIn(str(self.root), completed.stderr)


if __name__ == "__main__":
    unittest.main()
