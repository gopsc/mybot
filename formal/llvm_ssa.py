"""Relate the numeric specialization's observable LLVM result to its CIR registers."""

from __future__ import annotations

from functools import lru_cache
from math import frexp, isfinite
from struct import pack

import z3 as z

from pymybot.compiler.native_ssa import specialize
from pymybot.compiler.sema import scalar_type_hints
from .model import VerificationError, finite, prove


def number(x):
    bits = int.from_bytes(pack(">d", x), "big")
    return z.fpBVToFP(z.BitVecVal(bits, 64), z.Float64())


def comparison(op, left, right):
    if z.is_bool(left):
        return left == right if op in {"oeq", "eq"} else left != right
    unordered = z.Or(z.fpIsNaN(left), z.fpIsNaN(right))
    if op == "uno":
        return unordered
    if op == "ord":
        return z.Not(unordered)
    a, b = left, right
    rel = {
        "eq": z.fpEQ,
        "ne": lambda x, y: z.Not(z.fpEQ(x, y)),
        "lt": z.fpLT,
        "le": z.fpLEQ,
        "gt": z.fpGT,
        "ge": z.fpGEQ,
    }[op[1:]](a, b)
    return z.Or(unordered, rel) if op[0] == "u" else z.And(z.Not(unordered), rel)


@lru_cache(None)
def _reciprocal_scale(divisor, negated):
    """Prove the exact signed reciprocal rule once before using congruence."""
    if not divisor or not isfinite(divisor) or frexp(abs(divisor))[0] != 0.5:
        return None
    reciprocal = (-1.0 if negated else 1.0) / divisor
    if not isfinite(reciprocal):
        return None
    x = z.FP("dyadic_operand", z.Float64())
    original = z.fpDiv(z.RNE(), z.fpNeg(x) if negated else x, number(divisor))
    scaled = z.fpMul(z.RNE(), x, number(reciprocal))
    # SMT equality distinguishes signed zeros and equates the NaN value.
    # The root proof separately compares the observable finite result bits.
    name = f"llvm.ssa_refinement.dyadic_scale.{divisor.hex()}.{'negated' if negated else 'direct'}"
    proof = prove(name, [], original == scaled, "Binary64 round-to-nearest-even, including signed zero and subnormals")
    return reciprocal, proof


def _divide(a, b, literal, auxiliary):
    negated = a.decl().kind() == z.Z3_OP_FPA_NEG
    rule = None if literal is None else _reciprocal_scale(literal, negated)
    if rule is None:
        return z.fpDiv(z.RNE(), a, b)
    scale, proof = rule
    auxiliary[proof.name] = proof
    return _commute("fmul", a.arg(0) if negated else a, number(scale), auxiliary)


@lru_cache(None)
def _commutativity(op):
    a, b = z.FPs("commutative_lhs commutative_rhs", z.Float64())
    # IEEE addition and multiplication round the exact real operation once.
    # Work at that specification level to avoid bit-blasting two independent
    # significand adders/multipliers. Model signed zeros and exceptional
    # operands explicitly, including cancellation to positive zero under RNE.
    fp = z.Float64()

    def rounded(x, y):
        xr, yr = z.fpToReal(x), z.fpToReal(y)
        inf_x, inf_y = z.fpIsInf(x), z.fpIsInf(y)
        nx, ny = z.fpIsNegative(x), z.fpIsNegative(y)
        if op == "fadd":
            exact = xr + yr
            negative_zero = z.And(nx, ny)
            indeterminate = z.And(inf_x, inf_y, nx != ny)
            negative_inf = z.Or(z.And(inf_x, nx), z.And(inf_y, ny))
        else:
            exact = xr * yr
            negative_zero = negative_inf = z.Xor(nx, ny)
            indeterminate = z.Or(z.And(inf_x, z.fpIsZero(y)), z.And(inf_y, z.fpIsZero(x)))
        inf = z.If(negative_inf, z.fpMinusInfinity(fp), z.fpPlusInfinity(fp))
        zero = z.If(negative_zero, z.fpMinusZero(fp), z.fpPlusZero(fp))
        exact = z.simplify(exact, som=True, sort_sums=True)
        return z.If(
            z.Or(z.fpIsNaN(x), z.fpIsNaN(y), indeterminate),
            z.fpNaN(fp),
            z.If(z.Or(inf_x, inf_y), inf, z.If(exact == 0, zero, z.fpRealToFP(z.RNE(), exact, fp))),
        )

    return prove(
        "llvm.ssa_refinement.commutativity." + op,
        [],
        rounded(a, b) == rounded(b, a),
        "IEEE exact-operation/single-rounding specification, including signed zeros and exceptional results",
    )


def _commute(op, a, b, auxiliary):
    proof = _commutativity(op)
    auxiliary[proof.name] = proof
    if a.get_id() > b.get_id():
        a, b = b, a
    fn = {"fadd": z.fpAdd, "fmul": z.fpMul}[op]
    return fn(z.RNE(), a, b)


def ssa_checks(program, graph):
    from .verify_llvm import _const, _ops, _site_claim, _slot_column

    rounding = z.RNE()
    fp = z.Float64()
    # C/LLVM truncating fmod is distinct from SMT-LIB's nearest-quotient
    # fp.rem. Equal calls have equal results for a fixed rounding environment.
    rem = z.Function("truncating_fmod", fp, fp, fp)
    auxiliary = {}
    operations = {
        "fadd": lambda a, b: _commute("fadd", a, b, auxiliary),
        "fsub": lambda a, b: z.fpSub(rounding, a, b),
        "fmul": lambda a, b: _commute("fmul", a, b, auxiliary),
        "fdiv": lambda a, b: z.fpDiv(rounding, a, b),
        "frem": rem,
    }
    numeric = {"ADD_OR_CONCAT": "fadd", "SUB_F64": "fsub", "MUL_F64": "fmul", "DIV_F64": "fdiv", "FMOD_F64": "frem"}
    cmp = {
        "LT_F64": "olt",
        "LE_F64": "ole",
        "GT_F64": "ogt",
        "GE_F64": "oge",
        "EQ_SAME_TYPE": "oeq",
        "NE_SAME_TYPE": "one",
    }
    names = program.scalar_slots
    hints = scalar_type_hints(program)
    wanted = {}
    for fn in program.functions:
        for ins in fn.code:
            if ins.op == "BRANCH_COND":
                wanted.setdefault(ins.args[0], set()).add("boolean")
            if ins.op == "EVAL_EXPR":
                wanted.setdefault(ins.args[1], set()).add("number")
    checks = []
    for idx, (body, expr) in enumerate(program.expressions.items()):
        plan = specialize(expr, hints)
        if plan is None or plan.kinds[-1] not in wanted.get(body, set()):
            continue
        label = f"mt_ssa_{idx}"
        f = graph.fns.get(label)
        if f is None:
            raise VerificationError(f"Missing expected specialization {label} for {body}")
        vals = []
        domains = []
        slots = {n: z.FP(f"slot_{n}", fp) for n in names.values()}
        for op, *args in expr.registers:
            domain = z.BoolVal(True)
            if op == "F64":
                result = number(args[0])
            elif op == "BOOL":
                result = z.BoolVal(args[0])
            elif op == "READ":
                result = slots[names[args[0]]]
                domain = finite(result)
                if plan.kinds[len(vals)] == "boolean":
                    domain = z.Or(result == number(0.0), result == number(1.0))
                    result = z.Not(z.fpEQ(result, number(0.0)))
            elif op in {"POS_F64", "NEG_F64", "NOT_BOOL"}:
                (a,) = args
                result = {
                    "POS_F64": lambda: vals[a],
                    "NEG_F64": lambda: z.fpNeg(vals[a]),
                    "NOT_BOOL": lambda: z.Not(vals[a]),
                }[op]()
                domain = domains[a]
            else:
                a, b = args
                domain = z.And(domains[a], domains[b])
                if op in numeric:
                    result = operations[numeric[op]](vals[a], vals[b])
                    if op == "DIV_F64" and expr.registers[b][0] == "F64":
                        result = _divide(vals[a], vals[b], expr.registers[b][1], auxiliary)
                    domain = z.And(domain, finite(result))
                    if op in {"DIV_F64", "FMOD_F64"}:
                        domain = z.And(domain, z.Not(z.fpIsZero(vals[b])))
                elif op in cmp:
                    result = comparison(cmp[op], vals[a], vals[b])
                elif op == "AND_LAZY":
                    result = z.And(vals[a], vals[b])
                    domain = z.And(domains[a], z.Implies(vals[a], domains[b]))
                elif op == "OR_LAZY":
                    result = z.Or(vals[a], vals[b])
                    domain = z.And(domains[a], z.Implies(z.Not(vals[a]), domains[b]))
                else:
                    raise VerificationError(f"Unsupported specialized register {op}")
            vals.append(result)
            domains.append(domain)
        constraints = []
        phis = {}

        @lru_cache(None)
        def value(v):
            literal = _const(v)
            if literal is not None:
                if str(v.type) == "double":
                    return number(literal)
                if str(v.type) == "i1":
                    return z.BoolVal(bool(literal))
                return None
            inst = f.defs.get(v)
            if inst is None:
                return None
            op = inst.opcode
            raw = _ops(inst)
            if op == "load" and str(inst.type) == "double":
                col = _slot_column(f, raw[0], 8)
                return slots.get(col)
            if op == "phi" and str(inst.type) in {"i1", "double"}:
                if inst not in phis:
                    phis[inst] = z.FreshConst(z.BoolSort() if str(inst.type) == "i1" else fp, "phi")
                # Pure specialization graphs are acyclic. Collapse cloned
                # operands before solving their enclosing floating operation.
                incoming = [value(a) for a in raw]
                if incoming[0] is not None and all(a is not None and a.eq(incoming[0]) for a in incoming):
                    phis.pop(inst, None)
                    return incoming[0]
                return phis[inst]
            if op not in {*operations, "fcmp", "icmp", "and", "xor", "or", "select", "fneg", "uitofp", "call"}:
                return None
            if op == "call":
                c = f.calls[inst]
                if c.name.startswith("llvm.fabs."):
                    x = value(c.args[0])
                    return None if x is None else z.fpAbs(x)
                return None
            vs = [value(arg) for arg in raw]
            if any(x is None for x in vs):
                return None
            if op in operations:
                if op == "fdiv":
                    return _divide(*vs, _const(raw[1]), auxiliary)
                return operations[op](*vs)
            if op in {"fcmp", "icmp"}:
                text = str(inst).split(op + " ", 1)[1].split(" ", 1)[0]
                if op == "icmp" and (text not in {"eq", "ne"} or not z.is_bool(vs[0])):
                    return None
                return comparison(text, *vs)
            if op == "fneg":
                return z.fpNeg(vs[0])
            if op == "uitofp" and z.is_bool(vs[0]):
                return z.If(vs[0], number(1.0), number(0.0))
            if op == "select":
                return z.If(*vs)
            if all(z.is_bool(x) for x in vs):
                return {"and": z.And, "or": z.Or, "xor": z.Xor}[op](*vs)
            return None

        def on_edge(b, dst):
            if b in f.branch:
                cond, yes, no = f.branch[b]
                expression = value(cond)
                if expression is not None and yes != no:
                    return expression if yes == dst else z.Not(expression)
            return z.BoolVal(True)

        # Only arithmetic/Boolean branch conditions restrict the symbolic
        # path. Opaque status, deadline and tag checks may take either edge.
        path = {f.entry: z.BoolVal(True)}
        indegree = {b: len(f.pred[b]) for b in f.blocks}
        ready = [b for b, n in indegree.items() if n == 0]
        while ready:
            b = ready.pop()
            if b != f.entry:
                incoming = [z.And(path[p], on_edge(p, b)) for p in f.pred[b] if p in path]
                path[b] = z.simplify(z.Or(*incoming))
            for dst in set(f.edges[b]):
                indegree[dst] -= 1
                if indegree[dst] == 0:
                    ready.append(dst)
        root_reg = len(vals) - 1
        roots = [inst for inst in f.defs if inst.opcode == "store" and _ops(inst)[1] == f.args[2]]
        if not roots:
            raise VerificationError(f"Missing specialized result store in {label}")
        for inst in roots:
            val, _ = _ops(inst)
            actual = value(val)
            if actual is None or f.at[inst] not in path:
                raise VerificationError(f"Unsupported optimized result in {label}: {val}")
            expected = vals[-1]
            if z.is_bool(expected):
                expected = z.If(expected, number(1.0), number(0.0))
            # Newly discovered phi operands can themselves be phis.
            pending = list(phis)
            done = set()
            while pending:
                phi = pending.pop()
                if phi in done:
                    continue
                done.add(phi)
                choices = []
                for arg, pred in zip(phi.operands, phi.incoming_blocks):
                    incoming = value(arg)
                    if incoming is None or pred.name not in path:
                        raise VerificationError(f"Unsupported phi predecessor in {label}")
                    choices.append(z.And(path[pred.name], on_edge(pred.name, f.at[phi]), phis[phi] == incoming))
                constraints.append(z.Or(*choices))
                pending.extend(set(phis) - done)
            checks.append((label + "/root-mapping", z.BoolVal(f.roots.get(inst) == (idx, root_reg))))
            checks.append(
                (
                    label + "/register-result",
                    z.Implies(
                        z.And(domains[-1], path[f.at[inst]], *constraints),
                        z.fpToIEEEBV(actual) == z.fpToIEEEBV(expected),
                    ),
                )
            )
    result = _site_claim(
        "llvm.ssa_refinement",
        checks,
        "Guarded finite numeric inputs; optimized result bits and short-circuit phi paths versus CIR registers",
    )
    return [result, *[auxiliary[name] for name in sorted(auxiliary)]]
