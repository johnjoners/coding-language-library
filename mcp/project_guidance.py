"""Suggest caller-run checks from bounded project evidence."""

import re
from typing import Any

if __package__:
    from .build_plans import plan_build
    from .project_inspector import inspect_project
else:
    from build_plans import plan_build
    from project_inspector import inspect_project


_EXECUTION_WARNING = (
    "Every suggested check can execute untrusted project-controlled code and change project "
    "or system state, including through tests, build scripts, compiler plugins, package "
    "lifecycle hooks, environment synchronization, or network access. Run only with caller "
    "authorization in a trusted or isolated environment. Offline flags and no-emit options "
    "do not make execution safe or prevent file changes."
)


def _runtime_evidence(inspection: dict[str, Any], ecosystem: str) -> list[dict[str, Any]]:
    return [row for row in inspection["declared_runtimes"] if row["ecosystem"] == ecosystem]


def _resolved_versions(inspection: dict[str, Any], ecosystem: str) -> list[dict[str, Any]]:
    return [row for row in inspection["resolved_dependencies"] if row["ecosystem"] == ecosystem]


def _pep503_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _valid_pep508_requirement(name: str, requirement: str, marker: str | None) -> bool:
    """Recognize the small requirements subset used for check gating."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        return False
    if marker and re.match(r"\s*[A-Za-z_][A-Za-z0-9_]*\s*(?:==|!=|<=|>=|<|>|~=|===)\s*['\"][^'\"]+['\"]\s*$", marker) is None:
        return False
    return bool(re.fullmatch(r"(?:\s*(?:===|==|!=|<=|>=|<|>|~=)\s*[A-Za-z0-9][A-Za-z0-9.*+!_-]*\s*,?)*", requirement))


def _recipe_reference(recipe: dict[str, Any]) -> dict[str, Any]:
    plan = plan_build(recipe["id"], {"recipes": [recipe]})
    return {key: plan[key] for key in (
        "recipe_id", "digest", "language", "task_kind", "version_requirements", "source_urls"
    )}


def _tool_routes(recipe: dict[str, Any], inventory: dict[str, Any], adapters: dict[str, Any]) -> dict[str, Any]:
    tools = [tool for language in inventory["languages"] for tool in language["tools"]]
    routes = {}
    for kind, route in recipe["tool_routes"].items():
        matches = [tool for tool in tools if tool["name"] == route["name"]]
        source_urls = [{"url": matches[0]["homepage"], "applies_to": f"Catalogued {kind.replace('_', ' ')} package"}] if matches else []
        verification = next((adapter["verification"] for adapter in adapters["adapters"]
                             if adapter.get("name") == route["adapter"]), {})
        tested = (
            verification.get("status") == "tested"
            and verification.get("package") == route["name"]
            and verification.get("language") == recipe["language"]
            and isinstance(verification.get("executable"), str)
            and verification["executable"].endswith("langserver")
            and verification["executable"] in matches[0].get("executables", {}) if matches else False
        )
        arguments = verification.get("arguments", [])
        tested = bool(tested and arguments == ["--stdio"])
        routes[kind] = {
            **route,
            "adapter_pair_status": "tested_elsewhere" if tested else "not_tested",
            "executable": verification.get("executable") if tested else None,
            "arguments": arguments if tested else None,
            "source_urls": source_urls,
            "availability": "unknown",
            "compatibility": "unknown",
            "evidence": "Catalogue record only; no tool was executed for this project.",
            "adapter_evidence": verification if route["adapter"] else None,
        }
    return routes


def guide_build_project(path: str, registry: dict[str, Any], inventory: dict[str, Any], adapters: dict[str, Any]) -> dict[str, Any]:
    """Return evidence and fixed commands without changing the project."""
    inspection = inspect_project(path)
    recipes = {recipe["language"].lower(): recipe for recipe in registry["recipes"]}
    languages = inspection["existing_project"]["languages"]
    specifications = {
        "rust": ("Rust", "rust", "cargo", [{
            "id": "test", "argv": ["cargo", "test", "--locked", "--offline"],
            "purpose": "Run existing Rust tests with the locked dependency graph and no network access.",
            "network": False, "source_url": "https://doc.rust-lang.org/cargo/guide/tests.html",
            "source_evidence": "Cargo.toml and a readable Cargo.lock were detected; tool availability and compatibility were not checked.",
        }]),
        "python": ("Python", "python", "pypi", [{
            "id": "version", "argv": ["uv", "run", "--locked", "python", "--version"],
            "purpose": "Report the Python selected by the existing uv environment without updating its lockfile.",
            "network": False, "source_url": "https://docs.astral.sh/uv/reference/cli/#uv-run",
            "source_evidence": "pyproject.toml and a readable uv.lock were detected; tool availability and compatibility were not checked.",
        }, {
            "id": "test", "argv": ["uv", "run", "--locked", "pytest", "-q"],
            "purpose": "Run existing pytest tests without updating the lockfile.",
            "network": False, "source_url": "https://docs.pytest.org/en/stable/how-to/usage.html",
            "source_evidence": "A pytest declaration and readable uv.lock were detected; tool availability and compatibility were not checked.",
        }]),
        "typescript": ("TypeScript", "node", "npm", [{
            "id": "typecheck", "argv": ["npm", "exec", "--no", "--", "tsc", "--noEmit"],
            "purpose": "Type-check the existing TypeScript project without emitting files.",
            "network": False, "source_url": "https://www.typescriptlang.org/docs/handbook/compiler-options.html",
            "source_urls": ["https://docs.npmjs.com/cli/v11/commands/npm-exec", "https://www.typescriptlang.org/docs/handbook/compiler-options.html"],
            "source_evidence": "TypeScript declarations and a readable package-lock.json were detected; tool availability and compatibility were not checked.",
        }]),
    }
    stacks = []
    for language_id in ("rust", "python", "typescript"):
        if language_id not in languages:
            continue
        language, runtime, ecosystem, checks = specifications[language_id]
        checks = [dict(check) for check in checks]
        for check in checks:
            check["environment_effects"] = "caller_must_verify"
            caution = {
                "python": " uv run can synchronize the environment; --offline and --no-sync are caller choices after verification.",
                "typescript": " npm exec may fetch a missing command package into its cache; --no suppresses its confirmation prompt.",
                "rust": " Cargo may write build artifacts under its target directory.",
            }[language_id]
            if language_id in {"python", "typescript"}:
                check["network"] = "unknown"
            check["source_evidence"] = check["source_evidence"] + caution
            check["execution"] = "caller_authorized_execution_required"
            check["execution_warning"] = _EXECUTION_WARNING
        manifest = {"rust": "Cargo.toml", "python": "pyproject.toml", "typescript": "package.json"}[language_id]
        evidence = [row["source"] for row in inspection["dependencies"]
                    if row["ecosystem"] == ecosystem
                    and (language_id != "typescript" or row["name"] == "typescript")]
        if not evidence and any(row["path"] == manifest and row["status"] == "read"
                               for row in inspection["manifests"]):
            evidence = [manifest]
        if language_id == "typescript" and any(row["path"] == "tsconfig.json" and row["status"] == "read"
                                               for row in inspection["manifests"]):
            evidence.append("tsconfig.json")
        required_paths = {manifest}
        if language_id == "typescript":
            required_paths.add("tsconfig.json")
        evidence_gaps = [
            f"{row['path']}: {row['error']}" for row in inspection["manifests"]
            if row["path"] in required_paths and row["status"] != "read"
        ]
        required_lockfile = {"rust": "Cargo.lock", "python": "uv.lock", "typescript": "package-lock.json"}[language_id]
        lockfile = next(row for row in inspection["lockfiles"] if row["path"] == required_lockfile)
        if lockfile.get("status") != "read":
            evidence_gaps.append(f"{required_lockfile}: no readable matching lockfile evidence")
        if language_id == "typescript" and not any(row["path"] == "tsconfig.json" and row["status"] == "read"
                                                    for row in inspection["manifests"]):
            evidence_gaps.append("tsconfig.json: no readable TypeScript configuration")
        pytest_declarations = [row for row in inspection["dependencies"]
                               if row["ecosystem"] == "pypi" and _pep503_name(row["name"]) == "pytest"]
        if language_id == "python" and "resolved_dependencies.pypi.uv.lock:root" in inspection.get("unknowns", []):
            evidence_gaps.append("uv.lock: root package does not match the current pyproject.toml; checks are disabled")
        if language_id == "python" and pytest_declarations and not all(
                row["group"] == "runtime" and not row.get("marker") for row in pytest_declarations):
            evidence_gaps.append("pyproject.toml: pytest is not provably selected by default uv run; checks are disabled")
        if language_id == "python" and not any(not row.get("marker") for row in pytest_declarations):
            checks = []
        if language_id == "python" and not pytest_declarations:
            evidence_gaps.append("pyproject.toml: no declared pytest dependency")
        if language_id == "python" and any(not _valid_pep508_requirement(
                row["name"], row["requirement"], row.get("marker")) for row in pytest_declarations):
            evidence_gaps.append("pyproject.toml: invalid pytest requirement; caller must review dependency declarations")
        if language_id == "python" and not any(
                row["ecosystem"] == "pypi" and _pep503_name(row["name"]) == "pytest"
                for row in inspection["resolved_dependencies"]):
            evidence_gaps.append("uv.lock: no locked pytest package")
        if language_id == "typescript" and not any(
                row["ecosystem"] == "npm" and row["name"] == "typescript"
                for row in inspection["dependencies"]):
            evidence_gaps.append("package.json: no declared typescript dependency")
        if language_id == "typescript" and not any(
                row["ecosystem"] == "npm" and row["name"] == "typescript"
                for row in inspection["resolved_dependencies"]):
            evidence_gaps.append("package-lock.json: no locked typescript package")
        if language_id == "rust" and lockfile.get("status") == "read" and not inspection.get("cargo_lock_matches_manifest"):
            evidence_gaps.append("Cargo.lock: no matching root package evidence; syntax validity alone is not a verified match")
        if language_id == "typescript" and not inspection.get("typescript_root_package"):
            evidence_gaps.append("package-lock.json: no root typescript package with exact root identity and matching root declaration; nested, transitive, or mismatched alias entries are insufficient")
        relevant_lockfiles = {
            "rust": {"Cargo.lock", "Cargo.toml"},
            "python": {"uv.lock", "poetry.lock", "pyproject.toml"},
            "typescript": {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "package.json", "tsconfig.json"},
        }[language_id]
        if any(error.get("path") in relevant_lockfiles for error in inspection.get("errors", [])):
            evidence_gaps.append("stack-relevant manifest or lockfile evidence was unavailable or invalid; checks are disabled")
        if any(row.get("path") in relevant_lockfiles and row.get("status") in {"rejected", "invalid", "detected"}
               for row in inspection.get("lockfiles", [])):
            evidence_gaps.append("a stack-relevant lockfile was detected but not safely parsed; checks are disabled")
        if language_id in {"python", "typescript"}:
            relevant_locks = ({"uv.lock", "poetry.lock"} if language_id == "python"
                              else {"package-lock.json", "yarn.lock", "pnpm-lock.yaml"})
            present = [row["path"] for row in inspection["lockfiles"]
                       if row["path"] in relevant_locks and row.get("present")]
            if len(present) > 1:
                evidence_gaps.append(f"conflicting present lockfiles: {', '.join(present)}")
            for row in inspection.get("lockfiles", []):
                if row["path"] in relevant_locks and row.get("present") and row.get("status") != "read":
                    evidence_gaps.append(f"{row['path']}: present but not readable or parsed; {row.get('error', row.get('status', 'unknown'))}")
        if evidence_gaps:
            checks = []
        stacks.append({
            "language": language,
            "language_evidence": evidence,
            "runtime_evidence": _runtime_evidence(inspection, runtime),
            "resolved_versions": _resolved_versions(inspection, ecosystem),
            "compatibility": "unknown",
            "compatibility_evidence": {
                "status": "unknown",
                "reason": "No tool execution or supported-version comparison was performed.",
            },
            "compatibility_note": "Detected versions are not compatibility evidence; no tool execution was performed.",
            "tool_availability": "unknown",
            "file_changes": "none",
            "evidence_gaps": evidence_gaps,
            "recipe_reference": _recipe_reference(recipes[language_id]),
            "tool_routes": _tool_routes(recipes[language_id], inventory, adapters),
            "checks": checks,
        })
    return {
        "execution_policy": "caller_authorized_execution_required",
        "execution_warning": _EXECUTION_WARNING,
        "inspection": inspection,
        "stacks": stacks,
        "unknowns": ["No supported Rust, Python, or TypeScript guidance is inferred from JavaScript alone."]
        if not stacks else [],
    }
