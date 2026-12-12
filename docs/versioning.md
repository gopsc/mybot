# Versioning and compatibility

## Repository version

The repository tag `vX.Y.Z` describes the Python package. The version sources
are `pymybot/__init__.py`, `pyproject.toml` and `CITATION.cff` (currently
0.10.0). Earlier releases used a `+plus` suffix (a PEP 440 local version: fine
for tags, wheels and internal distribution, but PyPI rejects uploads with a
local version).

## Compatibility promises

Within a minor line (for example, `0.9.x`):

- CLI command names and JSON keys remain stable.
- `robots/*.sql` and `scripts/*.mt` accepted by earlier 0.2.x/0.3.x/0.4.x
  releases remain accepted, except where a security fix requires a documented
  rejection.
- Public Python module paths used by integrations (`pymybot.cli`,
  `pymybot.robot`, `pymybot.serve`) keep their entry points.
- The `serve` JSON-RPC protocol version is reported by `initialize`; new
  optional members may be added.

Breaking changes are allowed in a minor release before 1.0 but must be listed in
`CHANGELOG.md` under **Changed** or **Removed**, with a migration note.

## Script compatibility

The three script layers are data, not code:

- Structure SQL uses the strict grammar documented in
  `skills/pymybot-scripting/references/structure-sql.md`.
- MT actions use the grammar in
  `skills/pymybot-scripting/references/action-mt.md`.
- Lua drivers target the HAL contract in
  `skills/pymybot-scripting/references/driver-lua.md`.

The implementation may add optional columns/keys; unknown keys must fail loudly
rather than be silently ignored.

## Historical tags

Active archive tags (resolvable in the repository):

| Tag | Meaning |
| --- | --- |
| `v0.2.0` | First reproducible monorepo release |
| `v0.3.0` | Configurable history byte budget (`--max-history-bytes`) |
| `v0.3.1` | Session transcripts, transcript pruning, Nuitka/PyAV bundles |
| `v0.3.1beta` | Pre-release asset; superseded by `v0.3.1` |
| `v0.4.0` | Runtime prompt layers (SOUL/USER/STATS), MCP server and client, abort with `safe()` hooks, named Reflex blocks |
| `v0.5.0` | GUI editor tab, best-effort abort via serve/GUI, `pymybot new` scaffold, Struct JSON values as text |
| `v0.5.0+plus` | Block-level MT scope, double-quoted cells, `discover`/`assets` commands, DNS-rebinding hardening |
| `v0.6.0` | dnfs content source: load structures/drivers/scripts and Agent prompts from the tree-notes site; dnfs helper commands; selective prefetch |
| `v0.6.1` | `@Parallel` lockstep branches, `@Include` path expressions and agent `read_action_script` |
| `v0.8.0` | Shared operator config, declarative simulation world spec, topology-aware world merging and world-driven 3D scene |

The 0.7.0 changes are recorded in `CHANGELOG.md` (MT-CIR compiler and Z3
verification), but no `v0.7.0` tag was published.

Retired tags (removed from the remote, kept only as historical notes):

| Tag | Reason |
| --- | --- |
| `gui-v1` | Withdrawn 2026-10-25 binary release; the release and tag were removed |
