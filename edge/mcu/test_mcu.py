"""Opt-in QEMU integration tests. Run after setup.sh from the repository root."""
import shutil
import subprocess

import pytest

from edge.mcu.build import BOARDS, HERE, build, run_command
from pymybot.compiler.backend import emit
from pymybot.edge.bridge import run_bridge
from pymybot.edge.build import TRIPLES
from pymybot.edge.link import _inspect, emit_object
from pymybot.errors import ScriptError
from pymybot.matrix import Matrix, parse_matrices


# Exercise the real newlib allocator, including fragmentation, before starting
# the regular simulation host. Every command starts from a new system reset.
_PROBE = """
#include <stdlib.h>
#undef main
#define main simulation_main
#include "simulation.c"
#undef main

int mt_host_main(void) {
    enum { chunk = 8192, limit = MT_HEAP_BYTES / chunk };
    unsigned char *p[limit + 1];
    size_t count = 0;
    for (; count <= limit; ++count) {
        p[count] = malloc(chunk);
        if (!p[count]) break;
        p[count][0] = (unsigned char)count;
    }
    if (count > limit || count < limit / 2) return 5;
    for (size_t i = 0; i < count; i += 2) free(p[i]);
    for (size_t i = 0; i < count; i += 2) {
        p[i] = malloc(chunk / 2);
        if (!p[i]) return 6;
    }
    for (size_t i = 0; i < count; ++i) {
        if (i % 2 && p[i][0] != (unsigned char)i) return 7;
        free(p[i]);
    }
    return simulation_main();
}
"""


@pytest.mark.parametrize("port", BOARDS)
def test_mcu_startup_after_exhaustion(tmp_path, port):
    target = TRIPLES[port]
    tables = {"Probe": Matrix("Probe", [["name"], ["a"]])}
    source = parse_matrices("@Action\na.x;\n$(0x1.23456789abcdep-3);\n@\n")
    emitted = emit(source, tables, {}, output=tmp_path / "action.bc", kind="bc", opt=2, target=target, verify_z3=True)
    with pytest.raises(ScriptError, match="verified CIR"):
        emit_object(tmp_path, target, "0" * 64)
    emit_object(tmp_path, target, emitted["cir_sha256"])
    shutil.copyfile(HERE.parent / "host.c", tmp_path / "simulation.c")
    (tmp_path / "host.c").write_text(_PROBE, encoding="utf-8")

    # The C layout check must fail before an image can be linked.
    header = tmp_path / "layout.h"
    real_layout = header.read_text()
    header.write_text(real_layout + '_Static_assert(sizeof(void *) == 8, "wrong layout");\n')
    image = tmp_path / "image.elf"
    with pytest.raises(RuntimeError, match="wrong layout"):
        build(port, tmp_path, image, False)
    assert not image.exists()
    header.write_text(real_layout)
    build(port, tmp_path, image, False)
    _inspect(image, port, linked=True)
    # Preserve the real reset vector but change the ELF entry's Thumb bit.
    broken = tmp_path / "wrong-entry.elf"
    payload = bytearray(image.read_bytes())
    payload[24] ^= 1
    broken.write_bytes(payload)
    with pytest.raises(ScriptError, match="reset vector"):
        _inspect(broken, port, linked=True)

    command = run_command(port, image)
    for raw, expected in ((b"", 4), (b"FIXTURE\n", 4), (b"SELFTEST\n", 0)):
        reply = subprocess.run(command, input=raw, capture_output=True, timeout=10)
        assert reply.returncode == expected, reply.stderr
        assert reply.stdout == (b"" if expected else b"OK\n")

    value = float.fromhex("0x1.23456789abcdep-3")
    response = {"x": value, "text": "a" * 5000}
    result = run_bridge(command, lambda device, params: response)
    assert result["requests"] == [("a", {"x": value}, response)]
    assert result["receipts"] == [response]
