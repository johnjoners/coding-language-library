# Security Policy

## Supported version

The latest tagged release is supported, and the latest commit on `main` for unreleased changes. Tagged releases bundle the `data/` snapshots at build time; the server reports its version in `initialize`.

`inspect_project` reads only a fixed root manifest and lockfile allowlist through a pinned directory descriptor. Symlinks, hardlinks, special files, oversized input, and project traversal are rejected. `guide_build_project` reuses that inspector and converts only its evidence into fixed argv checks. Manifest values and scripts never become commands. Every suggested check can execute untrusted project-controlled code and change project or system state through tests, build scripts, compiler plugins, lifecycle hooks, environment synchronization, or network access. Run every check only with caller authorization in a trusted or isolated environment. Offline flags and no-emit options do not make execution safe or prevent file changes.

## Reporting a vulnerability

Use [GitHub private vulnerability reporting](https://github.com/johnjoners/coding-language-library/security/advisories/new). Do not report security issues in public issues or discussions. Include the affected version, steps to reproduce, and impact. No response-time guarantee is offered.

## Runtime boundary

The MCP server reads committed JSON, serves stdio requests, and does not make network calls, deliberately write project files, install packages, or launch language servers. Python may create bytecode caches during import, including inside the inspected project if the server is installed there. `check_tools` calls `PATH` lookup and returns executable names and absolute paths. `inspect_project` opens and reads a fixed allowlist of root manifest and lockfile names in a caller-supplied directory, read-only, limited to non-symlink, single-link regular files within byte limits; it does not execute project code. Both tools require a trusted local MCP client.

The refresh workflow runs only from the default branch on a schedule or manual dispatch. It checks public upstream sources, rebuilds snapshots, runs verification, and merges a refresh pull request when GitHub permits it. It deletes the refresh branch after a successful merge. Its repository token can write repository contents and pull requests; it does not bypass branch rules.
