"""A live robot HAL for standalone C11 demo tests."""
import json
import math
import shutil
import subprocess
import sys

import pytest

from pymybot.compiler.backend import emit
from pymybot.include import expand_includes
from pymybot.matrix import parse_matrices
from pymybot.security import dumps
from pymybot.sql import load_structure


# The standalone host exchanges only physical driver calls and receipts over
# pipes. The .mt loop, graph, delayed control state and all captures run in C.
_HOST = r"""
#include "mybot_rt.h"
#include <stdio.h>
#include <string.h>

static int32_t play(void *ud, const char *dev, size_t count, const mt_edge_param *params, mt_receipt *r) {
    (void)ud;
    static char buffer[8 * 1024 * 1024 + 2]; /* Full JSON receipt, LF and NUL. */
    printf("D %s", dev);
    for (size_t i = 0; i < count; ++i) {
        mt_edge_value v = params[i].value;
        printf(" %s ", params[i].name);
        if (v.tag == MT_EDGE_NUM) printf("n%.17g", v.number);
        else if (v.tag == MT_EDGE_TEXT) {
            putchar('t');
            for (size_t k = 0; k < v.size; ++k) printf("%02x", (unsigned char)v.text[k]);
        } else return 1;
    }
    putchar('\n');
    fflush(stdout);
    if (!fgets(buffer, sizeof buffer, stdin)) return 1;
    r->json = buffer;
    r->size = strcspn(buffer, "\n");
    return 0;
}
static void output(void *ud, const char *text, size_t size, int echo) {
    (void)ud;
    fputs(echo ? "E " : "R ", stdout);
    fwrite(text, 1, size, stdout);
    putchar('\n');
}
int main(int argc, char **argv) {
    if (argc != 1 && argc != 3) return 1;
    const char *method = argc == 3 ? argv[1] : "";
    const char *preset = argc == 3 ? argv[2] : "";
    mt_edge_param options[] = {
        {.name="METHOD", .value={.tag=MT_EDGE_TEXT, .text=method, .size=strlen(method)}},
        {.name="PRESET", .value={.tag=MT_EDGE_TEXT, .text=preset, .size=strlen(preset)}}
    };
    mt_edge_host h = {.play=play, .output=output, .bindings=options, .binding_count=argc == 3 ? 2 : 0};
    int code = mt_run_edge(&h);
    if (code) fprintf(stderr, "%s\n", h.error);
    return code;
}
"""


def build_edge(folder, demo, program, sql):
    pytest.importorskip("llvmlite.binding")
    if not sys.platform.startswith("linux") or not shutil.which("cc"):
        pytest.skip("requires an ELF C11 linker")
    obj = folder / "demo.o"
    parsed = expand_includes(parse_matrices(program), demo)
    emit(parsed, load_structure(sql.read_text(encoding="utf-8"), base_dir=demo), {}, output=obj, kind="obj", opt=2)
    return link_edge(folder, obj)


def link_edge(folder, obj):
    """Link an emitted MT object with the live simulation HAL."""
    (folder / "host.c").write_text(_HOST, encoding="utf-8")
    exe = folder / "edge"
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", *sorted(folder.glob("*.c")),
                    obj, "-lm", "-o", exe], check=True)
    return exe


def edge_run(binary, robot, driver, *options):
    with robot as bot:
        return edge_run_active(binary, bot, driver, *options)


def edge_run_active(binary, bot, driver=None, *options):
    """Run on an active simulation. Omit driver for a multi-device structure."""
    output = []
    with subprocess.Popen([binary, *options], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="utf-8") as process:
        try:
            for line in process.stdout:
                if line.startswith("R "):
                    output.append(json.loads(line[2:]))
                    continue
                if line.startswith("E "):
                    print(line[2:], end="", flush=True)
                    continue
                tag, device, *pairs = line.split()
                assert tag == "D" and (driver is None or device == driver)
                args = {key: (float(raw[1:]) if raw[0] == "n" else bytes.fromhex(raw[1:]).decode())
                        for key, raw in zip(pairs[::2], pairs[1::2], strict=True)}
                result = bot.registry.require(device).play(args)
                print(dumps(result), file=process.stdin, flush=True)
            if process.wait(timeout=10):
                raise subprocess.CalledProcessError(process.returncode, process.args)
        finally:
            if process.poll() is None:
                process.kill()
    return output


def compare_receipts(left, right):
    if isinstance(left, list):
        for a, b in zip(left, right, strict=True):
            compare_receipts(a, b)
    elif isinstance(left, dict):
        assert left.keys() == right.keys()
        for key in left:
            compare_receipts(left[key], right[key])
    elif type(left) in (float, int):
        assert math.isclose(left, right, rel_tol=0, abs_tol=1e-10), (left, right)
    else:
        assert left == right
