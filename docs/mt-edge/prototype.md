# Signed MT programs on four emulated ARM targets

[简体中文](prototype.zh-CN.md) · [Transfer binaries](transfer.md) · [Deployment design](README.md) · [Per-image results](qemu-results.json) · [MCU toolchains](../../edge/mcu/README.md)

The workstation compiles and verifies the action. A Linux supervisor installs its signed image and starts it from the console or through pinned OpenSSH. The ARM code runs the gain graphs, state, interlocks and driver calls. A bridge connects it to a fresh MuJoCo plant. A fixture runs offline with the calls and replies from a verified bridge run linked into the image.

**Simulation only.** The prototype rejects hardware profiles. MCU images use QEMU semihosting, which gives trusted firmware access to the host. The Linux supervisor acts as the MCU gateway. Physical boards, secure boot, independent device watchdogs, hardware stop latency and real-time deadlines remain unqualified.

## Reproduce the checks

Use an x86-64 Linux checkout, Python 3.12 with the project's test environment and `edge` and `mujoco` extras, Go 1.22 or later, OpenSSL, OpenSSH client and server, GNU binutils, `qemu-user`, `gcc-arm-linux-gnueabihf`, `gcc-aarch64-linux-gnu` and both static cross libc development packages. The [MCU setup](../../edge/mcu/setup.sh) prepares the other toolchains under `.tmp/mcu`. Use a normal user account for the loopback SSH tests. The test starts a temporary listener on 127.0.0.1 with fresh host and operator keys, disables forwarding and forces the supervisor command. It leaves system SSH configuration alone.

```sh
bash edge/mcu/setup.sh
work=$(mktemp -d "$PWD/.tmp/edge.XXXXXX")
openssl genpkey -algorithm Ed25519 -out "$work/private.pem"
openssl pkey -in "$work/private.pem" -pubout -out "$work/public.pem"
(
  cd edge/supervisor
  go test -race ./... && go vet ./...
  CGO_ENABLED=0 go build -o "$work/mt-edge" .
  CGO_ENABLED=0 GOARCH=arm GOARM=7 go build -o "$work/mt-edge-arm" .
  CGO_ENABLED=0 GOARCH=arm64 go build -o "$work/mt-edge-arm64" .
)
python -m demos.industrial_mt.verify_industrial_suite --jobs 6 --output "$work/gates"
python -m pytest -q edge/mcu/test_mcu.py
python -m tools.verify_edge_simulations --jobs 6 --out "$work/matrix" \
  --key "$work/private.pem" --public-key "$work/public.pem"
python -m tools.verify_edge_counterfactuals --jobs 2 --matrix "$work/matrix" \
  --out "$work/controls" --key "$work/private.pem" --public-key "$work/public.pem"
python -m tools.verify_edge_management --arm-supervisors --matrix "$work/matrix" \
  --out "$work/managed" --supervisor "$work/mt-edge" --public-key "$work/public.pem"
python -m tools.verify_edge_faults --matrix "$work/matrix" --out "$work/faults" \
  --supervisor "$work/mt-edge" --public-key "$work/public.pem"
```

The reports are `gates/verified.json`, `matrix/report.json`, `controls/report.json`, `managed/managed.json` and `faults/faults.json`. Every image has a sibling evidence directory containing the source inventory, optimized bitcode, target object, proof names, C layout checks, linker map, segment report, compiler commands and library digests. Keep the private key on the workstation. Only the public verification key enters device provisioning.

## Use one package

The following example uses the same `work` directory. A new build needs a fresh output directory. A profile may be a port name for a bridge or a closed JSON file containing `target`, `io` and `limits`. The [builder](../../pymybot/edge/build.py) also accepts repeated `--profile`, nonsecret `--bindings` JSON and ordered `--fixture` JSON triples of device, parameters and receipt.

```sh
cell=demos/industrial_mt/lift
python -m pymybot edge build --robot "$cell/robot.sql" --input "$cell/recovery.mt" \
  --profile linux-armv7hf --profile linux-aarch64 --key "$work/private.pem" --out "$work/live"

# Provision an independent simulation policy on the Linux host.
runner=$(python -c 'import json,shutil; print(json.dumps([shutil.which("qemu-arm")]))')
python -m pymybot edge provision --root "$work/lab" --device table-1 --profile linux-armv7hf \
  --public-key "$work/public.pem" --robot "$cell/robot.sql" --runner "$runner"
pkg="$work/live/linux-armv7hf"
"$work/mt-edge" --root "$work/lab" install "$pkg"
id=$(sha256sum "$pkg/manifest.json" | cut -d' ' -f1)
python -m pymybot edge start --device table-1 --local-root "$work/lab" --supervisor "$work/mt-edge" \
  --package "$id" --robot "$cell/robot.sql" --module-path "$cell/modules" \
  --ticket "$work/local.ticket" --trace "$work/local.trace"

# Use an offline package built by the matrix. No plant or Python runs on the target.
base="$work/matrix/linux-armv7hf/lift/recovery/fixture"
python -m pymybot edge provision --root "$work/offline" --device table-2 \
  --profile "$base/evidence/linux-armv7hf/profile.json" --public-key "$work/public.pem" \
  --robot "$cell/robot.sql" --runner "$runner"
"$work/mt-edge" --root "$work/offline" install "$base/linux-armv7hf"
id=$(sha256sum "$base/linux-armv7hf/manifest.json" | cut -d' ' -f1)
"$work/mt-edge" --root "$work/offline" start --package "$id" --run "$(openssl rand -hex 16)"
```

For native Linux ARM use the appropriate supervisor binary and omit `--runner`. Provision only a fresh private directory, a trusted public key and an independently chosen policy. For emulation the runner is a trusted absolute argv prefix. The supervisor appends an inherited read-only file descriptor for the verified executable. Only the provisioned runner and signed images can execute. Use this interface with trusted build outputs.

For remote operation bind a distinct operator identity to each key. The [loopback test](../../tools/verify_edge_management.py) shows the SSH settings. A forced command has the form below, with absolute paths chosen by the host administrator.

```text
/opt/mybot/mt-edge --root /srv/mybot/table-1 --remote --owner operator-1 --roles install,run,observe,stop serve
```

Use the same device name and public-key policy as the operator's target. The following shell example assumes a provisioned bridge and a pinned host key. Run status or stop from a second shell with the saved ticket.

```sh
remote=(--device table-1 --ssh operator@lab --known-hosts ./lab.hosts --identity ./operator)
python -m pymybot edge install "${remote[@]}" --package "$pkg"
id=$(sha256sum "$pkg/manifest.json" | cut -d' ' -f1)
python -m pymybot edge start "${remote[@]}" --package "$id" --ticket "$work/remote.ticket" \
  --robot "$cell/robot.sql" --module-path "$cell/modules"
python -m pymybot edge status "${remote[@]}" --ticket "$work/remote.ticket"
python -m pymybot edge events "${remote[@]}" --ticket "$work/remote.ticket" --after 0
python -m pymybot edge stop "${remote[@]}" --ticket "$work/remote.ticket"
```

A client saves the ticket before sending start. After a disconnect use status. Never retry an uncertain write. The supervisor retains the latest run, consumes its sequence before dispatch and confirms a replacement only after a no-I/O self-test. A failed confirmation leaves the active slot selected. It reports evicted tickets as unknown. Local runs use an absolute deadline. Remote runs also need an owner renewal every third of the lease. A latched stop prevents new bridge reservations. A previously reserved call may already have taken effect.

## What the measurements establish

The [results](qemu-results.json) cover source commit `7674364`. The original run started at `ffee822` with the recorded verifier hash. The host used Python 3.12.3, llvmlite 0.50.0, LLVM 22.1.0, Z3 5.5.0, MuJoCo 4.2.0, Go 1.27.5 and QEMU 8.2.2. Linux used GCC 13.3.0. The firmware used Arm GNU 13.2.Rel1 with newlib and Zephyr 3.7.0 for AN521.

| Emulated port | Direct passes | Largest absolute difference | Lift recovery ELF bytes | Gimbal recovery ELF bytes |
| --- | ---: | ---: | ---: | ---: |
| Linux ARMv7-A hard float | 22/22 | 5.55e-17 | 678,644 | 634,184 |
| Linux ARMv8-A AArch64 | 22/22 | 2.22e-16 | 908,736 | 909,080 |
| Bare-metal ARMv7E-M AN386 | 12/12 | 2.13e-14 | 245,300 | 212,668 |
| Zephyr ARMv8-M AN521 | 12/12 | 2.13e-14 | 576,720 | 544,812 |

ELF sizes refer to bridge images. They include metadata. The matrix counted 4,560 successful compiler proof results and 272 deployment proof results across the 68 builds. The four [deployment properties](../../formal/edge_deployment.py) model admission, ownership, consumed tickets and stop latching. Each checks satisfiable premises, an unsatisfiable counterexample query and a faulty variant with a counterexample. They assume the cryptographic and OS primitives and do not prove the Go or firmware binaries correct.

- All five workstation gates passed. The 40 industrial cases included 18 fault scenarios and 2,614 compiler checks. Interpreter and LLVM results matched exactly, with zero warnings in 167,760 integration steps. The regression suite passed 3,395 tests and skipped 173. The source fingerprint was unchanged.
- The six lift and camera programs passed 24 live runs and 24 offline runs. The 26 Linux industrial graph bridges cover all 13 programs per Linux port, including 12 of those live runs. Four additional runs covered complex registration and quaternion wrist control, plus two echo controls. The direct matrix recorded 25,154 calls, 45,662 receipts, 12 echoes and 146,190 integration steps with zero physics warnings.
- All 48 primary packages ran once locally and once over loopback SSH. Linux supervisors also ran under ARM QEMU in this check. Each 64-byte ticket was checked and then zeroed for comparison. All 96 streams matched the corresponding direct stream byte for byte. All 96 duplicate starts returned the saved result without another trace. All 12 deliberately disconnected graph controllers failed the workcell assertions.
- Six [fault and renewal checks](../../tools/verify_edge_faults.py) per port covered supervisor loss after one confirmed write, stop, stale reply, blocked call, lease expiry with a live gateway and a successful run longer than the initial lease. Unit tests also cover truncated uploads, failed confirmation, tampering, wrong policies and allocator exhaustion.

**Precision exception on the default workstation.** At tick 91 of ARMv7 `finishing/delayed_hold`, a one-ULP difference in `sin(yaw)` produced a two-ULP torque difference. Feedback amplified it to a maximum receipt error of `7.234052205262742e-6`, outside the `1e-10` limit. The ARMv7-A jobs apply `GLIBC_TUNABLES=glibc.cpu.hwcaps=-FMA` before starting both interpreter and plant. All 2,500 receipts then agreed exactly with the same signed image. The [diagnostic](../../tools/verify_edge_counterfactuals.py) retains both measurements. No tolerance was increased. Declared JSON vector arguments are compared as numeric arrays, other text exactly. Each fixture preserves its target's validated argument bytes.

## Deployment limits

The simulation protocol uses [binary frames](../../pymybot/edge/bridge.py) with raw little-endian binary64 and length-qualified UTF-8. It switches the attached start stream to the bridge after acceptance. Other management operations use independent sessions. A bounded record carries up to 8 MiB and the stream up to 64 MiB. The supervisor and workstation check order, count, terminal code and SHA-256 over the stream. The firmware sends a count and status. Fragment reassembly and a firmware-generated digest from the design remain open.

Linux verifies each signed package and runs a single simulation process. MCU admission, slot selection and lease enforcement run on the gateway. The MCU image runs the MT program and its offline fixture or bridge. Real boot-slot rollback, serial delivery, on-board signature and lease checks, watchdogs and output inhibits require a hardware port. The Zephyr simulation ELF has a writable executable segment. Static ELF limits and graph scratch estimates do not measure peak memory. Physical qualification in deployment gate 5 remains open, including timing at the 10 ms and 20 ms simulation periods.
