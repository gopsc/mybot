"""Strict frontend refinements over production decisions, expression trees and CIR."""

from __future__ import annotations

from inspect import signature
from itertools import product
from struct import pack
import sys

import z3 as z

from pymybot import expr, robot
from pymybot.compiler.cir import lower
from pymybot.compiler.expr_ir import lower_values
from pymybot.errors import ScriptError
from pymybot.matrix import parse_matrices

from .model import finite, prove
from .theorems import BOOL, ERR, NULL, NUM


def backend_selection(probe=None):
    # Probe the actual policy for all explicit modes and both availability
    # states. An invalid mode must fail even if native compilation is possible.
    default = signature(robot.Robot.run).parameters["backend"].default
    requested, available = z.Int("backend_request"), z.Bool("llvm_available")
    error, interpreted, compiled = range(3)

    def select(name, ready):
        try:
            selection = (probe or robot._select_backend)(name, ready)
        except ScriptError:
            return error
        return {"llvm": compiled, "interpreter": interpreted}.get(selection, -1)

    modes = (default, "llvm", "auto", "interpreter", "unknown")
    actual = z.IntVal(-1)
    for i, name in enumerate(modes):
        actual = z.If(requested == i, z.If(available, select(name, True), select(name, False)), actual)
    expected = z.If(
        requested <= 1,
        z.If(available, compiled, error),
        z.If(requested == 2, z.If(available, compiled, interpreted), z.If(requested == 3, interpreted, error)),
    )
    yield prove(
        "execution.strict_backend",
        [requested >= 0, requested < len(modes)],
        z.And(default == "llvm", actual == expected),
        "Robot.run default and production backend selection, including unavailable LLVM and explicit auto",
    )


def boolean_literals():
    left, right, is_or = z.Bools("literal rhs is_or")
    observed = []
    for bit, other, disjoin in product((False, True), repeat=3):
        token = "true" if bit else "false"
        literal = expr.Expression(token, compat=False)
        regs = lower_values(token, compat=False).registers
        reads = []
        body = token + ("||" if disjoin else "&&") + "rhs"
        value = expr.Expression(body, compat=False).evaluate(lambda name: reads.append(name) or other)
        observed.append(
            z.Implies(
                z.And(left == bit, right == other, is_or == disjoin),
                z.And(
                    not literal.identifiers,
                    literal.evaluate(lambda _: not bit) is bit,
                    regs == (("BOOL", bit),),
                    regs[0][1] is bit,
                    type(value) is bool,
                    z.If(is_or, z.Or(left, right), z.And(left, right)) == value,
                    z.If(is_or == left, reads == [], reads == ["rhs"]),
                ),
            )
        )
    yield prove(
        "expression.boolean_literals",
        [],
        z.And(*observed),
        "Both Boolean tokens, exact CIR tag/payload, truth tables and short-circuit read traces",
    )


def _compare_graph(registers, inputs):
    # Interpret the CIR emitted for a op b eq c op d. In this grammar fragment
    # ordering requires numbers and equality must combine Boolean results.
    orders = {"LT_F64": z.fpLT, "LE_F64": z.fpLEQ, "GT_F64": z.fpGT, "GE_F64": z.fpGEQ}
    values = []
    for op, *args in registers:
        if op == "READ":
            values.append(inputs[args[0]])
            continue
        if len(args) != 2:
            return None
        a, b = (values[i] for i in args)
        if op in orders and z.is_fp(a) and z.is_fp(b):
            values.append(orders[op](a, b))
        elif op in {"EQ_SAME_TYPE", "NE_SAME_TYPE"} and z.is_bool(a) and z.is_bool(b):
            values.append(a == b if op == "EQ_SAME_TYPE" else a != b)
        else:
            return None
    return values[-1]


def comparator_hierarchy():
    inputs = dict(zip("abcd", z.FPs("a b c d", z.Float64())))
    a, b, c, d = inputs.values()
    ordering = {"<": z.fpLT, "<=": z.fpLEQ, ">": z.fpGT, ">=": z.fpGEQ}
    source, claims = z.String("formula"), []
    for first, eq, last, gap in product(ordering, ("==", "!="), ordering, ("", " ")):
        body = gap.join(("a", first, "b", eq, "c", last, "d"))
        program = lower(parse_matrices(f"@if({body})\n@"), compat=False)
        (guard,) = program.expressions.values()
        result = _compare_graph(guard.registers, inputs)
        equal = ordering[first](a, b) == ordering[last](c, d)
        wanted = equal if eq == "==" else z.Not(equal)
        claims.append(z.Implies(source == body, result == wanted if z.is_bool(result) else False))
    yield prove(
        "expression.comparator_hierarchy",
        [finite(x) for x in inputs.values()],
        z.And(*claims),
        "All 32 mixed guard forms with and without spaces on arbitrary finite binary64 operands",
    )


def _bits(value):
    return z.BitVecVal(int.from_bytes(pack(">d", value), "big"), 64)


def hexadecimal_literals():
    # Exact dyadics supplied independently of float.fromhex. Round the positive
    # magnitude once; a unary minus must also flip the sign of underflowed zero.
    vectors = (
        ("0x2a", 42, 0),
        ("0X.Ap+3", 10, -1),
        ("0x1.P-2", 1, -2),
        ("0x1.00000000000008p0", 2**53 + 1, -53),
        ("0x1.00000000000018p0", 2**53 + 3, -53),
        ("0x1p-1075", 1, -1075),
        ("0x1p-1074", 1, -1074),
        ("0x3p-1075", 3, -1075),
        ("0x1p-1022", 1, -1022),
        ("0x1.fffffffffffffp1023", 2**53 - 1, 971),
        ("0x1p1024", 1, 1024),
    )
    token, claims = z.String("hex_token"), []
    for (body, significand, exponent), sign in product(vectors, ("", "+", "-")):
        exact = z.RealVal(significand << max(exponent, 0)) / (1 << max(-exponent, 0))
        rounded = z.fpRealToFP(z.RNE(), exact, z.Float64())
        expected = z.fpNeg(rounded) if sign == "-" else rounded
        for parse in (expr.parse_number, lambda s: expr.Expression(s, compat=False).evaluate(lambda _: None)):
            try:
                parsed = parse(sign + body)
            except ScriptError:
                claim = z.Not(finite(expected))
            else:
                claim = z.And(type(parsed) is float, finite(expected), _bits(parsed) == z.fpToIEEEBV(expected))
            claims.append(z.Implies(token == sign + body, claim))
    yield prove(
        "expression.hex_binary64",
        [],
        z.And(*claims),
        "Signed hex boundary vectors versus exact dyadics and IEEE RNE, including ties, subnormals and overflow",
    )


def addition():
    # Type preservation is universal over the six tags (theorems.py). Here
    # additionally check concrete payloads against independently supplied
    # renderings, especially Python's True == 1 and the sign of numeric zero.
    examples = (
        (1.2345678901234567, "1.23456789012346"),
        (-0.0, "-0"),
        (sys.float_info.max, "1.79769313486232e+308"),
        ("03", "03"),
        ("Ω", "Ω"),
        (True, "true"),
        (False, "false"),
        ({}, None),
        ([], None),
        (None, None),
    )
    lhs, rhs = z.Ints("left_example right_example")
    claims = []
    rejected = object()  # Distinct from a (wrongly) returned JSON null.
    for (i, (a, ta)), (j, (b, tb)) in product(enumerate(examples), repeat=2):
        try:
            output = expr._checked_value(expr._binary("+", a, b))
        except ScriptError:
            output = rejected
        if type(a) is type(b) is float:
            x, y = (z.fpBVToFP(_bits(n), z.Float64()) for n in (a, b))
            total = z.fpAdd(z.RNE(), x, y)
            if type(output) is float:
                claim = z.And(finite(total), _bits(output) == z.fpToIEEEBV(total))
            else:
                claim = z.And(output is rejected, z.Not(finite(total)))
        elif ta is not None and tb is not None and str in (type(a), type(b)):
            claim = isinstance(output, str) and z.Concat(z.StringVal(ta), z.StringVal(tb)) == output
        else:
            claim = output is rejected
        claims.append(z.Implies(z.And(lhs == i, rhs == j), claim))
    yield prove(
        "expression.plus_conversion",
        [0 <= lhs, lhs < len(examples), 0 <= rhs, rhs < len(examples)],
        z.And(*claims),
        "Dynamic + across all tags with representative decimal, text, Boolean and rejected operands",
    )

    left, right = z.Ints("left_bytes right_bytes")
    limit = 8 * 1024 * 1024
    yield prove(
        "resource.concat_bytes",
        [left >= 0, right >= 0],
        expr._concat_fits(left, right) == z.And(left <= limit, right <= limit - left),
        "Production UTF-8 length guard versus the remaining 8 MiB budget for arbitrary nonnegative byte counts",
    )


def strict_prefixes():
    tag, prefix = z.Int("input_tag"), z.String("prefix")
    opcodes = {"+": "POS_F64", "-": "NEG_F64", "!": "NOT_BOOL"}
    claims = [signature(t).parameters["compat"].default is False for t in (expr.Expression, expr.Reference)]
    for size in (1, 2):
        for signs in product("+-!", repeat=size):
            spelling = "".join(signs)
            actual = tag
            ops = [row[0] for row in lower_values(spelling + "x", compat=False).registers[1:]]
            for op in ops:
                required = {"POS_F64": NUM, "NEG_F64": NUM, "NOT_BOOL": BOOL}[op]
                actual = z.If(actual == required, actual, ERR)
            expected = z.If(z.And(*[tag == (BOOL if c == "!" else NUM) for c in signs]), tag, ERR)
            claims.append(
                z.Implies(prefix == spelling, z.And(ops == [opcodes[c] for c in reversed(signs)], actual == expected))
            )
    yield prove(
        "expression.strict_unary",
        [NUM <= tag, tag <= NULL],
        z.And(*claims),
        "Every one- and two-prefix CIR typing step over all six input tags, including cancelled signs",
    )

    # Exercise the production parser for every incoming budget state. A single
    # prefix is an inductive step shared with selectors and binary operators.
    before = z.Int("operators_already_used")
    claims = []
    for op in "+-!":
        accepted, increments = [], []
        for count in range(513):
            parser = expr._Parser(op + "x", compat=False)
            parser.ops = count
            try:
                parser.parse()
            except ScriptError:
                continue
            accepted.append(before == count)
            increments.append(z.Implies(before == count, before + 1 == parser.ops))
        claims.append(z.Implies(prefix == op, z.And(z.Or(*accepted) == (before < 512), *increments)))
    yield prove(
        "resource.strict_unary",
        [before >= 0, before <= 512],
        z.And(*claims),
        "Every strict prefix advances the production operator counter once or fails at 512",
    )


def strict_expressions():
    yield from backend_selection()
    yield from boolean_literals()
    yield from comparator_hierarchy()
    yield from hexadecimal_literals()
    yield from addition()
    yield from strict_prefixes()
