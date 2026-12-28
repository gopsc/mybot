"""Graph declarations use the ordinary front end, row scheduler and capture semantics."""
import json

import pytest

from pymybot.actions import ActionRunner
from pymybot.compiler.ast import Document, parse_source
from pymybot.compiler.backend import prepare
from pymybot.compiler.canonical import freeze_matrices
from pymybot.compiler.cir import lower
from pymybot.compiler.sema import check_matrices
from pymybot.errors import ScriptError
from pymybot.hardware import Budget, Registry
from pymybot.include import expand_includes
from pymybot.matrix import parse_matrices
from pymybot.robot import Robot
from pymybot.sql import load_structure

GRAPH = {
    "algebra": "complex", "root": "a",
    "nodes": [{"id": "a", "phase_deg": 0, "self_weight": 0.5},
              {"id": "b", "phase_deg": 180, "self_weight": 0.5}],
    "edges": [{"from": "a", "to": "b", "weight": 1}, {"from": "b", "to": "a", "weight": 1}],
}
PLANAR = {"mode": "planar_formation", "graph": "g", "dt": 0.02, "max_age_ticks": 1,
          "kp_pos": 2, "kp_yaw": 1, "max_speed": 0.5, "max_yaw_rate": 2, "trace": True}


def block(name="GainGraph(g)", value=GRAPH):
    return f"@{name}\n{json.dumps(value, ensure_ascii=False)}\n@\n"


OBS = block("Struct(obs)", {"a": [1, 0], "b": [-1, 0]})
CALL = "@Action\ng.obs g.save;\n$(obs) $x=re;\n@\n"


@pytest.fixture(params=["interpreter", "llvm"])
def run(request, tmp_path):
    native = request.param == "llvm"
    if native:
        pytest.importorskip("llvmlite.binding")

    def execute(source, registry=None, runner=None):
        registry = Registry() if registry is None else registry
        runner = runner or ActionRunner(registry, Budget())
        compiled = prepare(source, {}, tmp_path) if native else None
        matrices = compiled.matrices if native else parse_matrices(source)
        runner.declare_scalars(matrices)
        outputs = compiled.run(runner) if native else runner.run(matrices)
        return outputs, registry
    return execute


def test_ast_span_crlf_and_descriptors():
    spec = {**GRAPH, "nodes": [dict(GRAPH["nodes"][0], id="甲#;@")], "root": "甲#;@", "edges": []}
    spec["nodes"][0]["self_weight"] = 1
    source = (block("GraphControl(c)", PLANAR) + block(value=spec) + OBS + CALL).replace("\n", "\r\n")
    doc = parse_source(source)
    matrices = doc.to_matrices()
    check_matrices(matrices)
    for token in [b.json for b in doc.blocks[:2]]:
        assert source.encode()[token.span.start:token.span.end].decode() == token.text
    assert Document.from_matrices(matrices).to_matrices() == parse_matrices(freeze_matrices(matrices)) == matrices
    program = lower(matrices)
    for data in (program.serialized, program.edge_schema):
        decoded = json.loads(data)
        assert decoded["gain_graphs"]["g"] == spec
        assert decoded["graph_controls"]["c"] == PLANAR
        assert decoded["graph_analysis"]["g"]["P"] == [[1]]
    assert program.digest != lower(parse_matrices(source.replace("0.02", "0.04"))).digest


@pytest.mark.parametrize("payload", ['{"v":1,"v":2}', '{"v":NaN}', '{"v":1e400}', "["*34 + "0" + "]"*34])
@pytest.mark.parametrize("kind", ["GainGraph", "GraphControl"])
def test_raw_json_guards(payload, kind):
    with pytest.raises(ScriptError):
        parse_matrices(f"@{kind}(g)\n{payload}\n@\n")


@pytest.mark.parametrize("source,reason", [
    ("@if(1==1)\n" + block() + "@\n", "top level"),
    (block()*2, "Duplicate"),
    ("@Reflex(g)\n@\n" + block(), "Duplicate"),
    (block() + block("GraphControl(g)", PLANAR), "Duplicate"),
    (block("GraphControl(c)", PLANAR), "Unknown GainGraph"),
    (block() + block("GraphControl(c)", {"mode": "attitude_force", "graph": "g", "dt": 1,
                                        "kinematics": "zyx_hinge", "max_age_ticks": 2, "attitude_kp": 0,
                                        "rate_kd": 0, "predict": False, "torque_limit": 1}), "quaternion"),
    (block(value={**GRAPH, "nodes": [dict(node, self_weight=0) for node in GRAPH["nodes"]]}), "Periodic"),
    (block(value={**GRAPH, "edges": [dict(GRAPH["edges"][0], gain=[1, 0]), GRAPH["edges"][1]]}), "Unbalanced"),
    (block() + "@Action\ng.bad; 1;\n@\n", "Unknown parameter"),
])
def test_static_rejections(source, reason):
    with pytest.raises(ScriptError, match=reason):
        check_matrices(parse_matrices(source + OBS + CALL))


def test_protected_names():
    for table in ("Probe", "Daemon"):
        tables = load_structure(f"CREATE TABLE {table}(name String); INSERT INTO {table}(name) VALUES ('g');")
        with pytest.raises(ScriptError, match="shadow"):
            check_matrices(parse_matrices(block()+OBS+CALL), tables)
    registry = Registry()
    registry.flow_refs.add("g")
    with pytest.raises(ScriptError, match="flow reference"):
        ActionRunner(registry, Budget()).run(parse_matrices(block()+OBS+CALL))


def test_file_directives(tmp_path):
    (tmp_path / "lib.mt").write_text(block())
    for directive in ("Merge", "Replay", "Include"):
        matrices = parse_matrices(f"@{directive}\npath; lib.mt;\n@\n"+OBS+CALL)
        if directive == "Include":
            check_matrices(expand_includes(matrices, tmp_path))
        else:
            with pytest.raises(ScriptError, match=directive):
                expand_includes(matrices, tmp_path)


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_sql_imports(tmp_path, backend):
    if backend == "llvm":
        pytest.importorskip("llvmlite.binding")
    (tmp_path / "lib.mt").write_text(block(value={**GRAPH, "trace": True}) + "@Action\nnever.run; 1;\n@\n")
    sql = "INCLUDE 'lib.mt';"
    with Robot(sql, base_dir=tmp_path) as robot:
        assert robot.run(OBS+CALL, backend=backend)[0]["re"] == pytest.approx(1)
        with pytest.raises(ScriptError, match="Duplicate"):
            robot.run(block()+OBS+CALL, backend=backend)


def test_capture_untraced_and_live_echo(run, capsys):
    source = block() + OBS + CALL + "@Action\ng.obs g.frame g.echo; $(obs) $(x+3) ?;\n@"
    outputs, registry = run(source)
    assert len(outputs) == 1 and outputs[0]["frame"] == 4
    assert registry.resolve("x") == 1
    assert json.loads(capsys.readouterr().out) == outputs[0]


def test_only_visible_graph_calls_charge_the_shared_output_budget(run, monkeypatch):
    monkeypatch.setattr("pymybot.actions.MAX_OUTPUTS", 1)
    declarations = block() + block("GainGraph(show)", dict(GRAPH, trace=True)) + OBS
    visible = "@Action\nshow.obs show.save; $(obs) $y=re;\n@\n"
    outputs, registry = run(declarations + CALL * 2 + visible)
    assert registry.resolve("x") == registry.resolve("y") == 1
    assert len(outputs) == 1
    with pytest.raises(ScriptError, match="output budget"):
        run(declarations + visible * 2)


def test_reflex_can_return_hidden_result(run):
    outputs, registry = run(block()+OBS+"@Reflex(read)\n"+CALL+"@\n@Action\nread.out; $answer=re;\n@")
    assert outputs == [] and registry.resolve("answer") == 1 and registry.get("x") is None


def test_dynamic_header_typed_capture_and_control(run):
    source = (block("GraphControl(ctrl)", PLANAR)+block()+OBS+block("Struct(goals)", [])+
              block("Struct(pose)", [0, 0, 0]) + """@Alias
name alias; G g;
@
@Action
$(G).obs $(G).save;
$(obs) $goals=states;
@
@Action
ctrl.pose ctrl.states ctrl.node;
$(pose) $(goals) 0;
- - 1;
@
""")
    outputs, _ = run(source)
    assert [r["vx"] for r in outputs] == pytest.approx([0.5, -0.5])
    assert all(r["saturated"] for r in outputs)


def test_branch_state_commits_on_completion(run):
    traced = block(value={**GRAPH, "trace": True})
    action = "@Action\ng.obs; $(obs);\n@\n"
    longer = "@Action\ng.obs; $(obs); -; -;\n@\n"
    outputs, _ = run(traced+OBS+action+"@Parallel\n"+longer+action+"@\n"+action)
    assert [r["frame"] for r in outputs] == [0, 1, 1, 2, 3, 4]


def test_atomic_failure_and_run_reset(run):
    registry = Registry()
    runner = ActionRunner(registry, Budget())
    source = block(value={**GRAPH, "trace": True})+OBS+CALL
    with registry.session(), pytest.raises(ScriptError):
        run(source+"@Action\ng.obs g.save; $(obs) $bad=absent;\n@", registry, runner)
    with registry.session():
        outputs, _ = run(source, registry, runner)
        assert outputs[0]["frame"] == 0


def test_failed_readout_stops_dispatch(run):
    source = block(value={**GRAPH, "method": "unit_phase", "nodes": [
        dict(node, signature=signature) for node, signature in
        zip(({"id": "a", "self_weight": 0.5}, {"id": "b", "self_weight": 0.5}), ([1, 0], [-1, 0]))]})
    with pytest.raises(ScriptError, match="ERR"):
        run(source + block("Struct(obs)", [[1, 0], [1, 0]]) + CALL)


@pytest.mark.parametrize("body", ["g.frame; 1;", "g.obs; 1;", "g.obs g.frame; - 1;", "g.out; $x=re;"])
def test_missing_or_untyped_observations(body):
    with pytest.raises(ScriptError, match="requires"):
        check_matrices(parse_matrices(block() + f"@Action\n{body}\n@"))


def test_skip_inactive_graph_in_phase_gap():
    check_matrices(parse_matrices(block()+OBS+"@Action\ng.obs b.other; - 1; $(obs) -; - 2;\n@"))


@pytest.mark.parametrize("lang", ["", ".zh-CN"])
def test_documented_control_example(run, lang):
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "docs" / f"mt-formal-spec{lang}.md"
    source = path.read_text(encoding="utf-8").split("## 7. ")[1].split("```mt\n")[1].split("```")[0]
    check_matrices(parse_matrices(source))
    outputs, registry = run(source)
    assert registry.resolve("sample")["goals"] == [[1.5, 0], [-1.5, 0]]
    assert len(outputs) == 1 and outputs[0]["vx"] == pytest.approx(0.4)
