# CLI reference

The CLI is the automation-friendly control surface. Ordinary commands print
exactly one JSON object on stdout; diagnostics and streaming agent output go to
stderr. `serve` is the exception: it emits one JSON-RPC object per line on
stdout and appends a final CLI result line on exit (see [`serve` protocol](#serve-protocol)).

```sh
python -m pymybot --help
python -m pymybot --version
python -m pymybot doctor
```

## Entry points

| Command | Purpose | Activates hardware? |
| --- | --- | --- |
| `pymybot` | Open the GUI (default entry) | No |
| `pymybot --no-gui ...` | Terminal agent or controller command | Depending on command |
| `pymybot gui` | Explicit GUI entry | No |
| `pymybot check --robot SQL [--input MT]` | Validate structure SQL, modules, and expanded MT schemas, expressions and known types | No |
| `pymybot discover [--buses i2c,spi,uart,ftdi] [--probe]` | Read-only host device enumeration with structure SQL hints | No |
| `pymybot hardware --robot SQL` | List declared hardware and metadata | No |
| `pymybot scripts [--scripts-dir DIR]` | List `.mt` action scripts | No |
| `pymybot query --robot SQL --sql "..."` | `SHOW TABLES;` or `SELECT * FROM table [WHERE ...];` | No |
| `pymybot compile --robot SQL --input MT --emit FORMAT` | Emit MT-CIR or verified LLVM artifacts | No |
| `pymybot run --robot SQL --input MT [--backend BACKEND]` | Activate, run one action, deactivate | Yes |
| `pymybot sample --robot SQL --name VAR` | Read a named variable (`--count`, `--interval-ms`) | Yes |
| `pymybot apply-sql --robot SQL --sql "..."` | Apply restricted SQL to a temporary session | Yes |
| `pymybot agent ...` | PydanticAI task/REPL | Via approved tools |
| `pymybot serve` | Long-lived stdio JSON-RPC backend | Via requests |
| `pymybot mcp --robot SQL` | Standard MCP stdio server, read-only by default | Via `--allow-execution` |
| `pymybot new NAME [--dir DIR] [--force]` | Generate a runnable `robots/`, `scripts/` and `modules/` skeleton | No |
| `pymybot assets list [--kind all\|robots\|modules\|scripts]` | List bundled asset files, read-only | No |
| `pymybot assets read --kind KIND --path REL` | Print one bundled asset as UTF-8 text, read-only | No |
| `pymybot dnfs list [--dnfs-config FILE]` | List robots defined in a `dnfs.toml` mapping | No |
| `pymybot dnfs init [--path FILE] [--force]` | Write an annotated `dnfs.toml` template | No |
| `pymybot dnfs groups [--pid N] [--base-url URL]` | List remote child nodes (read-only) to author the mapping | No |
| `pymybot config show/init/set/export/import` | Read, edit or export the shared runtime `config.toml` | No |
| `pymybot doctor` | Environment/dependency/asset diagnostics, including prompt manifest and safety hashes | No |
| `pymybot sessions [--prune ...]` | List or prune runtime `sessions` transcripts | No |
| `pymybot prompts list` | List runtime prompt layers, hashes and modification status | No |
| `pymybot prompts restore [--missing-only \| --all --yes]` | Refill missing defaults, or back up and reset all layers | No |
| `pymybot roles list/create/show/clear-history` | Manage role-owned prompts, skills, MCP and resumable history | No |

`discover` enumerates UART/FTDI/I2C/SPI without opening anything; `--probe`
only opens and closes real serial ports (no writes, though DTR/RTS may pulse).
Its `hints` are ready-to-paste `CREATE TABLE`/`INSERT` statements, capped at 64
entries. `assets` is read-only: paths must stay inside the selected asset root
and match the kind's suffix (`.sql`, `.mt`, `.py`/`.lua`); symlinks, absolute
paths and traversal are rejected. For direct controller commands, a relative
`--robot`/`--input` name that does not exist relative to the current directory
falls back to the bundled `robots/` or `scripts/` root.

## Compiling Matrix Actions

Install the optional compiler and verification extras with `python -m pip install 'pymybot[compiler,formal]'`.
`pymybot check --input action.mt` works with the base installation; add `--robot robot.sql`
and your `--module-path` to validate device references against a structure without activating
hardware. `compile` reads the SQL schema without loading driver modules and prints one JSON
object on stdout with the artifact path, target triple, SHA-256 digests, and proof results.

```sh
pymybot compile --robot robot.sql --input action.mt --emit cir --verify-z3 -o action.cir.json
pymybot compile --robot robot.sql --input action.mt --emit ll --opt 2 --verify-z3 --stats -o action.ll
pymybot compile --robot robot.sql --input action.mt --emit obj --target aarch64-unknown-linux-gnu -o action.o
pymybot run --robot robot.sql --input action.mt --backend llvm
pymybot run --robot robot.sql --input action.mt --parallel-depth=path --parallel-yield=action --parallel-wait=timer
```

`run`, `agent`, and direct `--no-agent --input` accept three independent options. The GUI script editor, command panel and conversation permissions panel expose the same checkboxes under 并行调度. For agent calls these are operator settings, not tool arguments the model can change. Changing them starts a new backend dialogue session on the next request without replacing the active GUI robot. All are off by default; none grants action approval or hardware access, or changes standalone compilation.

- `--parallel-depth=shared|path`: default `shared`; `path` counts nesting per path (64 live branches, 256 live blocks per run).
- `--parallel-yield=row|action`: default `row`; `action` skips the extra return turn for pure Reflex rows that already yielded. Branch commits may happen earlier.
- `--parallel-wait=blocking|timer`: default `blocking`; `timer` overlaps waits for pure Lua Timer drivers without flow chains or dynamic metadata. It delays receipts, not Lua execution. Do not enable for custom timers with post-sleep side effects.

- **Formats:** `--emit cir` (MT-CIR JSON), `--emit ll` (LLVM IR), `--emit bc` (verified bitcode),
  `--emit obj` (relocatable object), and `--emit so` (ELF shared library; requires target GCC or
  `ld.lld`). Native formats place the C11 runtime headers and sources beside the output file.
- **Cross-targets:** Supports `x86_64`, `aarch64`, `armv7`, `armv6` (e.g. Raspberry Pi Zero), and
  `riscv64` (RV64GC / LP64D). Standalone C hosts can use either the full-language `mt_run_edge`
  entry (JSON or typed HAL receipts) or the lightweight `mt_run_numeric` trajectory entry.
  See the [native runtime ABI](mt-runtime-abi.md) ([简体中文](mt-runtime-abi.zh-CN.md)) and
  [formal specification](mt-formal-spec.md) ([简体中文](mt-formal-spec.zh-CN.md)).
- **Backends & caching:** `Robot.run(script, backend="auto")` uses MCJIT when LLVM is installed
  and falls back cleanly to `backend="interpreter"`. Up to eight compiled images are cached in
  memory (with dependency re-checks for `@Include`/`@Merge`/`@Replay`). Set `PYMYBOT_MT_CACHE` to a private,
  user-owned directory to reuse verified bitcode across processes. Static checking and AOT
  compilation enforce strict unary typing; live execution preserves compatibility unary parity.
- **Verification & diagnostics:** Run `python -m formal.run_proofs` for the 36 language-level Z3
  obligations. Passing `--verify-z3` to `compile` adds per-program MT-CIR checks (and post-optimization
  LLVM IR checks for native formats). `--stats` reports native SSA specialization, dynamic
  fallback, and trajectory fusion counts. See the [verification guide](../formal/README.md)
  ([简体中文](../formal/README.zh-CN.md)).
- **Benchmarks:** Run `python tools/bench_dsl_compiler.py --repeat 9 --hal-floor` to compare
  the Python interpreter, in-process LLVM JIT, and standalone C11 edge hosts (JSON and typed HAL),
  or pass `--no-edge` for in-process backends only. See the
  [compiler benchmark report](benchmarks/mt-compiler.md) ([简体中文](benchmarks/mt-compiler.zh-CN.md)).
  Editable installs with a C compiler and Python headers automatically build the optional
  `_native_fastpaths` extension; source installs without a C compiler fall back to pure Python.

## Agent roles

See [roles.md](roles.md) for the directory format, GUI behavior and history
semantics. Set `PYMB_PROMPTS_BUNDLE` to a trusted local bundle before creating a
role with a standard install. Typical usage:

```sh
pymybot roles create technician --description "Field technician"
pymybot roles list
# robots/mybot-arm.sql comes from: pymybot new mybot-arm
pymybot agent --role technician --robot robots/mybot-arm.sql --task "列出硬件"
pymybot roles clear-history technician --yes
```

Creation copies the trusted local prompt baseline. Optional `--skills-dir` and
`--mcp-config` on `roles create` import those resources into the role. Once
loaded, `--role` owns these resources and is therefore not combined with the
agent-level `--skills-dir`/`--mcp-config` overrides.

## Runtime prompts

Prompt management needs neither `--robot` nor a model/API key:

```sh
pymybot prompts list
pymybot prompts restore --missing-only    # default restore mode; keep existing edits
pymybot prompts restore --all --yes       # back up first, then replace all defaults
```

When a valid local bundle is available, the first `prompts list` or agent turn
bootstraps `<runtime root>/prompts` (default `~/.mybot/prompts`) from it. Existing
files are never silently overwritten. The default wheel, sdist, source checkout
and frozen builds ship **no** `prompts/` bundle, so first use does not create
defaults by itself: point `PYMB_PROMPTS_BUNDLE` at a bundle, or use the dnfs
prompt source described below. Without a valid bundle or dnfs source,
prompt-backed commands fail closed. Later listings only report missing files;
they do not repair them. The JSON list result contains `root` and `layers`; each layer reports
`id`, `file`, `editable`, `max_bytes`, `bytes`, `modified`, `mtime`, `sha256` and
`missing`. Restore reports `root`, `created` and `backup` (the latter is populated
for a full reset of an existing home). Full restore without `--yes` asks on a TTY;
non-interactive use returns a `UsageError` (exit 2), without changing files. Full
restore also recovers corrupt runtime safety files/manifests. Prompts and backups
may contain private text; keep them out of shared workspaces and version control.

| Layer | Ownership |
| --- | --- |
| 0 / 100 — safety prefix/suffix | Trusted bundled hashes; agent cannot change them |
| 10 — core | Operator only |
| 97 / 98 / 99 — SOUL / USER / STATS | Operator, or a separately approved `prompt:update_prompt` call |

This table describes the **local bundle** convention. A dnfs prompt node owns
its own numbering: pymybot lists whatever numbered children the node provides,
does not assume this fixed set of roles, and applies no trusted-hash pinning to
remote layers.

Action/file auto-approval never approves prompt updates. Updates check the
previous hash (CAS), retain backups and record audit hashes. Automatic STATS is
host-generated, sanitized metadata without arguments or secrets; disable it with
`--no-prompt-stats` on `agent`/`gui` (default: automatic statistics enabled).
The composed prompt is bounded to 128 KiB; its short hash identifies the snapshot
shown by the GUI, while layer listings retain full SHA-256 hashes.

The `modules/`, `robots/`, `scripts/` and `prompts/` assets have moved to dnfs;
source checkouts no longer carry those top-level directories, and the default
wheel, sdist, PyInstaller and Nuitka builds ship no `prompts/` bundle.
`paths.asset_path('prompts')` is still the lookup point, so an operator or a
custom build can place a bundle at `pymybot/assets/prompts/`, and
`PYMB_PROMPTS_BUNDLE` points at a local bundle directory (the test fixture
`tests/fixtures/prompts` is one). For prompt content in the default
distribution, use `--dnfs-prompts NODE` or a robot's `prompts` entry in
`dnfs.toml`. `doctor` validates a bundle when one is present, without
initializing or inspecting the real runtime home; a missing or invalid bundle
is reported as `assets.prompts.valid=false` and does not affect `healthy`,
which only tracks the interpreter and required dependency checks.
See [security.md](security.md#system-prompt-ownership) for the trust limits.

## Global options

| Option | Meaning |
| --- | --- |
| `--module-path DIR` | Replace default module search path; repeatable. Each entry must be an existing directory; any directory name works, not just `modules`. |
| `--camera-src-dir DIR` | Allow file-backed Camera sources inside this directory. |
| `--timeout SECONDS` | Wall-clock budget for the command/action (where applicable). |
| `--var NAME=VALUE` | Override a structure `Alias`/`Vars` row before activation, and bind a session alias for action scripts; repeatable. |
| `--var-env NAME=ENVVAR` | Same, but read the value from an environment variable at run time; repeatable, values stay out of argv. |
| `--allow-hardware` | Open physical devices, non-loopback HTTP or the Shell driver. |
| `--source filesystem\|dnfs` | Where to load structure/drivers/scripts from (default `filesystem`). With `dnfs`, `--robot` is a robot name from `dnfs.toml`. |
| `--world FILE` | World spec (TOML) describing the presentation-only simulated body: joints, legs, geometry, devices and scene. With `--source dnfs` the robot's own `world` mapping is used. Only the kinematic presentation backend exists; joint actions never produce physical effects, and simulated movement comes from simulator-only `motion` drivers. |
| `--dnfs-config FILE` | `dnfs.toml` manifest (default: `<runtime root>/dnfs.toml`, or `MYBOT_DNFS_CONFIG`). |
| `--dnfs-robot NAME` | Robot name to load from the manifest (overrides `--robot`). |
| `--refresh` | Force re-download of the dnfs cache instead of reusing a matching fingerprint. |
| `--cached-only` | Reuse a complete dnfs cache without contacting the server; only an incomplete cache falls back to the network. Mutually exclusive with `--refresh`. |
| `--no-gui` | Keep the terminal interface. |
| `--no-agent` | Bypass the model; with `--robot` and `--input`, run directly. |
| `--config FILE` | Operator configuration file (default: `<runtime root>/config.toml`); also settable with `MYBOT_CONFIG`. |

`--robot` and `--input` may be omitted when the config file supplies them; an
explicit flag always wins. `MYBOT_HOME` and `MYBOT_CONFIG` stay in the
environment because they locate the file.

`BOT4CJ_MODULE_PATH` is the environment-variable equivalent of repeated
`--module-path` (use the platform path separator).

### Structure variable overrides

`--var`/`--var-env` apply to every command that loads a structure (`check`,
`hardware`, `query`, `run`, `sample`, `apply-sql`, `agent`). A binding whose
name matches an `Alias` or `Vars` row replaces that row's value *before*
`build()`, so drivers that log in during activation receive the injected
value. Other rows are never overridden.

Reference the rows from ordinary structure cells with `$name` (Alias) or
`$(name)` (Vars, numeric):

```sql
CREATE TABLE Alias (name String, alias String);
INSERT INTO Alias (name, alias) VALUES ('user', 'COVER_ME');
INSERT INTO Alias (name, alias) VALUES ('pass', 'COVER_ME');
CREATE TABLE Vars (name String, value String);
INSERT INTO Vars (name, value) VALUES ('device', 1);
-- ... HTTP bus ...
CREATE TABLE Qsont (name String, HTTP String, user String, pass String, device Number);
INSERT INTO Qsont (name, HTTP, user, pass, device)
VALUES ('qs', '$cloud', '$user', '$pass', '$(device)');
```

The snippet is illustrative: save it as `robots/qsont.sql` in your own workspace
with a matching action script and driver (the shipped demo robots now live on
dnfs, loaded with `--source dnfs`).

```sh
export QS_USER=iot_01 QS_PASS=pass123
pymybot run --robot robots/qsont.sql --input scripts/qsont.mt \
  --timeout 30 --allow-hardware \
  --var-env user=QS_USER --var-env pass=QS_PASS --var device=1
```

The declared defaults stay in the tables, so `pymybot hardware`/`query` keep
showing them rather than injected values. Agent mode passes the same bindings
into activation and into every `run_action_script` call; operator bindings win
over model-supplied `vars`. In the GUI, enter them under **设置 → 变量覆盖**;
they stay in memory for this launch and are never written to `settings.json`.

## Operator configuration

Every entry point (CLI, GUI, `serve`, `mcp`) reads one operator-owned file in
the runtime root. The root is `$MYBOT_HOME` when set; otherwise a `.mybot`
directory beside the executable (frozen builds) or the checkout/script
(portable install); otherwise `~/.mybot`. The configuration file is
`<root>/config.toml` (override with `--config FILE` or `MYBOT_CONFIG`). It
removes the need to repeat flags or re-export variables on a new machine.
Prompts, roles, sessions and the dnfs cache follow the same root.

Precedence is always: **CLI flag > environment variable > this file > built-in
default**. `MYBOT_HOME` and `MYBOT_CONFIG` themselves must stay in the
environment because they locate the file; every other `MYBOT_*` variable keeps
working as an override. See [`config.toml.example`](config.toml.example) for the
annotated schema.

```toml
[agent]
model = "deepseek:deepseek-chat"
api_key_env = "DEEPSEEK_API_KEY"   # the variable name, not the secret

[paths]
workspace = "~/mybot-work"
module_path = ["~/mybot-work/modules"]
scripts_dir = "~/mybot-work/scripts"

[defaults]
robot = "spider"          # selects [robots.spider]; also the dnfs robot name
source = "filesystem"
timeout = 180

[robots.spider]
robot = "~/mybot-work/robots/spider.sql"
input = "~/mybot-work/scripts/walk.mt"
read_var = ["battery"]
vars = { mode = "demo" }   # same effect as --var mode=demo

[devices]
uart_arm = "/dev/ttyUSB0"  # referenced from structure SQL as $uart_arm
i2c_bus = "/dev/i2c-1"
```

Relative paths resolve against `paths.workspace` when it is set, otherwise
against the directory holding `config.toml`; `~` expands. The directories a
path points at must already exist: `pymybot` does not create a workspace, so a
missing one is reported instead of silently started in the launch directory. Under
`[robots.<name>]`, `robot` is the structure path in filesystem mode and the
robot name in dnfs mode; `[defaults].robot` names the preset and is used as the
robot name when no preset matches. In dnfs mode, a relative `input` such as
`<group>/<script>.mt` refers to the robot's cached scripts, not the local
workspace. This applies whether dnfs is selected by `[defaults].source` or
`--source dnfs`. An explicit `--source` overrides the file setting. To check or
run a local script against a dnfs robot, pass its absolute path to `--input`.

A config `module_path` replaces the module search path unless `--module-path` is
given (same rule as the flag), and `paths.*` fill the corresponding options for
every command that has them. A preset's `read_var`/`camera_var` merge with
repeated flags; `vars` behave like `--var` and lose to an explicit binding.

`[agent].enable_file_tools` and `[agent].enable_shell` are switches over
`[paths].workspace`: the workspace becomes `--workspace-dir`, so a config file
enables the file and shell tools without repeating the flag (the GUI's 文件工具
toggle means the same thing). `[agent].workspace_dir` names the directory
directly and wins over `[paths].workspace`; with neither set, turning a tool on
is a usage error rather than a silently ignored setting. `[agent].dnfs_prompts`
is the CLI's prompt node (`--dnfs-prompts` still wins); the GUI keeps taking that
node from the robot's `prompts` entry in `dnfs.toml`, and sends the same value to
`serve` as `dnfsPrompts` only from a frontend that sets it.
`[agent].debug_tool_errors` applies to both entry points and is the same
opt-in as `--debug-tool-errors`.

Device bindings become session aliases (`Alias`/`Vars` rows, `$name` in SQL), so
a port that moves between machines can be overridden without editing the file or
the SQL:

```sh
MYBOT_DEVICE_UART_ARM=/dev/ttyUSB2 pymybot run
```

### Secrets

The file normally stores `api_key_env`; the value stays in the environment,
which always wins over a literal `api_key = "..."`. The literal form is an
explicit opt-in for single-user machines: `config init`/`config set` create the
file `0600`, `config show` prints `***`, `config export` strips it, and `doctor`
warns when the file is readable by other users. Approval grants and
action-variable values are still never stored.

### Managing the file

```sh
pymybot config init                          # annotated template, 0600
pymybot config show                          # merged file, secrets redacted, warnings
pymybot config set agent.model openai:gpt-4o
pymybot config set devices.uart_arm /dev/ttyUSB2
pymybot config set agent.model --unset
pymybot config export --path portable.toml   # API key stripped; home paths become ~ (refuses an existing file unless --force)
pymybot config import portable.toml          # merge another file into this one
```

Comments and unknown keys survive edits. A write that would not load is rolled
back and reported as a usage error; unknown keys are warnings, not silent drops.
`doctor` reports the path, sections, warnings and whether a plaintext key is
present.

## dnfs content source

By default (`--source filesystem`) the controller loads a robot's structure SQL,
drivers and action scripts from local files: `--robot` is a structure file path
(a bare name falls back to the bundled `robots/` root), `--input` behaves the same
under `scripts/`, and drivers come from the `--module-path` directories.

Pass `--source dnfs` to load them from the qsont.me tree-notes site instead. In
this mode `--robot` is **not a path** but a **robot name** resolving to a
`[robots.<name>]` table in the operator-owned `dnfs.toml`; `--dnfs-robot` selects
it explicitly and wins over `--robot`. Each table maps a robot to its subtree
`root`, a `structure` node, driver group(s) in `modules` and action-script
group(s) in `scripts`. A driver group's child titles are used as module-relative
paths, so a title like `lib/hal/i2c.lua` materialises to
`modules/lib/hal/i2c.lua`. See [`dnfs.toml.example`](dnfs.toml.example) for the
full annotated schema and defaults.

The mapping is written by the operator, never by the remote tree, so remote
content cannot change which node is executed as a driver; downloaded drivers
still pass the same compile/validate gates and `--allow-hardware` rules as local
files. Loading is **selective**: only the structure SQL, the drivers that
structure actually instantiates (plus the shared `lib/` Lua modules, their
`require` closure and all Python drivers) and the action-script groups are
downloaded -- not the whole `modules` group. The result lands under
`$MYBOT_HOME/cache/dnfs/<domain>/<robot>/` and is reused while its
`(id, updated_at)` fingerprint is unchanged; `--refresh` forces a re-download and
an unavailable site falls back to the last cache with a warning. If the
structure-analysis is unsure (e.g. a `Daemon` table), it safely falls back to
fetching the whole group.

Confirming a cache is not free: it costs a login (when `[server].username` is
set), a root lookup and one `get_notes` per directory in the subtree. That is
why `--cached-only` exists -- it returns a complete cache without any request and
only falls back to the normal path when the cache is missing or incomplete. The
GUI uses it for every one-shot command and activation; startup reuses a complete
cache without syncing, and only the **同步 dnfs** menu performs the online check
or a `--refresh` re-download (a first launch with no cache still syncs once; see
[gui.md](gui.md)).

The same selection works from `pymybot mcp` (add `--source dnfs`), from the
`serve` JSON-RPC methods (`session.activate`, `run`, `agent.ask` accept
`source`, `dnfsConfig`, `dnfsRobot`, `refresh`) and from the GUI (the
**机器人上下文** panel exposes **内容源 / dnfs.toml / dnfs 机器人名**).

```sh
pymybot dnfs init                              # scaffold ~/.mybot/dnfs.toml
pymybot dnfs list                              # show configured robots
pymybot dnfs groups --pid <root-pid>           # inspect your tree (read-only)
pymybot check --source dnfs --robot <robot-name>
pymybot run   --source dnfs --robot <robot-name> --input <script-name>.mt
```

The Agent can also read/write dnfs tree notes through `dnfs_list` / `dnfs_read` /
`dnfs_add` / `dnfs_update` / `dnfs_delete` when started with `--enable-dnfs`
(GUI **dnfs 工具** checkbox, or the `enableDnfs` serve parameter). Reads are
unapproved; every add/update/delete calls the host approval prompt, and all
results are treated as untrusted data. Writes need a logged-in owner
(`[server].username` + `MYBOT_DNFS_PASSWORD`) and pass server-side moderation.

The Agent's own prompt layers can also live on dnfs. Pass
`--dnfs-prompts <node-title-or-id>`; numbered child nodes load in
numeric order **with no hash verification**. The node owns its numbering, so
pymybot does not assume a fixed set of layer numbers or roles — the remote tree
is treated as the operator's own content, and the bundled safety-layer tamper
detection is intentionally disabled. During a run the cloud is read-only:
in-memory updates take effect immediately and are written back only on a clean
exit, which requires a logged-in owner and passes server-side moderation.

The prompts node can also be set per robot in `dnfs.toml` with
`prompts = "<node-title-or-id>"` under `[robots.<name>]`. Then
`--source dnfs --robot <name>` picks it up automatically; an explicit
`--dnfs-prompts` still wins over the config. The GUI derives the node from that
config entry rather than exposing a separate editable field; `serve` also
accepts its own `dnfsPrompts` parameter and otherwise falls back to the robot's
config entry.

## Examples

```sh
# Create a runnable pure-software skeleton
python -m pymybot new mybot-arm

# Static validation, no hardware
python -m pymybot check --module-path modules \
  --robot robots/mybot-arm.sql --input scripts/mybot-arm.mt

# Pure-software end-to-end run (the generated ping driver)
python -m pymybot run --module-path modules \
  --robot robots/mybot-arm.sql --input scripts/mybot-arm.mt \
  --timeout 10

# Query the structure without activating it
python -m pymybot query --module-path modules \
  --robot robots/mybot-arm.sql --sql "SHOW TABLES;"

# Serve a long-lived session to an IDE
python -m pymybot serve
```

Every SQL statement must end with `;`, including a single statement. A missing
semicolon is `SQL: unexpected end of script`. The structure SQL and MT action
grammars are documented in
[`structure-sql.md`](../skills/pymybot-scripting/references/structure-sql.md) and
[`action-mt.md`](../skills/pymybot-scripting/references/action-mt.md).

## JSON contract

Success:

```json
{"ok":true,"command":"run","outputs":[{"result":"OK","ping":1.0}]}
```

Failure:

```json
{"ok":false,"error":{"type":"ScriptError","message":"..."}}
```

Exit codes: `0` success, `1` runtime error, `2` usage error, `130` interrupted.
A Ctrl+C/SIGTERM during an activating command stops the action and attempts the
same `safe()` hooks as `abort` before releasing hardware; ordinary action errors
keep the historical destroy-only cleanup.
The agent may add `tool_events` and `cleanup_errors`; it never includes tool
arguments, secrets or images in the final JSON. Full transcripts are written
separately; see [Session transcripts](#session-transcripts).

## `serve` protocol

`pymybot serve` exchanges one JSON-RPC 2.0 object per line on stdin/stdout.
Diagnostics go to stderr. When the process exits, a final CLI result JSON line
without a `jsonrpc` field appears on stdout (for example
`{"ok":true,"command":"serve","stopped":false}`); clients should ignore lines
without `jsonrpc`.

| Method | Parameters | Result |
| --- | --- | --- |
| `initialize` | — | `protocol`, `version`, `agent`, `mcp`, `status` |
| `session.status` | — | `state`, `robot`, `busy`, ... |
| `session.activate` | `robot`, optional `modulePaths`, `cameraSrcDir`, `allowHardware`, `vars`, `world`; with `source="dnfs"`, also `dnfsConfig`/`dnfsRobot`/`refresh` (`robot` is then a name, and the robot's own `world` mapping is used) | session state |
| `session.deactivate` | — | cancels work and cleans drivers |
| `abort` | — | best-effort stop for the active session or Agent executor; returns `state`, `aborted`, `safe_failures`, `destroy_failures` |
| `session.abort` | — | abort a direct robot session; always ends the session |
| `agent.abort` | — | stop the Agent executor; closes an idle conversation |
| `run` | `input`, optional `vars`, `timeout` | `outputs` for a direct robot session |
| `gui.run` | absolute `.mt` `input`, `generation` from the active `gui.load`; optional absolute `structure`, `timeout`, `parallelDepth`, `parallelYield`, `parallelWait` | `outputs` from the active virtual GUI robot; concurrent operations and physical hardware are rejected |
| `gui.camera` | `generation` from the active `gui.load`, `yaw` in the 3D orbit frame; optional `pitch` and `instance` | applies a `follow = true` camera-orbit rule by aligning the selected simulator body with the camera view so the camera stays behind it (`world yaw = pi - yaw`); unlike `gui.run` it keeps working while an action is running; physical hardware is rejected |
| `gui.move` | `generation`, `source`, `active`; optional `instance`, `forward` / `right` (m/s), `yawRate` (deg/s) | adds or releases one event binding's system movement contribution for the selected simulator instance; simultaneous sources are summed and applied to its motion device without taking the action slot; physical hardware is rejected |
| `apply-sql` | `sql` | session mutation |
| `sample` | `name`, optional `count`, `intervalMs`, `timeout` | `sample` notifications |
| `sim.subscribe` | optional `intervalMs` (16–1000, default 66) | starts or keeps a throttled `sim.state` notification stream; returns `ok`, `intervalMs` |
| `sim.unsubscribe` | — | stops the `sim.state` stream; returns `ok` |
| `agent.ask` | `task`, `robot`, `scriptsDir`, optional `role`, `vars`, `mcpConfig`, `allowMcpTools`, `historyTurns`, `maxHistoryBytes`, `maxContextTokens`, `contextReserveTokens`, `summarizeContext` (boolean; requires `maxContextTokens`), `summaryTargetTokens` (128–4096, default 1024), `summaryKeepRecentTurns` (0–10, default 2), `promptFile`, `autoStats` (boolean, default `true`), `contextBytes`, `intent`, `sandbox`, `enableWeb`, `allowWeb`, `searchEndpoint`, `workspaceDir`, `enableShell`, `allowShell`, `allowFileWrites`, agent options; with `source="dnfs"`, also `dnfsConfig`/`dnfsRobot`/`refresh` | multi-turn result with `intent` metadata and `agent.event` notifications |
| `agent.reset` | optional `role`, `clearHistory` | closes the conversation and releases any Agent-owned robot; a running GUI-owned robot and its Daemons remain active. Clears role history only when requested |
| `roles.list` / `roles.show` | optional `name` for `show` | list or inspect role-owned resources |
| `roles.create` | `name`, optional `description`, `skillsDir`, `mcpConfig` | create from the [trusted local prompt baseline](roles.md#directory-format) |
| `roles.clear_history` | `name` | clear an inactive role's resumable history |
| `cancel` | `id` | cancels a request (`-32800` for the cancelled request) |
| `shutdown` | — | cleanup and exit |

Only one hardware operation runs at a time (`-32001` when busy). An active
session and an agent conversation are mutually exclusive (`-32002` when the
state is wrong).

`abort` is the client-facing stop: it chooses the current owner, sets the stop
flag immediately, waits for the active action to unwind, calls optional driver
`safe()` hooks in reverse activation order, and releases the hardware. A direct
session is ended; an idle Agent conversation is closed. It is **best effort, not
a hardware emergency stop**: a blocking native call or uncooperative Python loop
can still delay it. `session.deactivate` is ordinary cleanup and does not call
`safe()`. The server may send a `confirm` request to the client; only
`{"approved": true}` executes a gated tool. Changing `autoStats` changes the
conversation configuration and reopens the agent, just like other configuration
changes. Non-boolean values are rejected with `-32602`. Prompt updates always
request a dedicated `prompt:update_prompt` confirmation, regardless of other grants.

## Agent options

Agent mode is documented in the README. The important flags are:

| Option | Meaning |
| --- | --- |
| `--model PROVIDER:MODEL` | `openai`, `openai-chat`, `anthropic` or `deepseek`; defaults to `MYBOT_MODEL`. |
| `--base-url URL` | Custom OpenAI-compatible endpoint; HTTPS required except loopback. |
| `--api-key-env NAME` | Environment variable holding the key; never pass the key itself. |
| `--task TEXT` | One-shot task; without it, start the REPL. `/clear` explicitly clears the current role history. |
| `--role NAME` | Load role-owned prompts, skills, MCP and resumable model history from `~/.mybot/roles/NAME`. |
| `--workspace-dir DIR` | Enable bounded file tools inside `DIR`. |
| `--enable-shell` | Enable the shell tool inside the workspace; protected prompts require usable bubblewrap, with no unisolated fallback. |
| `--allow-actions` | Pre-approve action scripts/reads/captures for this session. |
| `--enable-dnfs` | Expose dnfs tree-note tools `dnfs_list`/`dnfs_read`/`dnfs_add`/`dnfs_update`/`dnfs_delete`. Every add/update/delete requires host approval; connection uses `--dnfs-config` `[server]` (+ `MYBOT_DNFS_PASSWORD` to log in). |
| `--debug-tool-errors` | Include a bounded, sanitized driver error reason on stderr and in the executed tool's receipt. Operator opt-in; may reveal driver text (secrets/user data). Default off. |
| `--dnfs-prompts NODE` | Accepts an array of dnfs nodes (or a single id/title); numbered children compose in order **with no hash verification**, and the node owns its numbering. Runtime is read-only to the cloud; in-memory edits (incl. STATS) flush back on clean exit (needs `[server].username` + `MYBOT_DNFS_PASSWORD` and passes moderation). |
| `--allow-file-writes` | Pre-approve file creation/editing. |
| `--allow-shell` | Pre-approve shell commands (requires `--enable-shell`). |
| `--max-requests`, `--max-tool-calls`, `--max-history-bytes`, `--timeout` | Budgets. `--max-history-bytes` bounds retained conversation history (64 KiB–64 MiB, default 4 MiB). |
| `--history-turns` | Complete turns retained across tasks (1–20, default 6). |
| `--max-context-tokens` | Optional model context-window budget (1024–2 MiB tokens, disabled by default). Checks every model request and prunes old complete turns when needed; must exceed output plus reserve tokens. Recognizable binary images are estimated from dimensions and frame count, not Base64 bytes. |
| `--context-reserve-tokens` | Safety reserve within the context window (0–65536, default 2048), in addition to the 4096-token output budget. |
| `--summarize-context` | Summarize the oldest turns before pruning when over `--max-context-tokens` (which is required); provider-agnostic, falls back to plain pruning on failure. When an overflow happens inside one tool loop, the oldest oversized tool receipts are also compacted in place (recent large receipts are compressed only if needed; execution status is preserved). When over budget, camera attachments can be omitted oldest first, including attachments sent separately from their structured receipts. CLI default off; new GUI profiles default on with a 64000-token cap. |
| `--summary-target-tokens` | Max tokens for the generated summary (128–4096, default 1024). |
| `--summary-keep-recent-turns` | Recent complete turns kept verbatim when summarizing (0–10, default 2). |
| `--prompt-file FILE` | Additional operator-owned UTF-8 profile (max 8 KiB); does not replace runtime USER or the safety prefix/suffix. |
| `--no-prompt-stats` | Disable automatic host-generated STATS updates (also accepted by `gui`; default false). |
| `--context-bytes N` | Budget for the generated project inventory (workspace top level, structures, scripts, drivers, skills); 0 disables it (0–64 KiB, default 4096). |
| `--intent MODE` | `auto` (default), `off`, `chat`, `inspect`, `control`, `author` or `diagnose`. Auto narrows the tool allowlist and budget when the request clearly matches an intent; mixed requests union their tools; messages with no keywords stay unrestricted. |
| `--sandbox MODE` | `auto` (default), `off` or `bwrap`. Agent prompt protection requires usable bubblewrap: unavailable backends or `off` refuse shell execution. The host is read-only, the workspace is writable with prompt roots re-mounted read-only, the environment is cleared and network/PID/IPC/UTS namespaces are unshared. This protects prompt integrity, not host-file confidentiality. |
| `--web` | Enable `web_fetch` (HTTPS only) and, with `--search-endpoint`, `web_search`. Requires `pymybot[web]`. Private/link-local/loopback targets, redirects past three hops, non-text content and oversized bodies are refused. |
| `--allow-web` | Pre-approve web requests for this session (requires `--web`). |
| `--search-endpoint URL` | SearXNG base URL used by `web_search`; no endpoint means no search tool. |
| `--mcp-config FILE` | Operator `mcpServers` JSON; exposes external MCP tools to the model. See [mcp.md](mcp.md). |
| `--allow-mcp-tools` | Pre-approve external MCP tool calls (requires `--mcp-config` or `--role`). |
| `--var`, `--var-env` | Structure `Alias`/`Vars` overrides and action-script bindings, as described above. |
| `--no-session-log` | Do not write a session transcript (also accepted by `serve`). |

A turn blocks the fourth identical tool call with a structured `not_executed`
receipt instead of replaying a stuck loop; the transcript records `intent` and
`loop_guard` events.

## `mcp` server

`pymybot mcp --robot SQL` speaks standard MCP over stdio and reserves stdout for
JSON-RPC; diagnostics stay on stderr. It is read-only unless `--allow-execution`
is passed, and physical hardware still requires `--allow-hardware`. Tools,
resources, client configuration and the agent-side MCP client are documented in
[mcp.md](mcp.md).

## Session transcripts

`agent` and `serve` (`agent.ask`) write each conversation to
`<runtime root>/sessions/<timestamp>-<8-char id>/` by default:

- `meta.json` — start time, structure file, model name (no key), mode (`cli`/`serve`);
- `transcript.jsonl` — one JSON object per line: `session_start`, `user`,
  `assistant`, `tool_call` (with arguments), `tool_result` (bounded result),
  `usage`, `error`, `session_end`;
- `images/<sha256>.jpg|png` — images returned by actions or captures,
  de-duplicated by content; the JSONL only stores hash, MIME type, size and path.

Transcripts are for review and audit only. They are **not** resumable: hardware
state, unfinished actions and model context are never restored from them.
Resumable model messages are instead stored in the selected role's `history.json`;
see [roles.md](roles.md#resumable-history).

Disable with `--no-session-log` (`agent`, `serve`) or `MYBOT_SESSION_LOG=0`,
which the GUI's `serve` child inherits. `MYBOT_HOME` overrides the root
(default `~/.mybot`, or a `.mybot` beside the executable/script when present). Each event is capped at 64 KiB; each image at 8 MiB and
each session at 256 images / 128 MiB, beyond which only an `omitted` marker is
written. On POSIX, directories are `0700` and files `0600`.

### List and prune

```sh
pymybot sessions                                  # JSON list, newest first
pymybot sessions --delete ID --dry-run            # preview one deletion
pymybot sessions --delete ID --yes                # delete one session
pymybot sessions --delete ID --delete ID2 --yes   # repeatable
pymybot sessions --prune --keep 20 --dry-run      # show what would go
pymybot sessions --prune --keep 20 --yes          # delete older sessions
pymybot sessions --prune --keep 20 --older-than 30 --yes
```

`--prune` and `--delete` are mutually exclusive; both require `--yes` or
`--dry-run`. The GUI's **工具 → 会话管理** uses the same functions with
filtering, preview, delete and prune controls.

The newest `--keep` sessions are always protected. `--older-than DAYS` adds a
second condition among the rest, so a recent overflow is not deleted before it
ages out. Pruning never follows symlinks and ignores directories that do not
look like a session. On POSIX, a live session whose transcript has no
`session_end` is skipped; do not prune while a session is running on Windows.
Deletion requires `--yes`; `--dry-run` previews the same list without touching
disk.

See [`gui.md`](gui.md) for the graphical equivalent.
