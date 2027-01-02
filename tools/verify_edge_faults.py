"""Exercise cancellation, renewal, lost replies and resets on signed ARM images."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import time

from pymybot.edge import provision
from pymybot.edge.bridge import _decode, _HEADER, _reply, _sized, _ticket
from pymybot.edge.build import hal_contract, profile
from pymybot.edge.client import Client, frame, response
from pymybot.edge import canonical
from tools.verify_edge_management import loopback
from tools.verify_edge_simulations import LINUX, MCU, plant, runner, suite


def next_call(proc, ticket, n):
    while True:
        prefix = proc.stdout.read(4)
        size = int.from_bytes(prefix, "big")
        assert _HEADER.size < size <= _HEADER.size + (8 << 20)
        header = proc.stdout.read(_HEADER.size)
        kind, got, index = _HEADER.unpack(header)
        assert got == ticket
        body = proc.stdout.read(size - _HEADER.size)
        assert len(body) == size - _HEADER.size
        if kind == b"D":
            assert index == n
            return _decode(body)
        assert kind in (b"R", b"E", b"A")


def fault(client, console, case, root):
    dev = client.call("describe")
    ticket = dict(boot=dev["boot"], seq=dev["next"], run=secrets.token_hex(16))
    fields = dict(ticket, package=dev["package"], allow_hardware=False)
    wire = _ticket(dict(ticket, device=client.device))
    req = dict(op="start", request_id=secrets.token_hex(16), device=client.device, v=1)
    with subprocess.Popen(client.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        proc.stdin.write(frame(canonical(dict(req, **fields))))
        proc.stdin.flush()
        assert response(proc.stdout, req)["attached"]
        if case == "lease":
            # Leave the gateway alive and withhold both the handshake and renewals.
            proc.wait(timeout=dev["lease_ms"] / 1000 + 5)
        else:
            proc.stdin.write(b"RUN\n" + wire)
            proc.stdin.flush()
            device, args = next_call(proc, wire, 1)
            with plant("lift", "recovery") as bot:
                reply = _reply(bot.registry.require(device).play(args))
                ack = _sized(_HEADER.pack(b"A", wire, 1) + reply)
                proc.stdin.write(ack)
                proc.stdin.flush()
                next_call(proc, wire, 2)
                if case == "stop":
                    assert console.call("stop", **ticket)["state"] == "stopping"
                elif case == "reset":
                    # A local management process stands in for a gateway reset.
                    proc.kill()
                elif case == "stale_reply":
                    proc.stdin.write(ack)
                    proc.stdin.flush()
                else:
                    assert case == "blocked"
                proc.wait(timeout=10)
                assert proc.stdout.read() == b"", "unexpected further dispatch"
    state = console.call("status", **ticket)
    expected = {"stop": ("cancelled", "operator"), "reset": ("interrupted", "owner_lost"),
                "lease": ("cancelled", "lease_expired"), "stale_reply": ("failed", "trace"),
                "blocked": ("cancelled", "play_timeout")}
    assert (state["state"], state["reason"]) == expected[case], state
    assert state["calls"] == int(case != "lease")
    evidence = root.parent / (case + ".trace")
    if case != "lease":
        (root / "trace.bin").rename(evidence)
    again = client.call("start", **fields)
    assert again["duplicate"] and again["state"] == state["state"]
    assert not (root / "trace.bin").exists()
    return dict(case=case, state=state["state"], reason=state["reason"], confirmed=state["calls"],
                duplicate_suppressed=True)


def check(job):
    port, args = job
    cfg = profile(port)
    board = cfg["target"]["board"]
    pkg = args.matrix / port / "lift" / "recovery" / "bridge" / board
    root = args.out / board / "device"
    root.parent.mkdir()
    command = runner(port, "image")[:-1]
    command[0] = shutil.which(command[0])
    provision(root, device=board, key=args.public_key, profile=cfg,
              hal=hal_contract(suite.BASE / "lift" / "robot.sql"), runner=command)
    supervisor = [args.supervisor, "--root", root]
    console = Client(board, [*supervisor, "serve"])
    desc = console.install(pkg)
    tests = [fault(console, console, "reset", root)]
    with loopback([*supervisor, "--remote", "--owner", "operator", "serve"]) as ssh:
        remote = Client(board, ssh, remote=True)
        for case in ("stop", "stale_reply", "blocked", "lease"):
            tests.append(fault(remote, console, case, root))
        # Periodically pause below the per-call limit until a successful run
        # needs multiple renewals. Do not alter the signed timing policy.
        calls = 0
        with plant("lift", "recovery") as bot:
            def delayed(device, args):
                nonlocal calls
                calls += 1
                if calls % 12 == 0:
                    time.sleep(2)
                return bot.registry.require(device).play(args)

            result = remote.start(desc["package"], secrets.token_hex(16), ticket_path=root.parent / "slow.ticket",
                                  dispatch=delayed)
            suite.contracts("lift").verify("recovery", result["simulation"]["receipts"], bot)
        assert result["state"] == "succeeded" and result["elapsed_ms"] > desc["lease_ms"]
        assert result["calls"] == calls
        tests.append(dict(case="renew", state="succeeded", confirmed=calls, exceeded_initial_lease=True))
    return dict(port=port, package=desc["package"], tests=tests)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("out", "matrix", "supervisor", "public-key"):
        parser.add_argument("--" + key, type=lambda p: Path(p).resolve(), required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("enable assertions")
    (Path.cwd() / ".tmp").mkdir(exist_ok=True)
    args.out.mkdir(parents=True)
    with ProcessPoolExecutor(4) as pool:
        rows = list(pool.map(check, [(p, args) for p in (*LINUX, *MCU)]))
    (args.out / "faults.json").write_text(json.dumps(rows, indent=2) + "\n")
    print(f'{sum(len(r["tests"]) for r in rows)} checks passed')


if __name__ == "__main__":
    main()
