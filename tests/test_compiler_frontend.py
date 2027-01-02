"""Check the formal parser, source positions, static judgments and freeze bridge."""
from __future__ import annotations

import pytest

from pymybot.compiler.ast import Document, parse_source
from pymybot.compiler.canonical import freeze_matrices
from pymybot.compiler.sema import check_matrices
from pymybot.errors import ScriptError
from pymybot.expr import Expression
from pymybot.matrix import Matrix, parse_matrices


def test_original_utf8_spans_crlf_and_implicit_action():
    source = ('# Ω\r\n@Struct(st)\r\n{"name":"δ", "values":[0]}\r\n@\r\n'
              '@if(st.name=="δ")\r\ndev.a dev.b;\r\n$(st.values[0]+2) $st.values[0]=reading;\r\n@')
    tree = parse_source(source)
    encoded = source.encode()

    def actual(node):
        return encoded[node.span.start:node.span.end].decode()

    struct, guard = tree.blocks
    assert actual(struct.json).strip() == '{"name":"δ", "values":[0]}'
    assert actual(guard.header) == '@if(st.name=="δ")'
    assert actual(guard.header.expressions[0]) == 'st.name=="δ"'
    implicit, = guard.children
    assert implicit.header is None
    expr, capture = implicit.rows[1]
    assert (expr.kind, capture.kind) == ("expression", "capture")
    assert (expr.span.line, expr.span.column, expr.span.end_column) == (7, 1, 18)
    plus, = expr.expressions
    assert actual(plus) == "st.values[0]+2"
    assert plus.result_types == {"number", "text"}
    index, two = plus.children
    assert (index.kind, actual(index), actual(two)) == ("index", "st.values[0]", "2")
    field, zero = index.children
    assert actual(field) == "st.values"
    assert actual(field.children[0]) == "st" and actual(zero) == "0"
    assert actual(capture.expressions[0]) == "st.values[0]"
    assert tree.to_matrices() == parse_matrices(source)
    assert Document.from_matrices(tree.to_matrices()).to_matrices() == tree.to_matrices()


def test_classifies_cells_and_header_expressions():
    text = ('@Alias\nname alias;\nmsg "hello Ω";\n@\n'
            '@Action\n$("dev").$(msg); 0x1.8p2; -4e+2; -; ?;\n@')
    alias, action = parse_source(text).blocks
    assert alias.rows[1][1].kind == "quoted"
    assert [row[0].kind for row in action.rows] == ["column", "hex", "decimal", "inherit", "echo"]
    assert [e.value for e in action.rows[0][0].expressions] == ["dev", "msg"]


def test_grouped_expression_spans_and_comparison_hierarchy():
    text = ('# Ω\r\n@if(a < b == c > d &&\r\n true) # comment\r\n'
            '$("d" + 1).$(");#\\"" + 2) d.y;\r\n$( 0x1.8p+2 ) $(0x1 +\r\n 2);\r\n@\r\n')
    guard, = parse_source(text).blocks
    eq, flag = guard.header.expressions[0].children
    assert (eq.kind, eq.children[0].kind, eq.children[1].kind) == ("==", "<", ">")
    assert flag.value is True and flag.result_types == {"boolean"}
    assert (flag.span.line, flag.span.column) == (3, 2)
    action, = guard.children
    first, second = action.rows[1]
    hex_number, = first.expressions
    assert hex_number.value == 6.0
    assert text.encode()[hex_number.span.start:hex_number.span.end] == b"0x1.8p+2"
    assert second.span.end_line == 6
    assert tuple(e.kind for e in action.rows[0][0].expressions) == ("+", "+")
    assert parse_matrices(freeze_matrices(parse_matrices(text))) == parse_matrices(text)
    with pytest.raises(ScriptError, match="Line 3: unterminated quoted string"):
        parse_source('@Action\nd.p; $(1 +\n "missing);\n@')


@pytest.mark.parametrize("source", [
    "@Vars\nname value; true 1;\n@\n@Action\n@",
    "@Alias\nname alias; false hi;\n@\n@Action\n@",
    "@Struct(true)\n{}\n@\n@Action\n@",
    "@Action\nd.x; $false=value;\n@",
    "@Reflex(step)\n@\n@Action\nstep.true; 1;\n@",
])
def test_boolean_keywords_cannot_be_rebound(source):
    with pytest.raises(ScriptError, match="reserved boolean literal"):
        check_matrices(parse_matrices(source))


def test_freezing_rejects_unexpanded_replay_directive():
    from pymybot.security import SecurityError
    with pytest.raises(SecurityError, match="Unexpanded file directive"):
        freeze_matrices(parse_matrices("@Replay\npath;\na.mt;\n@\n"))


def test_freezing_replayed_declarations_keeps_scope_wrapper(tmp_path):
    from pymybot.include import expand_includes
    (tmp_path / "part.mt").write_text(
        "@Vars\nname value; x 1;\n@\n@Action\nd.p; $(x);\n@\n", encoding="utf-8")
    matrices = expand_includes(parse_matrices("@Replay\npath;\npart.mt;\n@\n"), tmp_path)
    frozen = freeze_matrices(matrices)
    assert parse_matrices(frozen) == matrices


@pytest.mark.parametrize("source", ["garbage", "@Action\n@\n1;", ";@Action\n@"])
def test_rejects_stray_tokens(source):
    with pytest.raises(ScriptError, match="outside an @ block"):
        parse_source(source)


@pytest.mark.parametrize("branches", ["dev.x; 0;\n@Action\n@\n", "@Action\n@\ndev.x; 0;\n"])
def test_rejects_raw_parallel_rows_before_and_after_child(branches):
    with pytest.raises(ScriptError, match="child blocks"):
        parse_source("@Parallel\n" + branches + "@\n")


def test_freezing_deep_implicit_actions_preserves_depth():
    text = "@if(1<2)\n" * 32 + "d.x;1;\n" + "@\n" * 32
    assert freeze_matrices(parse_matrices(text)) == "@if(1<2)\n" * 32 + "d.x;\n1;\n" + "@\n" * 32


@pytest.mark.parametrize(("source", "message"), [
    ("@Alias\nname alias;\na A;\n@", "executable"),
    ("@if(1)\n@", "boolean"),
    ('@Action\nd.p; $(1=="x");\n@', "operand types"),
    ("@Reflex(unused)\nd.p; $(false&&1);\n@\n@Action\n@", "operand types"),
    ("@Vars\nname value unused; n 1 2;\n@\n@Action\n@", "header"),
    ("@Vars\nname value round; n 1 -1;\n@\n@Action\n@", "0 to 15"),
    ('@Alias\nname alias; dev emitter;\n@\n@Action\ndev.x; 1;\n@', "Scalar"),
    ('@Struct(s)\n{"x":null}\n@\n@Action\nd.x; $(s.x);\n@', "Action parameter"),
    ('@Struct(s)\n{"x":[]}\n@\n@Action\nd.x; $(s.x[1]);\n@', "out of bounds"),
    ("@Action\nd.x; $(0x1p);\n@", "trailing input"),
    ("@Action\nd.x; $(true);\n@", "Action parameter"),
    ("@Vars\nname value; x $(false);\n@\n@Action\n@", "@Vars expression"),
    ("@Action\nd.x; $x=y..a;\n@", "expected"),
])
def test_check_rejects_static_errors_even_in_unused_definitions(source, message):
    with pytest.raises(ScriptError, match=message):
        check_matrices(parse_matrices(source))


@pytest.mark.parametrize("source", ['+"abc"', '--"abc"', "!!1"])
def test_compatibility_and_strict_unary_types(source):
    text = f"@Action\nd.x; $({source});\n@"
    check_matrices(parse_matrices(text), compat=True)
    with pytest.raises(ScriptError, match="operand types"):
        check_matrices(parse_matrices(text))


def test_expression_limits_and_ordered_unary():
    for source in ("+" * 513 + "1", "x" + ".x" * 129):
        with pytest.raises(ScriptError):
            Expression(source, compat=False)
    assert Expression("-(-+1)", compat=False).evaluate(None) == 1
    assert Expression("0" + "+1" * 512, compat=False).evaluate(None) == 512


def test_check_uses_declarations_bindings_and_schema_without_drivers():
    tables = {"Monitor": Matrix("Monitor", [["name", "port"], ["sensor", "local"]])}
    def check(header, raw, prefix="", bindings=None):
        check_matrices(parse_matrices(prefix + f"@Action\n{header}; {raw};\n@"), tables, bindings)

    check("$(device).x", "$(2+3)", bindings={"device": "sensor"})
    check("sensor.port", "?", bindings={"device": "sensor"})
    check("sensor.result", "$v=reading")
    with pytest.raises(ScriptError, match="reserved"):
        check("sensor.port", "-")
    with pytest.raises(ScriptError, match="not a registered device"):
        check("Act.x", "0")
    with pytest.raises(ScriptError, match="not a registered device"):
        check('$("abs"+"ent").x', "0")
    with pytest.raises(ScriptError, match="reserved"):
        check('sensor.$("mo"+"de")', "0")
    with pytest.raises(ScriptError, match="protected"):
        check("sensor.capture", "$sensor=v")
    with pytest.raises(ScriptError, match="not defined"):
        check("sensor.x", "$(absent)")
    with pytest.raises(ScriptError, match="declared @Struct"):
        check("sensor.capture", "$missing.x=v")
    with pytest.raises(ScriptError, match="duplicates"):
        check('$(a).x sensor.$("x")', "1 2", "@Alias\nname alias; a sensor;\n@\n")
    check("f.arg", '$("a")', "@Reflex(f)\n@Vars\nname value; arg 1;\n@\nsensor.x; $(arg);\n@\n")


def test_concatenation_counts_utf8_bytes_before_join(monkeypatch):
    from pymybot import expr
    monkeypatch.setattr(expr, "MAX_BODY", 6)
    assert Expression('"π"+true').evaluate(None) == "πtrue"
    with pytest.raises(ScriptError, match="Concatenated text"):
        Expression('false+"π"').evaluate(None)


@pytest.mark.parametrize("body", ["true+false", "1+true", "false+0", 'cfg+"x"', '"x"+cfg.items', 'cfg.n+""'])
def test_plus_rejects_nonscalars_and_boolean_arithmetic(body):
    cfg = {"items": [], "n": None}
    with pytest.raises(ScriptError):
        Expression(body).evaluate(lambda name: cfg)
    with pytest.raises(ScriptError, match="operand types"):
        check_matrices(parse_matrices('@Struct(cfg)\n{"items":[],"n":null}\n@\n@Action\nd.p; $(' + body + ');\n@'))
