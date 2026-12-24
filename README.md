# coding-language-library

A catalogue of programming languages and their tools, built from multiple upstream sources. The read-only MCP server lets clients search the catalogue and compare recorded stacks against a task.

| Path | Contents |
| --- | --- |
| `data/inventory.json` | Canonical records with source identities, match evidence, package identifiers, and tools |
| `data/sources.json` | Source roles, terms, filters, and monitor endpoints |
| `data/source_state.json` | Last generated upstream revisions, validators, digests, and counts |
| `data/suitability_profiles.json` | Evidence-backed stack profiles linked to canonical language IDs |
| `data/build_recipes.json` | Curated Rust CLI, Python API, and TypeScript web build plans |
| `data/task_profile.schema.json` | JSON Schema for the structured task profile |
| `data/wikipedia.json` | Supplemental discovery seed only |
| `data/discovery_candidates.json` | Seed candidates linked, ambiguous, or still discovery-only |
| `data/unresolved_matches.json` | Exact-key collisions and joins left unresolved |
| `data/adapters.json` | Adapter definition and the one tested pairing |
| `scripts/build_inventory.py` | Rebuilds the source union and snapshots |
| `scripts/monitor_sources.py` | Checks upstream revisions, validators, and content changes |
| `scripts/verify_inventory.py` | Checks identities, source counts, readiness, and generated totals |
| `mcp/server.py` | Read-only MCP interface |
| `mcp/task_matching.py` | Task-profile validation, hard-constraint checks, and weighted ranking |
| `SOURCES.md` | Source roles, monitoring cadence, and review cycle |
| `ARCHITECTURE.md` | System map and editable diagram |
| `DATA-LICENSE.md` | Code and dataset license boundaries |
| `SECURITY.md` | Supported version and private reporting route |
| `THIRD_PARTY_NOTICES.md` | Upstream license notices and bundled materials |

## Use

Run from a checkout:

```sh
uv run --python 3.11 --locked python mcp/server.py
```

Or run from Git, a tagged release, or PyPI:

```sh
uvx --from git+https://github.com/johnjoners/coding-language-library coding-language-library
```

```sh
uvx --from git+https://github.com/johnjoners/coding-language-library@v0.3.2 coding-language-library
```

```sh
uvx coding-language-library
```

The server reads bundled snapshots. It makes no network requests, installs no tools, and does not launch language servers.

| Tool | Does |
| --- | --- |
| `search_index` | Searches identities, aliases, extensions, source IDs, package IDs, and linked tools |
| `list_shelf` | Pages the union, filtered by source coverage or recorded tooling |
| `get_language` | Returns one source-linked record with its tool and adapter evidence |
| `check_tools` | Checks recorded tool and Homebrew executable names against `PATH` |
| `recommend_stack` | Ranks recorded stacks against a caller-supplied task profile |
| `compare_candidates` | Compares chosen stack IDs against one profile, failed constraints included |
| `get_suitability_evidence` | Returns documented suitability claims and evidence for a language ID |
| `inspect_project` | Reads fixed root manifests and lockfiles; does not execute project code |
| `plan_build` | Returns a build plan, source links, and a digest; does not run its checks |

`inspect_project` accepts one project directory and reads only its root manifests and lockfiles. `plan_build` accepts `python-api`, `typescript-web`, or `rust-cli`. Each plan separates dependency installation from offline checks and records the tested toolchain. Execution belongs to the authorized caller; a recipe is not a compatibility claim for another project or runtime.

## Task matching

Supply a structured profile using `data/task_profile.schema.json`. The matcher ranks the recorded stacks; it does not extract requirements from the task text. Missing or conditional evidence is reported as unknown.

| Profile field | Effect |
| --- | --- |
| `task` | Request text, validated for presence only; constraint terms named in it without a structured field are echoed in `unstructured_terms` on every result |
| `task_kind` | Optional `api`, `cli`, or `web`; hard filter where a stack records supported kinds. The current profiles do not record them, so results are unknown |
| `existing_project.languages` | +100 when a stack language matches |
| `existing_project.frameworks` | +60 when a stack framework matches |
| `team_experience` | +20 on a language or framework match |
| `priorities` | Position-weighted points, capped at 60, only where the profile records a supported signal with evidence |
| `target.platform` | Hard filter against the `platform.*` capability |
| `target.deployment` | Hard filter against the `deployment.*` capability |
| `requirements.required_integrations` | Hard filter per integration against `integration.*` |
| `requirements.memory_limit_mb` | Hard filter against the recorded `resources.memory_peak_mb` |
| `requirements.native_dependencies_allowed` | `false` fails a stack whose `dependencies.native` claim is `required` |

## Refresh and monitoring

A weekly workflow checks sources and opens a pull request when snapshots change. To check and rebuild locally:

```sh
uv run --locked --group catalog python scripts/monitor_sources.py
uv run --locked --group catalog python scripts/harvest_wikipedia.py
uv run --locked --group catalog python scripts/build_inventory.py
uv run --locked --group catalog python scripts/verify_inventory.py
```

Code and authored documentation are [MIT licensed](LICENSE); generated data follows upstream terms.

[SOURCES.md](SOURCES.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [SECURITY.md](SECURITY.md) · [DATA-LICENSE.md](DATA-LICENSE.md) · [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
