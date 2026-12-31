"""Numeric register specialization, guarded by the live tags of scalar inputs."""
from __future__ import annotations

from dataclasses import dataclass

from ..expr import expr_body
from .sema import operator_type, scalar_type_hints
from .expr_ir import _BINARY_TREE, _UNARY_TREE


@dataclass(frozen=True)
class Plan:
    kinds: tuple[str, ...]
    inputs: tuple[str, ...]


def specialize(graph, hints=None):
    kinds = []
    inputs = {}
    for op, *args in graph.registers:
        if op == "F64":
            kind = "number"
        elif op == "BOOL":
            kind = "boolean"
        elif op == "READ":
            inputs[args[0]] = None
            kind = (hints or {}).get(args[0], "number")
        elif op in _UNARY_TREE:
            kind = operator_type(_UNARY_TREE[op], kinds[args[0]])
        elif op in _BINARY_TREE and op != "SELECT_INDEX":
            kind = operator_type(_BINARY_TREE[op], kinds[args[0]], kinds[args[1]])
        else:
            return None
        if kind not in {"number", "boolean"}:
            return None
        kinds.append(kind)
    return Plan(tuple(kinds), tuple(inputs))


def stats(program, fuse_tables=True):
    sites = set()
    for fn in program.functions:
        for ins in fn.code:
            if ins.op == "BRANCH_COND":
                sites.add(("boolean", ins.args[0]))
            elif ins.op == "EVAL_EXPR":
                sites.add(("number", ins.args[1]))
            elif ins.op == "HEADER_RESOLVE":
                sites.update(("header", body) for raw in ins.args[1:3] if (body := expr_body(raw)) is not None)
    sites.update(("vars", body) for body in program.lazy_evaluators)
    hints = scalar_type_hints(program)
    native = guarded = 0
    for sink, body in sites:
        plan = specialize(program.expressions[body], hints)
        if plan is not None and plan.kinds[-1] == sink:
            native += 1
            guarded += bool(plan.inputs)
    indices = sum(1 for cap in program.captures.values() for op, _ in cap.selectors if op == "index")
    return {"native_ssa": native, "guarded_ssa": guarded, "dynamic": len(sites) + indices - native,
            "fused_trajectories": len(program.tables) if fuse_tables else 0,
            "batchable_root_tables": sum(i.op == "TABLE_BEGIN" for i in program.functions[0].code)
            if fuse_tables else 0,
            "static_headers": sum(len(headers) for headers, _, _ in program.row_plans),
            "planned_device_sites": sum(len(devices) for _, _, devices in program.row_plans)}
