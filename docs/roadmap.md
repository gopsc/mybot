# Roadmap

This is a direction document, not a promise. Priorities are reviewed after each
release; security and reproducibility work takes precedence.

## 0.2.x — consolidation

- [x] Community health files, issue forms and PR template.
- [x] Reproducible release workflow with checksums.
- [x] GUI restart/cancellation robustness.
- [ ] More virtual-device fixtures for recently added drivers.
- [ ] English translations for the remaining reference docs.

## 0.3.x — operator experience

- [ ] First-run model setup wizard in the GUI (no shared key, no hidden default).
- [ ] In-GUI guided hardware discovery (the CLI `discover` command already
  covers read-only UART/FTDI/I2C/SPI enumeration).
- [x] Action-script editor with syntax highlighting and dry-run.
- [ ] Sampling charts and a session timeline in the GUI.
- [x] Bounded conversation transcripts under `~/.mybot/sessions`
  (on by default; `--no-session-log` / `MYBOT_SESSION_LOG=0` disables them).
- [x] Runtime prompt layering (`SOUL` / `USER` / `STATS`), CLI list/restore and
  GUI management; trusted safety hashes, operator-only core, separately approved
  prompt updates with CAS/backups, and optional sanitized host-only STATS.
- [ ] Signed Windows/macOS installers (requires maintainer certificates).

## 0.4.x — runtime and scale

- [x] Standard MCP over stdio: `pymybot mcp` exposes the read-only controller,
  and the agent can call operator-configured external MCP servers.
- [x] Best-effort abort (`abort` / `session.abort` / GUI **急停**) with optional
  Python/Lua `safe()` hooks and a bounded, reverse-order stop path.
- [x] Shared frozen-asset plan for the onedir and onefile PyInstaller specs.
- [x] Runnable `pymybot new` scaffold and a README quick start.
- [ ] Remote MCP transports (HTTP/SSE), after a network threat-model review.
- [ ] Pluggable model providers beyond the current four, without duplicating
  HTTP code.
- [ ] Streaming tool results for long-running actions.
- [ ] Multi-robot sessions with explicit per-robot locks.
- [ ] Stronger cancellation for blocking native I/O (documented limits remain).
- [ ] Optional OpenTelemetry traces for agent/tool latency.

## 0.6.x — content sources and simulation

- [x] dnfs content source (0.6.0): `--source dnfs` loads structures, drivers and
  scripts from a `dnfs.toml` manifest; Agent prompt layers load from a dnfs node
  (`--dnfs-prompts`); `serve`/`gui`/`mcp` accept the same options.
- [x] `sim://` simulation backend: a deterministic SimWorld with lightweight
  body physics, a software gimbal camera and the `demos/sim_spider` demo
  (design notes in `docs/p3-simulation-design.md`).
- [x] GUI 3D scene: a QtQuick3D middle pane driven by the `serve`
  `sim.subscribe`/`sim.state` stream (`MYBOT_GUI_3D=0` disables it).
- [x] Context summary compression: `--summarize-context` summarizes the oldest
  turns before pruning when over the context budget (provider-agnostic; also in
  GUI 设置 → 模型与预算).

## Before 1.0

- Freeze the `serve` JSON-RPC protocol and publish a JSON schema.
- Publish a compatibility matrix per driver and firmware.
- Complete a security review of the agent’s file/shell/network boundaries.
