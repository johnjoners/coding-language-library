# Architecture

[Interactive diagram](architecture/coding-language-library.architecture.html) · [Editable diagram source](architecture/coding-language-library.architecture.json)

![Coding language catalogue architecture](architecture/coding-language-library.architecture.png)

`harvest_wikipedia.py` records the MediaWiki list as a discovery seed only.
`build_inventory.py` joins PLDB and Wikidata identity records with GitHub Linguist,
Mason, and Homebrew metadata; Wikipedia entries do not determine inventory membership.
`verify_inventory.py` checks the generated snapshot and the curated suitability
profiles, including claim statuses, conditions, and HTTPS evidence. The stdio
MCP server reads the committed files. It does not install tools or launch
language servers. The server runs from a checkout or from the installed
package, whose wheel bundles the `data/` snapshots alongside `mcp/`;
the server resolves the first layout that has an inventory.
`recommend_stack` filters and ranks recorded stacks against
a structured task profile; conditional support stays unknown, and unevidenced
constraints are reported rather than guessed. Each profile records the task
kinds it covers, so a kind outside them is a failed constraint rather than a
language limitation. Constraint terms left in the
task text are flagged in `unstructured_terms`, not parsed. Every recipe names
its stack in `stack_id`; `recommend_stack` and `compare_candidates` join on it
and return the recipe id and digest as `recipe_references`. Go and Java ran
their HTTP and PostgreSQL checks in a Linux container, so their linux and
container claims are supported on that run's image and architecture alone.

`inspect_project` reads a bounded allowlist of root manifests and lockfiles without
executing project code. It keeps dependency declarations, resolved versions, and
framework evidence separate. `guide_build_project` combines that evidence with the
committed recipe registry to suggest independent Rust, Python, and TypeScript tool
routes and fixed argv checks. Missing or invalid matching evidence suppresses checks
and is reported as an evidence gap. Manifest values never become commands, and no
starter files are returned. Tool availability and compatibility remain unknown
without test evidence. Each stack includes a recipe digest and version scope as a
reference for comparison with `plan_build`, not a task match or compatibility claim.
Inspection and guidance responses are paginated and capped; individual oversized
items may be clipped. Suggested checks can execute project-controlled code and
require caller authorization in a trusted or isolated environment.
`plan_build` returns a digest, version scope, and installation
and check commands from curated Python API, TypeScript web, Rust CLI, Go API,
and Java API recipes. Where a recorded measurement matches the plan digest, it
is returned in `measurement_references` with its environment, toolchain, and
method; a stale digest is reported in `stale_measurement_note` instead.
`measure_recipes.py` produces those observations outside the server: it runs
each recipe in a throwaway Linux container, samples memory per workload, and
writes `data/recipe_measurements.json` plus scratch logs. It is a caller-run
tool with Docker access, never part of the server's read path.
The server does not run either planner's commands or modify the project. Installation
may use the network; subsequent checks must be run by the authorized caller in a
disposable or project-local environment. The caller must also account for build
artifacts and possible environment synchronization or package downloads during
checks. A tested recipe does not establish compatibility for another project or
toolchain.

A catalogue match is not a compatibility check. Python with Pyright is the only
adapter pairing marked tested.
