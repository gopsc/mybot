"""Flat resumable control flow for expanded action matrices.

PCs identify instructions within a function. Yield resumes at the following PC;
a pending device call or parallel group resumes the containing instruction.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import hashlib
import json
from types import MappingProxyType

from ..actions import ActionRunner
from ..errors import ScriptError
from ..expr import expr_body, parse_number
from ..graph_runtime import GraphDefinitions, declarations as graph_declarations
from ..hardware import parse_digits
from ..matrix import MAX_BLOCK_DEPTH, Matrix, graph_name, is_control, is_parallel, reflex_name, split_action_column, struct_name
from .expr_ir import lower_capture, lower_values


@dataclass(frozen=True, slots=True)
class FrozenMatrix:
    """Read-only syntax retained for declarations, provenance and translation checks."""
    name: str
    rows: tuple[tuple[str, ...], ...]
    children: tuple[FrozenMatrix, ...]
    json_text: str | None

    @classmethod
    def copy(cls, matrix, depth=0):
        # A parser-generated Action segment can sit beneath 32 explicit blocks.
        if depth > MAX_BLOCK_DEPTH:
            raise ScriptError(f"Block nesting depth exceeds {MAX_BLOCK_DEPTH}")
        rows = tuple(tuple(row) for row in matrix.rows)
        if rows and any(len(row) != len(rows[0]) for row in rows):
            raise ScriptError(f"@{matrix.name}: every row must match the header column count")
        return cls(matrix.name, rows, tuple(cls.copy(c, depth + 1) for c in matrix.children), matrix.json_text)

    @property
    def header(self):
        return self.rows[0] if self.rows else ()

    @property
    def data(self):
        return self.rows[1:]

    inherited = Matrix.inherited
    require_col = Matrix.require_col


@dataclass(frozen=True)
class Instruction:
    op: str
    args: tuple = ()


@dataclass(frozen=True)
class Function:
    name: str
    code: tuple[Instruction, ...]

    def idle_backedges(self):
        """Map loop jumps to headers when a path can skip every row.

        Conditions may skip their whole body. A nested parallel group can
        also finish synchronously, so only unconditional rows rule out idling.
        """
        edges = {}
        for pc, ins in enumerate(self.code):
            if ins.op != "JUMP":
                continue
            header = ins.args[0]
            pos = header + 2  # BUDGET_CHECK, BRANCH_COND
            while pos < pc:
                op = self.code[pos]
                if op.op in {"ROW_YIELD", "ERROR"}:
                    break
                pos = op.args[1] if op.op == "BRANCH_COND" else pos + 1
            else:
                edges[pc] = header
        return edges


@dataclass(frozen=True, slots=True)
class NumericDeclaration:
    block: int
    row: int
    name: str
    body: str | None
    literal: float | None
    precision: int | None
    round_to: int | None
    error: str | None

    def describe(self, evaluators):
        if self.error is not None:
            read = [("ERROR", self.error)]
        else:
            read = [("F64", self.literal) if self.body is None else ("EVAL_VARS", evaluators[self.body]),
                    ("CHECK_FINITE_F64",)]
            if self.round_to is not None:
                read.append(("ROUND_HALF_UP", self.round_to))
        return {"block": self.block, "row": self.row, "name": self.name,
                "precision": self.precision, "round": self.round_to, "read": read}


@dataclass(frozen=True)
class Program:
    functions: tuple[Function, ...]
    blocks: tuple[FrozenMatrix, ...]
    matrices: tuple[FrozenMatrix, ...]
    tables: tuple
    reflexes: tuple[tuple[str, int], ...]
    compat: bool = False
    numeric_parameters: tuple[tuple[str, str | None], ...] = ()
    edge_devices: tuple | None = None
    edge_protected: tuple = ()
    edge_base: tuple = ()
    edge_overrides: tuple = ()
    gain_graphs: tuple[tuple[str, str], ...] = ()
    graph_controls: tuple[tuple[str, str], ...] = ()

    @cached_property
    def graph_definitions(self):
        return GraphDefinitions(self.gain_graphs, self.graph_controls)

    @cached_property
    def row_plans(self):
        """Static headers, row starts, and frozen scalar captures at each dispatch PC."""
        plans = []
        for function in self.functions:
            headers, rows, dispatches = {}, {}, {}
            width = start = block = None
            cells = []
            for pc, ins in enumerate(function.code):
                op = ins.op
                if op == "HEADER_BEGIN":
                    block = ins.args[0]
                    width = len(self.blocks[block].header)
                    end = pc + 1 + 2 * width
                    headers_pc = function.code[pc+2:end:2]
                    literal = (len(headers_pc) == width and all(
                        h.op == "HEADER_RESOLVE" and all(expr_body(k) is None for k in h.args[1:3])
                        for h in headers_pc))
                    if literal:
                        headers[pc] = (end, tuple(h.args for h in headers_pc))
                elif op == "ROW_BEGIN":
                    start, cells = pc, []
                elif op == "ROW_YIELD" and start is not None:
                    fast = literal and all(item.op not in {"EVAL_ECHO", "EVAL_INHERIT", "ERROR"}
                        and (item.op != "EVAL_CAPTURE" or self.captures[item.args[1]].field_keys is not None) for _, item in cells)
                    rows[start] = (width, fast)
                    if fast:
                        by_name = {}
                        for _, item in cells:
                            if item.op == "EVAL_CAPTURE":
                                col, raw = item.args
                                cap = self.captures[raw]
                                by_name.setdefault(headers_pc[col].args[1], []).append((cap.name, cap.field_keys, cap.path))
                        for site, item in cells:
                            if item.op == "DISPATCH_DEVICE":
                                name = headers_pc[item.args[0]].args[1]
                                dispatches[site] = tuple(by_name.get(name, ()))
                    start = None
                elif start is not None:
                    cells.append((pc, ins))
            plans.append((MappingProxyType(headers), MappingProxyType(rows), MappingProxyType(dispatches)))
        return tuple(plans)

    @cached_property
    def simple_reflexes(self):
        """Declaration-free call prologues and an optional first literal header."""
        result = {}
        for _, fid in self.reflexes:
            code = self.functions[fid].code
            if code[1].op != "SESSION_PUSH" or code[1].args[1]:
                continue
            block = code[1].args[0]
            first = None
            for pc in range(3, len(code)):
                if code[pc].op not in ("DEPTH_ENTER", "BUDGET_CHECK"):
                    if pc in self.row_plans[fid][0]:
                        first = code[pc].args[0]
                    break
            result[fid] = block, first
        return MappingProxyType(result)

    @cached_property
    def numeric_declarations(self):
        declarations = []
        for idx, matrix in enumerate(self.blocks):
            if matrix.name != "Vars" or not {"name", "value"} <= set(matrix.header):
                continue
            fields = {key: matrix.header.index(key) for key in ("value", "precision", "round") if key in matrix.header}
            previous = dict.fromkeys(fields, "-")
            name_col = matrix.header.index("name")
            for number, row in enumerate(matrix.data, 1):
                for key, col in fields.items():
                    if row[col] != "-":
                        previous[key] = row[col]
                name = row[name_col]
                body = expr_body(previous["value"])
                literal = precision = digits = error = None
                try:
                    precision = parse_digits(previous.get("precision"), name=name, column="precision")
                    digits = parse_digits(previous.get("round"), name=name, column="round")
                    if body is None:
                        literal = parse_number(previous["value"])
                except ScriptError as exc:
                    error = str(exc)
                declarations.append(NumericDeclaration(idx, number, name, body, literal, precision, digits, error))
        return tuple(declarations)

    @cached_property
    def lazy_evaluators(self):
        result = {}
        for decl in self.numeric_declarations:
            if decl.body is not None and decl.error is None and decl.body not in result:
                result[decl.body] = len(result)
        for _, kind, value, *_ in (*self.edge_base, *self.edge_overrides):
            if kind == "lazy" and value not in result:
                result[value] = len(result)
        return MappingProxyType(result)

    @cached_property
    def edge_schema(self):
        """Only execution data required at C host startup; no trajectory or CFG copy."""
        numbers = {(n.block, n.row): n for n in self.numeric_declarations}
        indices = {id(block): i for i, block in enumerate(self.blocks)}
        bodies = {i: [indices[id(child)] for child in block.children]
                  for i, block in enumerate(self.blocks) if reflex_name(block.name) is not None}
        def record(name, kind, value, precision=None, digits=None):
            if kind == "lazy":
                value = self.lazy_evaluators[value]
            return (name, kind, value, precision, digits)
        declarations = {}
        for idx, m in enumerate(self.blocks):
            records = []
            if m.name == "Alias":
                if not {"name", "alias"} <= set(m.header):
                    continue
                names, values = m.require_col("name"), m.require_col("alias")
                for i, row in enumerate(m.data, 1):
                    records.append(record(row[names], "text", m.inherited(i, values)))
            elif m.name == "Vars":
                for i in range(1, len(m.rows)):
                    n = numbers.get((idx, i))
                    if n is None or n.error:
                        continue
                    records.append(record(n.name, "lazy" if n.body is not None else "num",
                                          n.body if n.body is not None else n.literal, n.precision, n.round_to))
            elif (name := struct_name(m.name)) is not None:
                records.append(record(name, "struct", m.json_text))
            else:
                continue
            declarations[idx] = records
        return json.dumps({**self.graph_definitions.descriptors(), "declarations": declarations, "reflexes": self.reflexes,
                           "devices": self.edge_devices, "protected": self.edge_protected, "bodies": bodies,
                           "roots": [indices[id(m)] for m in self.matrices],
                           "base": [record(*r) for r in self.edge_base],
                           "overrides": [record(*r) for r in self.edge_overrides]},
                          ensure_ascii=True, separators=(",", ":"))

    @cached_property
    def expressions(self):
        result = {body: lower_values(body, self.compat) for body in self.lazy_evaluators}
        for function in self.functions:
            for ins in function.code:
                if ins.op == "HEADER_RESOLVE":
                    bodies = (expr_body(part) for part in ins.args[1:3])
                elif ins.op == "BRANCH_COND":
                    bodies = (ins.args[0],)
                elif ins.op == "EVAL_EXPR":
                    bodies = (ins.args[1],)
                else:
                    continue
                for body in bodies:
                    if body is not None and body not in result:
                        result[body] = lower_values(body, self.compat)
        return MappingProxyType(result)

    @cached_property
    def scalar_slots(self):
        slots = {}
        for graph in self.expressions.values():
            for op, *args in graph.registers:
                if op == "READ" and args[0] not in slots:
                    slots[args[0]] = len(slots)
        return MappingProxyType(slots)

    @cached_property
    def captures(self):
        result = {}
        for function in self.functions:
            for ins in function.code:
                if ins.op == "EVAL_CAPTURE" and ins.args[1] not in result:
                    result[ins.args[1]] = lower_capture(ins.args[1], self.compat)
        return MappingProxyType(result)

    @cached_property
    def symbols(self):
        symbols = {}
        for function in self.functions:
            for ins in function.code:
                if ins.op == "HEADER_RESOLVE":
                    for part in ins.args[1:3]:
                        if expr_body(part) is None and part not in symbols:
                            symbols[part] = len(symbols)
        return MappingProxyType(symbols)

    @cached_property
    def serialized(self):
        # The runtime needs declaration rows, but action row layout and comments
        # have already disappeared into the executable instruction stream.
        decls = {i: [m.name, m.rows, m.json_text] for i, m in enumerate(self.blocks)
                 if m.name in {"Vars", "Alias"} or struct_name(m.name) is not None}
        return json.dumps({**self.graph_definitions.descriptors(), "version": 1, "compat": self.compat, "functions": [
            [f.name, [[ins.op, *ins.args] for ins in f.code]] for f in self.functions],
            "declarations": decls, "tables": self.tables, "reflexes": self.reflexes,
            "edge_devices": self.edge_devices, "edge_protected": self.edge_protected, "edge_base": self.edge_base, "edge_overrides": self.edge_overrides,
            "numeric_declarations": [decl.describe(self.lazy_evaluators) for decl in self.numeric_declarations],
            "vars_evaluators": list(self.lazy_evaluators),
            "symbols": list(self.symbols), "scalar_slots": list(self.scalar_slots), "numeric_parameters": self.numeric_parameters,
            "expressions": {body: expr.registers for body, expr in self.expressions.items()},
            "captures": {raw: capture.serialized() for raw, capture in self.captures.items()}},
            separators=(",", ":"), allow_nan=False, ensure_ascii=True)

    def to_json(self):
        return self.serialized

    @cached_property
    def digest(self):
        return hashlib.sha256(self.serialized.encode()).hexdigest()


def lower(matrices, *, compat=False) -> Program:
    """Build CIR without evaluating cells or looking up devices.

    Syntax errors in executable statements become error instructions at the
    original point of execution. A driver in an earlier row may already have
    played when a bad cell or condition is reached.
    """
    roots = tuple(FrozenMatrix.copy(m) for m in matrices)
    blocks = []
    def collect(items):
        for item in items:
            blocks.append(item)
            collect(item.children)
    collect(roots)
    ids = {id(m): i for i, m in enumerate(blocks)}
    functions = []
    tables = []
    reflexes = {}
    jobs = [("main", roots, "main", None)]
    duplicate = None
    for index, m in enumerate(roots):
        name = reflex_name(m.name)
        if name is not None:
            if name in reflexes:
                duplicate = (index, name)
                break
            reflexes[name] = len(jobs)
            jobs.append((name, m.children, "reflex", m))

    for fn_name, body, kind, definition in jobs:
        code = []
        def emit(op, *args):
            code.append(Instruction(op, args))
            return len(code) - 1

        def action(matrix):
            data = matrix.data
            emit("BUDGET_CHECK")
            emit("HEADER_BEGIN", ids[id(matrix)])
            device_names = []
            for col, head in enumerate(matrix.header):
                emit("BUDGET_CHECK")
                try:
                    device, param = split_action_column(head)
                except ScriptError as exc:
                    emit("ERROR", str(exc))
                    return
                device_names.append(device)
                emit("HEADER_RESOLVE", col, device, param, any(r[col] not in {"-", ""} for r in data))
            if not data:
                return
            device_columns = range(len(device_names))
            if all(expr_body(d) is None for d in device_names):
                first = {}
                for col, name in enumerate(device_names):
                    first.setdefault(name, col)
                device_columns = tuple(first.values())
            previous = ["-"] * len(matrix.header)
            table = None
            if len(data) >= 16:
                try:
                    table = tuple(tuple(parse_number(raw) for raw in row) for row in data)
                except ScriptError:
                    pass
            if table is not None:
                table_id = len(tables)
                tables.append(table)
                emit("TABLE_BEGIN", len(data))
            for row in (data[:1] if table is not None else data):
                start = emit("BUDGET_CHECK")
                emit("ROW_BEGIN")
                for col, raw in enumerate(row):
                    emit("BUDGET_CHECK")
                    raw = previous[col] if raw == "-" else raw
                    previous[col] = raw
                    if table is not None:
                        emit("EVAL_TABLE", col, table_id)
                    elif raw == "-":
                        emit("EVAL_INHERIT", col)
                    elif raw == "?":
                        emit("EVAL_ECHO", col)
                        continue
                    elif (body := expr_body(raw)) is not None:
                        emit("EVAL_EXPR", col, body)
                    elif raw.startswith("$") and not raw.startswith("$("):
                        emit("EVAL_CAPTURE", col, raw)
                        continue
                    else:
                        try:
                            value = parse_number(raw)
                        except ScriptError as exc:
                            emit("ERROR", str(exc))
                            return
                        emit("EVAL_F64", col, value)
                    emit("PARAM_SET", col)
                for col in device_columns:
                    # Check exactly once per resolved device, including inactive ones.
                    emit("BUDGET_CHECK", col + 1)
                    emit("DISPATCH_DEVICE", col)
                    emit("CAPTURE_APPLY", col)
                emit("ROW_YIELD")
                if table is not None:
                    emit("TABLE_NEXT", start, len(data))

        def declarations(items):
            return tuple(ids[id(m)] for m in items if m.name in {"Vars", "Alias"} or struct_name(m.name) is not None)

        def sequence(items, scoped):
            emit("DEPTH_ENTER")
            decls = declarations(items) if scoped else ()
            if decls:
                emit("SCOPE_PUSH", decls, tuple(ids[id(m)] for m in items))
                declare(decls)
            actionable = False
            for m in items:
                emit("BUDGET_CHECK")
                if m.name == "Action":
                    actionable = True
                    if m.children:
                        sequence(m.children, True)
                    else:
                        action(m)
                elif is_control(m.name):
                    actionable = True
                    try:
                        expression = ActionRunner._condition(m)
                    except ScriptError as exc:
                        emit("ERROR", str(exc))
                        continue
                    start = emit("BUDGET_CHECK") if m.name.startswith("while(") else len(code) - 1
                    branch = emit("BRANCH_COND", expression.body, -1)
                    sequence(m.children, True)
                    if m.name.startswith("while("):
                        emit("JUMP", start)
                    code[branch] = Instruction("BRANCH_COND", (expression.body, len(code)))
                elif is_parallel(m.name):
                    actionable = True
                    if m.rows or not m.children:
                        emit("ERROR", "@Parallel takes child blocks such as @Action, not its own matrix rows"
                             if m.rows else "@Parallel needs at least one child block")
                        continue
                    children = []
                    for child in m.children:
                        child_id = len(jobs)
                        children.append(child_id)
                        jobs.append((f"parallel_{child_id}", (child,), "branch", None))
                    emit("PAR_FORK", tuple(children))
                    emit("PAR_STEP", tuple(children))
                    emit("PAR_ABSORB")
                elif (m.name not in {"Alias", "Vars"} and struct_name(m.name) is None
                      and reflex_name(m.name) is None and graph_name(m.name) is None):
                    emit("ERROR", f"Unsupported action block @{m.name[:160]}; Include/Merge/Replay must be expanded first")
            if decls:
                emit("SCOPE_POP")
            emit("DEPTH_LEAVE")
            return actionable

        def declare(decls):
            for index in decls:
                m = blocks[index]
                emit({"Vars": "DECL_VAR", "Alias": "DECL_ALIAS"}.get(m.name, "DECL_STRUCT"), index)

        if kind == "main":
            for index in range(len(roots)):
                emit("BUDGET_CHECK")
                if duplicate and duplicate[0] == index:
                    emit("ERROR", f"Duplicate Reflex definition '{duplicate[1]}'")
                    break
        else:
            emit("BUDGET_CHECK")
        if kind == "reflex":
            decls = declarations(body)
            emit("SESSION_PUSH", ids[id(definition)], decls)
            declare(decls)
            emit("REFLEX_BIND")
        elif kind == "main":
            # A C host establishes the outer session and --var equivalents
            # here. The Python Robot already owns those bindings.
            emit("RUN_ENTER", declarations(body))
        executable = sequence(body, kind == "branch")
        if kind == "main" and not executable:
            emit("ERROR", "No @Action matrix found in the script")
        if kind == "reflex":
            emit("SESSION_POP")
        emit("REFLEX_RET" if kind == "reflex" else "RETURN")
        functions.append(Function(fn_name, tuple(code)))
    graphs, controls = graph_declarations(roots)
    return Program(tuple(functions), tuple(blocks), roots, tuple(tables), tuple(reflexes.items()), compat,
                   gain_graphs=graphs, graph_controls=controls)
