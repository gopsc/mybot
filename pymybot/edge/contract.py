"""Simulation profiles and canonical artifacts shared by the builder, linker and proof model."""
from hashlib import sha256
import json
from pathlib import Path
import re

from ..errors import ScriptError
from ..security import read_file

MAX_IMAGE = 32 << 20


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return sha256(canonical(value)).hexdigest()


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


TRIPLES = {
    "linux-armv7hf": "armv7-unknown-linux-gnueabihf",
    "linux-aarch64": "aarch64-unknown-linux-gnu",
    "bare-v7em": "thumbv7em-none-eabi",
    "rtos-v8m": "thumbv8m.main-none-eabi",
}
MCU_BOARDS = {"bare-v7em": "mps2-an386", "rtos-v8m": "mps2-an521"}
ROOT = Path(__file__).resolve().parents[2]

if not (ROOT / "edge/host.c").is_file() or not (ROOT / "docs/mt-edge").is_dir():
    ROOT = Path(__file__).resolve().parents[1] / "assets"


def _digest(blob):
    return sha256(blob).hexdigest()


def _record(path, obj):
    data = canonical(obj)
    path.write_bytes(data)
    return _digest(data)


def profile(port, io="bridge", board=None):
    """Simulation defaults. Linux labels may identify separate lab slots."""
    if port not in TRIPLES:
        raise ScriptError(f"Unsupported port {port!r}")
    mcu = port in MCU_BOARDS
    return {"target": {"port": port, "triple": TRIPLES[port],
                       "board": MCU_BOARDS.get(port, port) if board is None else board},
            "io": io, "limits": {"run_ms": 120000, "play_ms": 5000, "lease_ms": 15000,
                                "stack_bytes": 524288 if mcu else 1048576,
                                "heap_bytes": 2097152 if mcu else 33554432,
                                "output_bytes": 8388608, "receipts": 10000}}


def load_profile(value):
    """Read a closed JSON board profile and reject unsupported runtime limits."""
    if isinstance(value, dict):
        value = json.loads(canonical(value))
    elif str(value) in TRIPLES:
        value = profile(str(value))
    else:
        value = json.loads(read_file(value, cap=4096), object_pairs_hook=unique)
    if not isinstance(value, dict) or set(value) != {"target", "limits", "io"}:
        raise ScriptError("Expected target, limits and io in board profile")
    target = value["target"]
    if not isinstance(target, dict) or not isinstance(target.get("port"), str):
        raise ScriptError("Missing board port")
    port, board = target["port"], target.get("board")
    if (not isinstance(board, str) or not re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", board)
            or board in {"evidence", "sources"}):
        raise ScriptError("Invalid board slug")
    expected = profile(port, value["io"], board)
    if target != expected["target"] or board != MCU_BOARDS.get(port, board):
        raise ScriptError("Board, port and target triple do not match")
    if value["io"] not in ("fixture", "bridge"):
        raise ScriptError("Only simulation fixture and bridge profiles are supported")
    limits = value["limits"]
    if (not isinstance(limits, dict) or limits.keys() != expected["limits"].keys()
            or not all(type(n) is int and 1 <= n <= 0xffffffff for n in limits.values())
            or not limits["play_ms"] < limits["lease_ms"] <= limits["run_ms"]):
        raise ScriptError("Invalid resource limits or timeout ordering")
    for field in ("output_bytes", "receipts", "stack_bytes", "heap_bytes"):
        if limits[field] != expected["limits"][field]:
            raise ScriptError(f"Unsupported simulation limit {field}")
    return value
