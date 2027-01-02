"""Run freestanding ELF actions against the same deterministic HAL as ActionRunner."""
from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import shutil
import subprocess
import sys

import pytest

from pymybot.actions import ActionRunner
from pymybot.compiler.backend import emit
from pymybot.errors import BudgetExceeded, DriverError, ScriptError
from pymybot.hardware import Alias, Budget, Number, Registry, Variable
from pymybot.matrix import Matrix, parse_matrices

pytest.importorskip("llvmlite.binding")
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("cc"),
                                reason="requires a native ELF C11 linker")

# A HAL returns a borrowed, bounded UTF-8 receipt. Hex-encoded parameter
# bytes keep text (including control bytes) unambiguous in the trace.
HAL = r'''
#include "mybot_rt.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct { int calls, checks, stop, checkpoint; char receipt[400]; } Recorder;
static void hex(const char *text, size_t n) {
    for (size_t i=0; i<n; ++i) printf("%02x", (unsigned char)text[i]);
}
static int32_t play(void *user,const char *device,size_t count,const mt_edge_param *params,mt_receipt *r) {
    Recorder *state=user;
    double value=(double)++state->calls; int failure=0;
    printf("D %s\n", device);
    for(size_t i=0;i<count;i++) {
        const mt_edge_param *p=&params[i];
        printf("P "); hex(p->name,p->name_size);
        if(p->value.tag==MT_EDGE_NUM) printf(" n %.17g\n", p->value.number);
        else if(p->value.tag==MT_EDGE_TEXT) {printf(" t ");hex(p->value.text,p->value.size);putchar('\n');}
        else return 1;
        if(!strcmp(p->name,"p")) value=p->value.tag==MT_EDGE_NUM?p->value.number:atof(p->value.text);
        if(!strcmp(p->name,"fail")) failure=1;
    }
    if(failure) return 1;
    char number[64];
    snprintf(number,sizeof(number),"%.17g",value);
    if(!strpbrk(number,".Ee")) strcat(number,".0");
    snprintf(state->receipt,sizeof(state->receipt),
        "{\"v\":%s,\"box\":{\"index\":1,\"label\":\"done\",\"items\":[10,20]},\"driver\":\"%s\"}",number,device);
    r->json=state->receipt; r->size=strlen(r->json);
    mt_edge_value selected;
    if(mt_receipt_get(r,"box.index",&selected)||selected.tag!=MT_EDGE_NUM||selected.number!=1) return 1;
    if(mt_receipt_get(r,"box.items",&selected)||selected.tag!=MT_EDGE_ARRAY||
       selected.size!=7||memcmp(selected.text,"[10,20]",7)) return 1;
    return 0;
}
static int32_t budget(void *user) {
    Recorder *s=user;
    return (s->checkpoint>=0 && s->checks++==s->checkpoint)||(s->stop>0&&s->calls==s->stop);
}
static void output(void *user,const char *text,size_t size,int echo) {
    (void)user;printf("%c ",echo?'E':'R');fwrite(text,1,size,stdout);putchar('\n');
}
int main(int argc,char **argv) {
    if(argc!=4) return 2;
    Recorder state={.stop=atoi(argv[1]),.checkpoint=atoi(argv[2])};
    mt_edge_param keys[] = {
        {.name="N",.value={.tag=MT_EDGE_NUM,.number=2.675}},
        {.name="other-key",.value={.tag=MT_EDGE_TEXT,.text="angle",.size=5}}
    };
    mt_edge_host host={.userdata=&state,.play=play,.output=output,
        .budget=state.stop||state.checkpoint>=0?budget:NULL,.bindings=keys,.binding_count=atoi(argv[3])?2:0};
    int status=mt_run_edge(&host);
    printf("S %d\n",status);
    if(status && !host.error[0]) return 3;
    return 0;
}
'''

CLOSED_LOOP = """@Struct(cfg)
{"items":[0,0],"i":0}
@
@Vars
name value;
n 0;
twice $(n*2);
@
@Reflex(step)
@Vars
name value;
local $(N+1);
@
@Action
a.p a.capture a.where;
$(local) $cfg.items[cfg.i]=v $cfg.i=box.index;
@
@Action
b.p;
$(cfg.items[0]);
@
@
@while(n<3)
a.p a.capture;
$(n+1) $n=v;
@
@Action
step.N step.read;
$(twice) $final=v;
@
@Action
a.p b.q;
$(final) $(cfg.items);
@
"""
PARALLEL = """@Vars
name value;
n 0;
@
@Reflex(read)
a.p a.c;
$(N) $n=v;
$(n+1) -;
@
@Parallel
@Action
read.N read.result;
10 $left=v;
@
@Action
b.p b.c;
30 $n=v;
@
@
@Action
a.p b.q;
$(left) $(n);
@
"""
FORMATS = """@Vars
name value precision round;
N 2.675 3 2;
other -1.25 2 1;
huge 4.7241141171970606e+55 1 7;
@
@Alias
name alias;
device a;
@
@Reflex(alter)
@Vars
name value;
N 98;
@
@Action
b.p;
$(N);
@
@
@Action
$(device).N b.p b.large;
$(N) $(other) $(huge+0);
@
@if(N>0)
@Alias
name alias;
N text;
@
@Action
a.q;
$(N+"!");
@
@
@Action
alter.N;
$(N);
@
@Action
a.p;
$(N);
@
"""
STRUCT = """@Struct(cfg)
{"a":[{"i":0}],"i":0}
@
@Vars
name value;
n 2;
@
@Alias
name alias;
s seed;
@
@Action
a.a a.b a.c;
$cfg.a[cfg.i].i=box.index $cfg.i=box.index $s=box.items;
@
@Action
a.a a.b a.c a.d;
$(cfg.a[0].i) $(cfg.i) $(cfg.a) $(s);
@
"""
ABORT = """@Reflex(read)
a.p;
1;
2;
3;
@
@Parallel
@Action
read.x;
1;
@
@Action
b.p;
7;
8;
@
@
"""


def reference(source, *, stop=0, checkpoint=-1, bindings=False, external=()):
    calls, outputs = [], []
    budget = Budget()
    checks = 0

    def check():
        nonlocal checks
        if checkpoint >= 0 and checks == checkpoint or stop and len(calls) == stop:
            raise BudgetExceeded("test stop")
        checks += 1

    budget.check = check

    class Driver(Variable):
        kind = "driver"

        def play(self, params):
            calls.append((self.name, list(params.items())))
            if "fail" in params:
                raise DriverError("test failure")
            result = {"v": float(params.get("p", len(calls))),
                      "box": {"index": 1, "label": "done", "items": [10, 20]}, "driver": self.name}
            return result

    class Collector:
        """Track completed sink writes even when a later capture aborts."""

        @property
        def items(self):
            return outputs

        def add(self, receipt):
            outputs.append(receipt)

    registry = Registry()
    for name in ("a", "b"):
        registry.add(Driver(name))
    for var in external:
        registry.add(var)
    runner = ActionRunner(registry, budget)
    matrices = parse_matrices(source)
    echoes = StringIO()
    code = 0
    from unittest.mock import patch
    with patch("pymybot.actions._OutputCollector", Collector), redirect_stdout(echoes):
        try:
            runner.declare_scalars(matrices)
            if bindings:
                before = registry.get("N")
                registry.override("N", Number("N", 2.675, precision=before.precision, round_to=before.round_to))
                registry.override("other-key", Alias("other-key", "angle"))
            runner.run(matrices)
        except (BudgetExceeded, ScriptError, DriverError) as exc:
            code = 3 if isinstance(exc, BudgetExceeded) else 2 if isinstance(exc, DriverError) else 1
    return calls, outputs, [json.loads(line) for line in echoes.getvalue().splitlines()], code


def build(path, source, extra=(), bindings=None, *, host=HAL, flags=()):
    tables = {"Probe": Matrix("Probe", [["name"], ["a"], ["b"]]), **{m.name: m for m in extra}}
    obj = path / "action.o"
    emit(parse_matrices(source), tables, bindings or {}, output=obj, kind="obj", opt=2)
    (path / "driver.c").write_text(host)
    executable = path / "controller"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fno-omit-frame-pointer",
                    "-O1", *flags, *sanitizer_flags(), *sorted(path.glob("*.c")), obj, "-lm", "-o", executable], check=True)
    return executable


def sanitizer_flags():
    # Distros may ship a C compiler without sanitizer runtime libraries.
    import os
    if os.environ.get("MT_EDGE_SANITIZERS"):
        return ["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie"]
    return []


def run(executable, stop=0, checkpoint=-1, bindings=False):
    command = [executable, str(stop), str(checkpoint), str(int(bindings))]
    result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=True)
    calls, outputs, echoes, code = [], [], [], None
    for line in result.stdout.splitlines():
        kind, rest = line.split(" ", 1)
        if kind == "D":
            calls.append((rest, []))
        elif kind == "P":
            name, tag, data = rest.split(" ", 2)
            calls[-1][1].append((bytes.fromhex(name).decode(), float(data) if tag == "n" else bytes.fromhex(data).decode()))
        elif kind in ("R", "E"):
            value = json.loads(rest)
            assert rest == json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            (outputs if kind == "R" else echoes).append(value)
        else:
            assert kind == "S"
            code = int(rest)
    return calls, outputs, echoes, code


@pytest.mark.parametrize("source", [CLOSED_LOOP, PARALLEL, FORMATS, STRUCT, ABORT,
                                   STRUCT + "@Action\na.p;\n$cfg.i=missing.path;\n@\n",
                                   ABORT + "@Action\nb.fail;\n1;\n@\n"])
def test_native_receipts_and_unwind(tmp_path, source):
    exe = build(tmp_path, source)
    for stop in (0, 1, 3):
        assert run(exe, stop) == reference(source, stop=stop)


def test_boolean_and_hex_literals_in_dynamic_and_native_guards(tmp_path):
    source = """@Struct(cfg)
{"true":true,"false":false,"items":[0,5]}
@
@Vars
name value;
gain $( 0x1.8p-1 + 0x1p-2 );
@
@if(true && 0 < gain == 2 > 1)
a.p; $(gain * ( 0X.8p+2 + 1 ));
@
@while(false && 1 / 0 > 0)
a.p; 0;
@
@if(cfg.true == true && cfg.false == false)
b.p; $(cfg.items[0x1] + 0x1p-2);
@
"""
    expected = reference(source)
    assert expected[0] == [("a", [("p", 3.0)]), ("b", [("p", 5.25)])]
    assert run(build(tmp_path, source)) == expected


def test_compile_and_runtime_bindings(tmp_path):
    tables = [Matrix("Vars", [["name", "value", "precision", "round"], ["N", "1.55", "3", "1"]]),
              Matrix("Alias", [["name", "alias"], ["device", "b"]])]
    source = "@Action\n$(device).N a.p a.other-key;\n$(N) $(N*2) 1;\n@\n"
    exe = build(tmp_path, source, tables)
    external = [Number("N", "1.55", precision=3, round_to=1), Alias("device", "b")]
    for on in (False, True):
        assert run(exe, bindings=on) == reference(source, bindings=on, external=external)


def test_compiled_override_keeps_script_precision(tmp_path):
    source = "@Vars\nname value precision round;\nN 1 3 2;\n@\n@Action\na.p;\n$(N);\n@\n"
    exe = build(tmp_path, source, bindings={"N": "2.675"})
    assert run(exe) == reference(source, bindings=True)


def test_lazy_resolver_across_sessions_and_forks(tmp_path):
    source = """@Vars
name value;
n 7;
twice $(n*2);
@
@Reflex(call)
a.p;
$(twice);
@
@Action
call.n;
2;
@
@Parallel
@Action
call.n;
3;
@
@Action
b.p;
4;
@
@
@Action
a.p;
$(twice);
@
"""
    assert run(build(tmp_path, source)) == reference(source)


def test_echo_nul_and_struct_bytes(tmp_path):
    source = r'''@Struct(cfg)
{"key":"k\u0000ey","v":"v\u0000á"}
@
@Action
a.$(cfg.key) a.echo;
$(cfg.v) ?;
@
'''
    assert run(build(tmp_path, source)) == reference(source)


def test_custom_budget_exact_checkpoints(tmp_path):
    exe = build(tmp_path, PARALLEL)
    for checkpoint in range(200):
        actual = run(exe, checkpoint=checkpoint)
        assert actual == reference(PARALLEL, checkpoint=checkpoint), checkpoint
        if actual[-1] == 0:
            break
    else:
        pytest.fail("never reached normal completion")


def test_json_boundaries_and_output_limits(tmp_path):
    """Test whole-run output budgets and wire receipt validation at the C ABI."""
    tables = {"Probe": Matrix("Probe", [["name"], ["a"]])}
    source = "@Action\na.x;\n" + "1;\n" * 10001 + "@\n"
    obj = tmp_path / "action.o"
    emit(parse_matrices(source), tables, {}, output=obj, kind="obj", opt=2)
    (tmp_path / "limits.c").write_text(r'''
#include "mybot_rt.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define LIMIT (8u*1024u*1024u)
typedef struct {const char *json; size_t n, outputs, calls;} State;
static int32_t play(void *ud,const char *dev,size_t n,const mt_edge_param *p,mt_receipt *r) {
    (void)dev;(void)n;(void)p;
    State *s=ud; s->calls++;
    r->json=s->json; r->size=s->n;
    return 0;
}
static void observed(void *ud,const char *json,size_t n,int echo) {
    (void)json;(void)n;(void)echo;
    ((State*)ud)->outputs++;
}
static int check(const char *json,size_t length,size_t calls,size_t outputs) {
    State s={.json=json,.n=length};
    mt_edge_host host={.userdata=&s,.play=play,.output=observed};
    int status=mt_run_edge(&host);
    return status!=1||s.calls!=calls||s.outputs!=outputs||!host.error[0];
}
int main(void) {
    const char *unicode="{\"result\":\"\\u00a0OK\\u2002\"}";
    if(check(unicode,strlen(unicode),10001,10000)) return 1;
    const char *invalid[]={"{}","[]","{\"a\":1,\"a\":2}","{\"a\":1e999}","{\"result\":\"O K\"}",
                           "{\"x\":\"\\ud800\"}","{\"x\":\"\xff\"}","{\"x\":0}tail"};
    for(size_t i=0;i<sizeof(invalid)/sizeof(*invalid);i++)
        if(check(invalid[i],strlen(invalid[i]),1,0)) return 2;
    char deep[128]="{\"x\":";
    for(int i=0;i<33;i++) strcat(deep,"[");
    strcat(deep,"0");
    for(int i=0;i<33;i++) strcat(deep,"]");
    strcat(deep,"}");
    if(check(deep,strlen(deep),1,0)) return 3;
    char *large=malloc(LIMIT+2); if(!large) return 4;
    memset(large,'a',LIMIT+2); memcpy(large,"{\"x\":\"",6);
    large[LIMIT-2]='"'; large[LIMIT-1]='}';
    int bad=check(large,LIMIT,2,1);
    large[LIMIT-2]='a';large[LIMIT-1]='"';large[LIMIT]='}';
    bad|=check(large,LIMIT+1,1,0);
    free(large);
    return bad?5:0;
}
''')
    executable = tmp_path / "limits"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O1", *sanitizer_flags(),
                    *sorted(tmp_path.glob("*.c")), obj, "-lm", "-o", executable], check=True)
    subprocess.run([executable], timeout=40, check=True)


def receipt_hal(typed):
    """Overwrite the HAL's borrowed buffers after the first output callback."""
    source = HAL.replace("char receipt[400];", "char receipt[400]; mt_edge_param fields[3], box[3]; mt_edge_value items[2];")
    start = source.index("    mt_edge_value selected;")
    end = source.index("    return 0;", start)
    if typed:
        make = r'''
    state->items[0]=(mt_edge_value){.tag=MT_EDGE_INT,.signed_integer=10};
    state->items[1]=(mt_edge_value){.tag=MT_EDGE_UINT,.unsigned_integer=20};
    state->box[0]=(mt_edge_param){.name="index",.name_size=5,.value={.tag=MT_EDGE_INT,.signed_integer=1}};
    state->box[1]=(mt_edge_param){.name="label",.name_size=5,.value={.tag=MT_EDGE_TEXT,.text="done",.size=4}};
    state->box[2]=(mt_edge_param){.name="items",.name_size=5,.value={.tag=MT_EDGE_ARRAY,.size=2,.elements=state->items}};
    state->fields[0]=(mt_edge_param){.name="v",.name_size=1,.value={.tag=MT_EDGE_NUM,.number=value}};
    state->fields[1]=(mt_edge_param){.name="box",.name_size=3,.value={.tag=MT_EDGE_OBJECT,.size=3,.members=state->box}};
    state->fields[2]=(mt_edge_param){.name="driver",.name_size=6,.value={.tag=MT_EDGE_TEXT,.size=strlen(device),.text=device}};
    r->json=NULL;r->fields=state->fields;r->count=3;
'''
    else:
        make = ""
    source = source[:start] + make + source[end:]
    return source.replace("(void)user;printf", "Recorder *state=user;printf").replace(
        "fwrite(text,1,size,stdout);putchar('\\n');",
        "fwrite(text,1,size,stdout);putchar('\\n'); memset(state->receipt,'?',sizeof(state->receipt)); "
        "memset(state->fields,0,sizeof(state->fields));")


@pytest.mark.parametrize("typed", [False, True], ids=["wire", "fields"])
def test_borrowed_receipts_reflex_and_echo(tmp_path, typed):
    source = """@Reflex(read)
a.p a.echo;
$(n) ?;
@
@Parallel
@Action
read.n read.c read.echo;
1 $one=box.items ?;
@
@Action
read.n read.c;
8 $two=box.label;
@
@
@Action
a.q b.q;
$(one) $(two);
@
"""
    exe = build(tmp_path, source, host=receipt_hal(typed))
    assert run(exe) == reference(source)
    assert run(exe, stop=1) == reference(source, stop=1)


@pytest.mark.parametrize("flags", [("-DMT_RECEIPT_KEY_SLOTS=16",), ("-DMT_RECEIPT_LAZY_KEYS",)])
def test_wide_streaming_key_index_modes(tmp_path, flags):
    keys = {f"k{i}": {"a": [1, 2], "punct": '",{}'} for i in range(240)}
    wire = json.dumps(keys, separators=(",", ":"))
    duplicate = wire[:-1] + r',"k\u0031\u0037":1}'
    c = r'''
#include "mt_json.h"
#include <stdio.h>
#include <string.h>
int main(int argc,char **argv) {
    int ok=0;size_t size=0;
    if(argc!=3 || !mj_validate_receipt(argv[1],strlen(argv[1]),&ok,&size) || !ok || size!=strlen(argv[1])) return 1;
    return mj_validate_receipt(argv[2],strlen(argv[2]),&ok,&size) ? 2 : 0;
}
'''
    from pathlib import Path
    runtime = Path(__file__).resolve().parents[1] / "pymybot" / "compiler" / "c_runtime"
    src = tmp_path / "check.c"
    src.write_text(c)
    exe = tmp_path / "check"
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", *flags, *sanitizer_flags(),
                    "-I", runtime, src, runtime / "mt_json.c", "-lm", "-o", exe], check=True)
    subprocess.run([exe, wire, duplicate], timeout=10, check=True)


def test_validated_receipt_envelope_invalidation(tmp_path):
    hal = r'''
#include "mybot_rt.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct { char **packets; size_t calls; } State;
static int32_t play(void *ud,const char *d,size_t n,const mt_edge_param *p,mt_receipt *r) {
    (void)d;(void)n;(void)p;
    State *s=ud; r->json=s->packets[s->calls++];r->size=strlen(r->json);
    return 0;
}
static void output(void *ud,const char *text,size_t n,int echo) {
    (void)ud;(void)echo;fwrite(text,1,n,stdout);putchar('\n');
}
int main(int argc,char **argv) {
    if(argc!=3) return 4;
    State s={.packets=argv+1};mt_edge_host h={.userdata=&s,.play=play,.output=output};
    return mt_run_edge(&h);
}
'''
    exe = build(tmp_path, "@Action\na.x;\n1;\n2;\n@\n", host=hal)
    first = b'{"a":"valid","value":37,"result":"OK"}'
    for new, expected in [(b'0', b'0'), (b'-17', b'-17'), (b'-0', b'0'), (b'1e2', b'100.0'),
                          (b'1.23000', b'1.23'), (b'null', b'null'),
                          (b'00', None), (b'-01', None), (b'-', None), (b'+2', None),
                          (b'3e555', None), (b'3x', None), (b'7,"value":0', None)]:
        result = subprocess.run([exe, first, first.replace(b'37', new)], capture_output=True, timeout=5)
        assert result.returncode == (1 if expected is None else 0), result.stderr
        assert result.stdout.splitlines() == [first] + ([] if expected is None else [first.replace(b'37', expected)])
    for bad in [first.replace(b'valid', b'val\xffd'), first.replace(b'OK', b'NO'), first[:-1], first + b'?']:
        result = subprocess.run([exe, first, bad], capture_output=True, timeout=5)
        assert result.returncode == 1 and result.stdout.splitlines() == [first]


def test_typed_validation_and_exact_budget(tmp_path):
    hal = r'''
#include "mybot_rt.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct {int mode; size_t calls,outputs;mt_edge_param fields[2];} State;
static int32_t play(void *ud,const char *d,size_t n,const mt_edge_param *p,mt_receipt *r) {
    (void)d;(void)n;(void)p;
    State *s=ud;++s->calls;
    s->fields[0]=(mt_edge_param){.name="val",.name_size=3,.value={.tag=MT_EDGE_UINT,.unsigned_integer=UINT64_MAX}};
    s->fields[1]=(mt_edge_param){.name="result",.name_size=6,.value={.tag=MT_EDGE_TEXT,.text="OK",.size=2}};
    r->fields=s->fields;r->count=2;
    switch(s->mode) {
        case 0: { mt_edge_value selected;
                  if(mt_receipt_get(r,"result",&selected)||selected.tag!=MT_EDGE_TEXT||
                     selected.size!=2||memcmp(selected.text,"OK",2)) return 1;
                  break; }
        case 1: s->fields[1].value.text="NO";break;
        case 2: s->fields[1]=s->fields[0];break;
        case 3: s->fields[0].value=(mt_edge_value){.tag=MT_EDGE_NUM,.number=NAN};break;
        case 4: s->fields[0].value=(mt_edge_value){.tag=MT_EDGE_ARRAY,.size=1,.elements=&s->fields[0].value};break;
        case 5: s->fields[0].value=(mt_edge_value){.tag=MT_EDGE_TEXT,.text="\xff",.size=1};break;
    }
    return 0;
}
static void observe(void *ud,const char *json,size_t n,int echo) {
    State *s=ud;(void)echo;s->outputs++;
    fwrite(json,1,n,stdout);putchar('\n');
}
int main(void) {
    for(int mode=0;mode<6;mode++) {
        State s={.mode=mode};mt_edge_host h={.userdata=&s,.play=play,.output=observe};
        int result=mt_run_edge(&h);
        if(result!=(mode?1:0)||s.calls!=1||s.outputs!=(mode?0u:1u)) return 1;
    }
    return 0;
}
'''
    exe = build(tmp_path, "@Action\na.x;\n1;\n@\n", host=hal)
    result = subprocess.run([exe], capture_output=True, check=True, timeout=5)
    assert result.stdout == b'{"val":18446744073709551615,"result":"OK"}\n'


def graph_block(name, spec):
    return f"@{name}\n{json.dumps(spec)}\n@\n"


def graph_source(algebra, method, *, trace=True, name="network", **extra):
    ids = ("r", "u", "v")
    nodes = [{"id": key, **({"phase_deg": i * 120} if algebra == "complex" else
                            {"frame": [int(i == j) for j in range(4)]})}
             for i, key in enumerate(ids)]
    edges = [{"from": a, "to": b, "weight": 1} for a, b in ("ur", "ru", "vu", "rv")]
    return graph_block(f"GainGraph({name})", {
        "algebra": algebra, "root": "r", "method": method, "trace": trace, "nodes": nodes,
        "edges": edges, "preset": "retained_half", **extra,
    })


def graph_replay(tmp_path, source):
    """Every graph action runs locally. A HAL callback would appear in the trace."""
    from pymybot.compiler.backend import prepare

    def compare(actual, expected):
        if isinstance(expected, dict):
            assert actual.keys() == expected.keys()
            for k, value in expected.items():
                compare(actual[k], value)
        elif isinstance(expected, list):
            assert len(actual) == len(expected)
            for a, b in zip(actual, expected):
                compare(a, b)
        elif isinstance(expected, float):
            assert actual == pytest.approx(expected, abs=1e-10, rel=0)
        else:
            assert type(actual) is type(expected) and actual == expected

    calls, receipts, echoes, status = reference(source)
    assert not calls and not status and receipts
    runner = ActionRunner(Registry(), Budget())
    artifact = prepare(source, {}, tmp_path, opt=2)
    runner.declare_scalars(artifact.matrices)
    stream = StringIO()
    with redirect_stdout(stream):
        compare(artifact.run(runner), receipts)
    compare([json.loads(line) for line in stream.getvalue().splitlines()], echoes)
    exe = build(tmp_path, source, flags=("-O2",))
    calls, outputs, emitted, code = run(exe)
    assert not calls and code == 0
    compare(outputs, receipts)
    compare(emitted, echoes)
    # Cancellation inside a packet history or a prediction must unwind the
    # same prefix as cancellation at an ordinary action checkpoint.
    for index in (28, 43, 70, 92, 185, 310):
        actual = run(exe, checkpoint=index)
        expected = reference(source, checkpoint=index)
        compare(list(actual), list(expected))
    return outputs


def test_edge_complex_phase_formation_and_lti(tmp_path):
    data = {"obs": {"r": [2, 1], "u": [-2, 1], "v": [0.1, 1.2]}, "pose": [3, -4, -3.13],
            "states": [], "root": [], "linear": [[[1, 2], -2], [[3, 1], 0], [-2, 0.5]]}
    control = {"dt": 0.02, "max_age_ticks": 5, "graph": "network", "trace": True}
    source = (
        graph_source("complex", "unit_phase") + graph_source("complex", "linear", name="raw")
        + graph_block("GraphControl(formation)", {
            **control, "mode": "planar_formation", "kp_pos": 1.3, "kp_yaw": 1.2,
            "max_speed": 0.6, "max_yaw_rate": 0.2, "radius": 2, "target": [1, -1],
        })
        + graph_block("GraphControl(lti)", {
            **control, "mode": "lti_consensus", "A": [[1, 0.1], [0, 1]],
            "B": [[0], [0.1]], "K": [[0.2, -0.3]],
        }) + graph_block("Struct(data)", data)
        + """@Action
network.obs network.a network.b raw.obs;
$(data.obs) $data.states=states $data.root=root $(data.obs);
@
@Action
formation.states formation.node formation.pose;
$(data.states) 2 $(data.pose);
@
@Action
formation.root formation.node formation.pose lti.states;
$(data.root) 1 $(data.pose) $(data.linear);
@
""")
    outputs = graph_replay(tmp_path, source)
    assert len(outputs) == 5 and outputs[2]["saturated"] and outputs[-1]["max_norm"] > 0


def test_edge_planar_saturation_at_one_ulp_boundary(tmp_path):
    # For (0.04, 0.49), CPython and glibc hypot disagree by one ulp on
    # x86-64. Test the observable decision, including either side of equality.
    source = graph_block("GraphControl(move)", {
        "mode": "planar_formation", "dt": 0.02, "max_age_ticks": 1, "kp_pos": 1,
        "kp_yaw": 0, "max_speed": 0.49162994213127414, "max_yaw_rate": 1, "trace": True,
    }) + """@Struct(d)
{"pose":[0,0,0],"goals":[[0.04,0.48999999999999994],[0.04,0.49],[0.04,0.49000000000000005]]}
@
@Action
move.pose move.root;
$(d.pose) $(d.goals[0]);
- $(d.goals[1]);
- $(d.goals[2]);
@
"""
    outputs = graph_replay(tmp_path, source)
    assert [o["saturated"] for o in outputs] == [False, False, True]


def test_edge_zyx_pole_at_one_ulp_boundary(tmp_path):
    # The first column has norm 1e-12 in XY by the shared binary64 rule.
    # Taking the nonsingular branch for this sample reverses the pitch torque.
    source = graph_block("GraphControl(wrist)", {
        "mode": "attitude_force", "dt": 0.02, "max_age_ticks": 1, "predict": False,
        "kinematics": "zyx_hinge", "attitude_kp": 1, "rate_kd": 0, "torque_limit": 3, "trace": True,
    }) + """@Struct(d)
{"q":[0.7071067811862776,0,0.7071067811868175,4.56561953837755e-13],"goal":[1,0,0,0]}
@
@Action
wrist.q wrist.q_d;
$(d.q) $(d.goal);
@
"""
    outputs = graph_replay(tmp_path, source)
    assert outputs[0]["t1"] == pytest.approx(-1.5707963267956602, abs=1e-10, rel=0)


def test_edge_quaternion_packets_and_rate_prediction(tmp_path):
    data = {
        "obs": [[1, 0, 0, 0], [0, -0.8, -0.6, 0], [0, 0, 0.6, 0.8]],
        "nonacute": [[1, 0, 0, 0], [0, -1, 0, 0], [0, 0, 1, 0]],
        "packets": {"latency_slots": [[1, 2, 1, 3]] * 12,
                    "dropped": [[True, False, False, True], [False] * 4] * 6},
        "selected": [[t, t-1, t, t] for t in range(12)],
        "q": [], "goal": [0.5, -0.5, 0.5, -0.5], "rate": [0.1, 0.2, -0.3], "phase": "polish",
        "updates": [{"q": [0, 1, 0, 0], "source_tick": 1}, {"q": [1, 0, 0, 0], "source_tick": 0}],
    }
    source = (graph_source("quaternion", "aligned", trace=False)
              + graph_source("quaternion", "markley", name="moment", preset="maximin_4link")
              + graph_block("Struct(data)", data))
    for name, kinematics in (("hinge", "zyx_hinge"), ("body", "so3_body")):
        source += graph_block(f"GraphControl({name})", {
            "graph": "network", "mode": "attitude_force", "dt": 0.02, "max_age_ticks": 2,
            "kinematics": kinematics, "attitude_kp": 5, "rate_kd": 0.32, "torque_limit": 3,
            "predict": True, "trace": True, "force_loop": {
                "target_n": 12, "ki": 0.002, "offset_limit_m": 0.002, "active_phase": "polish",
            },
        })
    source += """@Alias
name alias;
method network;
@
@Action
$(method).obs $(method).packets $(method).capture $(method).echo;
$(data.obs) $(data.packets) $data.q=q ?;
@
@Action
network.obs network.in_world network.echo moment.obs moment.packets;
$(data.nonacute) 1 ? $(data.obs) $(data.selected);
@
"""
    for name in ("hinge", "body"):
        source += f"""@Action
{name}.q {name}.q_d {name}.source_tick {name}.rate {name}.rate_d {name}.force_n {name}.phase;
$(data.q) $(data.goal) 0 $(data.rate) $(data.rate) 14 $(data.phase);
- - - - - 100 -;
- - - - - 12 -;
@
@Action
{name}.packets {name}.q_d {name}.rate;
$(data.updates) $(data.goal) $(data.rate);
@
"""
    outputs = graph_replay(tmp_path, source)
    assert len(outputs) == 11 and outputs[2]["eig_gap"] > 1e-9
    assert outputs[-1]["source_tick"] == 1 and outputs[-1]["age_ticks"] == 2


def test_edge_silent_graph_reflex_parallel_and_unwind(tmp_path):
    source = graph_source("complex", "linear", trace=False) + """@Struct(d)
{"obs":[[1,0],[1,1],[0,1]],"bad":[[0,0]],"o":[]}
@
@Reflex(silent)
network.obs;
$(d.obs);
@
@Action
silent.c;
$d.o=states;
@
@Parallel
@Action
network.obs network.echo;
$(d.o) ?;
- -;
@
@Action
network.obs network.echo;
$(d.obs) ?;
@
@
@Action
network.obs network.echo;
$(d.obs) ?;
@
"""
    outputs = graph_replay(tmp_path, source)
    assert [v["frame"] for v in outputs] == [1, 1, 2, 3]
    failure = source.replace("$(d.obs) ?;", "$(d.bad) ?;", 1)
    # A failed graph call must discard suspended branches and all run state.
    expected = reference(failure)
    assert expected[-1] == 1
    assert run(build(tmp_path, failure, flags=("-O2",))) == expected


def test_edge_graph_readout_and_packet_guards(tmp_path):
    # One ELF, with each malformed row selected by a numeric host binding.
    source = (graph_source("complex", "unit_phase")
              + graph_source("quaternion", "markley", name="moment", rounds=1)
              + graph_block("GraphControl(wrist)", {
                  "mode": "attitude_force", "dt": 0.02, "max_age_ticks": 2, "predict": True,
                  "kinematics": "zyx_hinge", "attitude_kp": 5, "rate_kd": 0.32, "torque_limit": 3,
              }) + """@Vars
name value;
N 1;
@
@Struct(d)
{"q":[1,0,0,0],"zero":[[0,0],[0,0],[0,0]],"orthogonal":[[1,0,0,0],[0,1,0,0],[0,0,1,0]],
"bad":[{"q":[1,0,0,0]}],"future":[[1,0,0,0]]}
@
@if(N==1)
network.obs;
$(d.zero);
@
@if(N==2)
moment.obs moment.in_world;
$(d.orthogonal) 1;
@
@if(N==3)
moment.obs moment.packets;
$(d.orthogonal) $(d.future);
@
@if(N==4)
wrist.q_d wrist.packets;
$(d.q) $(d.bad);
@
@if(N==5)
wrist.tick wrist.q wrist.source_tick wrist.q_d;
3 $(d.q) 0 $(d.q);
@
@if(N==6)
wrist.tick wrist.q wrist.source_tick wrist.q_d;
2 $(d.q) 0 $(d.q);
@
""")
    host = HAL.replace(".number=2.675", ".number=atoi(argv[3])")
    exe = build(tmp_path, source, host=host, flags=("-O2",))
    for case in range(1, 7):
        expected = reference(source.replace("N 1;", f"N {case};"))
        assert expected == ([], [], [], 1)
        assert run(exe, bindings=case) == expected


def test_text_plus_preserves_operand_order_and_scalar_spelling(tmp_path):
    source = '''@Struct(s)
{"flag":false,"digits":"03"}
@
@Action
a.left a.right a.combo a.sum;
$(true+"!") $("off="+s.flag) $(s.digits+1+true) $(1+2+"kg");
$((1<2)+"!") $("off="+false) $("temp="+-0x0) $("bar="+(1/3));
@
'''
    expected = reference(source)
    assert expected[0] == [
        ("a", [("left", "true!"), ("right", "off=false"), ("combo", "031true"), ("sum", "3kg")]),
        ("a", [("left", "true!"), ("right", "off=false"), ("combo", "temp=-0"),
               ("sum", "bar=0.333333333333333")]),
    ]
    assert run(build(tmp_path, source)) == expected
