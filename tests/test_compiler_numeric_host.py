"""Drive the standalone C trajectory adapter against SQL-dependent headers."""
from __future__ import annotations

import shutil
from pathlib import Path
import subprocess
import sys

import pytest

from pymybot.compiler.backend import emit
from pymybot.matrix import parse_matrices
from pymybot.sql import load_structure


@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("cc"),
                    reason="standalone ELF C adapter requires Linux and a C compiler")
def test_native_adapter_resolves_schema_and_session_scalar_keys(tmp_path):
    pytest.importorskip("llvmlite.binding")
    tables = load_structure("""
        CREATE TABLE Alias (name String, alias String);
        INSERT INTO Alias (name,alias) VALUES ('key','position');
        CREATE TABLE Vars (name String, value String, precision String, round String);
        INSERT INTO Vars (name,value,precision,round) VALUES ('display','2.675','3','2');
        INSERT INTO Vars (name,value,precision,round) VALUES ('runtime','$(display+1)','-','-');
        CREATE TABLE Servo (name String);
        INSERT INTO Servo (name) VALUES ('servo');
    """)
    script = "@Action\nservo.key servo.display servo.bound; 1 2 3;\n@\n@Action\nservo.runtime; 4;\n@"
    obj = tmp_path / "actions.o"
    emit(parse_matrices(script), tables, {"bound": "angle"}, output=obj, kind="obj")
    host = tmp_path / "host.c"
    host.write_text("""
        #include "mybot_rt.h"
        #include <stdio.h>
        static int32_t play(void *u, const char *dev, size_t n, const mt_param *p) {
            for (size_t i=0; i<n; ++i) printf("%s.%s=%.0f\\n", dev, p[i].name, p[i].value);
            return 0;
        }
        int main(void) { return mt_run_numeric(NULL, NULL, play); }
    """)
    exe = tmp_path / "host"
    subprocess.run(["cc", str(host), str(obj), str(tmp_path / "mybot_rt.c"), "-lm", "-o", str(exe)], check=True)
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.stdout.splitlines() == ["servo.position=1", "servo.2.680=2", "servo.angle=3"]
    assert run.returncode == 1


@pytest.mark.skipif(not shutil.which("cc"), reason="C11 JSON adapter requires cc")
def test_edge_receipt_shortest_float_roundtrips(tmp_path):
    # The two rounding intervals around an exact power of two can differ in
    # width. The nearest decimal with a given digit count can miss below it.
    runtime = Path(__file__).resolve().parents[1] / "pymybot/compiler/c_runtime"
    source = tmp_path / "roundtrip.c"
    source.write_text("""
        #include "mt_json.h"
        #include <stdio.h>
        #include <stdlib.h>
        int main(void) {
            double value;
            while (scanf("%la", &value) == 1) {
                size_t size;
                MJ *node = mj_num(value);
                char *text = mj_dump(node, 0, &size);
                if (!text) return 1;
                puts(text);
                free(text);
                mj_drop(node);
            }
            return 0;
        }
    """)
    exe = tmp_path / "roundtrip"
    subprocess.run(["cc", "-std=c11", "-O2", "-I", runtime, source, runtime / "mt_json.c",
                    "-lm", "-o", exe], check=True)
    values = [-0., 0., 1e-5, -1e20, 2.675, *(2.**n for n in range(-1074, 1024))]
    actual = subprocess.run([exe], input="\n".join(x.hex() for x in values),
                            text=True, capture_output=True, check=True)
    assert actual.stdout.splitlines() == [repr(x) for x in values]
