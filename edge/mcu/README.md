# MT firmware in QEMU system emulation

Both ports execute the checked Thumb action and the full [C11 host](../host.c)
on the emulated processor. The [workstation](../../tools/verify_edge_simulations.py)
either services the simulated I/O or checks an offline trace. The gain graphs,
control loops and interlocks run in firmware in both modes.

| Port | Machine | Execution | Code and data origins |
| --- | --- | --- | --- |
| `bare-v7em` | `mps2-an386`, Cortex-M4 | [Reset vector](startup.c) and one foreground invocation | `0x00000000`, `0x20000000` |
| `rtos-v8m` | `mps2-an521`, Cortex-M33 | [Dedicated Zephyr thread](zephyr/main.c) on CPU0 | `0x10000000`, `0x38000000` |

Each machine has 4 MiB of code space and 4 MiB of RAM for this profile.
The linker reserves at least 512 KiB for the bare-metal stack. Zephyr allocates
512 KiB to the MT thread. [Both ports](console.c) use a 2 MiB newlib arena,
1,024 receipt key slots, the base AAPCS32 calling convention and software
double precision. Each invocation begins with a fresh reset and waits for
a command. Binary semihosting preserves the exact [framed protocol](../../pymybot/edge/bridge.py)
and returns the MT status as the QEMU process exit code.

**Use trusted simulation images only.** Native semihosting permits access to
the workstation. These profiles use the QEMU console and exit trap. They have
no physical HAL, production bootloader, watchdog or board-level safety controls.
The Zephyr ELF uses the board model's writable executable code segment.
Simulation results do not establish hardware timing or safety.

## Prepare the tools

Run from the checkout on x86-64 Ubuntu 24.04 with Python 3, pip 22.3 or later,
curl, tar, xz, CMake, Ninja, Git, binutils and the host shared libraries required
by QEMU. The setup script uses the local APT package index and extracts packages
under `.tmp/mcu` without installing anything system-wide. It verifies the
archive digests for Arm GNU Toolchain 13.2.Rel1, Zephyr 3.7.0 and its CMSIS
revision, then creates a separate environment for Zephyr's Python dependencies.
The Arm distribution supplies newlib with retargetable locking for Zephyr.

```sh
bash edge/mcu/setup.sh
python -m pytest -q edge/mcu/test_mcu.py
```

The tests need the project's test, compiler and formal dependencies. They
reject a mismatched C layout, exhaust and fragment the target allocator,
check recovery on both processors and exercise startup and binary I/O with
a receipt larger than 4 KiB.

To use existing tools, set `GNUARMEMB_TOOLCHAIN_PATH` to the Arm distribution
root, `ZEPHYR_BASE` to the Zephyr source tree, `ZEPHYR_MODULES` to the CMSIS
module directory and `QEMU_SYSTEM_ARM` to the emulator executable. Make the
Zephyr Python dependencies available to CMake.

## Run the industrial examples

With the simulation and signing dependencies installed, use a fresh temporary
key pair for this local run. The verifier builds, signs, checks and boots the
three lift cases and three camera cases once in each I/O mode on each port.
It creates a fresh MuJoCo plant for each bridge run. The offline runs use
read-only request and reply pairs linked into the firmware.

```sh
work=$(mktemp -d .tmp/mcu/check.XXXXXX)
openssl genpkey -algorithm Ed25519 -out "$work/private.pem"
openssl pkey -in "$work/private.pem" -pubout -out "$work/public.pem"
python -m tools.verify_edge_simulations --cell lift --cell gimbal \
  --port bare-v7em --port rtos-v8m --jobs 2 \
  --key "$work/private.pem" --public-key "$work/public.pem" --out "$work/results"
```

Read `results/report.json` for case results. Per-board evidence includes
the checked module, proof inventory, ABI layout checks, link map, ELF,
compiler commands, library digests and static sizes. The RTOS build retains
the resolved kernel configuration, device tree and linker script.

For linker development, [build.py](build.py) accepts `--port`, `--directory`,
`--output` and optionally `--fixture`. The input directory holds `action.o`,
its matching emitted C runtime files, the shared host, `layout.h` and, for
offline mode, `fixture.h`. The signed [builder](../../pymybot/edge/build.py)
performs the proof, ELF and profile checks around this link step.
