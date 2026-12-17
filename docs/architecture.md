# Architecture

pymybot separates *what the robot is* from *how a part is driven* and *what
should happen over time*.

## Three layers

```mermaid
flowchart LR
    SQL["Structure SQL<br/>robots/*.sql"] --> ROBOT["Robot<br/>variables + buses"]
    DRIVER["Python / Lua driver<br/>modules/*.py / *.lua"] --> ROBOT
    MT["Action script<br/>scripts/*.mt"] --> RUNNER["Action runner"]
    ROBOT --> RUNNER
    RUNNER --> HAL["HAL / buses"]
    HAL --> DEV["I2C · SPI · UART · TCP · HTTP · Camera · Shell"]
    HAL --> SIM["sim:// simulation world"]
```

| Layer | File | Responsibility | Trust level |
| --- | --- | --- | --- |
| Structure | `robots/*.sql` | Declares variables, buses, addresses and controller links | Operator-authored |
| Driver | `modules/*.py` / `*.lua` | Implements build/call and optional read/destroy | Trusted in-process code |
| Action | `scripts/*.mt` | Matrices of device parameters, captures, loops and control flow | Operator-authored |

Each ordinary SQL table selects `<Table>.py` or `<Table>.lua` from the configured
module roots (`--module-path`, repeatable). Roots are searched in order, **Python
before Lua within each root**; an earlier root's Lua beats a later root's Python.
`Alias`, `Vars` and `Daemon` retain their special handling. A row is a variable
instance. `$name` references a previously declared bus/controller, and `-`
inherits the previous row's value.

## Native Python contract

Activation executes the selected source in a fresh module namespace and creates
one `Driver(context)` instance **per SQL row**. `build(data)` and `call(data)` are
required; `read(data)` is optional and falls back to `call(data)`, optional
`destroy(data)` performs cleanup, and optional `safe(data)` is the best-effort
abort hook. Methods receive a dictionary of resolved metadata, action parameters
and trigger results as applicable, with `mode` set to the entry point. Return a
nonempty dictionary of JSON-compatible values; `result` may be omitted, or be
`"OK"` for success / `"ERR"` with `message` for failure.

`Robot.abort()` sets the runtime stop flag, calls `safe()` in reverse activation
order with a fresh bounded budget, then destroys every driver. It is not a
hardware emergency stop: a blocking native call or uncooperative Python loop can
still delay it. An aborted `Robot` is latched and must be replaced, not
reactivated.

`context.call(operation, *args)` uses existing HAL operations (for example,
`uart_read`, `i2c_transfer`, `close_handle`) with the same permissions, handle
ownership/cleanup and cancellation checks as Lua's HAL bridge. These are host
operation names, not the Lua convenience helpers. `context.check()` checks the
cooperative budget. Python is trusted, **not sandboxed**: imports and direct
native I/O are unrestricted; neither blocking native calls nor uncooperative
Python loops can be forcibly interrupted. Per-row module/instance isolation is
not process isolation; imported packages may share state.

The I2C/SPI/UART/TCP/HTTP/Camera/Shell ordinary-table drivers use Python; their
sources now live in the dnfs tree rather than this repository, so the behavior
below describes those distributed drivers and cannot be re-verified from this
checkout. TCP declares only name/host/port; activation validates without
connecting, and MT explicitly controls connect/close, timeout/num_recv and
hexadecimal/UTF-8 I/O. Each TCP row opens its own stream; no endpoint-level
connection sharing or replay.
HAL-backed buses expose the existing HAL handles to Lua device drivers rather
than creating a separate bus backend. Python I2C/SPI/UART drivers open buses
with `proto=virt` or a `virt-*` path as in-memory HAL handles with physical
access disabled, including legacy device-looking paths under explicit
`proto=virt`; they never fall back to physical hardware. I2C/SPI buses and
cameras opened with a `sim://` or `sim-*` path route to the deterministic
in-process simulation world in `pymybot/sim.py`; like `virt`, sim paths are
non-physical and exempt from `--allow-hardware`. The `motion` device type is
simulator-only: its world-spec entry is rejected on any non-`sim://` bus and
its registers drive the simulated body's velocity hold. See
[`p3-simulation-design.md`](p3-simulation-design.md) for the simulated state
model.
Lua device drivers retain their existing `virtbus` models and per-runtime
isolation. Other Python drivers do not automatically gain Lua virtual models.
Existing Daemon chunks remain Lua-only; static validation rejects a
Python-selected `driver` or `devices` entry rather than silently selecting a
different source.

## Runtime flow

```mermaid
sequenceDiagram
    participant CLI as CLI / GUI / serve
    participant Robot
    participant Registry
    participant Driver as Python / Lua driver
    participant HAL
    participant Device

    CLI->>Robot: load structure SQL
    Robot->>Robot: validate tables, references, controller graph
    CLI->>Robot: active()
    Robot->>Driver: create module + instance / Lua state per variable
    Driver->>HAL: open bus / device (build)
    HAL->>Device: configure
    CLI->>Robot: run MT action
    Robot->>Registry: resolve variables and expressions
    Robot->>Driver: call(data)
    Driver->>HAL: transfer
    HAL->>Device: I2C/SPI/UART/HTTP/Camera
    Device-->>Driver: result
    Driver-->>Robot: result dictionary / table
    Robot-->>CLI: outputs (one JSON envelope)
    CLI->>Robot: deactivate()
    Robot->>Driver: optional destroy, release owned handles
```

Key invariants:

- Every ordinary controller command emits exactly **one JSON line** on stdout.
  Diagnostics go to stderr; Lua `print` and the Python driver's default `print`
  are redirected. Trusted Python code must keep direct/imported-library output
  off stdout too. `serve` is the exception: it streams one JSON-RPC object per
  line and appends one final CLI JSON line on exit.
- `check`, `hardware`, `scripts` and `query` never activate drivers. Python
  source is compiled without execution; imports, constructors and method
  availability are not validated by this static check.
- `run`, `sample` and `apply-sql` activate the robot; activation itself may
  write to hardware.
- Foreground scripts are serialized per robot. Existing `chunk` workers use
  independent Lua states. A `Daemon(name, target, interval)` worker instead calls
  an existing driver or a public MT Reflex without arguments. It waits until all
  devices are built. Each driver instance serializes access to its runtime;
  an entire multi-driver Reflex is **not** atomic. MT overlays and driver budgets
  are thread-local. Drivers used as targets must support serialized calls from
  different threads. Hot SQL pauses new ticks while changing the registry.
- Structure `INCLUDE 'file.mt';` loads named Reflex definitions only, not
  top-level actions or scalars; `INCLUDE 'file.sql';` merges another structure
  declaration (recursively, with cycle detection) so thin scene wrappers can
  reuse an existing structure without copying it. Hardware bindings win over
  script-local Reflexes, which win over the structure library. The library is
  pinned for the lifetime of the loaded structure and contributes to the
  compiler cache key. A `Daemon` target may also name a relative `.mt` action
  script, executed once per tick under the same script and path rules.
- An exception after an action starts is latched as “result unknown”; the
  runtime never claims a rollback.

## Python package map

| Module | Responsibility |
| --- | --- |
| `pymybot/cli.py` | Argument parsing, JSON contract, command dispatch |
| `pymybot/config.py` | Shared `config.toml` loading, flag/env/file precedence and redacted export |
| `pymybot/robot.py` | Structure loading, validation, activation |
| `pymybot/hardware.py` | Variable registry (`Registry`), cooperative budgets (`Budget`) and `DriverVariable` wrappers |
| `pymybot/sql.py` | Strict in-memory SQL grammar and table operations |
| `pymybot/matrix.py` | MT action matrix parser and validator |
| `pymybot/include.py` | Sandboxed `@Include` content copying and phase-based `@Merge` matrix expansion |
| `pymybot/actions.py` | Action runner: aliases, captures, control flow |
| `pymybot/expr.py` | Expression parser/evaluator and numeric rendering |
| `pymybot/runtime.py` | Shared HAL bridge, Lupa/LuaJIT (or standard-Lua) bootstrap and Python↔Lua conversion |
| `pymybot/native.py` | Compile-only validation, per-row Python modules, Driver context and results |
| `pymybot/hal.py` | I2C/SPI/UART/TCP/HTTP/Camera/Shell host operations (physical, `virt` and `sim` backends) |
| `pymybot/sim.py` | Deterministic in-process simulation world and HAL device adapters behind `sim://` buses |
| `pymybot/world_spec.py` | Declarative TOML world parsing/validation and structure-topology cross-checks |
| `pymybot/compiler/` | MT compiler front end, CIR/SSA/LLVM backends and the C11 edge runtime |
| `pymybot/daemon.py` | Lua chunk and named driver/Reflex workers, lifecycle and snapshots |
| `pymybot/agent.py` | PydanticAI agent, model configuration, tool loop |
| `pymybot/prompts.py` | Manifest-ordered runtime prompt layers, trusted safety hashes, bounded composition, CAS/backups and private storage |
| `pymybot/prompt_dnfs.py` | Read-only local dnfs prompt cache layers with no hash verification and in-memory-only updates |
| `pymybot/roles.py` | Role creation/loading, role-owned prompt/skills/MCP paths and bounded atomic model-history persistence |
| `pymybot/agent_prompt.py` | Operator profile validation and legacy prompt composition compatibility |
| `pymybot/agent_context.py` | Bounded, mtime-cached project inventory injected as untrusted data |
| `pymybot/agent_memory.py` | Conservative request-token estimation across messages, instructions and tool schemas |
| `pymybot/agent_intent.py` | Deterministic bilingual intent routing, tool allowlists and budgets |
| `pymybot/agent_skills.py` | Operator skill loading (SKILL.md frontmatter plus references) with sandboxed reads |
| `pymybot/agent_executor.py` | Approval-gated tool implementations |
| `pymybot/agent_workspace.py` | Bounded, link-safe workspace file tools and shell |
| `pymybot/sandbox.py` | Shell sandbox backend probe and bubblewrap command builder |
| `pymybot/process.py` | Shared shell process helpers (host-user privileges; not a sandbox) |
| `pymybot/agent_web.py` | Bounded HTTPS fetch, SSRF guards and SearXNG search |
| `pymybot/serve.py` | Long-lived stdio JSON-RPC 2.0 backend |
| `pymybot/session_log.py` | Append-only bounded session transcripts with content-addressed images |
| `pymybot/mcp_server.py` | Standard MCP stdio server over the same executor (read-only by default) |
| `pymybot/mcp_client.py` | Operator `mcpServers` configuration for external agent tools |
| `pymybot/gui/` | PySide6 front-end: protocol client, settings, approvals, script/structure editor |
| `pymybot/scaffold.py` | `pymybot new` SQL/MT/Python skeleton generator |
| `pymybot/discover.py` | Read-only UART/FTDI/I2C/SPI host discovery |
| `pymybot/dev_enum.py` | Trusted in-package I2C/SPI/UART enumeration shared by `discover` and the `Dev_enum` driver |
| `pymybot/errors.py` | Shared controller exception hierarchy (script, driver, budget, interruption) |
| `pymybot/security.py` | Bounded reads and strict JSON output |
| `pymybot/paths.py` | Source/frozen asset resolution |
| `pymybot/source.py` | Pluggable structure/driver/script sources; read-only dnfs cache loader (`DnfsSource`) |
| `skills/pymybot-dnfs/scripts/` | Skill-owned dnfs HTTP client, remote pull/push and prompt-cache scripts |

## Entry points

```mermaid
flowchart TB
    U[User] --> G[GUI]
    U --> C[CLI]
    U --> A[Agent REPL]
    U --> S[serve JSON-RPC]
    M[MCP client] -->|stdio JSON-RPC| X[mcp server]
    U --> M
    G -->|spawn + stdio| S
    C --> R[Robot]
    A --> E[Agent executor]
    S --> E
    X --> E
    E --> R
    A -->|approved external tools| N[External MCP servers]
    R --> D[Python / Lua drivers]
    D --> H[HAL]
```

- **GUI** never executes robot logic itself; it drives one `serve` child process
  and marshals all callbacks onto the Qt GUI thread.
- **Agent modes** execute tools through `RobotExecutor`, which runs hardware
  work on a dedicated owner thread and asks for approval through a callback.
  An optional role under `~/.mybot/roles` supplies the session's PromptLibrary,
  Skills, MCP configuration and resumable model history; it does not change
  hardware ownership or approval boundaries.
  External MCP tools stay outside that owner thread and are surfaced by
  PydanticAI toolsets, but approval, result bounding and transcripts use the
  same session rules.
- **MCP server mode** is a protocol adapter over `RobotExecutor`: the model is
  absent, the operator passes static and execution switches at launch, and
  stdout carries only MCP JSON-RPC.
- **CLI controller mode** skips the model entirely and is suitable for CI.

## Asset and path resolution

The only asset class still bundled with the package is `skills`
(`pymybot/assets/skills` in wheels/frozen builds, the top-level `skills/`
directory in a source checkout). The former `modules/`, `robots/`, `scripts/`
and `prompts/` assets have migrated to dnfs, the qsont.me tree-notes site: the
runtime loads structure, drivers and scripts with `--source dnfs`,
`--dnfs-config` (see [`dnfs.toml.example`](dnfs.toml.example)), `--dnfs-robot`
from a local cache under `$MYBOT_HOME/cache/dnfs`; the application never
contacts dnfs and only `skills/pymybot-dnfs/scripts/` refreshes the cache.
All entry points also read one operator config file (`$MYBOT_HOME/config.toml`;
`--config FILE` or `MYBOT_CONFIG` selects another) for shared defaults and
per-robot presets — CLI flags always win over the file. A simulation world
comes from `--world FILE`, or from the robot's own `world` mapping under
`--source dnfs`; `pymybot/world_spec.py` validates it before use.
Prompt layers have two further sources: `--dnfs-prompts NODE` loads them in
memory from a local dnfs prompt cache (`pymybot/prompt_dnfs.py`), and
`PYMB_PROMPTS_BUNDLE` points the file-backed `PromptLibrary` at a local defaults bundle. For local
development and tests, `tests/fixtures/` and `demos/sim_spider/` supply
structures, drivers and scripts. Frozen builds use `pymybot/paths.py` and
`sys._MEIPASS`; never rely on the current working directory. See
[`development.md`](development.md) for the packaging flow.

## Further reading

- [CLI reference](cli.md)
- [GUI guide](gui.md)
- [Security model](security.md)
- [Testing](testing.md)
- [Scripting reference](../skills/pymybot-scripting/SKILL.md)
