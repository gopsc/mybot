# Testing

## Test layers

| Layer | Location | What it proves |
| --- | --- | --- |
| Unit | `tests/test_{sql,dsl,expr,matrix,...}.py` | Parser/typing/error semantics |
| HAL | `tests/test_hal.py` | Bus framing, URL/gating, camera and shell boundaries |
| Virtual devices | `tests/fixtures/virt/*.sql` + `*.mt` | Real driver build/call/destroy paths without hardware |
| Robot integration | `tests/test_robot.py`, `tests/test_daemon.py` | Activation, inheritance, controllers, sampling |
| Industrial MT | [40 workcell programs](../demos/industrial_mt/README.md) and `tests/test_industrial_mt.py` | Compare interpreter and LLVM receipts, echoes and simulated physics, including 18 fault or recovery cases |
| Agent | `tests/test_agent*.py` | Offline model loop, approval, budgets, cleanup |
| MCP | `tests/test_mcp_*.py` | Real stdio and Streamable HTTP clients, permissions, resources, cancellation, stalled output, TCP resets, process restart and replay prevention |
| Transcripts | `tests/test_session_log.py` | JSONL bounds, permissions, list/prune safety |
| Serve/GUI | `tests/test_serve.py`, `tests/test_gui.py` | JSON-RPC lifecycle, restart races, dialogs, editor check/run |
| Packaging | `tools/ci_smoke.py` | sdist → wheel → isolated venv → assets/CLI |
| Docs/skill sync | `tests/test_docs_skill_sync.py`, `tools/check_docs_skill_sync.py` | Skill links/paths resolve, references declare and register their authority |

The suite must run without physical hardware. The `test` extra includes
PySide6; GUI tests use Qt's offscreen platform and run on headless CI. When the
migrated top-level assets (`modules/`, `robots/`, `scripts/`) are absent,
`tests/conftest.py` skips the legacy cases in `tests/test_gui.py` and the tests
listed in `tests/known_missing_assets.txt`; the self-contained GUI cases still
run. Agent tests are not allowed to silently skip
when dependencies are missing in the
agent channel—`ci_smoke.py agent` fails instead. The agent channel installs
`.[agent,mcp,web,test]` so `tests/test_mcp*.py` and the web-tool tests run there rather than skip.

## General commands

```sh
python -m pytest -q
python -m pytest tests/test_hal.py -q
python -m pytest -q -k camera
python -m pytest --durations=10 -q
```

## CI channels

| Channel | OS / Python | Purpose |
| --- | --- | --- |
| base | Ubuntu 3.11, 3.12, 3.13, 3.14 | No `pydantic_ai` installed; controller regression |
| industrial replay | Ubuntu 3.12 | Install MuJoCo, replay all 40 cases, check motion registers and run the inspection, lift and gimbal cases through the standalone C11 host |
| windows | Windows / 3.13 | faulthandler, UTF-8 and Qt behaviour |
| macos | macOS / 3.13 | Base install, `--version` and `doctor` (the `time` `check`/`run` asset smoke was removed with the dnfs migration) |
| agent | Ubuntu 3.11; Windows 3.13 | Offline model/agent integration + MCP server/client |
| wheel | Ubuntu 3.11; Windows 3.13 | Build from sdist, install into clean venv |
| quickstart | Ubuntu 3.14 | Base install, `--version` and `doctor` (the README command smoke was removed with the dnfs migration) |
| lint | Ubuntu | ruff gate from `pyproject.toml` (syntax, undefined names, unused imports/variables, exception chaining, side-effect-only expressions), docs/skill sync and release metadata |
| docker | Ubuntu | headless image builds and `doctor` runs inside it |

## Virtual device fixtures

Each fixture declares `proto='virt'` in the SQL structure and drives a
registered register map. A fixture should be small, deterministic and assert
both a successful read and at least one failure mode (NACK, short read or
timeout) when the driver supports it.

## Windows notes

- LuaJIT raises Lua errors as SEH `0xE24C4A02`; the CLI disables
  `faulthandler`. See [`windows-faulthandler.md`](history/windows-faulthandler.md).
- stdout/stderr are forced to UTF-8. Tests assert JSON survives non-ASCII output
  on a GBK console.
- Symlink creation may be unavailable; `tests/conftest.py` converts that into a
  skip instead of a failure.

## Agent harness evaluation

`tests/test_agent_harness_eval.py` runs offline with `FunctionModel`: it asserts
intent tool gating, the repeated-call loop guard, prompt/context injection and
result metadata without a provider, network or hardware. Web and sandbox tests
use local servers/kernel probing and skip when their optional dependency or
namespace support is unavailable.

## Adding a regression test

1. Reproduce the failure with the smallest input.
2. Assert the exact JSON/error shape, not just “raises”.
3. Add a comment explaining the real-world failure mode.
4. Run the full suite; if a test now passes only because a mock was weakened,
   fix the mock.
