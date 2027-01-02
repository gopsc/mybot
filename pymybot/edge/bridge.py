"""Binary stdio protocol for the simulation host in edge/host.c.

Each invocation starts with RUN or FIXTURE and LF followed by the 64-byte
ticket. SELFTEST with LF takes no ticket and returns OK with LF. The framed
stream uses u32be length (excluding itself), one type byte, the ticket,
u32be index and a body. D and A share a one-based call number. A is the
JSON reply, also recorded by the target in both modes. R and E are JSON
receipts and echoes indexed by one-based record number. T carries the total
preceding record count and a single native status byte. Never replay a call.

Requests contain a length-prefixed device name and ordered pairs of names
and values. Strings are u32be-sized UTF-8, including embedded NULs. Values
are n + little-endian binary64, t + string, or ASCII 0/1 for Booleans.
Only trusted simulated drivers may be connected to this transport.
"""
from contextlib import suppress
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import secrets
import signal
import struct
import subprocess
import tempfile
import threading

from pymybot.security import dumps
from . import unique

_TICKET = struct.Struct(">32sQQ16s")
_HEADER = struct.Struct(">c64sI")
_SIZE = struct.Struct(">I")
_NUMBER = struct.Struct("<d")
_REQUEST = 4096
_REPLY = 16384
_MAX_RECORD = 8 * 1024 * 1024
_MAX_TRACE = 64 * 1024 * 1024


def _sized(data):
    return _SIZE.pack(len(data)) + data


def _encode(device, params):
    data = bytearray(_sized(device.encode()))
    for key, value in params.items():
        data += _sized(key.encode())
        if isinstance(value, str):
            data += b"t" + _sized(value.encode())
        elif isinstance(value, bool):
            data += b"1" if value else b"0"
        elif isinstance(value, (int, float)) and math.isfinite(value):
            data += b"n" + _NUMBER.pack(value)
        else:
            raise ValueError("unsupported simulation argument")
    if len(data) > _REQUEST:
        raise ValueError("simulation request exceeds bound")
    return bytes(data)


def _decode(data):
    cursor = 0

    def take(length):
        nonlocal cursor
        cursor += length
        if cursor > len(data):
            raise ValueError("truncated simulation request")
        return data[cursor-length:cursor]

    def string():
        return take(_SIZE.unpack(take(4))[0]).decode()

    device = string()
    args = {}
    while cursor < len(data):
        key, tag = string(), take(1)
        if key in args:
            raise ValueError("duplicate argument")
        if tag == b"n":
            value, = _NUMBER.unpack(take(8))
            if not math.isfinite(value):
                raise ValueError("non-finite simulation argument")
        elif tag == b"t":
            value = string()
        elif tag in (b"0", b"1"):
            value = tag == b"1"
        else:
            raise ValueError("unknown simulation argument")
        args[key] = value
    return device, args


def _reply(receipt):
    raw = dumps(receipt).encode()
    if not isinstance(receipt, dict) or not receipt or len(raw) > _REPLY:
        raise ValueError("invalid or oversized plant receipt")
    return raw


def write_fixture(path, requests):
    """Generate the read-only table for a fixture build from oracle calls."""
    data = bytearray()
    for device, params, result in requests:
        data += _sized(_encode(device, params)) + _sized(_reply(result))
    if not data:
        raise ValueError("empty fixture")
    with Path(path).open("w", encoding="ascii") as out:
        out.write("static const unsigned char mt_fixture_data[] = {\n")
        for i in range(0, len(data), 32):
            out.write(",".join(map(str, data[i:i+32])) + ",\n")
        out.write("};\n")


def _ticket(ticket):
    device = ticket["device"].encode("ascii")
    run = bytes.fromhex(ticket["run"])
    boot, seq = int(ticket["boot"]), int(ticket["seq"])
    if (not 1 <= len(device) <= 32 or b"\0" in device or len(run) != 16
            or run.hex() != ticket["run"] or not 1 <= boot < 2**64 or not 1 <= seq < 2**64):
        raise ValueError("invalid simulation ticket")
    return _TICKET.pack(device, boot, seq, run)


def _read(stream, size):
    data = bytearray()
    while len(data) < size:
        part = stream.read(size - len(data))
        if not part:
            raise EOFError("truncated simulation stream")
        data.extend(part)
    return bytes(data)


def _json(body):
    value = json.loads(body.decode(), object_pairs_hook=unique)
    if not isinstance(value, dict) or not value:
        raise ValueError("invalid simulation receipt")
    # Reject non-finite constants and overflowing exponents recursively.
    dumps(value)
    return value


def _write(stream, data):
    remaining = memoryview(data)
    while remaining:
        sent = stream.write(remaining)
        if not sent:
            raise BrokenPipeError("short simulation write")
        remaining = remaining[sent:]
    stream.flush()


def _collect(process, dispatch, fixture, ticket, trace):
    wire = _ticket(ticket)
    _write(process.stdin, (b"FIXTURE\n" if fixture else b"RUN\n") + wire)
    requests, receipts, echo = [], [], []
    count = total = 0
    digest = sha256()
    pending = None
    while True:
        prefix = _read(process.stdout, 4)
        size, = _SIZE.unpack(prefix)
        total += size + 4
        if not _HEADER.size < size <= _HEADER.size + _MAX_RECORD or total > _MAX_TRACE:
            raise ValueError("simulation stream exceeds bound")
        header = _read(process.stdout, _HEADER.size)
        tag, actual_ticket, index = _HEADER.unpack(header)
        if actual_ticket != wire:
            raise ValueError("foreign simulation ticket")
        body = _read(process.stdout, size - _HEADER.size)
        record = prefix + header + body
        if trace is not None:
            _write(trace, record)
        digest.update(record)
        if tag == b"T":
            if index != count or len(body) != 1 or pending is not None:
                raise ValueError("incomplete simulation trace")
            return {"requests": requests, "receipts": receipts, "echo": echo, "ticket": ticket,
                    "status": body[0], "records": count, "trace_sha256": digest.hexdigest()}
        count += 1
        if tag == b"D" and pending is None and len(body) <= _REQUEST and index == len(requests) + 1:
            device, args = _decode(body)
            pending = (device, args)
            if not fixture:
                reply = _reply(dispatch(device, args.copy()))
                _write(process.stdin, _sized(_HEADER.pack(b"A", wire, index) + reply))
        elif tag == b"A" and pending is not None and len(body) <= _REPLY and index == len(requests) + 1:
            if not fixture and body != reply:
                raise ValueError("target recorded a different reply")
            requests.append((*pending, _json(body)))
            pending = None
        elif tag in (b"R", b"E") and pending is None and index == count:
            if tag == b"R":
                receipts.append(_json(body))
            else:
                echo.append(body.decode())
        else:
            raise ValueError("unexpected simulation record")


def run_bridge(argv=None, dispatch=None, *, process=None, timeout=60, fixture=False,
               cwd=None, ticket=None, trace=None):
    """Run one simulated image, optionally persisting raw records to a binary file.

    dispatch(device, params) returns a simulated receipt. Fixture mode never
    dispatches. An accepted process must have binary stdin/stdout pipes and a
    separate session on POSIX. A timeout kills the POSIX process group or
    the individual client on Windows, even during blocked pipe I/O.
    """
    if not fixture and dispatch is None:
        raise ValueError("bridge requires a simulation callback")
    if ticket is None:
        ticket = {"device": "simulation", "boot": "1", "seq": "1", "run": secrets.token_hex(16)}
    expired = threading.Event()
    with tempfile.TemporaryFile() as errors:
        if process is None:
            process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=errors, start_new_session=os.name == "posix")
        with process as proc:
            def terminate():
                with suppress(ProcessLookupError):
                    if os.name == "posix" and os.getpgid(proc.pid) == proc.pid:
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()

            def expire():
                expired.set()
                terminate()

            timer = threading.Timer(timeout, expire)
            timer.start()
            try:
                result = _collect(proc, dispatch, fixture, ticket, trace)
                proc.stdin.close()
                if proc.stdout.read(1):
                    raise ValueError("trailing simulation data")
                if proc.wait() or result["status"]:
                    raise subprocess.CalledProcessError(proc.returncode or result["status"], proc.args)
                errors.seek(max(0, errors.tell() - 4096))
                return {**result, "stderr": errors.read().decode(errors="replace")}
            finally:
                timer.cancel()
                timer.join()
                if proc.poll() is None:
                    terminate()
                if expired.is_set():
                    raise subprocess.TimeoutExpired(proc.args, timeout)
