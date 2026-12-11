"""Differential check of the streaming scanner and the immutable JSON tree reader."""
import ctypes as ct
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys

import pytest


class Info(ct.Structure):
    _fields_ = [("size", ct.c_size_t), ("start", ct.c_size_t), ("end", ct.c_size_t),
                ("canonical", ct.c_int), ("ok", ct.c_int)]


@pytest.fixture(scope="module")
def json_lib(tmp_path_factory):
    cc = shutil.which("cc")
    if not cc or sys.platform == "win32":
        pytest.skip("requires a POSIX C compiler")
    runtime = Path(__file__).resolve().parents[1] / "pymybot" / "compiler" / "c_runtime"
    so = tmp_path_factory.mktemp("receipt-scanner") / "scanner.so"
    subprocess.run([cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared",
                    runtime / "mt_json.c", "-lm", "-o", so], check=True)
    lib = ct.CDLL(str(so))
    ptr = ct.c_void_p
    buf = ct.c_char_p
    def declare(name, result, *args):
        method = getattr(lib, name)
        method.restype, method.argtypes = result, args
    declare("mj_parse", ptr, buf, ct.c_size_t, ct.c_uint)
    declare("mj_dump", ptr, ptr, ct.c_int, ct.POINTER(ct.c_size_t))
    declare("mj_drop", None, ptr)
    declare("mj_get", ptr, ptr, buf)
    declare("mj_success_status", ct.c_int, ptr)
    declare("mj_scan_receipt", ct.c_int, buf, ct.c_size_t, ct.POINTER(Info), ptr, ct.c_size_t)
    return lib


def compare(lib, wire):
    size = ct.c_size_t()
    info = Info()
    root = lib.mj_parse(wire, len(wire), 32)
    compact = None
    ok = False
    if root:
        dumped = lib.mj_dump(root, 0, ct.byref(size))
        if dumped:
            compact = ct.string_at(dumped, size.value)
            ct.CDLL(None).free(ct.c_void_p(dumped))
        result = lib.mj_get(root, b"result")
        ok = not result or bool(lib.mj_success_status(result))
        lib.mj_drop(root)
    valid = bool(compact and compact.startswith(b"{") and compact != b"{}")
    scanned = lib.mj_scan_receipt(wire, len(wire), ct.byref(info), None, 0)
    assert bool(scanned) == valid, wire[:160]
    if valid:
        assert (info.size, bool(info.ok), bool(info.canonical)) == (len(compact), ok, wire == compact), wire[:160]
        buf = ct.create_string_buffer(info.size)
        assert lib.mj_scan_receipt(wire, len(wire), ct.byref(info), buf, len(buf))
        assert buf.raw == compact


def test_receipt_boundaries(json_lib):
    samples = [b'{}', b'[]', b'{"result":" O K"}', b'{"r\\u0065sult":"\\u2000OK\\u2029"}',
               b'{"x":true,"x":false}', b'{"x":1,"\\u0078":2}', b'{"x":"\\ud800"}',
               b'{"x":"\xc0\x80"}', b'{"x":"\x00"}', b'{"x":1e99999999999999}', b'{"x":-0.0}',
               b'{"n":1.' + b'0' * 1500 + b'1e-308}', b'{"n":-' + b'9'*309 + b'}']
    wide = b",".join(b'"k%d":null' % i for i in range(42))
    samples += [b"{" + wide + b"}", b'{' + wide + b',"\\u006b41":1}',
                b'{"a":{' + wide + b'},"b":{' + wide + b'}}']
    for n in (31, 32, 33):
        samples += [b'{"a":' + b'[' * n + b'0' + b']' * n + b'}']
    for wire in samples:
        compare(json_lib, wire)


def test_receipt_generated(json_lib):
    rng = random.Random(3902)
    chars = 'A中ñ🌐"\\\b\r\n\x00𝄞'
    def value(depth):
        tag = rng.randrange(7 if depth else 4)
        if tag == 0:
            return rng.choice([False, None, True, 0, -0.0])
        if tag == 1:
            return rng.randrange(-10**60, 10**60)
        if tag == 2:
            return rng.uniform(-1, 1) * 10.0**rng.randint(-307, 307)
        if tag == 3:
            return "".join(rng.choices(chars, k=rng.randrange(12)))
        if tag == 4:
            return {str(i): value(depth - 1) for i in range(rng.randrange(6))}
        return [value(depth - 1) for _ in range(rng.randrange(5))]
    for i in range(800):
        receipt = {"device": value(3), "payload": value(3)}
        if i % 3 == 0:
            receipt["result"] = rng.choice(["OK", "  OK ", "\u2028OK", False, {"result": "OK"}, "K"])
        wire = json.dumps(receipt, ensure_ascii=bool(i % 2), separators=(",", ":") if i % 4 else None).encode()
        compare(json_lib, wire)
        if i % 5 == 0:
            j = rng.randrange(len(wire))
            compare(json_lib, wire[:j] + rng.randbytes(1) + wire[j + 1:])
