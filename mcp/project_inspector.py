"""Inspect fixed root manifests without executing project code."""

import json
import os
import re
import stat
import sys
import tomllib
from typing import Any

_MANIFEST_LANGUAGES = {
    "Cargo.toml": "rust",
    "package.json": "javascript",
    "pyproject.toml": "python",
    "tsconfig.json": "typescript",
}
_LOCKFILE_MANAGERS = {
    "Cargo.lock": "cargo",
    "package-lock.json": "npm",
    "pnpm-lock.yaml": "pnpm",
    "poetry.lock": "poetry",
    "uv.lock": "uv",
    "yarn.lock": "yarn",
}
_LOCKFILE_PARSERS = {"Cargo.lock": "toml", "package-lock.json": "json", "uv.lock": "toml"}
_PEP508_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\s*\[\s*([^\]]*)\s*\])?")
_MAX_FILE_BYTES = 256 * 1024
_MAX_TOTAL_BYTES = 1024 * 1024


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _parse_tsconfig(content: str) -> Any:
    """Parse JSON with comments and trailing commas without altering strings."""
    stripped = []
    index = 0
    in_string = False
    escaped = False
    while index < len(content):
        char = content[index]
        if in_string:
            stripped.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
        elif char == '"':
            stripped.append(char)
            in_string = True
            index += 1
        elif content.startswith("//", index):
            end = index + 2
            while end < len(content) and content[end] not in "\r\n":
                end += 1
            stripped.append(" ")
            index = end
        elif content.startswith("/*", index):
            end = content.find("*/", index + 2)
            if end == -1:
                raise ValueError("unterminated comment")
            stripped.append(" ")
            index = end + 2
        else:
            stripped.append(char)
            index += 1

    text = "".join(stripped)
    cleaned = []
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            cleaned.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            cleaned.append(char)
            in_string = True
        elif char == ",":
            before = next((c for c in reversed(cleaned) if not c.isspace()), "")
            next_index = index + 1
            while next_index < len(text) and text[next_index].isspace():
                next_index += 1
            after = text[next_index] if next_index < len(text) else ""
            if not before or before not in '"}]0123456789el' or not after or after not in "]}":
                cleaned.append(char)
        else:
            cleaned.append(char)
    return json.loads("".join(cleaned), parse_constant=_reject_json_constant)


def _read_root_file(root_fd: int, name: str, remaining: int) -> bytes | None:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        descriptor = os.open(name, flags, dir_fd=root_fd)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise ValueError("not a single-link regular file") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("not a single-link regular file")
        limit = min(_MAX_FILE_BYTES, remaining)
        if info.st_size > limit:
            raise ValueError("file exceeds the inspection byte limit")
        chunks = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(65536, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > limit:
                raise ValueError("file exceeds the inspection byte limit")
        return b"".join(chunks)
    except OSError:
        raise ValueError("cannot be read safely") from None
    finally:
        os.close(descriptor)


def _dependencies(document: dict[str, Any], name: str) -> tuple[list[dict[str, Any]], list[str]]:
    rows = []
    unknowns = []
    if name == "Cargo.toml":
        for key in ("build-dependencies", "target"):
            if key in document:
                unknowns.append(f"dependencies.cargo.Cargo.toml:{key}")
        groups = [("runtime", "dependencies", document.get("dependencies", {})),
                  ("development", "dev-dependencies", document.get("dev-dependencies", {}))]
        workspace = document.get("workspace", {})
        if isinstance(workspace, dict):
            groups.append(("workspace", "workspace.dependencies", workspace.get("dependencies", {})))
        else:
            unknowns.append("dependencies.cargo.Cargo.toml:workspace")
        for group, key, values in groups:
            if not isinstance(values, dict):
                unknowns.append(f"dependencies.cargo.Cargo.toml:{key}")
                continue
            for package, requirement in values.items():
                package_name = package
                if isinstance(requirement, dict):
                    if "workspace" in requirement:
                        unknowns.append(f"dependencies.cargo.Cargo.toml:{key}.{package}.workspace")
                    if "package" in requirement:
                        package_name = requirement["package"]
                        if not isinstance(package_name, str) or not package_name:
                            unknowns.append(f"dependencies.cargo.Cargo.toml:{key}.{package}.package")
                            continue
                    requirement = requirement.get("version", "")
                if isinstance(requirement, str):
                    row = {"ecosystem": "cargo", "name": package_name, "group": group,
                           "requirement": requirement, "source": f"Cargo.toml:{key}.{package}"}
                    if package_name != package:
                        row["alias"] = package
                    rows.append(row)
                else:
                    unknowns.append(f"dependencies.cargo.Cargo.toml:{key}.{package}")
    elif name == "pyproject.toml":
        project = document.get("project", {})
        declarations = []
        if isinstance(project, dict):
            dynamic = project.get("dynamic", [])
            if not isinstance(dynamic, list):
                unknowns.append("dependencies.pypi.pyproject.toml:project.dynamic")
            else:
                for item in ("dependencies", "optional-dependencies"):
                    if item in dynamic:
                        unknowns.append(f"dependencies.pypi.pyproject.toml:project.dynamic.{item}")
            if isinstance(project.get("dependencies", []), list):
                declarations.append(("runtime", "project.dependencies", project.get("dependencies", [])))
            else:
                unknowns.append("dependencies.pypi.pyproject.toml:project.dependencies")
            optional = project.get("optional-dependencies", {})
            if isinstance(optional, dict):
                for group, items in optional.items():
                    if isinstance(items, list):
                        declarations.append((f"optional:{group}", f"project.optional-dependencies.{group}", items))
                    else:
                        unknowns.append(f"dependencies.pypi.pyproject.toml:project.optional-dependencies.{group}")
            else:
                unknowns.append("dependencies.pypi.pyproject.toml:project.optional-dependencies")
        else:
            unknowns.append("dependencies.pypi.pyproject.toml:project")
        tool = document.get("tool", {})
        if isinstance(tool, dict):
            for key in ("poetry", "pdm", "hatch", "setuptools"):
                if key in tool:
                    unknowns.append(f"dependencies.pypi.pyproject.toml:tool.{key}.dependencies")
        elif "tool" in document:
            unknowns.append("dependencies.pypi.pyproject.toml:tool")
        groups = document.get("dependency-groups", {})
        if isinstance(groups, dict):
            for group, items in groups.items():
                if isinstance(items, list):
                    declarations.append((f"dependency-group:{group}", f"dependency-groups.{group}", items))
                else:
                    unknowns.append(f"dependencies.pypi.pyproject.toml:dependency-groups.{group}")
        else:
            unknowns.append("dependencies.pypi.pyproject.toml:dependency-groups")
        for group, source, items in declarations:
            for item in items:
                if (isinstance(item, str) and (match := _PEP508_NAME.match(item))
                        and (not item[match.end():].strip() or item[match.end():].lstrip()[0] in "<>=!~@(;")):
                    requirement, separator, marker = item[match.end():].partition(";")
                    row = {"ecosystem": "pypi", "name": match.group(1), "group": group,
                           "requirement": requirement.strip(), "source": f"pyproject.toml:{source}"}
                    if separator:
                        row["marker"] = marker.strip()
                    if match.group(2) is not None:
                        row["extras"] = [extra.strip() for extra in match.group(2).split(",") if extra.strip()]
                    rows.append(row)
                elif isinstance(item, dict) and set(item) == {"include-group"} and isinstance(item["include-group"], str):
                    unknowns.append(f"dependencies.pypi.pyproject.toml:{source}.include-group")
                else:
                    unknowns.append(f"dependencies.pypi.pyproject.toml:{source}")
    elif name == "package.json":
        for key in ("peerDependencies", "optionalDependencies", "bundledDependencies", "bundleDependencies"):
            if key in document:
                unknowns.append(f"dependencies.npm.package.json:{key}")
        for group, key in (("runtime", "dependencies"), ("development", "devDependencies")):
            values = document.get(key, {})
            if not isinstance(values, dict):
                unknowns.append(f"dependencies.npm.package.json:{key}")
                continue
            for package, requirement in values.items():
                if isinstance(requirement, str):
                    rows.append({"ecosystem": "npm", "name": package, "group": group,
                                 "requirement": requirement, "source": f"package.json:{key}.{package}"})
                    if requirement.startswith("npm:"):
                        unknowns.append(f"dependencies.npm.package.json:{key}.{package}.alias")
                else:
                    unknowns.append(f"dependencies.npm.package.json:{key}.{package}")
    return rows, unknowns


def _open_root(path: str | os.PathLike[str]) -> int:
    raw_path = os.fspath(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
    if not raw_path or len(raw_path) > 4096:
        raise ValueError("project root must be an accessible, non-symlink directory")
    parts = raw_path.split(os.sep)
    descriptor = None
    try:
        descriptor = os.open(os.sep if os.path.isabs(raw_path) else ".", flags)
        for part in parts:
            if part in ("", "."):
                continue
            next_descriptor = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        return descriptor
    except (OSError, ValueError):
        if descriptor is not None:
            os.close(descriptor)
        raise ValueError("project root must be an accessible, non-symlink directory") from None


def _cargo_lock_matches(documents: dict[str, Any]) -> bool:
    manifest = documents.get("Cargo.toml")
    lock = documents.get("Cargo.lock")
    if not isinstance(manifest, dict) or not isinstance(lock, dict):
        return False
    package = manifest.get("package")
    entries = lock.get("package")
    if not isinstance(entries, list):
        return False
    if isinstance(package, dict):
        name, version = package.get("name"), package.get("version")
        if not isinstance(name, str) or not isinstance(version, str):
            return False
        return any(isinstance(entry, dict) and entry.get("name") == name
                   and entry.get("version") == version and "source" not in entry
                   for entry in entries)
    # Member names and versions live in member manifests, which are outside the
    # fixed inspection allowlist. A member path and inherited version are not
    # proof that a lock package belongs to this workspace.
    return False


def _typescript_root_package(documents: dict[str, Any]) -> dict[str, Any] | None:
    manifest = documents.get("package.json")
    lock = documents.get("package-lock.json")
    if not isinstance(manifest, dict) or not isinstance(lock, dict):
        return None
    packages = lock.get("packages")
    if not isinstance(packages, dict):
        return None
    root_lock = packages.get("")
    root_package = packages.get("node_modules/typescript")
    if not isinstance(root_lock, dict) or not isinstance(root_package, dict):
        return None
    declarations = {}
    for source, document in (("package.json", manifest), ("package-lock.json", root_lock)):
        for group in ("dependencies", "devDependencies", "optionalDependencies"):
            values = document.get(group, {})
            if isinstance(values, dict) and isinstance(values.get("typescript"), str):
                declarations[f"{source}:{group}"] = values["typescript"]
    manifest_specs = {spec for source, spec in declarations.items() if source.startswith("package.json:")}
    root_specs = {spec for source, spec in declarations.items() if source.startswith("package-lock.json:")}
    if not manifest_specs or manifest_specs != root_specs or len(manifest_specs) != 1:
        return None
    version = root_package.get("version")
    if not isinstance(version, str) or not version.strip():
        return None
    spec = next(iter(manifest_specs))
    if spec.startswith("npm:"):
        if spec != f"npm:typescript@{version}" or root_package.get("name") != "typescript":
            return None
    elif root_package.get("name") not in (None, "typescript") or spec != version:
        return None
    return {"version": version, "source": "package-lock.json:packages.node_modules/typescript",
            "root_declarations": declarations}


def inspect_project(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Return project evidence from a fixed allowlist of root files."""
    root_fd = _open_root(path)
    try:
        if not stat.S_ISDIR(os.fstat(root_fd).st_mode):
            raise ValueError("project root must be an accessible, non-symlink directory")
        documents = {}
        manifests = []
        lockfiles = []
        errors = []
        remaining = _MAX_TOTAL_BYTES

        def read(name):
            nonlocal remaining
            try:
                content = _read_root_file(root_fd, name, remaining)
                if content is not None:
                    remaining -= len(content)
                return content, None
            except ValueError as error:
                return None, str(error)

        for name in sorted(_MANIFEST_LANGUAGES):
            content, error = read(name)
            if error:
                manifests.append({"path": name, "status": "rejected", "error": error})
                errors.append({"path": name, "message": error})
            elif content is not None:
                try:
                    if name == "tsconfig.json":
                        document = _parse_tsconfig(content.decode("utf-8-sig"))
                    else:
                        document = tomllib.loads(content.decode("utf-8")) if name.endswith(".toml") else json.loads(content.decode("utf-8"), parse_constant=_reject_json_constant)
                    if not isinstance(document, dict):
                        raise TypeError("manifest root must be an object")
                    documents[name] = document
                    manifests.append({"path": name, "status": "read", "bytes": len(content)})
                except (UnicodeDecodeError, ValueError, TypeError, RecursionError) as error:
                    message = str(error) if isinstance(error, TypeError) else "invalid manifest syntax or encoding"
                    manifests.append({"path": name, "status": "invalid", "error": message})
                    errors.append({"path": name, "message": message})
        for name in sorted(_LOCKFILE_MANAGERS):
            content, error = read(name)
            if error:
                lockfiles.append({"path": name, "present": True, "status": "rejected", "error": error})
                errors.append({"path": name, "message": error})
            elif content is not None:
                status = "read" if name in _LOCKFILE_PARSERS else "detected"
                lockfiles.append({"path": name, "present": True, "status": status, "bytes": len(content)})
                if name in _LOCKFILE_PARSERS:
                    try:
                        document = tomllib.loads(content.decode("utf-8")) if _LOCKFILE_PARSERS[name] == "toml" else json.loads(content.decode("utf-8"), parse_constant=_reject_json_constant)
                        if not isinstance(document, dict):
                            raise TypeError("lockfile root must be an object")
                        if name == "package-lock.json" and not isinstance(document.get("packages", {}), dict):
                            raise TypeError("lockfile packages must be an object")
                        if name in {"Cargo.lock", "uv.lock"} and not isinstance(document.get("package", []), list):
                            raise TypeError("lockfile package must be an array")
                        documents[name] = document
                    except (UnicodeDecodeError, ValueError, TypeError, RecursionError) as error:
                        message = str(error) if isinstance(error, TypeError) else "invalid lockfile syntax or encoding"
                        lockfiles[-1]["status"] = "invalid"
                        lockfiles[-1]["error"] = message
                        errors.append({"path": name, "message": message})
            else:
                lockfiles.append({"path": name, "present": False})
        languages = {_MANIFEST_LANGUAGES[row["path"]] for row in manifests if row["status"] == "read"}
        runtimes = []
        cargo = documents.get("Cargo.toml", {}).get("package", {})
        if not isinstance(cargo, dict):
            cargo = {}
        if isinstance(cargo.get("rust-version"), str) and cargo["rust-version"].strip():
            runtimes.append({"ecosystem": "rust", "constraint": cargo["rust-version"], "source": "Cargo.toml:package.rust-version"})
        project = documents.get("pyproject.toml", {}).get("project", {})
        if (isinstance(project, dict) and isinstance(project.get("requires-python"), str)
                and project["requires-python"].strip()):
            runtimes.append({"ecosystem": "python", "constraint": project["requires-python"], "source": "pyproject.toml:project.requires-python"})
        engines = documents.get("package.json", {}).get("engines", {})
        if isinstance(engines, dict) and isinstance(engines.get("node"), str) and engines["node"].strip():
            runtimes.append({"ecosystem": "node", "constraint": engines["node"], "source": "package.json:engines.node"})
        dependency_results = [_dependencies(document, name) for name, document in documents.items()]
        dependencies = [row for rows, _ in dependency_results for row in rows]
        if any(row["ecosystem"] == "npm" and row["name"] == "typescript"
               and not row["requirement"].startswith("npm:") for row in dependencies):
            languages.add("typescript")
        dependency_unknowns = [unknown for _, unknowns in dependency_results for unknown in unknowns]
        manifest_ecosystems = {"Cargo.toml": "cargo", "package.json": "npm", "pyproject.toml": "pypi"}
        for manifest in manifests:
            if manifest["status"] != "read" and manifest["path"] in manifest_ecosystems:
                dependency_unknowns.append(f"dependencies.{manifest_ecosystems[manifest['path']]}.{manifest['path']}")
        for manifest, ecosystem in (("Cargo.toml", "rust"), ("pyproject.toml", "python")):
            if manifest in documents and ecosystem not in {row["ecosystem"] for row in runtimes}:
                dependency_unknowns.append(f"runtimes.{ecosystem}")
        for lock in lockfiles:
            if lock.get("status") in {"detected", "invalid", "rejected"}:
                dependency_unknowns.append(f"resolved_dependencies.{_LOCKFILE_MANAGERS[lock['path']]}.{lock['path']}")
        npm_lock = documents.get("package-lock.json", {})
        if "dependencies" in npm_lock and "packages" not in npm_lock:
            dependency_unknowns.append("resolved_dependencies.npm.package-lock.json:dependencies")
        dependencies.sort(key=lambda row: (row["ecosystem"], row["name"], row["group"]))
        npm_aliases = {}
        npm_declarers = [("", documents.get("package.json", {}))]
        npm_declarers.extend(npm_lock.get("packages", {}).items())
        for package_key, package in npm_declarers:
            if not isinstance(package, dict):
                continue
            for group in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
                values = package.get(group, {})
                if isinstance(values, dict):
                    for alias, spec in values.items():
                        if isinstance(spec, str) and spec.startswith("npm:"):
                            npm_aliases.setdefault(alias, set()).add(package_key)
        resolved = []
        for name in ("Cargo.lock", "uv.lock"):
            ecosystem = "cargo" if name == "Cargo.lock" else "pypi"
            for package in documents.get(name, {}).get("package", []):
                if isinstance(package, dict) and isinstance(package.get("name"), str) and isinstance(package.get("version"), str):
                    if (name == "Cargo.lock" and "source" not in package
                            and (package["name"], package["version"]) == (cargo.get("name"), cargo.get("version"))):
                        continue
                    if name == "uv.lock" and package.get("source") in ({"virtual": "."}, {"editable": "."}):
                        if (isinstance(project, dict)
                                and isinstance(project.get("name"), str) and project["name"].strip()
                                and isinstance(project.get("version"), str) and project["version"].strip()
                                and re.sub(r"[-_.]+", "-", package["name"]).lower()
                                == re.sub(r"[-_.]+", "-", project["name"]).lower()
                                and package["version"] == project["version"]):
                            continue
                        dependency_unknowns.append("resolved_dependencies.pypi.uv.lock:root")
                    resolved.append({"ecosystem": ecosystem, "name": package["name"], "version": package["version"], "source": f"{name}:package"})
                else:
                    dependency_unknowns.append(f"resolved_dependencies.{ecosystem}.{name}:package")
        for key, package in documents.get("package-lock.json", {}).get("packages", {}).items():
            if not key:
                continue
            if not isinstance(package, dict) or not isinstance(package.get("version"), str):
                dependency_unknowns.append(f"resolved_dependencies.npm.{key}")
                continue
            if isinstance(package.get("version"), str):
                installed_name = key.rsplit("node_modules/", 1)[-1] if "node_modules/" in key else ""
                metadata_name = package.get("name")
                if "name" in package and (not isinstance(metadata_name, str) or not metadata_name):
                    dependency_unknowns.append(f"resolved_dependencies.npm.{key}.name")
                    continue
                parent_key = key.rsplit("/node_modules/", 1)[0] if "/node_modules/" in key else ""
                if (not metadata_name and installed_name in npm_aliases
                        and (key == f"node_modules/{installed_name}"
                             or ("/node_modules/" in key and any(
                                 declarer == parent_key or declarer.startswith(f"{parent_key}/node_modules/")
                                 for declarer in npm_aliases[installed_name])))):
                    dependency_unknowns.append(f"resolved_dependencies.npm.{key}.name")
                    continue
                package_name = metadata_name if isinstance(metadata_name, str) and metadata_name else installed_name
                if not package_name:
                    dependency_unknowns.append(f"resolved_dependencies.npm.{key}.name")
                    continue
                row = {"ecosystem": "npm", "name": package_name, "version": package["version"], "source": f"package-lock.json:packages.{key}"}
                if installed_name and installed_name != package_name:
                    row["alias"] = installed_name
                resolved.append(row)
        resolved.sort(key=lambda row: (row["ecosystem"], row["name"], row["version"]))
        framework_names = {"npm": {"express", "react", "next"}, "pypi": {"fastapi", "flask", "django"}}
        framework_evidence = [{"name": row["name"], "source": row["source"]} for row in dependencies
                              if not (row["ecosystem"] == "npm" and row["requirement"].startswith("npm:"))
                              and re.sub(r"[-_.]+", "-", row["name"]).lower() in framework_names.get(row["ecosystem"], set())]
        unknowns = ["frameworks.additional" if framework_evidence else "frameworks"]
        unknowns.extend(dependency_unknowns)
        if "node" not in {row["ecosystem"] for row in runtimes} and "package.json" in documents:
            unknowns.append("runtimes.node")
        return {
            "existing_project": {"languages": sorted(languages), "frameworks": []},
            "manifests": manifests,
            "lockfiles": lockfiles,
            "typescript_root_package": _typescript_root_package(documents),
        "cargo_lock_matches_manifest": _cargo_lock_matches(documents),
        "package_managers": sorted({_LOCKFILE_MANAGERS[row["path"]] for row in lockfiles if row["present"] and row["status"] == "read"}),
            "declared_runtimes": sorted(runtimes, key=lambda row: row["ecosystem"]),
            "dependencies": dependencies,
            "resolved_dependencies": resolved,
            "framework_evidence": framework_evidence,
            "unknowns": sorted(set(unknowns)),
            "errors": errors,
        }
    finally:
        os.close(root_fd)


def main(argv: list[str] | None = None) -> int:
    """Write a JSON manifest for exactly one project root."""
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print("usage: python -m mcp.project_inspector PATH", file=sys.stderr)
        return 2
    try:
        result = inspect_project(arguments[0])
    except ValueError as error:
        print(f"project inspection failed: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
