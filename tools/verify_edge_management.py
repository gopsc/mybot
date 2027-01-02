"""Exercise the same signed images through the Linux console and a pinned loopback sshd.

Run after tools.verify_edge_simulations. No system SSH files, passwords, remote
machines or existing operators are used. The temporary keys die with the test.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from multiprocessing import get_context
import os
from unittest.mock import patch
import secrets
import shlex
import shutil
import socket
import subprocess
import tempfile
import time

from pymybot.edge import provision, verify_package
from pymybot.edge.bridge import _ticket
from pymybot.edge.build import hal_contract, profile
from pymybot.edge.client import Client, ssh_command
from tools.verify_edge_simulations import LINUX, MCU, PRIMARY, plant, runner, suite


@contextmanager
def loopback(command):
    with tempfile.TemporaryDirectory(prefix="mt-ssh-", dir=Path.cwd() / ".tmp") as tmp:
        here = Path(tmp)
        for key in ("host", "operator"):
            subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-q", "-f", key], cwd=tmp, check=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        known = here / "known"
        known.write_text(f"[127.0.0.1]:{port} " + (here / "host.pub").read_text())
        config = here / "sshd.conf"
        config.write_text(f"""HostKey {here}/host
PidFile {here}/pid
ListenAddress 127.0.0.1
Port {port}
DisableForwarding yes
PermitTTY no
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthenticationMethods publickey
AuthorizedKeysFile {here}/operator.pub
ForceCommand {shlex.join(map(str, command))}
LogLevel ERROR
""")
        with subprocess.Popen([shutil.which("sshd") or "/usr/sbin/sshd", "-D", "-e", "-f", config]) as server:
            try:
                for _ in range(100):
                    with socket.socket() as check:
                        if check.connect_ex(("127.0.0.1", port)) == 0:
                            break
                    if server.poll() is not None:
                        raise RuntimeError("loopback sshd startup failed")
                    time.sleep(.02)
                else:
                    raise TimeoutError("loopback sshd unavailable")
                yield ssh_command("127.0.0.1", known, here / "operator", port)
            finally:
                server.terminate()
                server.wait(timeout=10)


def normalized(path, ticket, checksum):
    raw = path.read_bytes()
    assert suite.digest(raw) == checksum
    wire = _ticket(ticket)
    # Preserve every byte except the per-run ticket. Validate its position in
    # each frame instead of replacing arbitrary matching bytes in the body.
    data = bytearray(raw)
    pos = 0
    while pos < len(data):
        n = int.from_bytes(data[pos:pos + 4], "big")
        assert 69 < n <= 69 + (8 << 20) and pos + 4 + n <= len(data)
        assert data[pos + 5:pos + 69] == wire
        data[pos + 5:pos + 69] = bytes(64)
        pos += 4 + n
    assert pos > 0 and pos == len(data)
    return suite.digest(data)


def verify(job):
    args, port, cell, name, mode = job
    cfg = profile(port, mode)
    board = cfg["target"]["board"]
    base = args.matrix / port / cell / name / mode
    pkg = base / board
    row = json.loads((base / f"{board}.json").read_bytes())
    expected = normalized(base / f"{board}.trace", row["ticket"], row["trace_sha256"])
    hal = hal_contract(suite.BASE / cell / "robot.sql")
    verify_package(pkg, key=args.public_key, profile=cfg, hal=hal)
    command = runner(port, "image")[:-1]
    command[0] = shutil.which(command[0])
    directory = args.out / port / cell / name / mode
    directory.mkdir(parents=True)
    root = directory / "device"
    provision(root, device=board, key=args.public_key, profile=cfg, hal=hal, runner=command)
    console = [args.supervisor, "--root", root]
    if args.arm_supervisors and port in LINUX:
        suffix = "-arm" if port == "linux-armv7hf" else "-arm64"
        console = [command[0], str(args.supervisor) + suffix, "--root", root]
    assert row["host_glibc_tunables"] == os.getenv("GLIBC_TUNABLES", "")
    records = []
    with loopback([*console, "--remote", "--owner", "operator", "--roles", "install,run,observe,stop", "serve"]) as ssh:
        for remote in (False, True):
            kind = "ssh" if remote else "local"
            client = Client(board, ssh if remote else [*console, "serve"], remote=remote)
            if remote:
                desc = client.install(pkg)
            else:
                desc = json.loads(subprocess.check_output([*console, "install", pkg], timeout=30))
            assert desc["package"] == row["package"] and desc["ok"]
            run = secrets.token_hex(16)
            ticket = dict(run=run, boot=desc["boot"], seq=desc["next"])
            path = directory / f"{kind}.ticket"
            if mode == "bridge":
                with plant(cell, name) as bot:
                    result = client.start(row["package"], run, ticket_path=path,
                                          dispatch=lambda d, a: bot.registry.require(d).play(a))
                    metrics = suite.contracts(cell).verify(name, result["simulation"]["receipts"], bot)
                    suite.compare(row["metrics"], metrics)
            elif remote:
                result = client.start(row["package"], run, ticket_path=path)
            else:
                result = json.loads(subprocess.check_output([*console, "start", "--run", run,
                                    "--package", row["package"]], timeout=150))
            assert result["ok"] and result["state"] == "succeeded" and result["native"] == 0
            assert result["calls"] == row["requests"] and result["records"] == row["records"]
            trace = directory / f"{kind}.trace"
            (root / "trace.bin").rename(trace)
            assert normalized(trace, dict(ticket, device=board), result["trace_sha256"]) == expected
            # Simulate losing the terminal acknowledgement. An exact duplicate
            # must return the same durable receipt without launching a child.
            again = client.call("start", **ticket, package=row["package"], allow_hardware=False)
            assert again["duplicate"] and again["trace_sha256"] == result["trace_sha256"]
            assert not (root / "trace.bin").exists()
            records.append(dict(port=port, cell=cell, case=name, io=mode, management=kind,
                                package=row["package"], records=result["records"], calls=result["calls"],
                                normalized_sha256=expected, duplicate_suppressed=True))
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("out", "matrix", "supervisor", "public-key"):
        parser.add_argument("--" + key, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--arm-supervisors", action="store_true", help="emulate sibling -arm and -arm64 supervisors too")
    parser.add_argument("--case", action="append", help="optional case filter, e.g. recovery")
    args = parser.parse_args()
    jobs = [(args, port, cell, name, io) for cell, name in suite.cases(PRIMARY)
            if not args.case or name in args.case for port in (*LINUX, *MCU) for io in ("fixture", "bridge")]
    if not jobs or not __debug__:
        parser.error("select cases and enable assertions")
    args.out.mkdir(parents=True)
    (Path.cwd() / ".tmp").mkdir(exist_ok=True)
    rows = []
    for armv7 in (True, False):
        group = [job for job in jobs if (job[1] == "linux-armv7hf") == armv7]
        settings = {"GLIBC_TUNABLES": "glibc.cpu.hwcaps=-FMA"} if armv7 else {}
        with patch.dict(os.environ, settings), ProcessPoolExecutor(
                args.jobs, mp_context=get_context("spawn")) as workers:
            for batch in workers.map(verify, group):
                rows.extend(batch)
                print(f"{len(rows)}/{2*len(jobs)}", flush=True)
    (args.out / "managed.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
