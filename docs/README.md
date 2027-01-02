# Documentation index

[中文 README](../README.md) · [中文使用指南](Introduce.md) · [English README](README.en.md)

| Document | Read it when you want to… |
| --- | --- |
| [使用指南 (Chinese)](Introduce.md) | install, run a first action, and use the GUI, agent and MCP entries |
| [Architecture](architecture.md) | understand the layers, runtime flow and package map |
| [Simulation world spec](sim-world-spec.md) | read the implemented schema: what a world declares and how each stage was built (§8) |
| [Topology derivation analysis](sim-world-topology-analysis.md) | see what a structure SQL can derive and what a world spec must still say |
| [P3 simulation design](p3-simulation-design.md) | read the simulation design notes that led to the declarative world |
| [World spec example](sim-world-spec.example.toml) | copy a complete declarative world declaration |
| [Operator config example](config.toml.example) | fill in the shared `config.toml` used by all entry points |
| [dnfs mapping example](dnfs.toml.example) | map your own robot to structure, driver and script nodes |
| [CLI reference](cli.md) | run commands, compile actions, parse JSON, use `serve` |
| [How robots agree and move](gain-graph-introduction.md) · [简体中文](gain-graph-introduction.zh-CN.md) | learn complex and quaternion consensus through two worked robot simulations |
| [MT formal specification](mt-formal-spec.md) · [简体中文](mt-formal-spec.zh-CN.md) | formal grammar, typing rules, operational semantics, and bounds of `.mt` |
| [Industrial MT suite](../demos/industrial_mt/README.md) · [简体中文](../demos/industrial_mt/README.zh-CN.md) | reproduce 40 MuJoCo cases and all five verification gates |
| [Gain graph feedback and LLVM timings](benchmarks/industrial-gains.md) · [简体中文](benchmarks/industrial-gains.zh-CN.md) | compare the lift and camera with feedback bypassed and inspect timings for the full 40-case suite |
| [Original industrial LLVM results](benchmarks/industrial-mt.md) · [简体中文](benchmarks/industrial-mt.zh-CN.md) | compare the original 34 programs with the interpreter, warm LLVM JIT and standalone code from verified IR |
| [Industrial gain graphs](../demos/gain_workcells/README.md) · [简体中文](../demos/gain_workcells/README.zh-CN.md) | reproduce the four-color register and spindle alignment experiments |
| [Simulation timings](benchmarks/gain-simulations.md) · [简体中文](benchmarks/gain-simulations.zh-CN.md) | compare wall time and precision for the interpreter, JIT and saved LLVM IR |
| [Quaternion polishing](../demos/sim_polishing/README.md) · [简体中文](../demos/sim_polishing/README.zh-CN.md) | run the Z-up MuJoCo wrist at 50 Hz and replay sensor loss and contact trials |
| [Complex formation](../demos/sim_formation/README.md) · [简体中文](../demos/sim_formation/README.zh-CN.md) | steer three simulated robots around a target in a Y-up scene |
| [Gain graph SQL drivers](../demos/graph_drivers/README.md) · [简体中文](../demos/graph_drivers/README.zh-CN.md) | connect observations to an estimator and controller using SQL |
| [Workstation builds and ARM execution](mt-edge/README.md) · [简体中文](mt-edge/README.zh-CN.md) | build and verify signed Linux, bare-metal and RTOS simulation images |
| [Transfer signed binaries](mt-edge/transfer.md) · [简体中文](mt-edge/transfer.zh-CN.md) | deploy from Windows, Linux or macOS to an ARM Linux supervisor or QEMU gateway |
| [Native MT runtime ABI](mt-runtime-abi.md) · [简体中文](mt-runtime-abi.zh-CN.md) | integrate compiled `.mt` actions with standalone C11 edge hosts or custom runtimes |
| [Formal verification (Z3)](../formal/README.md) · [简体中文](../formal/README.zh-CN.md) | Z3 language proofs, CIR validation, and post-`-O2` LLVM IR checks |
| [Compiler benchmarks](benchmarks/mt-compiler.md) · [简体中文](benchmarks/mt-compiler.zh-CN.md) | interpreter vs. LLVM JIT vs. standalone C11 edge latency and ARM object sizes |
| [MCP](mcp.md) | expose pymybot to MCP clients and give the agent external MCP tools |
| [GUI guide](gui.md) | install, configure and operate the window |
| [Agent roles](roles.md) | create and load role-owned prompts, skills, MCP and resumable history |
| [Development](development.md) | set up, test, lint, package and freeze |
| [Testing](testing.md) | understand the test layers and CI channels |
| [Release](release.md) | cut a reproducible release |
| [Versioning](versioning.md) | know which version means what |
| [Roadmap](roadmap.md) | see what is next and what is explicitly out of scope |
| [Security](security.md) | understand trust boundaries and reporting |
| [FAQ](faq.md) | troubleshoot installation, hardware and agent issues |
| [History](history/README.md) | understand the branch consolidation |
| [Camera migration](history/camera-migration.md) | understand the PyAV/Pillow pipeline change |
| [Windows faulthandler](history/windows-faulthandler.md) | debug LuaJIT SEH errors on Windows |

Scripting references live under
[`../skills/pymybot-scripting/references/`](../skills/pymybot-scripting/references).
They are the written source of truth for the structure SQL and MT grammars;
[`../skills/README.md`](../skills/README.md) maps every other topic back to the
document that owns it.
