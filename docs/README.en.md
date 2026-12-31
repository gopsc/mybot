# pymybot

**A three-layer robot controller — structure SQL, Python/Lua drivers and MT action
scripts — with one backend for the GUI, CLI, AI agent and MCP.**

[中文 README](../README.md) · [中文使用指南](Introduce.md) · [Documentation](README.md) · [Roadmap](roadmap.md) · [Security](../.github/SECURITY.md)

![pymybot GUI](screenshots/gui.png)

> The screenshot shows the PySide6 window and the local loopback model: the agent
> lists hardware, runs a virtual action after approval, and brings the result back.

## Why we built it

Hardware projects rarely fail on the interesting part. They fail on the last mile:
which bus a sensor is on, which bytes initialize it, which script changes when the
board changes, and whether an action actually went out. Once you want an AI agent
in the loop, there is another question: what exactly did it touch, and what happens
if it fails halfway through?

pymybot puts that last mile in one place. You describe the robot in structure SQL,
write how one device works in Python or Lua, and describe what should happen in an
MT action script. Buses, permissions, approvals, receipts, logs, and the GUI, CLI,
agent and MCP front-ends all go through the same executor.

It is not meant to replace your application code. It is meant to own the part where
software has to touch real hardware safely.

## Four entry points

One backend, four ways in. Pick the one that fits the job; you do not need a
separate implementation for the desktop, CI and the model.

| Entry | Use it for | Command |
| --- | --- | --- |
| GUI | Desktop debugging, demos, per-tool approval | `pymybot` |
| CLI controller | CI/CD, scripts, no model required | `pymybot check / run / sample / ...` |
| AI agent | Natural-language robot control | `pymybot --no-gui --robot ... --task "..."` |
| MCP | Claude Desktop, Cursor and other MCP clients | `pymybot mcp --robot ...` |

A long-lived `serve` backend exposes the same session over stdio JSON-RPC 2.0 for
IDEs and custom front-ends. The MCP server is a read-only-by-default protocol
adapter over the same executor, so tool receipts, fault latching and serialization
rules do not change with the entry point. See [mcp.md](mcp.md).

## What we deliberately did not build

- **Three separate layers.** Structure, drivers and actions are written
  independently. Change a sensor without rewriting the action; change the action
  without touching the driver.
- **A requirement for real hardware.** Virtual buses, register models, the
  `loop://` serial loopback and per-driver fixtures let CI run the full chain
  without a board.
- **An open-by-default bridge.** Physical buses, non-loopback HTTP/TCP and the Shell
  driver require an explicit opt-in. HAL gates those entry points; the driver
  itself is trusted code, not a sandbox.
- **A shell that quietly drops its isolation.** Agent shell needs a usable
  bubblewrap with the prompt directories mounted read-only. If that cannot be set
  up — Windows included — it refuses to run instead of falling back to an
  unisolated workspace.
- **Actions as arbitrary code.** An action script is matrix data. Every dispatch,
  capture and result has a JSON receipt.
- **Pretending failures are clean.** If an exception happens after an action has
  been dispatched, the result is latched as “result unknown”. We do not claim a
  rollback, and a non-zero exit code is not reported as “not executed”.

## Quick start

Use Python 3.11 or later. The test extra below includes the LLVM compiler for
the default strict mode of `pymybot run` and `Robot.run`. For a smaller install,
use `.[compiler]`. With only the base package, select `--backend interpreter`
or pass `backend="interpreter"` explicitly. The example uses virtual hardware.

```sh
git clone https://github.com/gopsc/mybot.git
cd mybot
python -m venv .venv
.venv/bin/pip install -e ".[test]"

.venv/bin/python -m pymybot --version
.venv/bin/python -m pymybot doctor

# No hardware required: generate a runnable skeleton, then check and run it
.venv/bin/python -m pymybot new mybot-arm
.venv/bin/python -m pymybot check --module-path modules \
  --robot robots/mybot-arm.sql --input scripts/mybot-arm.mt
.venv/bin/python -m pymybot run --module-path modules \
  --robot robots/mybot-arm.sql --input scripts/mybot-arm.mt --timeout 10

# GUI (PySide6 / Qt 6; optional for headless CLI use):
.venv/bin/pip install -e ".[gui]"
.venv/bin/python -m pymybot
# The window includes a script/structure editor: open .mt actions or robots/*.sql,
# run the static check, or run a selected action against the edited structure.

# Agent:
.venv/bin/pip install -e ".[agent,test]"
export MYBOT_MODEL="deepseek:deepseek-chat"
export DEEPSEEK_API_KEY="sk-..."
.venv/bin/python -m pymybot --no-gui \
  --robot robots/mybot-arm.sql --task "List the hardware"
```

On Windows, use `.venv\Scripts\pip` and `.venv\Scripts\python`.

To install every optional group at once (gui, test, camera, web, mcp, agent,
linux, package) instead of picking them one by one:

```sh
.venv/bin/pip install -e ".[all]"
```

`abort` and the GUI **急停** button are best-effort software stops: they call an
optional driver `safe()` hook before releasing hardware. They are not a hardware
emergency stop.

Agent conversations are transcribed to `<runtime root>/sessions` by default
(`~/.mybot/sessions`, or `.mybot/sessions` beside the executable/script when
present; tool arguments, bounded results and images; API keys in environment
variables are never read into the transcript). Disable with `--no-session-log`,
`MYBOT_SESSION_LOG=0`, or the GUI settings toggle; list and prune with
`pymybot sessions [--prune --keep N --yes]`; see
[the CLI guide](cli.md#session-transcripts).

## Prompt layers

The agent's instructions are Markdown layers ordered by `manifest.json`. The
default bundle has moved to dnfs and is **not shipped** in the standard wheel,
sdist or frozen build: `PYMB_PROMPTS_BUNDLE` points at a local bundle directory
(the test fixture `tests/fixtures/prompts` is one), `--dnfs-prompts NODE` loads
the layers from a dnfs node, and a robot's `prompts` entry in `dnfs.toml`
selects a node for that robot. `paths.asset_path('prompts')` still resolves a
bundle placed at `pymybot/assets/prompts/` by a custom build. With a local
bundle, layers 0 and 100 are the safety prefix and suffix, pinned to hashes
baked into the bundle — change one byte and validation fails; dnfs prompt mode
performs no hash pinning (see [security.md](security.md)). 10 is the
operator's core. 97, 98 and 99 are SOUL, USER and STATS, and those are the only
layers the model may touch, each time through a dedicated `prompt:update_prompt`
approval. Auto-approved actions or file writes do not cover it. These numbers
and roles are the **local bundle** convention: a dnfs node owns its own
numbering, so remote layers are listed as provided and are not pinned to
trusted hashes or assumed to carry these roles.

When a local bundle is available, first use copies its defaults to
`<runtime root>/prompts` (default `~/.mybot/prompts`) without overwriting files you
already changed; without a bundle or dnfs source, prompt-backed commands fail
closed and no defaults are invented. The composed prompt is capped at 128 KiB.
The status bar shows a short hash of the snapshot actually used for the turn;
设置 → 提示词 lets you read the layers, edit 97/98/99, refill missing files, or
restore everything.

```sh
pymybot prompts list                     # no robot, no model
pymybot prompts restore --missing-only   # keep edits, fill gaps
pymybot prompts restore --all --yes      # back up first, then reset all layers
```

Without `--yes`, a full restore only asks on a terminal; scripts get a refusal.
Updates compare the previous hash, keep a backup, and record before/after hashes
and the reason in the audit trail — not the prompt text.
STATS is host-generated and sanitized — no arguments or secrets — and can be
turned off with `--no-prompt-stats`, the GUI toggle, or `autoStats: false` on
serve. `doctor` validates the bundled manifest and safety hashes without creating
your runtime directory; an invalid or missing bundle is reported as
`assets.prompts.valid=false` and does not affect `healthy`.

## Design

Think of the three layers as a wiring diagram, a device manual and a run sheet.

```mermaid
flowchart LR
    SQL["Structure SQL<br/>robots/*.sql"] --> ROBOT["Robot<br/>variables + buses"]
    DRIVER["Python / Lua driver<br/>modules/*.py / *.lua"] --> ROBOT
    MT["MT action<br/>scripts/*.mt"] --> RUNNER["Action runner"]
    ROBOT --> RUNNER
    RUNNER --> HAL["HAL"]
    HAL --> DEV["I2C · SPI · UART · TCP · HTTP · Camera · Shell"]
```

- **Structure SQL** declares variables, buses, addresses and references.
- **Python / Lua drivers** implement `build / call`, with optional `read / destroy`,
  for one device family. Ordinary table names resolve to `modules/<Table>.py` or
  `.lua`. Roots are searched in order, Python before Lua within each root; an
  earlier root’s Lua still beats a later root’s Python. Repeat `--module-path DIR`
  to add roots.
- **MT actions** describe frames of parameters, captures and control flow.

Static commands never activate hardware. Physical devices, non-loopback HTTP/TCP and
the Shell driver require an explicit opt-in. HAL-backed drivers share the same
permission, handle-ownership and cancellation checks as Lua. Python drivers are
still trusted in-process code: imports and direct native I/O are unrestricted, and
budgets and cancellation are cooperative. See [security.md](security.md).

TCP also has a direct MT interface: the structure declares only
`name`, `host` and `port`; the action uses `connect`, `close`,
`timeout`, `num_recv`, `send_hex`, `send_str`, `recv_hex` and `recv_str`. The TCP
driver and its samples now ship on dnfs (`--source dnfs`); the operation table is
in [driver-lua.md](../skills/pymybot-scripting/references/driver-lua.md). Activation
does not connect. Start a local TCP echo server before running the example;
text arguments use MT string expressions such as `$("hello")`.

For a complete runnable example, the [Chinese usage guide](Introduce.md#写一个驱动)
walks through the `pymybot new` skeleton — structure SQL, a Python driver and an
MT action — and runs it without a board; `demos/sim_spider` is a fuller
pure-software demo. The driver contract is documented in
[`skills/pymybot-scripting/references/driver-lua.md`](../skills/pymybot-scripting/references/driver-lua.md).

## Documentation

Architecture, CLI, GUI, development, testing, release, versioning and security
guides live in [`docs/`](README.md). Scripting references live in
[`skills/pymybot-scripting/`](../skills/pymybot-scripting/SKILL.md).

## Contributing

Read [`CONTRIBUTING.md`](../.github/CONTRIBUTING.md). Use issues for
bugs/features, keep the default branch (`main`) the only long-lived branch,
and never commit credentials.

## License

MIT — see [`LICENSE`](../LICENSE).
