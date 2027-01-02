# Send signed MT binaries from Windows, Linux or macOS

[简体中文](transfer.zh-CN.md) · [Build and QEMU guide](prototype.md) · [Deployment contract](README.md)

Use `pymybot edge install` to upload **the whole signed package**. The execution client runs `mt-edge` on Linux. It verifies the image, stages it in the inactive slot and checks startup before selecting it. Installation leaves the program idle. A separate `start` request runs it.

This example sends the offline lift recovery fixture. The sending computer needs Python 3.11 or later, OpenSSH and the same project revision as the builder. From a checkout of that revision, run `python -m pip install .` in an active virtual environment. Fixture deployment needs no cross-compiler, signing key or MuJoCo on the sending computer. The end-to-end SSH tests used Linux loopback. The examples for Windows and macOS have not been tested on those operating systems.

## 1. Select the target and prepare the receiver

| Build profile | Package subdirectory | Execution client |
| --- | --- | --- |
| `linux-armv7hf` | `linux-armv7hf` | Linux ARMv7-A hard-float supervisor |
| `linux-aarch64` | `linux-aarch64` | Linux ARMv8-A AArch64 supervisor |
| `bare-v7em` | `mps2-an386` | Linux gateway running the QEMU AN386 model |
| `rtos-v8m` | `mps2-an521` | Linux gateway running Zephyr in the QEMU AN521 model |

The sending computer's CPU does not determine which binary to send. Match the receiver's board, ABI, I/O mode and HAL policy. MCU packages run in simulation. This procedure does not flash a physical board. Semihosting gives firmware access to the gateway, so run only trusted builds.

**One-time setup by the receiver administrator.** Use the [build commands](prototype.md#reproduce-the-checks) to produce the supervisor. Install the matching Linux ARM binary as `/opt/mybot/mt-edge` on the receiver, or use the gateway's native Linux build. Independently approve the release **public** key, board profile and workcell SQL. Prepare a new private state directory once, using a trusted provisioning environment. For the AArch64 example, the approved profile must select `linux-aarch64` and `fixture`.

```sh
python -m pymybot edge provision --root /srv/mybot/table-1 --device table-1 \
  --public-key ./release-public.pem --profile ./approved-fixture.json \
  --robot demos/industrial_mt/lift/robot.sql
```

The parent directory must exist. Provisioning can run on the workstation if you transfer the fresh directory securely to the receiver before its first use. Give the supervisor account exclusive access. Keep the existing state directory across upgrades so that consumed tickets remain recorded. Omit `--runner` on native ARM Linux. For a simulation gateway, provide a trusted JSON argv prefix as shown in the [example](prototype.md#use-one-package). The [QEMU command builder](../../edge/mcu/build.py) shows the MCU options. Omit the final image argument because the supervisor supplies the verified file descriptor.

Pin a distinct SSH operator key to a forced command on the receiver. Disable forwarding and interactive access. This example grants staging, starting, observing and stopping for one lab device.

```text
/opt/mybot/mt-edge --root /srv/mybot/table-1 --remote --owner operator-1 --roles install,run,observe,stop serve
```

## 2. Prepare the sending computer

1. Obtain the server's SSH host key through a trusted channel and verify its fingerprint with the administrator. Store the approved OpenSSH entry in `lab.hosts`. The local `operator` file is your SSH identity. Restrict access to your account, for example with `chmod 600 ./operator` on Linux or macOS. Keep the release signing private key on the builder.
2. Copy the target's three regular files together as binary data. Preserve `manifest.json`, its detached `manifest.sig` and the exact `image` bytes. Avoid editor rewrites, line-ending conversions, symlinks and extra directory entries. The examples assume the [matrix](prototype.md#reproduce-the-checks) is under `./matrix`. For a standalone build, use `<out>/<board>`.
3. Replace the sample account, hostname, device and paths. Add `--port` if necessary. Run `describe` first. Compare the returned `profile_sha256` and `hal_sha256` with the approved values. Confirm that `io` is `fixture` and the state is `ready`.

## 3. Upload, confirm and start

### Windows PowerShell

```powershell
$remote = @('--device', 'table-1', '--ssh', 'operator@lab.example',
            '--known-hosts', '.\lab.hosts', '--identity', '.\operator')
$pkg = '.\matrix\linux-aarch64\lift\recovery\fixture\linux-aarch64'
python -m pymybot edge describe @remote
```

Once the device and policy match, compare the confirmed package ID with the SHA-256 of the original manifest before starting.

```powershell
$id = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $pkg 'manifest.json')).Hash.ToLowerInvariant()
$result = python -m pymybot edge install @remote --package $pkg | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$result.ok -or $result.package -ne $id) { throw 'Installation unconfirmed' }
python -m pymybot edge start @remote --package $id --ticket .\lift-01.ticket.json
```

### Linux or macOS with Bash or Zsh

```sh
remote=(--device table-1 --ssh operator@lab.example --known-hosts ./lab.hosts --identity ./operator)
pkg=./matrix/linux-aarch64/lift/recovery/fixture/linux-aarch64
python -m pymybot edge describe "${remote[@]}"
```

Once the device and policy match, run the following. The client queries the active package again after activation and fails if its ID changed. The shell starts the fixture only after a successful install.

```sh
id=$(python -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$pkg/manifest.json") &&
python -m pymybot edge install "${remote[@]}" --package "$pkg" &&
python -m pymybot edge start "${remote[@]}" --package "$id" --ticket ./lift-01.ticket.json
```

For local delivery over removable storage, copy the same three-file directory and use `mt-edge --root /srv/mybot/table-1 install /media/usb/linux-aarch64` on the receiver. For live simulation, choose a separately provisioned `bridge` policy and matching signed image. Run the client with MuJoCo from the checkout root and append `--robot demos/industrial_mt/lift/robot.sql --module-path demos/industrial_mt/lift/modules` to `start`.

## 4. Check the outcome or request a stop

Choose a new ticket path for each intentional run. Keep the starting terminal connected while it renews the lease. Expect `state` equal to `succeeded` and `native` equal to `0`. In a second terminal define the same connection arguments. Use the saved ticket to query progress or recover a lost acknowledgement.

```powershell
python -m pymybot edge status @remote --ticket .\lift-01.ticket.json
```

```sh
python -m pymybot edge status "${remote[@]}" --ticket ./lift-01.ticket.json
```

Replace `status` with `stop` to cancel that exact run. If the connection breaks during installation, use `describe` to inspect the active package. If a start result is unknown, **do not send another start**. Reconcile the saved ticket with the receiver's latest state first.
