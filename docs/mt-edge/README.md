# Compile MT on a workstation and run it on ARM

[简体中文](README.zh-CN.md) · [Transfer binaries](transfer.md) · [Prototype and QEMU results](prototype.md) · [Manifest schema](manifest.schema.json) · [Example](manifest.example.json) · [Runtime ABI](../mt-runtime-abi.md) · [Language](../mt-formal-spec.md)

**Draft for review · prototype v1.** The workstation builds one native image per board profile from one checked `.mt` program. Each target runs its own control loop. An operator can install and start the same image locally or from a workstation. The first demonstration runs a lift and an inspection camera with real gain graph computations on the targets and simulated loads.

The [implemented simulation prototype](prototype.md) adds signed packaging, four emulated ports and a Linux supervisor alongside `pymybot compile`. The requirements below describe the deployment design, including work that still requires physical boards. This design keeps `Robot.run`, the six DSL value types and native ABI v1 unchanged. It leaves synchronized multi-board scheduling and hard real-time certification to later work.

## 1. Execution boundary

```mermaid
flowchart LR
    A["MT + SQL + includes + fixed bindings"] --> B["Workstation<br/>check, lower, verify per target"]
    B --> C["Link against target C11 runtime,<br/>board support and HAL"]
    C --> D["Signed package per profile"]
    D --> E["Local installer or remote supervisor"]
    E --> F["Linux process, RTOS task<br/>or bare-metal main loop"]
    F --> G["Local HAL<br/>fixture or physical I/O"]
    F -. "simulation bridge only" .-> H["Workstation MuJoCo plant"]
```

The workstation owns source expansion, LLVM, Z3, cross-toolchains, linking and evidence. The device owns `mt_run_edge`, graph state, sequencing, interlocks, timers and the decision to dispatch. A monitoring client can request a stop. It cannot supply the next control decision. Neither Python nor a compiler is required on the device.

**Local and remote describe who manages the run.** The I/O profile independently selects the source of measurements. For example, a remotely started fixture can execute with no simulator, and a locally started bridge still requires the plant connection.

## 2. Target profiles

All ports below are little-endian and use binary64 arithmetic. The port selects a family. An immutable board profile fixes the actual CPU, permitted instructions, calling convention, toolchain, memory map, boot path, HAL and resource limits. No target selection by CPU family name alone.

| Port | LLVM triple | ABI and proposed deployment unit |
| --- | --- | --- |
| `linux-armv7hf` | `armv7-unknown-linux-gnueabihf` | ARMv7-A, ELF32, hard-float [AAPCS32](https://github.com/ARM-software/abi-aa/blob/main/aapcs32/aapcs32.rst). Require VFPv3 and NEON for the measured build. Static Linux executable. |
| `linux-aarch64` | `aarch64-unknown-linux-gnu` | ARMv8-A, ELF64, [AAPCS64](https://github.com/ARM-software/abi-aa/blob/main/aapcs64/aapcs64.rst) LP64. Static Linux executable. |
| `bare-v7em` | `thumbv7em-none-eabi` | ARMv7E-M Thumb-2, base AAPCS32, software floating point. Firmware with board startup and foreground loop. |
| `rtos-v8m` | `thumbv8m.main-none-eabi` | ARMv8-M Mainline, base AAPCS32, software floating point. Firmware with a dedicated Zephyr task. |

ARMv8-M requires its own 32-bit firmware. An AArch64 Linux binary cannot run there. The RTOS port and the bare-metal port share the same application interface. A board using another float ABI, instruction subset, RTOS or boot layout needs its own qualified profile.

### What works today

At `0b10643`, the current compiler emitted the following relocatable object sizes in bytes for the two recovery programs. Each lift build passed 68 checks and each gimbal build passed 67, including both graph checks. Each program retained its CIR and SQL schema digests across all five triples.

| Program | Linux ARMv7 | Linux AArch64 | Thumb v7E-M | Thumb v8-M | Linux x86-64 control |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Lift](../../demos/industrial_mt/lift/recovery.mt) | 140,128 | 138,528 | 104,480 | 104,480 | 142,872 |
| [Gimbal](../../demos/industrial_mt/gimbal/recovery.mt) | 95,384 | 94,688 | 71,804 | 71,804 | 99,072 |

These are host-side measurements with llvmlite 0.50.0 and LLVM 22.1.0. They establish neither final image size nor successful linking, execution or timing. To reproduce one object, run from the checkout with the compiler and formal extras installed.

```sh
cell=demos/industrial_mt/lift
out=$(mktemp -d)
python -m pymybot compile --robot "$cell/robot.sql" --input "$cell/recovery.mt" \
  --target armv7-unknown-linux-gnueabihf --emit obj --opt 2 --verify-z3 --stats \
  -o "$out/action.o" > "$out/compile.json"
readelf -hAWs "$out/action.o"
```

The ARMv7 objects advertise VFP register arguments and NEON. The Thumb objects reference software double helpers. The [current LLVM target selection](../../pymybot/compiler/llvm_ir.py) relies on ARM triple defaults. The builder must pin CPU features and relocation settings or reject any profile whose requirements it cannot demonstrate.

## 3. Workstation build and package

1. **Freeze inputs.** Resolve SQL, public Reflex definitions, included and replayed MT files, and explicit nonsecret bindings into a read-only snapshot. Record the entry points, sorted relative paths and individual byte digests. Reject escaping paths and undeclared dependencies. Use the same expansion and default standalone scheduler across profiles. Freeze overrides at build time. Reject runtime variable injection and unsupported scheduler options.
2. **Verify each target.** Check without activation. Emit the object from the exact optimized module checked by LLVM and Z3 at `-O2`. Require the named language, CIR and post-optimization obligations, including `cir.graph_contracts` and `llvm.graph_descriptor_integrity` for graph programs. Every required result must be `unsat`. Check the common CIR and schema identities across the build. Record each module and object digest separately.
3. **Link on the workstation.** Link the matching host, HAL, `mybot_rt.c`, `mybot_edge.c`, `mt_json.c`, `action.o`, math and compiler support libraries. Keep the emitted headers and `mt_gain_graph.c` together. [The host](../../pymybot/compiler/c_runtime/mybot_edge.c) includes the graph implementation privately. Disable fast-math and FP contraction. Check target data layout, C offsets, ABI version, float convention and unresolved symbols. Neither the workstation JIT cache nor an arbitrary host library is a deployment input.
4. **Finish the image.** Linux uses a pinned target sysroot. Reject a dynamic interpreter or unresolved shared dependency in this static profile. Firmware uses a board linker script, vector table, startup, libc, compiler helpers, watchdog, flash partitions and, for the RTOS port, a pinned kernel configuration. Retain the ELF, symbols and link map. Package the signed bootable image. Check the final load addresses, memory use and board identifiers.
5. **Publish only complete builds.** Preserve the compile response, versions, flags, hashes, map, profile and proof inventory in the workstation evidence directory. Build in private staging directories. A failed target prevents publication of the requested set. Installing on several devices remains a separate operation on each device.

One package directory contains exactly three regular files. No symlinks or executable install scripts.

| File | Contract |
| --- | --- |
| `manifest.json` | Closed [v1 schema](manifest.schema.json), UTF-8, at most 4 KiB. Reject duplicate keys and unknown versions. Package ID is the lowercase SHA-256 of these exact bytes. |
| `manifest.sig` | Detached [Ed25519](https://www.rfc-editor.org/rfc/rfc8032.html) signature over the exact manifest bytes, verified using a maintained library and locally provisioned release keys. |
| `image` | Exactly the signed payload length and SHA-256. A single Linux executable or board firmware. |

Each `*_sha256` hashes the exact archived bytes of the named input inventory, profile, HAL contract or evidence index. The CIR and schema digests come directly from [the compiler](../../pymybot/compiler/backend.py). The evidence index covers prepublication evidence and the image digest, never the manifest or later run logs. The [illustrative manifest](manifest.example.json) contains zero placeholders. Admission rejects these, even if the shape validates.

The target checks the signature and image before executing any package code. Bind the verified bytes to the actual launch slot so an image cannot be substituted between verification and use. Compare the signed board, profile, HAL, I/O mode, ABI, resource limits and image kind with locally provisioned policy. Reject mismatches before opening devices. A valid signature grants no permission to operate hardware. Keep signing keys off targets and deployment clients.

## 4. Device runtime and I/O

Run a fresh [ABI v1 host](../../pymybot/compiler/c_runtime/mybot_rt.h) per invocation. Keep the whole sampled loop inside that invocation so estimation history survives ticks. The full C11 host owns `@GainGraph` and `@GraphControl`. The numeric-only adapter cannot run these programs. Complex values remain `[re, im]` and quaternions `[w, x, y, z]`. Native pointers, `size_t` and C structs never cross a transport.

The HAL contract lists permitted logical devices, ordered parameters, type, unit, range, receipt fields, deadlines and shutdown behavior. Validate dynamic device resolution against it at dispatch. Reject unsupported SQL triggers, controllers, daemons and driver dependencies unless implemented by the selected adapter. The compiler does not translate Python or Lua drivers.

| I/O mode | Behavior |
| --- | --- |
| `fixture` | Offline. Link the fixture data into the image. Compare every device request with the next expected request before returning the recorded receipt. Reject wrong order, missing calls, extra calls or wrong arguments. All control calculations still run on the device. |
| `bridge` | Simulation only. The device sends each ordered driver request to a fresh workstation plant and waits for its actual receipt. The workstation advances MuJoCo. Use a separate bounded channel from management. |
| `hardware` | Board-local, allowlisted C drivers. Require explicit hardware authorization, a local enable and an independent output inhibit. Simulation fault-injection registers must have no physical mapping. |

Resolve and validate a row before its first dispatch. Preserve header order, per-device batching, captures, visibility, echo ordering, cooperative parallelism and first-error behavior. Validate returned typed fields or length-delimited JSON before use. An earlier write may have taken effect even if a later operation fails. Abort subsequent dispatches and never retry an uncertain write.

### Resource admission

- Require both a static link-map check and runtime high-water measurements for each board. Budget flash, writable sections, heap arena, task and interrupt stacks, guard space, DMA and I/O buffers separately. Count both firmware slots and boot metadata. Unbounded or unmeasured requirements block board qualification.
- For MCU builds start with `MT_RECEIPT_KEY_SLOTS=1024` (8 KiB instead of the default 16 MiB table). Route allocation, reallocation and frees through a bounded per-run arena. Test exhaustion and fragmentation. Check libc number parsing, formatting, locale, atomics, math and software double helpers on the target.
- Budget graph scratch space and retained samples from the actual declarations. The [packet-history path](../../pymybot/compiler/c_runtime/mt_gain_graph.c) can require 257 × 64² × 8 bytes for one workspace alone. Reject over-budget graphs without dropping edges, rounds or precision.
- Preserve the language ceilings of 100,000 steps per expression, 10,000 visible receipts and 8 MiB compact output per invocation. A profile may impose tighter bounds. Enforce them in the host before publication, including when observers are absent. Stream results with bounded buffers. A void output callback alone cannot enforce an error return.

## 5. Installation and control

**Offline.** A Linux operator imports the three files from local storage into an inactive slot. A directly connected programmer or removable medium stages the MCU package through the trusted boot path. After installation the device can boot, inspect and start a fixture or authorized local HAL without a workstation. A local button or console issues a fresh start. Power-on alone never starts an action.

**Remote.** A workstation connects to a pinned Linux supervisor or to a pinned Linux gateway with an exclusive, physically trusted serial or USB connection to one MCU. Use authenticated SSH with an [OpenSSH forced command and forwarding disabled](https://man.openbsd.org/sshd_config). Separate install, run, observe and stop permissions. The gateway relays the management protocol and renewals only while the owning client is present. The MCU verifies its own image and enforces its own deadline and lease. An untrusted field bus needs a separately authenticated transport before deployment.

**Replacement.** An idle device accepts a bounded upload to the inactive slot. Each slot retains the image, signed manifest and signature as one package. Activation, confirmation and rollback select that complete package by ID, including its policy. On boot recheck the selected image against its own manifest. Recover the previous confirmed package if slot metadata is incomplete. Verify, atomically select, restart into an inhibited state and perform a no-I/O self-test before confirmation. Revert to the previous confirmed image on failed startup or interrupted replacement. Use a bootloader with test, confirm and revert support, such as [MCUboot test swaps](https://docs.mcuboot.com/design.html). A revert never reissues the previous run. Reject replacement while a run is active.

### Proposed operator interface

The following commands illustrate the proposed inventory interface. For executable commands with explicit key, profile and connection options, use the [prototype guide](prototype.md). Profile names here refer to local inventory entries. Each profile includes the board and I/O contract.

```sh
pymybot edge build --robot demos/industrial_mt/lift/robot.sql \
  --input demos/industrial_mt/lift/recovery.mt --profile lab-aarch64-01 \
  --profile lab-v7em-01 --out out/lift

# Linux local console, with the package already copied to removable storage
mt-edge install /media/lift/lab-aarch64-01
mt-edge start --package "$id" --run "$run"

# Workstation controlling a different board through its gateway
pymybot edge install --device table-2 --package out/lift/lab-v7em-01
pymybot edge start --device table-2 --package "$mcu_id" --run "$other_run"
# In another terminal, use the ticket saved by the starting client
pymybot edge status --device table-2 --boot "$boot" --seq "$seq" --run "$other_run"
pymybot edge stop --device table-2 --boot "$boot" --seq "$seq" --run "$other_run"
```

An install returns the exact package ID. The caller creates a fresh run ID, discovers the boot epoch and next sequence, and saves that ticket before sending start. A remote start stays attached and renews the lease until completion or loss of contact. Hardware starts also require `--allow-hardware` and target policy approval. All CLI calls emit one final JSON object on stdout. Diagnostics and progress use stderr. Report a missing terminal response as `unknown` with nonzero exit status.

### Management protocol v1

Each message is one UTF-8 JSON object prefixed by its unsigned 32-bit big-endian byte length. Reject lengths outside 1–4096 before allocating, invalid UTF-8, duplicate keys, unsupported versions and unexpected fields. No shell text or path names are accepted on the wire. All messages carry `v=1`, `op`, `request_id` and `device`. Request and run IDs are 128-bit random values encoded as 32 lowercase hex digits. IDs identify operations, never authorize them.

| Request | Additional fields and behavior |
| --- | --- |
| `describe` | Returns device, boot epoch, profile and HAL digests, current package, next start sequence and active run if present. |
| `stage` | `package` (manifest digest). Follow with two length-prefixed binary frames holding manifest and signature, then image chunks of 1–4096 bytes until the declared byte count. Enforce the slot limit before accepting chunks. Drop incomplete uploads. |
| `activate` | `package`. Select only the fully verified inactive slot. The CLI's install operation stages, activates and rechecks the confirmed ID after restart. |
| `start` | `boot`, `seq`, `package`, `run`, `allow_hardware`. The client obtains fresh epoch and sequence values from the target. Bind run ownership to the authenticated operator. |
| `renew` | `boot`, `seq`, `run`, `counter`. Owner only. Require a strictly increasing counter, an unexpired lease and the same active run. Never extend the absolute run deadline. |
| `status`, `stop` | `boot`, `seq`, `run`. Query durable state or latch cancellation of that exact run. Repeating a stop cannot affect a later run. |
| `events` | `boot`, `seq`, `run`, `after`. Fetch the next available event by sequence. Signal any gap explicitly. Observers cannot block control or extend a lease. |

Use decimal strings for 64-bit counters, starting at 1, with `after="0"` before the first event. Replies echo the request identity and return `ok`, `state` and a typed result or stable error code. Persist the last terminal result across reset. Evicted history returns `unknown`. The following start request uses illustrative IDs after discovery.

```json
{"v":1,"op":"start","request_id":"10101010101010101010101010101010","device":"table-2","boot":"17","seq":"4","package":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","run":"20202020202020202020202020202020","allow_hardware":false}
```

The simulation bridge uses a separate ordered stream. A request carries the full ticket `(device, boot, seq, run)`, a strictly increasing call index, device name and an ordered list of arguments. The plant owns simulation time and reports ticks in device receipts. Use decimal strings for finite round-trip binary64 values and base64 for length-qualified text. A reply echoes the ticket and index and supplies one JSON receipt or a HAL error. Use the same length framing with separate board-qualified message bounds. Malformed, late or mismatched replies fail the call. Never use this bridge to route physical writes.

### Run lifecycle

```text
ready -> accepted -> running -> succeeded
                    |      `-> failed
                    `-> stopping -> cancelled
accepted/running/stopping + reset -> interrupted
terminal + cleanup and reconciliation -> ready
```

- Serialize local and remote requests through one device owner. Persist the accepted identity and consume `(boot, seq)` atomically before the first dispatch. Only one run may own a device at a time. First check for an exact duplicate from the original owner with the same ticket, package and permissions. Return the stored state without executing. Otherwise accept only the current epoch and exact next sequence while ready. Check the full ticket on each run-scoped operation, even after history eviction. Reboot advances the persistent epoch. Never wrap counters. Corrupt or unavailable durable state inhibits execution.
- Keep health and stop handling independent of the execution task. Use the target's monotonic clock. A remote run starts with a lease of `lease_ms`, renewed every third of that interval. Expiry latches cancellation even if the gateway survives. Local runs have no network lease. Both modes enforce `run_ms` and a bounded `play_ms` for every HAL call. Require `play_ms < lease_ms <= run_ms` at admission.
- Check a latched stop before each physical call and at ABI budget checkpoints. On stop, deadline, failure or reset, inhibit new calls, request the board-defined safe state, release ownership after cleanup and record the last confirmed call index. A blocking driver needs bounded I/O and a watchdog outside the MT task. Record uncertain effects and inhibit restart until reconciled. A software stop provides no physical safety guarantee.
- Keep the runtime return code distinct from the management outcome. Native codes are 0 success, 1 script, 2 driver, 3 budget or cancellation and 4 host. Reset may leave no return code. Store the reason, boot, package, run, elapsed target time and counters. After a lost acknowledgement, query status using the saved ticket. An authorized stop remains available. Never resume a suspended instruction or automatically resubmit a start.

## 6. Acceptance plan

**Lossless test trace.** During qualification, log ordered HAL requests and replies plus the target's visible receipts and echoes from the C11 output callbacks. This includes graph traces produced entirely on the device. Use a dedicated trace sink, separate from best-effort `events`. A fixture writes to reserved local storage for later collection. A bridge may stream to a separate collector. Each bounded fragment carries the ticket, record number, record kind, total byte length and offset. Finish with a record count and SHA-256 over the ordered length-prefixed records. Require an exact reconstruction. A gap, duplicate, overflow, missing trailer or digest mismatch fails that run. Test records larger than 4 KiB. Never reissue an action to fill gaps.

| Gate | Evidence required before claiming success |
| --- | --- |
| 1 · Source and translation | Pass the [existing five workstation gates](../../demos/industrial_mt/README.md#five-verification-gates) on the frozen source. Check target-specific optimized IR and record all named proofs. Add separate Z3 models for target admission, single ownership, consumed sequences and stop latching. Require satisfiable assumptions, unsatisfiable counterexample queries and failing negative controls. |
| 2 · Linked image | For all four ports, inspect the final ELF, check C and LLVM layout agreement and exercise a binary64 callback in both directions. Verify static memory and firmware slot bounds. Reject the wrong board, ABI, ISA features, recipient HAL, invalid signature, altered image and oversized manifest before any device call. |
| 3 · Target execution | Run both Linux images under [QEMU user mode](https://www.qemu.org/docs/master/user/main.html). Boot both firmware images in a matching [system board model](https://www.qemu.org/docs/master/system/target-arm.html) or on the physical board. Exercise local and remote start on each port. Preserve the exact call order, argument names, arrays, Boolean values, echoes, errors and terminal decisions. Compare finite numeric fields with absolute tolerance `1e-10` against the interpreter. |
| 4 · Closed loop and failures | Run the six [lift and gimbal cases](../benchmarks/industrial-gains.md) on each port using a fresh bridged MuJoCo plant, then run the same six with offline fixtures. Require 24 bridge and 24 fixture passes, split by port. For bridge runs check every integration step, graph participation, command dependence, jam stop and blur inhibition. Reject deliberate graph bypasses. Exercise the 13 graph cases on both Linux targets as extended coverage. |
| 5 · Board qualification | Demonstrate both management paths on the exact hardware profile. Inject duplicate starts, reset after a write, truncated transfer, stale reply, lost acknowledgement, lease loss, blocked HAL, exhaustion and failed confirmation. Check the dispatch log for zero repeated effects and zero new application dispatches after the stop latch. Record board latency, memory and cancellation limits separately from simulation and emulation. |

Report per-board results as **built**, **linked**, **emulated**, **board-tested** or **blocked**, with evidence for each stage. A board report must identify clocks, firmware, image digest, load, trial count, worst and percentile tick latency, missed deadlines, peak stack and heap, and time from stop to output inhibit. The [10 ms camera](../../demos/industrial_mt/gimbal/README.md) and [20 ms lift](../../demos/industrial_mt/lift/README.md) periods are simulation targets. Measure timed loops against local fixtures or a qualified local HAL, separately from bridge delay. Any missed deadline prevents a claim at that rate.

**Open decisions before implementation.** Choose one actual board and boot layout for each MCU port, the Linux userlands, the permitted HALs and the per-board memory and stop budgets. Until those are measured, the prototype can establish functional portability only.
