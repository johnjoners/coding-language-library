"""Validated, read-only build plans; callers choose whether to execute them."""

import hashlib
import json


def plan_build(recipe_id, registry):
    if not isinstance(recipe_id, str) or not recipe_id:
        raise ValueError("recipe id must be a non-empty string")
    recipes = registry.get("recipes", []) if isinstance(registry, dict) else []
    if not isinstance(recipes, list):
        raise ValueError("build recipe registry recipes must be a list")
    matches = [recipe for recipe in recipes if isinstance(recipe, dict) and recipe.get("id") == recipe_id]
    if not matches:
        raise ValueError("unknown build recipe")
    if len(matches) > 1:
        raise ValueError("duplicate build recipe id")
    recipe = matches[0]
    required = ("language", "task_kind", "checks", "files", "version_requirements", "source_urls")
    missing = [field for field in required if field not in recipe]
    if missing:
        raise ValueError(f"build recipe is missing required field {missing[0]}")
    digest_content = json.dumps(recipe, sort_keys=True)
    digest = hashlib.sha256(digest_content.encode("utf-8")).hexdigest()
    plan = {
        "recipe_id": recipe_id,
        "digest": f"sha256:{digest}",
        "digest_content": digest_content,
        "language": recipe["language"],
        "task_kind": recipe["task_kind"],
        "checks": recipe["checks"],
        "files": recipe["files"],
        "version_requirements": recipe["version_requirements"],
        "source_urls": recipe["source_urls"],
        "execution_policy": "caller_authorized_execution_required",
    }
    if "tool_routes" in recipe:
        plan["tool_routes"] = recipe["tool_routes"]
    if "stack_id" in recipe:
        plan["stack_id"] = recipe["stack_id"]
    return plan
