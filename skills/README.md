# Skills

This directory holds operator-trusted, agent-facing reference material. It is
loaded only when the agent is enabled and is never executed.

| Skill | Purpose |
| --- | --- |
| [`pymybot-scripting/`](pymybot-scripting/SKILL.md) | Structure SQL, MT actions, Python/Lua drivers, daemon, virtbus and error workflow references |
| [`pymybot-sim-tuning/`](pymybot-sim-tuning/SKILL.md) | Quantitatively diagnosing and tuning simulator gait/action scripts against servo limits, kinematics and real Robot verification |
| [`amap-lbs/`](amap-lbs/SKILL.md) | Calling Amap (高德) Web services with coordinates: interfaces, query building, infocode handling, key injection and loopback testing |
| [`pymybot-dnfs/`](pymybot-dnfs/SKILL.md) | Complete dnfs (qsont.me tree-notes) operations: dnfs.toml mapping, CLI/entry usage, cache and pull semantics, client/prompt APIs, skill-based Agent access, troubleshooting and executable `scripts/` helpers |

## Single source of truth

The agent cannot read [`../docs/`](../docs) — only `read_skill` — so these files
must stay self-sufficient for scripting work while never restating what the docs
already own. Each topic has exactly one authority:

| Topic | Authority | Skill reference |
| --- | --- | --- |
| Structure SQL grammar | `pymybot/sql.py`, `pymybot/robot.py` | [`references/structure-sql.md`](pymybot-scripting/references/structure-sql.md) |
| MT action grammar | `pymybot/{matrix,expr,actions,include}.py` | [`references/action-mt.md`](pymybot-scripting/references/action-mt.md) |
| Python/Lua driver contract | [`../docs/architecture.md`](../docs/architecture.md), [`../docs/security.md`](../docs/security.md) | [`references/driver-lua.md`](pymybot-scripting/references/driver-lua.md) |
| Daemon sampling | [`../docs/architecture.md`](../docs/architecture.md) | [`references/daemon.md`](pymybot-scripting/references/daemon.md) |
| Virtual device models | [`../docs/testing.md`](../docs/testing.md) | [`references/virt-model.md`](pymybot-scripting/references/virt-model.md) |
| CLI commands and gates | [`../docs/cli.md`](../docs/cli.md), [`../docs/security.md`](../docs/security.md) | [`references/workflow-errors.md`](pymybot-scripting/references/workflow-errors.md) |
| Simulator gait tuning | `pymybot/sim.py`, `pymybot/world_spec.py` | [`references/gait-tuning.md`](pymybot-sim-tuning/references/gait-tuning.md) |
| dnfs config, mapping, read-only cache and skill pull | `pymybot/source.py`, `skills/pymybot-dnfs/scripts/_dnfs_remote.py`, [`../docs/cli.md`](../docs/cli.md) | [`references/config-cache.md`](pymybot-dnfs/references/config-cache.md) |
| dnfs CLI and serve/GUI/MCP cache wiring | `pymybot/cli.py`, `pymybot/serve.py`, [`../docs/gui.md`](../docs/gui.md), [`../docs/mcp.md`](../docs/mcp.md) | [`references/cli-ops.md`](pymybot-dnfs/references/cli-ops.md) |
| dnfs skill client, pull/push and prompt cache API | `skills/pymybot-dnfs/scripts/_dnfs_client.py`, `pymybot/prompt_dnfs.py` | [`references/client-api.md`](pymybot-dnfs/references/client-api.md) |
| dnfs prompt cache layers and skill-based Agent access | `pymybot/agent.py`, `pymybot/prompt_dnfs.py`, [`../docs/security.md`](../docs/security.md#system-prompt-ownership) | [`references/agent-tools.md`](pymybot-dnfs/references/agent-tools.md) |
| dnfs errors and validation | [`../docs/faq.md`](../docs/faq.md) | [`references/troubleshooting.md`](pymybot-dnfs/references/troubleshooting.md) |
| dnfs executable skill scripts | `skills/pymybot-dnfs/scripts/`, `pymybot/source.py`, `pymybot/prompt_dnfs.py` | [`references/scripts.md`](pymybot-dnfs/references/scripts.md) |

The Amap skill has no prose authority in this repository: the upstream vendor
documentation at `lbs.amap.com` owns the interface semantics, and the runtime
boundaries live in `pymybot/hal.py` and `pymybot/runtime.py`. Its references are
the written summary the agent reads, so they carry the `Source:` line themselves.

| Topic | Skill reference |
| --- | --- |
| Amap endpoint paths, parameters and response shapes | [`amap-lbs/references/endpoints.md`](amap-lbs/references/endpoints.md) |
| Query-string building, percent-encoding, coordinates, `strategy` | [`amap-lbs/references/params.md`](amap-lbs/references/params.md) |
| Two-layer status checks, full `infocode` table, retry policy | [`amap-lbs/references/errors.md`](amap-lbs/references/errors.md) |
| Key injection, digital signature, quotas, privacy | [`amap-lbs/references/security-quota.md`](amap-lbs/references/security-quota.md) |
| Key-free loopback verification and acceptance checklist | [`amap-lbs/references/testing.md`](amap-lbs/references/testing.md) |

The scripting grammars have no prose authority outside the implementation, so
the reference *is* the written source of truth for them; docs link here instead
of restating the grammar. Everything else is authored in `docs/` first.

Rules for editing a reference:

- Changed behaviour goes into the authority first, then the skill reference.
- Keep only what the agent gets wrong without help: hard rules, exact error
  strings, limits, worked examples. Replace architecture and workflow prose with
  one line plus a `docs/` link.
- Never copy a docs section wholesale. `tools/check_docs_skill_sync.py` warns on
  long verbatim runs and fails on dead links, unregistered references and a
  missing `Source:` line.
- The `../docs/` links are for reviewing the repository. Wheels and frozen builds
  package `skills/` without `docs/`, so a rule must never depend on following one.

Runtime prompt layering is implemented separately from these scripting references:
bundled `prompts/` defaults seed `<runtime root>/prompts` (default `~/.mybot`,
or a portable `.mybot` beside the executable/script), with CLI list/restore and
GUI management. Safety layers 0/100 are pinned to trusted bundled hashes; core
is operator-only. Agent changes to SOUL/USER/STATS (97/98/99) require a dedicated
per-call prompt approval, CAS and backup; ordinary action/file grants do not
apply. Automatic STATS is sanitized host metadata and can be disabled. See
[`../docs/cli.md`](../docs/cli.md#runtime-prompts) and
[`../docs/security.md`](../docs/security.md#system-prompt-ownership).
