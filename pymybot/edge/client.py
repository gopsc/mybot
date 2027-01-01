"""One-shot local or pinned OpenSSH sessions. Never retry an uncertain start."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import threading

from . import canonical, package_bytes, unique


def ssh_command(host, known_hosts, identity, port=22):
    if not host or host.startswith("-") or not known_hosts or not identity:
        raise ValueError("SSH requires a host, pinned known_hosts and operator identity")
    # OpenSSH parses -o as a config line, including splitting a list of
    # known-host files even when subprocess passed it as one argument.
    pin = Path(known_hosts).resolve().as_posix()
    if any(c in pin for c in '"\r\n'):
        raise ValueError("unsupported known_hosts path")
    return ["ssh", "-T", "-F", "none", "-oBatchMode=yes", "-oIdentitiesOnly=yes",
            "-oStrictHostKeyChecking=yes", f"-oGlobalKnownHostsFile={os.devnull}",
            "-oClearAllForwardings=yes", "-oConnectTimeout=10", "-oConnectionAttempts=1",
            "-oServerAliveInterval=5", "-oServerAliveCountMax=2",
            f'-oUserKnownHostsFile="{pin}"', "-i", str(identity), "-p", str(port), host]


def frame(data):
    if not 0 < len(data) <= 4096:
        raise ValueError("management frame exceeds bound")
    return struct.pack(">I", len(data)) + data


def response(stream, identity):
    size = stream.read(4)
    if len(size) != 4 or not 0 < (n := int.from_bytes(size, "big")) <= 4096:
        raise ConnectionError("unknown outcome, missing or invalid supervisor response")
    data = stream.read(n)
    if len(data) != n:
        raise ConnectionError("unknown outcome, truncated response")
    result = json.loads(data.decode(), object_pairs_hook=unique)
    if not isinstance(result, dict) or any(result.get(k) != v for k, v in identity.items()):
        raise ConnectionError("unknown outcome, mismatched response identity")
    if result.get("ok") is not True:
        raise RuntimeError(result.get("error", "unknown"))
    return result


class Client:
    def __init__(self, device, command, *, remote=False):
        self.device, self.command, self.remote = device, command, remote

    @contextmanager
    def _session(self, op, fields, upload=None, timeout=60):
        identity = dict(v=1, op=op, device=self.device, request_id=secrets.token_hex(16))
        request = frame(canonical({**fields, **identity}))
        with subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              start_new_session=os.name == "posix") as proc:
            watchdog = threading.Timer(timeout, proc.kill)
            watchdog.start()
            try:
                proc.stdin.write(request)
                if upload:
                    for data in upload:
                        for pos in range(0, len(data), 4096):
                            proc.stdin.write(frame(data[pos:pos + 4096]))
                proc.stdin.flush()
                if op != "start":
                    proc.stdin.close()
                reply = response(proc.stdout, identity)
                yield reply, proc
                if not proc.stdout.closed and proc.stdout.read(1):
                    raise ConnectionError("unexpected trailing data")
                if proc.wait():
                    raise ConnectionError("unknown outcome, supervisor disconnected")
            finally:
                watchdog.cancel()
                watchdog.join()
                if proc.poll() is None:
                    proc.kill()

    def call(self, op, *, upload=None, **fields):
        with self._session(op, fields, upload) as (result, _):
            return result

    def install(self, path):
        upload = package_bytes(path)
        package = sha256(upload[0]).hexdigest()
        self.call("stage", package=package, upload=upload)
        self.call("activate", package=package)
        result = self.call("describe")
        if result["package"] != package:
            raise RuntimeError("active package changed after confirmation")
        return result

    def start(self, package, run, *, ticket_path, dispatch=None, trace=None, hal_sha256=None):
        if not re.fullmatch("[a-f0-9]{32}", run) or run == "0" * 32:
            raise ValueError("invalid run ID")
        desc = self.call("describe")
        if desc["package"] != package or desc["state"] != "ready":
            raise RuntimeError("device busy or package mismatch")
        if (desc["io"] == "bridge") != (dispatch is not None):
            raise ValueError("provide a simulation plant for bridge runs only")
        if hal_sha256 is not None and desc["hal_sha256"] != hal_sha256:
            raise ValueError("simulation plant HAL mismatch")
        ticket = dict(boot=desc["boot"], seq=desc["next"], run=run)
        with Path(ticket_path).open("xb") as saved:
            saved.write(canonical(dict(ticket, device=self.device, package=package)))
            saved.flush()
            os.fsync(saved.fileno())
        if os.name == "posix":
            directory = os.open(Path(ticket_path).parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        stop = threading.Event()

        def renew():
            counter = 0
            while not stop.wait(desc["lease_ms"] / 3000):
                counter += 1
                try:
                    self.call("renew", **ticket, counter=str(counter))
                except (OSError, RuntimeError, ValueError):
                    # A missed renewal cannot be replayed. The supervisor enforces expiry.
                    return

        heartbeat = threading.Thread(target=renew, daemon=True)
        if self.remote:
            heartbeat.start()
        try:
            timeout = desc["run_ms"] / 1000 + 10
            with self._session("start", dict(ticket, package=package, allow_hardware=False),
                               timeout=timeout) as (result, proc):
                if result.get("attached"):
                    from .bridge import run_bridge
                    records = run_bridge(process=proc, dispatch=dispatch, ticket=dict(ticket, device=self.device),
                                         timeout=timeout, trace=trace)
                    result = self.call("status", **ticket)
                    if result.get("trace_sha256") != records["trace_sha256"]:
                        raise ConnectionError("unknown outcome, trace mismatch")
                    result["simulation"] = records
                return result
        finally:
            stop.set()
            if self.remote:
                heartbeat.join(timeout=1)
