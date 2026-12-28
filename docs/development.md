# Development guide

## Toolchain

| Requirement | Version |
| --- | --- |
| Python | 3.11–3.14 |
| Lua runtime | provided by the `lupa` wheel; LuaJIT where available, otherwise standard Lua (FFI drivers require LuaJIT) |
| PySide6 | 6.10–6.x, included in `gui`, `test` and `package` extras |
| MCP SDK | `>=1.30,<3` is the declared range for the `mcp` and `agent` extras; the server supports the SDK 1.x and 2.x callback APIs and both stdio and Streamable HTTP transports |
| Node/npm | not required |
| PyInstaller | 6.x, only for frozen builds |

## Setup

```sh
git clone https://github.com/gopsc/mybot.git
cd mybot
python -m venv .venv
.venv/bin/pip install -e ".[test]"
# agent, MCP and GUI:
.venv/bin/pip install -e ".[agent,mcp,test]"
# everything at once (gui, test, camera, web, mcp, agent, linux, package):
.venv/bin/pip install -e ".[all]"
```

Use the platform paths under Windows (`.venv\Scripts\pip`).

### Optional MuJoCo physics

The simulator runs on a light kinematic model by default and needs no extra
dependency. A world may instead ask for the optional MuJoCo backend:

```sh
.venv/bin/pip install -e ".[mujoco]"
```

```toml
[physics]
backend = "mujoco"   # omit, or "kinematic", for the lightweight model
```

- A world that names `mujoco` while the dependency is missing fails with an
  explicit error. It never falls back to `kinematic` on its own.
- MuJoCo steps at `1 / max(500, substep_hz)`; the 500 Hz floor is a numerical
  stability setting and does not change the outer `dt`.
- First-person captures on the MuJoCo backend need an offscreen OpenGL context.
  The light backend renders with Pillow and has no such requirement.
- Masses, servo gains, torque limits and contact parameters in the shipped
  examples are demonstration assumptions, not measurements. Treat a MuJoCo
  result as a plausibility check, not as a prediction of physical accuracy.

## Everyday commands

```sh
python -m pytest -q                       # full suite, no hardware
python -m pytest tests/test_gui.py -q     # Qt widgets tested offscreen, including headless CI
python -m pymybot new demo                # scaffold robots/demo.sql, scripts/demo.mt, modules/Demo.py
python -m pymybot check --module-path modules --robot robots/demo.sql --input scripts/demo.mt
python -m pymybot run --module-path modules --robot robots/demo.sql --input scripts/demo.mt --timeout 10
python -I tools/ci_smoke.py base        # fail if pydantic_ai leaked into base env
python -I tools/ci_smoke.py agent       # fail if agent imports are missing
python -I tools/ci_smoke.py wheel       # sdist -> wheel -> clean venv
python -I tools/check_docs_skill_sync.py  # skill links/paths resolve, references declare a Source
python -I tools/check_release_metadata.py # pyproject/__init__/CITATION/CHANGELOG agree
```

`--no-gui` is required for the terminal agent when no subcommand is given;
controller subcommands such as `check` and `run` always use the terminal.

## Code layout

```text
pymybot/            Python package
skills/             operator-trusted agent reference skills
tests/              pytest suite and virtual-device fixtures (tests/fixtures)
demos/              local runnable demos (demos/sim_spider: sim:// spider)
docs/               operator and maintainer documentation
tools/              packaging helpers and PyInstaller spec
```

The former top-level `modules/`, `robots/`, `scripts/` and `prompts/` asset
trees were migrated to dnfs (`--source dnfs`, see
[dnfs.toml.example](dnfs.toml.example)). `pymybot new NAME` scaffolds a local
skeleton; `demos/sim_spider/` and `tests/fixtures/` stay in the repository.

## Style and quality

- Python 3.11+, no mandatory third-party formatter. Keep imports grouped,
  functions focused and docstrings short and factual.
- Comments should explain *why*, not restate *what*.
- No duplicate JSON/path/process helpers: reuse `security.py`, `process.py`,
  `agent_workspace.py` and `paths.py`.
- Do not add a broad `except Exception: pass` unless it is cleanup that cannot
  affect the result; log or surface the failure instead.
- Public operator-visible text is Chinese; code identifiers and commit messages
  are English.

A narrow lint gate runs in CI (`ruff`, `select = E9,F63,F7,F82,F401,F841,B904,B018`:
syntax errors, undefined names, unused imports/variables, exception chaining and
side-effect-only expressions). Full `ruff` output is advisory because the
repository predates a formatter baseline; do not reformat unrelated files in a
behaviour PR.

Behaviour changes belong in `docs/` first; the agent-facing files under
`skills/` then summarise and link instead of restating them. The same lint job
runs [`tools/check_docs_skill_sync.py`](../tools/check_docs_skill_sync.py),
which fails on dead skill links, missing repository paths, a reference without a
`Source:` line and references that
[`skills/README.md`](../skills/README.md) does not register.

## Adding a driver

1. Add `modules/<Name>.py` implementing `Driver(context)`, or `modules/<Name>.lua`
   using `lib/drv_common.lua` and `lib/bus_contract.lua`.
2. Add `tests/fixtures/virt/<name>_virt.sql` and
   `tests/fixtures/virt/<name>_virt.mt`; register the virtual device model in
   `modules/lib/virtbus/regmap.lua` when applicable.
3. Run `python -m pytest tests/test_migrated_drivers.py -q` and the fixture
   directly. Use `tests/test_virtual_drivers.py` for synthetic bus/protocol models.
4. Document the device, address range, units and known limitations in
   `docs/` or the driver header.
5. Never make a virtual result look like a real measurement; use clearly named
   files (`*_virt`).

## Frozen builds

```sh
python -m pip install -e ".[agent,camera,package]"
python -m PyInstaller --noconfirm --clean tools/mybot.spec
```

Both `tools/mybot.spec` and the experimental onefile spec import
`tools/bundle_assets.py`, the single source of truth for the bundled asset plan
(modules, robots, scripts, skills, prompts), GUI assets and optional package
metadata. The example asset roots were migrated to dnfs, so a normal checkout
only contributes `skills/` and the GUI assets; the plan still copies any asset
root that exists locally. Add a new asset root there rather than duplicating it
in a spec.

The spec produces `dist/mybot/` with:

- `pymybot.exe` — console CLI; no arguments opens the GUI and hides its console;
- `_internal/pymybot/assets/` — the asset roots present in the checkout
  (normally `skills/`; modules, robots, scripts and prompts were migrated to dnfs);
- `README.md`, `LICENSE` next to the executable, plus `robots/` and `scripts/`
  only when those directories exist in the checkout;
- the GUI launches `pymybot.exe serve` with `CREATE_NO_WINDOW`, so no console
  flashes behind the window.

The `package` extra includes PySide6; PyInstaller's Qt hooks collect the
Widgets libraries and platform plugins. The `camera` extra keeps PyAV and its
FFmpeg libraries in the bundle; omit it only for a build that will never capture
images.

`pymybot/paths.py` resolves assets via `sys._MEIPASS` in frozen builds. Keep it
as the only place that knows about frozen paths; other modules call
`paths.frozen()` instead of reading `sys.frozen`.

Nuitka standalone builds also work: Nuitka does not set `sys.frozen` but injects
`__compiled__` into every compiled module, which `paths.frozen()` recognises.
Place the data next to the executable as `pymybot/assets/` (the same layout
`asset_dir()` probes when `_MEIPASS` is absent).

[`tools/nuitka_build.py`](../tools/nuitka_build.py) builds the POSIX bundle:

```sh
pip install -e ".[agent,camera,web,mcp]"      # add gui for PySide6
pip install nuitka
python tools/nuitka_build.py                  # add --no-gui, --onefile, --dry-run
```

It derives the include list from what is installed, so the same command yields a
CLI-only bundle or a windowed one. After the build it copies the Python driver
sources that Nuitka skips from data directories and runs the frozen prompt smoke
test. Windows uses
[`tools/nuitka_compile_test.ps1`](../tools/nuitka_compile_test.ps1). Neither is
part of release CI or a supported release artifact.

### Prompt asset checks

`paths.asset_path('prompts')` is the common source/wheel/PyInstaller/Nuitka
lookup; `PYMB_PROMPTS_BUNDLE` overrides it (the test suite points it at
`tests/fixtures/prompts`). The bundled `prompts/` defaults were removed from the
repository in 0.6.0 — prompt layers are served from dnfs (`--dnfs-prompts`).
`BuildPy`, `MANIFEST.in`, the PyInstaller suffix table and Nuitka data-directory
arguments still copy a local defaults bundle (every Markdown layer plus
`manifest.json`) when one exists. Do not package a developer's `MYBOT_HOME` or
backups. `doctor` reports absent bundled prompts without creating runtime files;
when a valid bundle is present it validates the manifest and trusted safety
hashes, and first-use copies belong only in the selected `MYBOT_HOME/prompts`.

```sh
python -I tools/ci_smoke.py wheel
python -I tools/ci_smoke.py frozen --executable /absolute/path/to/pymybot
```

Wheel smoke uses fresh temporary dist/venv/work directories outside the checkout,
compares all asset hashes, and exercises first-use copying with isolated
`MYBOT_HOME`. When the wheel ships no bundled asset directories (the
dnfs-migrated default), the asset/example smoke is skipped and only `--help` is
verified; the prompt smoke likewise skips when `doctor` reports no valid bundled
prompts. Frozen smoke accepts an already-built executable (Windows:
`pymybot.exe`), runs from a temporary working directory and checks the same prompt
copy/manifest/hash contract. Use fresh explicit `--distpath`/`--workpath` directories
for PyInstaller experiments; never point build cleanup at an operator's prompt home.

## Dependency policy

- Runtime dependencies use compatible ranges (`>=current,<next-major`).
- Update ranges deliberately; run the full suite and the agent/wheel channels.
- Do not add a dependency for something the standard library already does well
  (JSON, HTTP, paths) unless it materially improves safety or portability.
- Dependabot opens weekly PRs; a human must review security-sensitive changes.

## Branches and releases

The default branch (`main`) is the only long-lived branch. Feature branches are
short-lived.
Releases are tagged `vX.Y.Z`; the workflow builds and publishes artifacts from
the tag. See [`release.md`](release.md).
