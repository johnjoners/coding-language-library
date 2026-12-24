#!/usr/bin/env python3
"""Read-only MCP access to the source-linked language catalogue."""

from __future__ import annotations

import json
import math
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Any

if __package__:
    from .build_plans import plan_build
    from .project_inspector import inspect_project
    from .task_matching import compare_candidates, get_suitability_evidence, recommend_stack
else:
    from build_plans import plan_build
    from project_inspector import inspect_project
    from task_matching import compare_candidates, get_suitability_evidence, recommend_stack

HERE = Path(__file__).resolve().parent
DATA = next((candidate for candidate in (HERE.parent / "data", HERE / "data")
             if (candidate / "inventory.json").is_file()), HERE / "data")
PROTOCOL = "2024-11-05"


def load_inventory() -> dict[str, Any]:
    return json.loads((DATA / "inventory.json").read_text(encoding="utf-8"))


def load_adapters() -> dict[str, Any]:
    return json.loads((DATA / "adapters.json").read_text(encoding="utf-8"))


def load_suitability_profiles() -> dict[str, Any]:
    return json.loads((DATA / "suitability_profiles.json").read_text(encoding="utf-8"))


def norm(value: str) -> str:
    return "".join(ch for ch in value.casefold() if ch.isalnum() or ch in "+#")


def identifiers(row: dict[str, Any]) -> list[str]:
    values = [row["id"], row["name"], *row.get("aliases", [])]
    for source, details in row.get("sources", {}).items():
        values.append(str(details.get("id", "")))
        if source == "github_linguist" and details.get("language_id") is not None:
            values.append(str(details["language_id"]))
        values.extend(details.get("aliases", []))
    return [str(value) for value in values if value]


def get_language(query: str) -> dict[str, Any]:
    key = norm(query)
    exact = [row for row in load_inventory()["languages"]
             if query == row["id"] or any(norm(value) == key for value in identifiers(row))]
    if not exact:
        raise ValueError(f"'{query}' is not in the source-linked inventory")
    if len(exact) > 1:
        raise ValueError(f"'{query}' matches multiple records: {', '.join(row['id'] for row in exact)}")
    return exact[0]


def flatten(value: Any) -> list[str]:
    if isinstance(value, str): return [value]
    if isinstance(value, dict): return [item for child in value.values() for item in flatten(child)]
    if isinstance(value, list): return [item for child in value for item in flatten(child)]
    return []


def package_summary(row: dict[str, Any]) -> dict[str, Any]:
    categories = Counter(category for tool in row["tools"] for category in tool["categories"])
    return {"id": row["id"], "name": row["name"], "aliases": row["aliases"],
            "sources": sorted(row["sources"]), "readiness": row["readiness"],
            "tool_counts": dict(sorted(categories.items())), "tools": [p["name"] for p in row["tools"]],
            "package_identifiers": row["package_identifiers"],
            "homebrew_formulas": [p["name"] for p in row["homebrew_formulas"]]}


def tool_search_index(args: dict[str, Any]) -> str:
    query = str(args.get("query", "")).strip()
    if not query: raise ValueError("query is required")
    key = norm(query)
    index = load_inventory()
    matches = [package_summary(row) for row in index["languages"] if any(key in norm(s) for s in flatten(row))]
    offset = max(0, int(args.get("offset", 0)))
    limit = min(100, max(1, int(args.get("limit", 25))))
    return json.dumps({"total": len(matches), "offset": offset, "limit": limit,
        "source_counts": index["counts"], "results": matches[offset:offset + limit]}, ensure_ascii=False, indent=1)


def readiness_match(row: dict[str, Any], category: str) -> bool:
    filters = {"language-server": "language-server-catalogued", "runtime-or-compiler": "runtime-or-compiler-catalogued",
        "development-tools": "development-tools-catalogued", "package-manager": "package-manager-identifiers-recorded",
        "linguist": "github-language-identified", "wikidata": "wikidata-linked", "pldb": "pldb-listed",
        "single-source": "single-source"}
    if category == "all": return True
    if category not in filters: raise ValueError(f"unknown filter '{category}'; use {', '.join([*filters, 'all'])}")
    return filters[category] in row["readiness"]


def tool_list_shelf(args: dict[str, Any]) -> str:
    index = load_inventory()
    category = str(args.get("filter", "all"))
    rows = [package_summary(row) for row in index["languages"] if readiness_match(row, category)]
    offset = max(0, int(args.get("offset", 0)))
    limit = min(100, max(1, int(args.get("limit", 50))))
    return json.dumps({"generated_at": index["generated_at"], "total": len(rows), "offset": offset,
        "limit": limit, "filter": category, "results": rows[offset:offset + limit]}, ensure_ascii=False, indent=1)


def tool_get_language(args: dict[str, Any]) -> str:
    row = get_language(str(args.get("name", "")))
    lsp_tools = [tool for tool in row["tools"] if "LSP" in tool["categories"]]
    adapter = load_adapters()["adapters"][0]
    verification = adapter.get("verification", {})
    candidates = []
    for tool in lsp_tools:
        binaries = tool.get("executables", {})
        executable = (verification.get("executable") if tool["name"] == verification.get("package")
                     and verification.get("executable") in binaries else next(iter(binaries), None))
        if not executable: continue
        tested = tool["name"] == verification.get("package") and executable == verification.get("executable")
        candidates.append({"status": "tested-with-this-pairing" if tested else "candidate-not-yet-tested",
            "adapter": adapter["url"], "adapter_version": adapter["version"], "adapter_install": adapter["install"],
            "language_server_package": tool["name"], "language_server_install": tool["install"],
            "executable": executable, "mcp_command": adapter["name"],
            "mcp_args": ["--workspace", "<absolute project path>", "--lsp", executable,
                *(["--", *verification.get("arguments", [])] if tested else [])],
            "source_id": tool["source_id"], "tested_mcp_tools": verification.get("mcp_tools", []) if tested else []})
    result = dict(row)
    result["mcp_candidates"] = candidates
    result["use_note"] = "Catalogue evidence does not prove installation or compatibility."
    return json.dumps(result, ensure_ascii=False, indent=1)


def tool_check_tools(args: dict[str, Any]) -> str:
    row = get_language(str(args.get("name", "")))
    candidates: set[str] = set()
    for package in row["tools"]:
        if set(package["categories"]) & {"LSP", "Runtime", "Compiler"}:
            candidates.update(package.get("executables", {}))
    for formula in row["homebrew_formulas"]:
        if formula["available"]: candidates.update(formula.get("executables", []))
    limit = min(100, max(1, int(args.get("limit", 40))))
    checked = [{"executable": exe, "found_on_path": shutil.which(exe) is not None,
                "path": shutil.which(exe)} for exe in sorted(candidates)[:limit]]
    return json.dumps({"id": row["id"], "name": row["name"], "checked": len(checked), "limit": limit,
        "note": "PATH check only; absolute paths are returned and isolated environments may not be visible.",
        "executables": checked}, ensure_ascii=False, indent=1)


def tool_recommend_stack(args: dict[str, Any]) -> str:
    result = recommend_stack(args.get("task_profile", {}), load_suitability_profiles(), args.get("limit", 5))
    return json.dumps({"recommendations": result}, ensure_ascii=False, indent=1)


def tool_compare_candidates(args: dict[str, Any]) -> str:
    result = compare_candidates(args.get("candidate_ids", []), args.get("task_profile", {}), load_suitability_profiles())
    return json.dumps({"comparisons": result}, ensure_ascii=False, indent=1)


def tool_get_suitability_evidence(args: dict[str, Any]) -> str:
    result = get_suitability_evidence(args.get("language_id", ""), args.get("capability"), load_suitability_profiles())
    return json.dumps(result, ensure_ascii=False, indent=1)


def tool_plan_build(args: dict[str, Any]) -> str:
    registry = json.loads((DATA / "build_recipes.json").read_text(encoding="utf-8"))
    return json.dumps(plan_build(args.get("recipe_id", ""), registry), ensure_ascii=False, indent=1)


def tool_inspect_project(args: dict[str, Any]) -> str:
    path = args.get("path")
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path is required")
    return json.dumps(inspect_project(path), ensure_ascii=False, indent=1)


TASK_PROFILE_SCHEMA = json.loads((DATA / "task_profile.schema.json").read_text(encoding="utf-8"))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


TOOLS = {
 "inspect_project": (tool_inspect_project, {"description": "Read fixed root manifests and lockfiles for Rust, Python, and TypeScript. No project code runs.",
  "annotations": READ_ONLY, "inputSchema": {"type": "object", "properties": {"path": {"type": "string", "minLength": 1}}, "required": ["path"]}}),
 "plan_build": (tool_plan_build, {"description": "Return a curated build plan and checks for the caller to execute. No commands run. The digest is SHA-256 of the UTF-8 bytes of digest_content, the complete recipe as JSON.",
  "annotations": READ_ONLY, "inputSchema": {"type": "object", "properties": {"recipe_id": {"type": "string", "enum": ["python-api", "typescript-web", "rust-cli"]}}, "required": ["recipe_id"]}}),
 "search_index": (tool_search_index, {"annotations": READ_ONLY,"description": "Search canonical identities, aliases, extensions, source IDs, package IDs, and linked tools.",
  "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "offset": {"type": "integer", "default": 0}, "limit": {"type": "integer", "default": 25}}, "required": ["query"]}}),
 "list_shelf": (tool_list_shelf, {"annotations": READ_ONLY,"description": "Page through the source union or filter by source coverage and recorded tooling.",
  "inputSchema": {"type": "object", "properties": {"filter": {"type": "string", "enum": ["all", "language-server", "runtime-or-compiler", "development-tools", "package-manager", "linguist", "wikidata", "pldb", "single-source"], "default": "all"}, "offset": {"type": "integer", "default": 0}, "limit": {"type": "integer", "default": 50}}}}),
 "get_language": (tool_get_language, {"annotations": READ_ONLY,"description": "Get a source-linked record and its tool and adapter evidence.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}),
 "check_tools": (tool_check_tools, {"annotations": READ_ONLY,"description": "Check recorded language-tool and Homebrew executable names against PATH.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "limit": {"type": "integer", "default": 40}}, "required": ["name"]}}),
 "recommend_stack": (tool_recommend_stack, {"description": "Rank recorded language stacks for a structured task profile. Unknown constraints remain visible; the tool installs nothing.", "annotations": READ_ONLY, "inputSchema": {"type": "object", "properties": {"task_profile": TASK_PROFILE_SCHEMA, "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20}}, "required": ["task_profile"]}}),
 "compare_candidates": (tool_compare_candidates, {"description": "Compare stack IDs against one structured task profile, including failed and unknown constraints.", "annotations": READ_ONLY, "inputSchema": {"type": "object", "properties": {"candidate_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "task_profile": TASK_PROFILE_SCHEMA}, "required": ["candidate_ids", "task_profile"]}}),
 "get_suitability_evidence": (tool_get_suitability_evidence, {"description": "Return documented suitability claims and evidence for a canonical language ID.", "annotations": READ_ONLY, "inputSchema": {"type": "object", "properties": {"language_id": {"type": "string"}, "capability": {"type": "string"}}, "required": ["language_id"]}}),
}


def respond(msg_id: Any, result: Any = None, error: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id}
    out["error" if error is not None else "result"] = error if error is not None else result
    return out


def has_nonfinite_number(value: Any) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, float) and not math.isfinite(item):
            return True
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def handle(msg: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(msg, dict):
        return respond(None, error={"code": -32600, "message": "invalid request: envelope must be an object"})
    method, msg_id = msg.get("method"), msg.get("id")
    if nesting_depth(msg_id) > MAX_JSON_NESTING:
        return respond(None, error={"code": -32600, "message": "invalid request: excessively nested value"})
    valid_id = (msg_id is None or isinstance(msg_id, str) or
                (isinstance(msg_id, (int, float)) and not isinstance(msg_id, bool)
                 and not has_nonfinite_number(msg_id)))
    if msg.get("jsonrpc") != "2.0" or not isinstance(method, str) or not valid_id:
        return respond(msg_id if valid_id else None,
                       error={"code": -32600, "message": "invalid request"})
    if "id" not in msg: return None
    if "params" in msg and not isinstance(msg["params"], (dict, list)):
        return respond(msg_id, error={"code": -32602, "message": "invalid params: expected an object"})
    if has_nonfinite_number(msg.get("params")):
        return respond(msg_id, error={"code": -32602, "message": "invalid params: nonfinite number"})
    if method == "initialize":
        return respond(msg_id, {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": {"name": "coding-language-library", "version": "0.3.2"}})
    if method == "ping": return respond(msg_id, {})
    if method == "tools/list": return respond(msg_id, {"tools": [{"name": n, **spec} for n, (_, spec) in TOOLS.items()]})
    if method == "tools/call":
        params = msg.get("params", {})
        if not isinstance(params, dict):
            return respond(msg_id, error={"code": -32602, "message": "invalid params: expected an object"})
        name = params.get("name")
        if not isinstance(name, str):
            return respond(msg_id, error={"code": -32602, "message": "invalid params: tool name must be a string"})
        if name not in TOOLS: return respond(msg_id, error={"code": -32602, "message": f"unknown tool {name}"})
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return respond(msg_id, error={"code": -32602, "message": "invalid params: arguments must be an object"})
        try:
            text = TOOLS[name][0](arguments)
            return respond(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
        except (ValueError, KeyError, OSError, TypeError) as exc:
            return respond(msg_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
    return respond(msg_id, error={"code": -32601, "message": f"method not found: {method}"})


MAX_JSON_NESTING = 100


def nesting_depth(value: Any, depth: int = 0) -> int:
    if depth > MAX_JSON_NESTING:
        return depth
    if isinstance(value, dict):
        return max((nesting_depth(item, depth + 1) for item in value.values()), default=depth)
    if isinstance(value, list):
        return max((nesting_depth(item, depth + 1) for item in value), default=depth)
    return depth


def write_reply(reply: dict[str, Any]) -> None:
    if nesting_depth(reply) > MAX_JSON_NESTING:
        reply = respond(None, error={"code": -32600, "message": "invalid request: excessively nested value"})
    encoded = json.dumps(reply, ensure_ascii=True, check_circular=False)
    sys.stdout.write(encoded + "\n")
    sys.stdout.flush()


def reject_json_constant(value: str) -> None:
    raise ValueError("non-JSON numeric constant")


def main() -> int:
    for line in sys.stdin:
        if not line.strip(): continue
        try: msg = json.loads(line, parse_constant=reject_json_constant)
        except (json.JSONDecodeError, RecursionError, ValueError):
            sys.stdout.write(json.dumps(respond(None, error={"code": -32700, "message": "parse error"})) + "\n")
            sys.stdout.flush(); continue
        reply = handle(msg)
        if reply is not None:
            write_reply(reply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
