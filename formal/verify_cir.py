"""Translation validation for a concrete expanded Matrix tree and its flat CIR.

The witness variables in solver failures refer to a function/PC or source row.
No target hardware, LLVM JIT, Python expression evaluation or driver I/O runs.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from struct import pack

import z3 as z

from pymybot.expr import Expression, Reference, expr_body, parse_number
from pymybot.matrix import is_control, is_parallel, reflex_name, split_action_column, struct_name

from .graph_contracts import graph_contracts
from .model import VerificationError, finite, prove


def _require(condition, message):
    if not condition:
        raise VerificationError(f"Malformed CIR: {message}")


def _index(items, index, label):
    _require(type(index) is int and 0 <= index < len(items), f"invalid {label} {index!r}")
    return items[index]


def _check_cycles(program):
    """A finite graph has a cycle iff it has a nonempty successor-closed walk.

    In the graph with checkpoints removed, a violation is a nonempty subset in
    which each selected vertex has at least one selected successor. The model
    names the vertices. Only leaders are needed; straight-line edges contract.
    """
    edges = defaultdict(set)
    for fid, function in enumerate(program.functions):
        code = function.code
        _require(code, f"{function.name}: missing entry")
        if fid or program.matrices:
            _require(code[0].op == "BUDGET_CHECK" and not code[0].args,
                     f"{function.name}: missing checked entry")
        leaders = {0}
        targets = {}
        for pc, ins in enumerate(code):
            op, args = ins.op, ins.args
            extra = ()
            if op in {"JUMP", "TABLE_NEXT"}:
                extra = (args[0],)
            elif op == "BRANCH_COND":
                extra = (args[1],)
            for target in extra:
                _index(code, target, "branch PC")
            targets[pc] = extra
            leaders.update(extra)
            # PAR_STEP may finish immediately, so its fallthrough remains.
            # Nonterminal turns check live visits/rounds; see scheduler's rank lemma.
            if extra or op in {"BUDGET_CHECK", "ERROR", "ROW_YIELD", "RETURN", "REFLEX_RET", "PAR_STEP",
                                "DISPATCH_DEVICE"}:
                leaders.add(pc)
                if pc + 1 < len(code):
                    leaders.add(pc + 1)
        ordered = sorted(leaders) + [len(code)]
        for start, end in zip(ordered, ordered[1:]):
            node = (fid, start)
            # A cut vertex terminates every uninterrupted walk.
            successors = edges[node]
            op = code[end-1].op
            if op == "BUDGET_CHECK" and not code[end-1].args:
                continue
            if op in {"REFLEX_RET", "RETURN", "ERROR"}:
                continue
            successors.update((fid, dest) for dest in targets[end-1])
            if op != "JUMP":
                _require(end < len(code), f"{function.name}: fallthrough past end")
                successors.add((fid, end))
            if op == "PAR_STEP":
                successors.update((callee, 0) for callee in code[end-1].args[0])
            if op == "DISPATCH_DEVICE":
                # Dynamic target resolution may name any Reflex; overapproximate.
                successors.update((callee, 0) for _, callee in program.reflexes)
    marks = {node: z.Bool(f"walk_f{node[0]}_pc{node[1]}") for node in edges}
    obligations = []
    for node, outgoing in edges.items():
        _require(outgoing <= marks.keys(), f"invalid call target at {node}")
        obligations.append(z.Implies(marks[node], z.Or(*[marks[dest] for dest in outgoing])))
    return prove("cir.budget_cycles", obligations, z.Not(z.Or(*marks.values())),
                 "All basic blocks and all Reflex entries; PAR_STEP includes checked live visits and bounded hole scans")


class _Comparison:
    """Finite pointwise equality, using lossless token interning (no hashing assumption)."""
    def __init__(self):
        self.identities = {}
        self.pairs = {}

    def compare(self, expected, actual, observation):
        reference = self.identities.setdefault(expected, len(self.identities))
        lowered = self.identities.setdefault(actual, len(self.identities))
        self.pairs.setdefault((reference, lowered), observation)

    def check(self, name, scope):
        witness = z.String("location")
        claims = []
        for (ref, impl), label in self.pairs.items():
            claims.append(z.Implies(witness == label, z.IntVal(ref) == impl))
        return prove(name, [], z.And(*claims), scope)


def _cell(raw):
    if raw == "-":
        return ("phase",)
    if raw == "?":
        return ("echo",)
    if (body := expr_body(raw)) is not None:
        return ("expression", body)
    if raw.startswith("$"):
        return ("capture", raw)
    return ("float64", pack(">d", parse_number(raw)))


def _reference_row(row, devices):
    events = []
    for col, token in enumerate(row):
        events.append(("read", col, token))
        if token[0] not in {"capture", "echo"}:
            events.append(("set", col))
    literal_devices = all(expr_body(name) is None for name in devices)
    for col, device in enumerate(devices):
        if literal_devices and device in devices[:col]:
            continue
        events.extend([("dispatch", col), ("apply", col)])
    return tuple(events)


def _row_effects(code, tables, iteration):
    effects = []
    for ins in code:
        op, args = ins.op, ins.args
        if op == "BUDGET_CHECK":
            continue
        col = args[0] if args else None
        if op == "EVAL_TABLE":
            table = _index(tables, args[1], "table")
            row = _index(table, iteration, "table row")
            # LLVM uses the first row's width for flattened indexing.
            _require(len(row) == len(table[0]), "nonrectangular trajectory")
            token = ("float64", pack(">d", _index(row, col, "table column")))
        elif op == "EVAL_F64":
            token = ("float64", pack(">d", args[1]))
        elif op in {"EVAL_EXPR", "EVAL_CAPTURE"}:
            token = ("expression" if op == "EVAL_EXPR" else "capture", args[1])
        elif op in {"EVAL_INHERIT", "EVAL_ECHO"}:
            token = ("phase" if op == "EVAL_INHERIT" else "echo",)
        else:
            labels = {"PARAM_SET": "set", "DISPATCH_DEVICE": "dispatch", "CAPTURE_APPLY": "apply"}
            _require(op in labels, f"unexpected row operation {op!r}")
            effects.append((labels[op], col))
            continue
        effects.append(("read", col, token))
    return tuple(effects)


def _expected_functions(program):
    """Project source preorders, cleanup and branch targets to structural PCs."""
    blocks = {id(m): i for i, m in enumerate(program.blocks)}
    tasks = [("main", program.matrices, "main", None)]
    reflexes = []
    for m in program.matrices:
        name = reflex_name(m.name)
        if name is not None:
            reflexes.append((name, len(tasks)))
            tasks.append((name, m.children, "reflex", m))
    yield "reflexes", tuple(reflexes)
    for name, body, kind, definition in tasks:
        operators = []

        def decls(items):
            return tuple(blocks[id(m)] for m in items if m.name in {"Vars", "Alias"} or struct_name(m.name) is not None)

        def declare(indices):
            for idx in indices:
                tag = program.blocks[idx].name
                operators.append(({"Vars": "DECL_VAR", "Alias": "DECL_ALIAS"}.get(tag, "DECL_STRUCT"), idx))

        def visit(items, scoped):
            operators.append(("DEPTH_ENTER",))
            locals_ = decls(items) if scoped else ()
            if locals_:
                operators.append(("SCOPE_PUSH", locals_, tuple(blocks[id(m)] for m in items)))
                declare(locals_)
            for m in items:
                if m.name == "Action":
                    if m.children:
                        visit(m.children, True)
                    else:
                        operators.append(("HEADER_BEGIN", blocks[id(m)]))
                elif is_control(m.name):
                    at = len(operators)
                    operators.append(None)
                    visit(m.children, True)
                    if m.name.startswith("while("):
                        operators.append(("JUMP", at))
                    operators[at] = ("BRANCH_COND", m.name[m.name.index("(")+1:-1], len(operators))
                elif is_parallel(m.name):
                    children = tuple(range(len(tasks), len(tasks) + len(m.children)))
                    operators.extend([("PAR_FORK", children), ("PAR_STEP", children), ("PAR_ABSORB",)])
                    for callee, child in zip(children, m.children):
                        tasks.append((f"parallel_{callee}", (child,), "branch", None))
            if locals_:
                operators.append(("SCOPE_POP",))
            operators.append(("DEPTH_LEAVE",))

        if kind == "main":
            operators.append(("RUN_ENTER", decls(body)))
        if kind == "reflex":
            indices = decls(body)
            operators.append(("SESSION_PUSH", blocks[id(definition)], indices))
            declare(indices)
            operators.append(("REFLEX_BIND",))
        visit(body, kind == "branch")
        if kind == "reflex":
            operators.extend([("SESSION_POP",), ("REFLEX_RET",)])
        else:
            operators.append(("RETURN",))
        yield name, tuple(operators)


def _control_projection(code):
    names = {"DEPTH_ENTER", "DEPTH_LEAVE", "SCOPE_PUSH", "SCOPE_POP", "SESSION_PUSH", "SESSION_POP",
             "RUN_ENTER", "REFLEX_BIND", "REFLEX_RET", "RETURN", "PAR_FORK", "PAR_STEP", "PAR_ABSORB",
             "BRANCH_COND", "JUMP", "HEADER_BEGIN", "DECL_ALIAS", "DECL_STRUCT", "DECL_VAR"}
    pcs = [pc for pc, ins in enumerate(code) if ins.op in names]
    operators = []
    for pc in pcs:
        op, args = code[pc].op, code[pc].args
        if op == "BRANCH_COND":
            body, target = args
            _require(code[target].op in {"BUDGET_CHECK", "SCOPE_POP", "DEPTH_LEAVE"},
                     f"condition jumps into an unprepared block at {pc}")
            operators.append((op, body, bisect_left(pcs, target)))
        elif op == "JUMP":
            _require(code[args[0]].op == "BUDGET_CHECK", f"unchecked loop backedge at {pc}")
            operators.append((op, bisect_left(pcs, args[0])))
        else:
            operators.append((op, *args))
    return tuple(operators)


def _check_rows(program):
    comparison = _Comparison()
    gaps = {}
    projection = list(_expected_functions(program))
    comparison.compare(projection.pop(0)[1], tuple(program.reflexes), "Reflex definition order")
    _require(len(projection) == len(program.functions), "wrong number of resumable functions")
    for fid, (function, expected) in enumerate(zip(program.functions, projection)):
        code = function.code
        matrix = None
        block = None
        source_index = 0
        previous = []
        headers = []
        loop_count = 0
        row_start = None
        loop_header = None
        row_interiors = set()
        header_plans, row_plans, dispatch_plans = {}, {}, {}

        def finish_matrix():
            if matrix is not None:
                expected_header = tuple((i, *split_action_column(head),
                                         any(row[i] not in {"-", ""} for row in matrix.data))
                                        for i, head in enumerate(matrix.header))
                comparison.compare(expected_header, tuple(headers), f"function {fid} block {block} headers")
                comparison.compare(len(matrix.data), source_index, f"function {fid} block {block} row count")

        for pc, ins in enumerate(code):
            op, args = ins.op, ins.args
            where = f"function {fid} pc {pc}"
            if op == "ERROR":
                raise VerificationError(f"Cannot validate a compiled source error at {where}: {args[0]}")
            if op in {"BRANCH_COND", "ROW_BEGIN", "HEADER_BEGIN", "HEADER_RESOLVE", "DISPATCH_DEVICE"} or op.startswith("EVAL_"):
                selector = (args[0] + 1,) if op == "DISPATCH_DEVICE" else ()
                _require(pc > 0 and code[pc-1].op == "BUDGET_CHECK" and code[pc-1].args == selector,
                         f"unchecked {op} at {where}")
            if row_start is not None and op != "ROW_YIELD":
                row_interiors.add(pc)
                continue
            if op == "HEADER_BEGIN":
                finish_matrix()
                block, = args
                matrix = _index(program.blocks, block, "matrix")
                source_index, previous, headers = 0, ["-"] * len(matrix.header), []
                parts = tuple(split_action_column(h) for h in matrix.header)
                devices = tuple(d for d, _ in parts)
                literal_header = all(expr_body(part) is None for pair in parts for part in pair)
                if literal_header:
                    observations = tuple((i, d, p, any(r[i] not in {"-", ""} for r in matrix.data))
                                         for i, (d, p) in enumerate(parts))
                    header_plans[pc] = (pc + 1 + 2 * len(parts), observations)
            elif op == "HEADER_RESOLVE":
                _require(matrix is not None, f"header outside matrix at {where}")
                headers.append(args)
            elif op == "TABLE_BEGIN":
                _require(matrix is not None and loop_count == 0, f"unexpected table at {where}")
                loop_count, = args
                _require(loop_count == len(matrix.data) and loop_count > 0, f"wrong trajectory length at {where}")
            elif op == "ROW_BEGIN":
                _require(matrix is not None, f"row outside matrix at {where}")
                row_start = pc + 1
                if loop_count:
                    loop_header = pc - 1
                    _require(loop_header >= 0 and code[loop_header].op == "BUDGET_CHECK", "unchecked table loop")
            elif op == "ROW_YIELD":
                _require(row_start is not None, f"yield outside row at {where}")
                row_interiors.add(pc)
                body = code[row_start:pc]
                # Existence of an effect index <= an evaluation/freeze index
                # is exactly the forbidden same-row causal edge.
                evals = [k for k, e in enumerate(body) if e.op.startswith("EVAL_") or e.op == "PARAM_SET"]
                effects = [k for k, e in enumerate(body) if e.op in {"DISPATCH_DEVICE", "CAPTURE_APPLY"}]
                if evals and effects:
                    gap = min(effects) - max(evals)
                    gaps.setdefault(gap, where)
                for iteration in range(loop_count or 1):
                    row = _index(matrix.rows, source_index + 1, "source row")
                    _require(len(previous) == len(row), "nonrectangular source")
                    previous = [old if raw == "-" else raw for old, raw in zip(previous, row)]
                    cells = tuple(_cell(raw) for raw in previous)
                    expected_row = _reference_row(cells, devices)
                    actual_row = _row_effects(body, program.tables, iteration)
                    comparison.compare(expected_row, actual_row, f"function {fid} block {block} row {source_index+1}")
                    captures = defaultdict(list)
                    eligible = literal_header
                    for col, token in enumerate(cells):
                        if token[0] in {"phase", "echo"}:
                            eligible = False
                        elif token[0] == "capture":
                            target, _, path = token[1][1:].partition("=")
                            reference = Reference(target, compat=program.compat)
                            if any(op != "field" for op,_ in reference._selectors) or not path or not all(path.split(".")):
                                eligible = False
                            frozen_keys = tuple(key for op,key in reference._selectors if op == "field")
                            captures[devices[col]].append((reference.name, frozen_keys, path))
                    row_plans[row_start-1] = (len(parts), eligible)
                    if eligible:
                        for offset, item in enumerate(body):
                            if item.op == "DISPATCH_DEVICE":
                                dispatch_plans[row_start+offset] = tuple(captures[devices[item.args[0]]])
                    source_index += 1
                row_start = None
            elif op == "TABLE_NEXT":
                _require(loop_count > 0 and args == (loop_header, loop_count), f"invalid trajectory backedge at {where}")
                loop_count = 0
            elif op.startswith("EVAL_") or op in {"PARAM_SET", "DISPATCH_DEVICE", "CAPTURE_APPLY"}:
                raise VerificationError(f"Malformed CIR: {op} outside a row at {where}")
        _require(row_start is None and not loop_count, f"unterminated row/table in function {fid}")
        finish_matrix()
        actual_plans = program.row_plans[fid]
        for name, wanted, actual in zip(("literal headers", "eligible rows", "frozen capture plans"),
                                        (header_plans, row_plans, dispatch_plans), actual_plans):
            comparison.compare(tuple(wanted.items()), tuple(actual.items()), f"function {fid} {name}")
        definition = next((i for i, m in enumerate(program.blocks)
                           if (reflex_name(m.name), fid) in program.reflexes), None)
        prebound = None
        if definition is not None:
            children = program.blocks[definition].children
            declarations = [m for m in children if m.name in {"Vars", "Alias"} or struct_name(m.name) is not None]
            if not declarations:
                prologue = {"BUDGET_CHECK", "SESSION_PUSH", "REFLEX_BIND", "DEPTH_ENTER"}
                first_pc = next(i for i, ins in enumerate(code) if ins.op not in prologue)
                prebound = (definition, code[first_pc].args[0] if first_pc in header_plans else None)
        comparison.compare(prebound, program.simple_reflexes.get(fid), f"function {fid} prebound entry/header")
        for ins in code:
            if ins.op in {"JUMP", "TABLE_NEXT", "BRANCH_COND"}:
                dest = ins.args[1 if ins.op == "BRANCH_COND" else 0]
                _require(dest not in row_interiors, "control transfer into an unprepared row")
        comparison.compare(expected, (function.name, _control_projection(code)), f"function {fid} control projection")
    if gaps:
        location = z.String("row_location")
        eval_pc, dispatch_pc = z.Ints("last_eval first_dispatch")
        alternatives = [z.And(location == loc, dispatch_pc - eval_pc == gap) for gap, loc in gaps.items()]
        yield prove("cir.row_atomicity", [z.Or(*alternatives)], eval_pc < dispatch_pc,
                    "Every emitted row's evaluations and index freezes precede all effects")
    yield comparison.check("cir.row_and_branch_refinement",
                           "All expanded source rows, header activation, exact binary64 tables, fork/Reflex order")


def _hex_magnitude(token):
    """Reconstruct a validated unsigned hexadecimal token independently of strtod."""
    mantissa, _, exponent = token[2:].lower().partition("p")
    whole, _, fraction = mantissa.partition(".")
    digits = (whole + fraction).lstrip("0")
    if not digits:
        return z.fpPlusZero(z.Float64())
    # A 9-digit exponent already exceeds any adjustment from an 8 MiB
    # mantissa. Avoid materializing unbounded integers or powers of two.
    power = int(exponent.lstrip("+-0")[:9] or "0")
    if exponent.startswith("-"):
        power = -power
    leading = power + 4 * (len(digits) - len(fraction) - 1)
    if leading > 1023:
        return z.fpPlusInfinity(z.Float64())
    if leading < -1078:  # Even a leading F.FFF... is below half the minimum subnormal.
        return z.fpPlusZero(z.Float64())
    # Starting at the first nonzero digit, 15 hex digits give at least 57
    # bits. Preserve all 53 significand bits, the rounding bit and a sticky bit.
    head = digits[:15]
    sticky = int(bool(digits[15:].strip("0")))
    significand = (int(head, 16) << 1) | sticky
    shift = leading - 4 * (len(head) - 1) - 1
    exact = z.RealVal(significand << max(shift, 0)) / (1 << max(-shift, 0))
    return z.fpRealToFP(z.RNE(), exact, z.Float64())


def _register_signature(root, text, locations, hex_literals):
    """Represent the source expression in postorder with exact literal bits."""
    # Independent of the producer's opcode and register mapping.
    ops = {"+": "ADD_OR_CONCAT", "-": "SUB_F64", "*": "MUL_F64", "/": "DIV_F64", "%": "FMOD_F64",
           "==": "EQ_SAME_TYPE", "!=": "NE_SAME_TYPE", "<": "LT_F64", "<=": "LE_F64", ">": "GT_F64",
           ">=": "GE_F64", "&&": "AND_LAZY", "||": "OR_LAZY", "index": "SELECT_INDEX",
           "not": "NOT_BOOL", "positive": "POS_F64", "negate": "NEG_F64", "field": "SELECT_FIELD",
           "variable": "READ"}
    regs, ids = [], {}
    pending = [(root, False)]
    while pending:
        node, ready = pending.pop()
        if not ready:
            pending.append((node, True))
            pending.extend((x, False) for x in reversed(node[1:]) if isinstance(x, tuple))
            continue
        if node[0] == "literal":
            val = node[1]
            if type(val) is bool:
                instruction = ("BOOL", val)
            elif type(val) is float:
                instruction = ("F64", pack(">d", val))
                if locations is not None:
                    start, end = locations[id(node)]
                    token = text[start:end].strip("() \t\r\n")
                    if token.startswith(("0x", "0X")):
                        hex_literals[token, instruction[1]] = None
            else:
                instruction = ("TEXT", val)
        else:
            instruction = (ops[node[0]], *(ids[id(x)] if isinstance(x, tuple) else x for x in node[1:]))
        ids[id(node)] = len(regs)
        regs.append(instruction)
    return tuple(regs)


def _graph_trees(program, comparison, hex_literals):
    bodies, captures = set(), set()
    for function in program.functions:
        for ins in function.code:
            if ins.op == "EVAL_EXPR":
                bodies.add(ins.args[1])
            if ins.op == "BRANCH_COND":
                bodies.add(ins.args[0])
            if ins.op == "HEADER_RESOLVE":
                bodies.update(body for text in ins.args[1:3] if (body := expr_body(text)) is not None)
            if ins.op == "EVAL_CAPTURE":
                captures.add(ins.args[1])
    initializers = {}
    for matrix in program.blocks:
        if matrix.name == "Vars" and "value" in matrix.header:
            column = matrix.header.index("value")
            for row in matrix.data:
                body = expr_body(row[column])
                if body is not None and body not in initializers:
                    initializers[body] = len(initializers)
    # Edge emission also binds lazy SQL declarations and run overrides.
    for _, kind, body, *_ in (*program.edge_base, *program.edge_overrides):
        if kind == "lazy" and body not in initializers:
            initializers[body] = len(initializers)
    if initializers or program.lazy_evaluators:
        comparison.compare(tuple(initializers.items()), tuple(program.lazy_evaluators.items()),
                           "lazy initializer dispatch IDs")
    bodies.update(initializers)
    _require(program.expressions.keys() == bodies and program.captures.keys() == captures,
             "incomplete expression or capture register map")

    def check_graph(source, graph, label, text, locations):
        # Python equality (and struct.pack) would silently accept True as 1.
        literal_types = {"F64": float, "BOOL": bool, "TEXT": str}
        for op, *args in graph.registers:
            if op in literal_types:
                _require(len(args) == 1 and type(args[0]) is literal_types[op], f"invalid {op} payload in {label}")
        actual = tuple((op, pack(">d", args[0])) if op == "F64" else (op, *args)
                       for op, *args in graph.registers)
        comparison.compare(_register_signature(source, text, locations, hex_literals), actual, label)
        # Invoke the same reconstruction as the emitter after checking refs.
        for idx, (op, *args) in enumerate(graph.registers):
            if op in literal_types or op == "READ":
                continue
            for arg in args[:1] if op == "SELECT_FIELD" else args:
                _require(type(arg) is int and 0 <= arg < idx, f"invalid register dependency in {label}")
        return graph.tree()

    for body in sorted(bodies):
        locations = {} if "0x" in body or "0X" in body else None
        source = Expression(body, compat=program.compat, locations=locations)._root
        yield body, check_graph(source, program.expressions[body], f"expression {body}", body, locations)
    for raw in sorted(captures):
        target, _, path = raw[1:].partition("=")
        locations = {} if "0x" in target or "0X" in target else None
        ref = Reference(target, compat=program.compat, locations=locations)
        capture = program.captures[raw]
        _require(capture.error is None, f"invalid capture {raw}")
        expected = tuple((op, expr if op == "field" else None) for op, expr in ref._selectors)
        actual = tuple((op, expr if op == "field" else None) for op, expr in capture.selectors)
        comparison.compare((ref.name, path, expected), (capture.name, capture.path, actual), raw)
        for idx, ((op, key), (actual_op, graph)) in enumerate(zip(ref._selectors, capture.selectors)):
            if op == actual_op == "index":
                yield raw, check_graph(key, graph, f"capture {raw} index {idx}", target, locations)


def _validate_folds(program):
    from pymybot.compiler.optimizations import fold_constants

    comparison = _Comparison()
    hex_literals = {}
    obligations = []
    location = z.Int("fold_ordinal")
    fp = z.Float64()
    ops = {"+": z.fpAdd, "-": z.fpSub, "*": z.fpMul}
    for body, root in _graph_trees(program, comparison, hex_literals):
        candidate = fold_constants(root)
        if not candidate:
            continue
        reference = {}
        pending = [(root, False)]
        while pending:
            node, exiting = pending.pop()
            op = node[0]
            if not exiting:
                pending.append((node, True))
                pending.extend((child, False) for child in node[1:] if isinstance(child, tuple))
                continue
            if op == "literal" and type(node[1]) is float:
                bits = int.from_bytes(pack(">d", node[1]), "big")
                reference[id(node)] = (z.fpBVToFP(z.BitVecVal(bits, 64), fp), 1)
            elif op in ops and id(node[1]) in reference and id(node[2]) in reference:
                left, nleft = reference[id(node[1])]
                right, nright = reference[id(node[2])]
                # Frames entered for this binary node at phase 0, 1, 2.
                reference[id(node)] = (ops[op](z.RNE(), left, right), nleft + nright + 3)
            if id(node) not in candidate:
                continue
            _require(id(node) in reference, f"fold is not pure literal arithmetic in {body[:120]}")
            value, steps = reference[id(node)]
            actual = candidate[id(node)]
            bits = int.from_bytes(pack(">d", actual.value), "big")
            obligations.append(z.Implies(location == len(obligations),
                                         z.And(finite(value), z.fpToIEEEBV(value) == z.BitVecVal(bits, 64),
                                               z.IntVal(actual.steps) == steps)))
        _require(candidate.keys() <= reference.keys(), "fold references a missing or impure expression")
    if comparison.pairs:
        yield comparison.check("cir.expression_graphs", "Source AST and emitted registers for cells, headers, frozen indices and lazy initializers")
    if hex_literals:
        ordinal = z.Int("hex_ordinal")
        claims = []
        for i, (token, bits) in enumerate(hex_literals):
            rounded = _hex_magnitude(token)
            expected = z.BitVecVal(int.from_bytes(bits, "big"), 64)
            claims.append(z.Implies(ordinal == i, z.And(finite(rounded), z.fpToIEEEBV(rounded) == expected)))
        yield prove("cir.hex_literals", [], z.And(*claims),
                    "Expression hex magnitudes reconstructed from source spans and rounded to binary64 by Z3")
    if obligations:
        yield prove("cir.constant_folds", [], z.And(*obligations),
                    "Every production fold on every distinct emitted expression; binary64 bits and eval-step count")


def verify_program(program):
    """Check this program against its expanded source and reject malformed CFGs."""
    _require(program.functions, "missing main entry")
    return [*graph_contracts(program), _check_cycles(program), *_check_rows(program), *_validate_folds(program)]
