"""Translation checks over LLVM's verified, optimized instruction graph.

Read ABI call targets from the target layout and loaded vtable slot. Source-site
metadata identifies a CIR location; it never establishes an instruction's effect.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
import re
from struct import pack

import z3 as z
from llvmlite import binding as llvm

from pymybot.compiler.abi import OPERATIONS
from .model import VerificationError, finite, prove


def _const(v):
    return v.get_constant_value() if v.value_kind.name in {"constant_int", "constant_fp"} else None


def _signed(v):
    value = _const(v)
    if value is None:
        return None
    bits = v.type.type_width
    return value if value < 1 << (bits - 1) else value - (1 << bits)


def _ops(i):
    return list(i.operands)


def _reachable(entry, edges, stops=()):
    seen = set()
    todo = [entry]
    while todo:
        node = todo.pop()
        if node in seen or node in stops:
            continue
        seen.add(node)
        todo.extend(edges.get(node, ()))
    return seen


@dataclass
class Call:
    name: str
    args: tuple


class Function:
    def __init__(self, fn, module):
        self.name = fn.name
        self.rt = next(iter(fn.arguments), None)
        self.args = tuple(fn.arguments)
        self.blocks = {b.name: tuple(b.instructions) for b in fn.blocks}
        self.entry = next(iter(self.blocks))
        self.defs = {i: i for instructions in self.blocks.values() for i in instructions}
        self.at = {i: b for b, instructions in self.blocks.items() for i in instructions}
        self.calls = {}
        self.sites = {}
        self.regs = {}
        self.roots = {}
        self.edges = {}
        self.pred = defaultdict(set)
        self.branch = {}
        self.module = module
        # LLVM prints an individual instruction with local metadata numbering.
        # The complete function uses the module's canonical metadata IDs.
        annotated = iter(line for line in str(fn).splitlines() if re.search(r"!mt\.(site|reg|root) !\d+", line))
        for b, instructions in self.blocks.items():
            end = instructions[-1]
            operands = _ops(end)
            self.edges[b] = [v.name for v in operands if v.value_kind.name == "basic_block"]
            for dst in self.edges[b]:
                self.pred[dst].add(b)
            if end.opcode == "br" and len(operands) == 3:
                self.branch[b] = (operands[0], operands[2].name, operands[1].name)
            for i in instructions:
                line = next(annotated) if re.search(r"!mt\.(site|reg|root) !\d+", str(i)) else ""
                for tag, dest in (("site", self.sites), ("reg", self.regs), ("root", self.roots)):
                    if m := re.search(r"!mt\." + tag + r" !(\d+)", line):
                        dest[i] = module.metadata.get(int(m[1]))
                if i.opcode == "call":
                    args = _ops(i)
                    called = args.pop()
                    if called.value_kind.name == "function":
                        name = called.name
                    else:
                        name = self.slot(called)
                    self.calls[i] = Call(name, tuple(args))
        self.doms = self._doms()
        self._edge_cache = {}

    def _doms(self):
        live = _reachable(self.entry, self.edges)
        dom = {b: set(live) for b in live}
        dom[self.entry] = {self.entry}
        changed = True
        while changed:
            changed = False
            for b in self.blocks:
                if b not in live or b == self.entry:
                    continue
                ins = [dom[p] for p in self.pred[b] if p in live]
                new = {b} | set.intersection(*ins)
                if dom[b] != new:
                    dom[b] = new
                    changed = True
        return dom

    def edge_dominates(self, src, dst, block):
        if dst not in self.doms[block]:
            return False
        if self.pred[dst] == {src}:
            return True
        edge = src, dst
        if edge not in self._edge_cache:
            edges = self.edges | {src: [x for x in self.edges[src] if x != dst]}
            self._edge_cache[edge] = _reachable(self.entry, edges)
        return block not in self._edge_cache[edge]

    def ptr_field(self, ptr):
        """Return byte/typed GEP indices relative to runtime argument zero."""
        gep = self.defs.get(ptr)
        if gep is None or gep.opcode != "getelementptr":
            return None
        values = _ops(gep)
        if values[0] != self.rt:
            return None
        offsets = tuple(_const(v) for v in values[1:])
        return offsets if None not in offsets else None

    def slot(self, ptr):
        ld = self.defs.get(ptr)
        if ld is None or ld.opcode != "load":
            return "indirect"
        field = self.ptr_field(_ops(ld)[0])
        if field is None:
            return "indirect"
        width = self.module.ptrsize
        if len(field) == 1:
            idx, rem = divmod(field[0] - 2 * width, width)
            if rem:
                return "indirect"
        elif field[:2] == (0, 2) and len(field) == 3:
            idx = field[2]
        else:
            return "indirect"
        return OPERATIONS[idx] if 0 <= idx < len(OPERATIONS) else "indirect"


class Graph:
    def __init__(self, module):
        module.verify()
        self.text = str(module)
        self.metadata = {
            int(n): tuple(map(int, vals))
            for n, *vals in re.findall(r"^!(\d+) = !\{i32 (-?\d+), i32 (-?\d+)\}", self.text, re.M)
        }
        defined = [f for f in module.functions if not f.is_declaration]
        first_ptr = next(a for f in defined for a in f.arguments if a.type.is_pointer)
        layout = llvm.create_target_data(module.data_layout)
        self.ptrsize = layout.get_abi_size(first_ptr.type)
        # At O2 LLVM erases the identified runtime type and emits byte GEPs.
        # Use the selected target's layout, including its 64-bit alignment.
        fields = f"i32, ptr, [{len(OPERATIONS)} x ptr], ptr, i64, i32, i32, i32, i32, i8, i8, i32, i32, ptr, i32, i8"
        with llvm.parse_assembly("@layout = external global {" + fields + "}") as abi:
            t = next(iter(abi.global_variables)).global_value_type
            self.runtime_offsets = [layout.get_element_offset(t, i) for i, _ in enumerate(t.elements)]
        self.fns = {fn.name: Function(fn, self) for fn in defined}


def _site_claim(name, checks, scope):
    # A location string in a SAT model makes a mutation immediately actionable.
    witness = z.String("llvm_location")
    return prove(name, [], z.And(*[z.Implies(witness == location, predicate) for location, predicate in checks]), scope)


class Predicates:
    """Interpret the emitted fcmp/boolean subset; unsupported conditions are fresh."""

    def __init__(self, f):
        self.f = f
        self.cache = {}
        self.fp_unknown = {}
        self.bool_unknown = {}

    def fp(self, v):
        if (n := _const(v)) is not None:
            return z.FPVal(n, z.Float64())
        if v in self.fp_unknown:
            return self.fp_unknown[v]
        # Break cyclic phis conservatively. LLVM can clone one fneg onto
        # several incoming edges while testing the original divisor for zero.
        self.fp_unknown[v] = z.FP(f"f{len(self.fp_unknown)}", z.Float64())
        inst = self.f.defs.get(v)
        op = self.f.calls.get(v)
        if op and op.name.startswith("llvm.fabs."):
            self.fp_unknown[v] = z.fpAbs(self.fp(op.args[0]))
        elif inst is not None and inst.opcode == "fneg":
            self.fp_unknown[v] = z.fpNeg(self.fp(_ops(inst)[0]))
        elif inst is not None and inst.opcode == "phi":
            incoming = [self.fp(a) for a in inst.operands]
            if all(term.eq(incoming[0]) for term in incoming):
                self.fp_unknown[v] = incoming[0]
        return self.fp_unknown[v]

    def condition(self, v):
        if v in self.cache:
            return self.cache[v]
        inst = self.f.defs.get(v)
        if _const(v) is not None:
            return z.BoolVal(bool(_const(v)))
        if inst is not None and inst.opcode == "fcmp":
            op = re.search(r"\bfcmp (\w+) ", str(inst))[1]
            a, b = [self.fp(i) for i in inst.operands]
            isnan = z.Or(z.fpIsNaN(a), z.fpIsNaN(b))
            rel = {
                "eq": z.fpEQ,
                "ne": lambda x, y: z.Not(z.fpEQ(x, y)),
                "lt": z.fpLT,
                "le": z.fpLEQ,
                "gt": z.fpGT,
                "ge": z.fpGEQ,
            }
            if op in {"uno", "ord"}:
                value = isnan if op == "uno" else z.Not(isnan)
            elif op[1:] in rel and op[0] in "ou":
                cmp = rel[op[1:]](a, b)
                value = z.Or(isnan, cmp) if op[0] == "u" else z.And(z.Not(isnan), cmp)
            else:
                raise VerificationError(f"Unsupported floating comparison {op}")
        elif inst is not None and inst.opcode in {"and", "or", "xor"} and str(inst.type) == "i1":
            a, b = [self.condition(i) for i in inst.operands]
            value = {"and": z.And, "or": z.Or, "xor": z.Xor}[inst.opcode](a, b)
        else:
            if v not in self.bool_unknown:
                self.bool_unknown[v] = z.Bool(f"b{len(self.bool_unknown)}")
            value = self.bool_unknown[v]
        self.cache[v] = value
        return value

    def path(self, block):
        dom = self.f.doms[block]
        conditions = []
        for parent in dom:
            if parent == block or parent not in self.f.branch:
                continue
            cond, yes, no = self.f.branch[parent]
            if self.f.edge_dominates(parent, yes, block):
                conditions.append(self.condition(cond))
            elif self.f.edge_dominates(parent, no, block):
                conditions.append(z.Not(self.condition(cond)))
        return z.And(*conditions)


def _error_only(f, entry):
    """Does every path enter a definite error pad before any other effect?"""
    live = _reachable(
        entry,
        f.edges,
        {
            f.at[i]
            for i, c in f.calls.items()
            if c.name == "set_error"
            and all(
                earlier not in f.calls or f.calls[earlier].name.startswith("llvm.")
                for earlier in f.blocks[f.at[i]][: f.blocks[f.at[i]].index(i)]
            )
        },
    )
    for b in live:
        if not f.edges[b] or any(i in f.calls and not f.calls[i].name.startswith("llvm.") for i in f.blocks[b]):
            return False
    try:
        tuple(TopologicalSorter({b: set(f.edges[b]) & live for b in live}).static_order())
    except CycleError:
        return False
    return True


def _fp_checks(graph):
    checks = []
    for f in graph.fns.values():
        pred = Predicates(f)
        users = defaultdict(list)
        for inst in f.defs:
            for v in inst.operands:
                users[v].append(inst)
        for i in f.defs:
            if i.opcode not in {"fdiv", "frem"}:
                continue
            at = f.at[i]
            divisor = pred.fp(_ops(i)[1])
            result = pred.fp(i)
            label = f"{f.name}/{at}/{i.opcode}"
            checks.append((label + "/divisor", z.Implies(pred.path(at), z.Not(z.fpIsZero(divisor)))))
            # Trace the guard predicates through to their branch or value sink.
            # A comparison can also become an observable Boolean parameter.
            pending = [(i, use) for use in users[i]]
            seen = set()
            while pending:
                source, u = pending.pop()
                if (source, u) in seen:
                    continue
                seen.add((source, u))
                call = f.calls.get(u)
                if (call and call.name.startswith("llvm.fabs.")) or u.opcode in {"fcmp", "and", "or", "xor"}:
                    pending.extend((u, use) for use in users[u])
                    continue
                if u.opcode == "br":
                    b = f.at[u]
                    cond, yes, no = f.branch[b]
                    for dst, direction in [(yes, True), (no, False)]:
                        if not _error_only(f, dst):
                            path = z.And(pred.path(b), pred.condition(cond) == direction)
                            checks.append((f"{label}/branch/{b}->{dst}", z.Implies(path, finite(result))))
                    continue
                if u.opcode == "phi":
                    uses = [p.name for arg, p in zip(u.operands, u.incoming_blocks) if arg == source]
                else:
                    uses = [f.at[u]]
                for block in uses:
                    checks.append((label + "/use/" + block, z.Implies(pred.path(block), finite(result))))
    return _site_claim(
        "llvm.fp_guards", checks, "Postopt fdiv/frem divisors and finite-result guards on SSA value uses"
    )


def _err_return(f, live, value, block, seen=None):
    """Can this SSA value reach a negative return on a cleanup-free path?"""
    if (const := _signed(value)) is not None:
        return const < 0
    ins = f.defs.get(value)
    if ins is not None and ins.opcode == "phi":
        visited = set() if seen is None else seen
        if ins in visited:
            return True
        return any(
            _err_return(f, live, v, p.name, visited | {ins})
            for v, p in zip(ins.operands, ins.incoming_blocks)
            if p.name in live
        )
    # A checked status on its success edge has a known nonnegative sign.
    for ancestor in f.doms[block]:
        if ancestor == block or ancestor not in f.branch:
            continue
        cond, yes, no = f.branch[ancestor]
        cmp = f.defs.get(cond)
        if cmp is None or cmp.opcode != "icmp":
            continue
        a, b = _ops(cmp)
        if a != value:
            continue
        txt = str(cmp)
        if ("icmp slt " in txt and _signed(b) == 0 and f.edge_dominates(ancestor, no, block)) or (
            "icmp sgt " in txt and _signed(b) == -1 and f.edge_dominates(ancestor, yes, block)
        ):
            return False
    return True


def _child_pointer(f, value, seen=None):
    """Match every origin of a delegated pointer against child or children[i]."""
    seen = set() if seen is None else seen
    if value in seen:
        return False
    i = f.defs.get(value)
    if i is None:
        return False
    if i.opcode == "phi":
        return all(_child_pointer(f, x, seen | {value}) for x in i.operands)
    if i.opcode != "load":
        return False
    (ptr,) = i.operands
    if _frame_field(f, ptr, 5):
        return True
    addr = f.defs.get(ptr)
    if addr is None:
        return False
    if addr.opcode == "getelementptr":
        array = _ops(addr)[0]
    else:
        array = ptr  # optimized index zero
    source = f.defs.get(array)
    return source is not None and source.opcode == "load" and _frame_field(f, _ops(source)[0], 6)


def _is_budget_call(f, inst):
    call = f.calls.get(inst)
    return call is not None and call.name in {"budget_check", "eval_step"}


def _fail_route(f, start, index, failed):
    """Trace a negative callback result until the first cleanup or forbidden effect."""
    todo = [(start, index, frozenset({failed}))]
    seen = set()
    dependencies = {}
    while todo:
        state = todo.pop()
        b, at, negative = state
        if state in seen:
            continue
        seen.add(state)
        terminated = False
        for i in f.blocks[b][at:]:
            c = f.calls.get(i)
            if c and c.name == "unwind":
                terminated = True
                break
            if c and not c.name.startswith("llvm.") or i.opcode == "ret":
                return False
        if terminated:
            continue
        ds = f.edges[b]
        if b in f.branch:
            condition, yes, no = f.branch[b]
            truth = _negative_condition(f, condition, negative)
            if truth is not None:
                ds = [yes if truth else no]
        if not ds:
            return False
        next_states = []
        for dst in ds:
            aliases = set(negative)
            for phi in f.blocks[dst]:
                if phi.opcode != "phi":
                    break
                aliases.discard(phi)
                if any(arg in negative and pred.name == b for arg, pred in zip(phi.operands, phi.incoming_blocks)):
                    aliases.add(phi)
            next_states.append((dst, 0, frozenset(aliases)))
        dependencies[state] = next_states
        todo.extend(next_states)
    # Every failure path must reach cleanup, even if a changed branch points
    # back to a block already inspected from another predecessor.
    try:
        tuple(TopologicalSorter(dependencies).static_order())
    except CycleError:
        return False
    return True


def _negative_condition(f, condition, negative):
    if _const(condition) is not None:
        return bool(_const(condition))
    cmp = f.defs.get(condition)
    if cmp is None or cmp.opcode != "icmp":
        return None
    a, b = _ops(cmp)
    if a not in negative or (_const(b) is None):
        return None
    predicate = str(cmp).split("icmp ", 1)[1].split()[0]
    n = _signed(b)
    if n >= 0 and predicate in {"eq", "sgt", "sge", "slt", "sle", "ne"}:
        return predicate in {"slt", "sle", "ne"}
    if n == -1 and predicate in {"sle", "sgt"}:
        return predicate == "sle"
    return None


def _unwind_checks(graph):
    checks = []
    for f in graph.fns.values():
        if not f.name.startswith(("mt_step_", "mt_expr_", "mt_capture_", "mt_ssa_")):
            continue
        cleaned = {f.at[i] for i, c in f.calls.items() if c.name == "unwind"}
        live = _reachable(f.entry, f.edges, cleaned)
        for ins, c in f.calls.items():
            if (c.name in OPERATIONS or c.name.startswith("mt_")) and c.name != "unwind":
                b = f.at[ins]
                clean = _fail_route(f, b, f.blocks[b].index(ins) + 1, ins)
                checks.append((f.name + "/" + b + "/" + c.name + "/error", z.IntVal(int(clean)) == 1))
        for b, instructions in f.blocks.items():
            if instructions[-1].opcode == "ret" and b in live:
                value = _ops(instructions[-1])[0]
                checks.append((f.name + "/" + b, not _err_return(f, live, value, b)))
    return _site_claim(
        "llvm.unwind_balance",
        checks,
        "Negative step/expression frame returns require an ABI unwind on the incoming path",
    )


def _frame_field(f, ptr, idx, base_frame=None):
    args = f.args
    if len(args) < 2:
        return False
    frame = args[1] if base_frame is None else base_frame
    if idx == 0 and ptr == frame:
        return True
    inst = f.defs.get(ptr)
    if inst is None or inst.opcode != "getelementptr":
        return False
    base, *indices = _ops(inst)
    if base != frame:
        return False
    offsets = tuple(_const(i) for i in indices)
    width = f.module.ptrsize
    first_pointer = (20 + width - 1) // width * width
    address = idx * 4 if idx < 5 else first_pointer + (idx - 5) * width
    if idx >= 10:
        address = first_pointer + 5 * width + (idx - 10) * 4
    # Frame 7 is a 32-bit ID; the next pointer takes the same padded slot.
    return offsets in {(0, idx), (address,)}


def _child_choice(f, block, child):
    """The host starts a row with no outstanding Reflex; only dispatch creates one."""
    if block not in f.branch:
        return f.edges[block]
    cond, yes, no = f.branch[block]
    cmp = f.defs.get(cond)
    if cmp is None or cmp.opcode != "icmp":
        return [yes, no]
    a, b = _ops(cmp)
    if b.value_kind.name != "constant_pointer_null":
        return [yes, no]
    load = f.defs.get(a)
    if load is None or load.opcode != "load" or not _frame_field(f, _ops(load)[0], 5):
        return [yes, no]
    eq = "icmp eq " in str(cmp)
    return [yes if eq == (not child) else no]


def _slot_column(f, ptr, field):
    offset = 0
    while (gep := f.defs.get(ptr)) is not None and gep.opcode == "getelementptr":
        base, *raw = _ops(gep)
        nums = tuple(_const(v) for v in raw)
        text = str(gep)
        if None in nums:
            return None
        if "i8, ptr" in text and len(nums) == 1:
            offset += nums[0]
        elif "%mt_val" in text and len(nums) == 1:
            offset += nums[0] * 16
        elif "%mt_val" in text and len(nums) == 2 and nums[1] == 2:
            offset += nums[0] * 16 + 8
        else:
            return None
        ptr = base
    load = f.defs.get(ptr)
    if load is None or load.opcode != "load" or not _frame_field(f, _ops(load)[0], field):
        return None
    col, rem = divmod(offset - 8, 16)
    return col if rem == 0 and col >= 0 else None


def _row_requirements(code):
    """Required successful row observations. Source producers and columns stay explicit."""
    expected = []
    for pc, ins in code:
        op, a = ins.op, ins.args
        if op == "ROW_BEGIN":
            expected.append((pc, {"param_begin_row"}, None))
        elif op in {"EVAL_F64", "EVAL_TABLE", "EVAL_CAPTURE", "EVAL_ECHO", "EVAL_INHERIT"}:
            expected.append(
                (
                    pc,
                    {
                        "EVAL_F64": {"param_set_f64", "buffer_store"},
                        "EVAL_TABLE": {"param_set_f64", "buffer_store"},
                        "EVAL_CAPTURE": {"capture_freeze"},
                        "EVAL_ECHO": {"mark_echo"},
                        "EVAL_INHERIT": {"param_inherit"},
                    }[op],
                    a[0],
                )
            )
        elif op == "EVAL_EXPR":
            expected.append((pc, {"param_set_value", "buffer_store", "param_set_f64"}, a[0]))
        elif op in {"DISPATCH_DEVICE", "CAPTURE_APPLY"}:
            expected.append((pc, {"dispatch_device"} if op == "DISPATCH_DEVICE" else {"capture_apply"}, a[0]))
        elif op == "ROW_YIELD":
            expected.append((pc, {"yield"}, None))
    return expected


def _capability_edges(fn, flags, frame_fields=None):
    """Specialize the CFG to constant run capabilities and trusted frame markers."""
    frame_fields = frame_fields or {}

    def flag(value):
        if (n := _const(value)) is not None:
            return n
        i = fn.defs.get(value)
        if i is None:
            return None
        if i.opcode == "load":
            ptr = _ops(i)[0]
            offset = fn.ptr_field(ptr)
            for field, state in flags.items():
                if offset in {(0, field), (fn.module.runtime_offsets[field],)}:
                    return int(state)
            for field, state in frame_fields.items():
                if _frame_field(fn, ptr, field):
                    return state
            return None
        if i.opcode not in {"icmp", "and", "or", "xor"}:
            return None
        left, right = (flag(arg) for arg in i.operands)
        if i.opcode == "and" and (left == 0 or right == 0):
            return 0
        if i.opcode == "or" and str(i.type) == "i1" and (left == 1 or right == 1):
            return 1
        if left is None or right is None:
            return None
        if i.opcode == "icmp":
            if "icmp eq " in str(i):
                return int(left == right)
            if "icmp ne " in str(i):
                return int(left != right)
            return None
        return {"and": left & right, "or": left | right, "xor": left ^ right}[i.opcode]

    edges = fn.edges.copy()
    for block, (condition, yes, no) in fn.branch.items():
        enabled = flag(condition)
        if enabled is not None:
            edges[block] = [yes if enabled else no]
    return edges


def _call_prologue(program, fid, fn, checks):
    if fid not in dict(program.reflexes).values():
        return
    code = program.functions[fid].code
    expected_header = program.simple_reflexes.get(fid, (None, None))[1]
    marker = 0 if expected_header is None else expected_header + 1
    # Clearing both markers must expose every ordinary ABI callback. A match
    # for this one prevalidated block can suppress precisely its header call.
    modes = [(False, 0, 0), (True, 0, 0), (True, 1, 0)]
    if marker:
        modes.extend([(True, 1, marker), (True, 1, marker + 1)])
    for planned, prebound, ready in modes:
        edges = _capability_edges(fn, {10: planned, 15: planned}, {10: prebound, 11: ready})
        live = _reachable(fn.entry, edges)
        for pc, ins in enumerate(code):
            if ins.op == "HEADER_BEGIN" and pc in program.row_plans[fid][0]:
                callback = "static_header"
                expected = planned and not (marker and ins.args[0] == expected_header and ready == marker)
            elif ins.op in {"SESSION_PUSH", "SESSION_POP", "REFLEX_BIND"}:
                callback = ins.op.lower()
                expected = not (fid in program.simple_reflexes and prebound)
            else:
                continue
            actual = any(
                call.name == callback and fn.sites.get(i) == (fid, pc) and fn.at[i] in live
                for i, call in fn.calls.items()
            )
            checks.append((f"{fn.name}/prologue-{int(planned)}-{prebound}-{ready}/{pc}/{callback}", actual == expected))


def _base_pointer(fn, value):
    """Strip pointer reinterpretations and address-preserving zero GEPs."""
    while (inst := fn.defs.get(value)) is not None:
        raw = _ops(inst)
        if inst.opcode == "bitcast" or inst.opcode == "getelementptr" and all(_const(a) == 0 for a in raw[1:]):
            value = raw[0]
        else:
            break
    return value


def _correct_table(fn, value, rows):
    base = _base_pointer(fn, value)
    if base.value_kind.name != "global_variable":
        return False
    definition = str(base)
    count = sum(map(len, rows))
    if f"constant [{count} x double]" not in definition:
        return False
    if "zeroinitializer" in definition:
        actual = [bytes(8)] * count
    else:
        tokens = re.findall(r"\bdouble (0x[0-9A-Fa-f]+|[-+0-9.eE]+)(?=[,\]])", definition)
        actual = [bytes.fromhex(token[2:]) if token.startswith("0x") else pack(">d", float(token)) for token in tokens]
    return actual == [pack(">d", value) for row in rows for value in row]


def _table_resume(fn, call, status, destination):
    """Track the callback's known result to the first distinct statement."""
    block = fn.at[call]
    todo = [(block, fn.blocks[block].index(call) + 1)]
    visited = set()
    dependencies = {}
    while todo:
        state = todo.pop()
        if state in visited:
            continue
        visited.add(state)
        b, start = state
        if b.startswith(f"pc_{destination}_") and "." not in b:
            continue
        for inst in fn.blocks[b][start:]:
            if inst.opcode == "store" and _ops(inst)[0] == call:
                ptr = fn.defs.get(_ops(inst)[1])
                if ptr is not None and ptr.opcode == "alloca":
                    continue
            if inst in fn.calls or inst.opcode in {"ret", "store"}:
                return False
        out = fn.edges[b]
        if b in fn.branch:
            cond, yes, no = fn.branch[b]
            cmp = fn.defs.get(cond)
            if cmp is not None and cmp.opcode == "icmp":
                a, v = _ops(cmp)
                rhs = _signed(v)
                if a == call and rhs is not None:
                    pred = str(cmp).split("icmp ", 1)[1].split()[0]
                    outcome = {
                        "eq": status == rhs,
                        "ne": status != rhs,
                        "slt": status < rhs,
                        "sgt": status > rhs,
                        "sle": status <= rhs,
                        "sge": status >= rhs,
                    }.get(pred)
                    if outcome is not None:
                        out = [yes if outcome else no]
        if not out:
            return False
        dependencies[state] = [(dst, 0) for dst in out]
        todo.extend(dependencies[state])
    try:
        tuple(TopologicalSorter(dependencies).static_order())
    except CycleError:
        return False
    return True


def _optional_pointer(fn, call):
    target = _ops(call)[-1]
    site = fn.at[call]
    for b in fn.doms[site]:
        if b not in fn.branch:
            continue
        condition, yes, no = fn.branch[b]
        cmp = fn.defs.get(condition)
        if cmp is None or cmp.opcode != "icmp":
            continue
        ptr, null = _ops(cmp)
        if ptr == target and null.value_kind.name == "constant_pointer_null":
            edge = yes if "icmp ne " in str(cmp) else no if "icmp eq " in str(cmp) else None
            if edge and fn.edge_dominates(b, edge, site):
                return True
    return False


def _table_effects(fn, program, fid, code, sites, covered, checks):
    for end, ins in enumerate(code):
        if ins.op != "TABLE_NEXT":
            continue
        start, length = ins.args
        tid = code[start + 3].args[1]
        rows = program.tables[tid]
        if fid == 0 and any(k == "numeric_row" for _, k, _ in sites[start]):
            checks.append(
                (f"{fn.name}/{start}/table-hook-coverage", any(k == "numeric_table" for _, k, _ in sites[start - 1]))
            )
        for pc, kind in ((start, "numeric_row"), (start - 1, "numeric_table")):
            for call, name, actual_id in sites[pc]:
                if name != kind:
                    continue
                args = fn.calls[call].args
                prefix = f"{fn.name}/{pc}/{kind}"
                covered.add(call)
                checks.append((prefix + "/descriptor", actual_id == tid and _const(args[3]) == len(rows[0])))
                checks.append((prefix + "/optional-hook", _optional_pointer(fn, call)))
                if kind == "numeric_table":
                    checks.extend(
                        [
                            (prefix + "/root-only", fid == 0),
                            (prefix + "/rows", _const(args[6]) == length == len(rows)),
                            (prefix + "/data", _correct_table(fn, args[4], rows)),
                            (prefix + "/complete", _table_resume(fn, call, 0, end + 1)),
                            (prefix + "/fallback", _table_resume(fn, call, 2, start)),
                        ]
                    )


def _row_path(fn, edges, starts, observed, req, code, begin, end, label):
    transitions = set()
    for start in starts:
        todo = [(fn.at[start], fn.blocks[fn.at[start]].index(start) + 1, 0, False)]
        seen = set()
        while todo:
            state = todo.pop()
            if state in seen:
                continue
            seen.add(state)
            b, index, last, child = state
            instructions = fn.blocks[b]
            if index == len(instructions):
                # A dispatch returning WAIT (2) owns a continuation at the
                # same dispatch PC, just like a suspended child. Admit only
                # the equality edge of the actual, last observed dispatch.
                wait_edge = None
                if b in fn.branch:
                    cond, yes, no = fn.branch[b]
                    cmp = fn.defs.get(cond)
                    if cmp is not None and cmp.opcode == "icmp":
                        value, status = _ops(cmp)
                        owner = fn.defs.get(value)
                        if (_const(status) == 2 and observed.get(owner) == last and owner in fn.calls
                                and fn.calls[owner].name in {"dispatch_device", "row_dispatch"}):
                            if "icmp eq " in str(cmp):
                                wait_edge = yes
                            elif "icmp ne " in str(cmp):
                                wait_edge = no
                for dst in _child_choice(fn, b, child):
                    if dst in edges[b]:
                        todo.append((dst, 0, last, child or dst == wait_edge))
                continue
            inst = instructions[index]
            call = fn.calls.get(inst)
            if call and call.name in {"unwind", "set_error"}:
                continue
            invalid = len(req) + 1
            if inst.opcode == "ret":
                transitions.add((last, invalid))
                continue
            if inst.opcode == "store" and _frame_field(fn, _ops(inst)[1], 0):
                resume = _const(_ops(inst)[0])
                if resume is not None and begin <= resume < end and code[resume].op == "DISPATCH_DEVICE":
                    if not child or req[last][0] != resume:
                        transitions.add((last, invalid))
                    continue
            ix = observed.get(inst)
            if ix is not None:
                transitions.add((last, ix))
                if ix == len(req) - 1 or ix <= last or ix == invalid:
                    continue
                last = ix
            if call and call.name in {"dispatch_device", "row_dispatch"}:
                todo.append((b, index + 1, last, True))
                child = False
            elif call and call.name == "reflex_return":
                child = False
            todo.append((b, index + 1, last, child))
    left, right = z.Ints("observed_previous observed_next")
    alternatives = [z.And(left == src, right == dst) for src, dst in transitions]
    return label, z.Implies(z.Or(*alternatives), right == left + 1)


def _effect_checks(program, graph):
    checks = []
    effect_names = {
        "param_begin_row",
        "param_set_f64",
        "param_set_value",
        "capture_freeze",
        "mark_echo",
        "param_inherit",
        "dispatch_device",
        "capture_apply",
        "numeric_row",
        "numeric_table",
        "row_dispatch",
        "static_header",
    }
    for fid, func in enumerate(program.functions):
        fn = graph.fns.get(f"mt_step_{fid}")
        if fn is None:
            raise VerificationError(f"Optimized module lost step function {fid}")
        code = func.code
        headers, plans, dispatches = program.row_plans[fid]
        if fid == 0 and (program.gain_graphs or program.graph_controls):
            # The numeric-only host must refuse before any external driver call.
            counts = [_const(c.args[3]) for c in fn.calls.values() if c.name == "run_enter"]
            expected = len(program.reflexes) + len(program.gain_graphs) + len(program.graph_controls)
            checks.append(("run_enter/local targets", counts == [expected]))
        sites = defaultdict(list)
        covered = set()
        for inst, c in fn.calls.items():
            site = fn.sites.get(inst)
            clear = c.name.startswith("llvm.memset.") and site is not None
            if not clear and c.name not in effect_names:
                continue
            if not site or site[0] != fid:
                checks.append((f"{fn.name}/{fn.at[inst]}/unmapped-{c.name}", False))
                continue
            pc = site[1]
            if clear:
                base = fn.defs.get(_base_pointer(fn, c.args[0]))
                valid = (
                    pc in plans
                    and base is not None
                    and base.opcode == "load"
                    and _frame_field(fn, _ops(base)[0], 9)
                    and _const(c.args[1]) == 0
                    and _const(c.args[2]) == plans[pc][0] * 16
                )
                checks.append((f"{fn.name}/{pc}/clear-address-and-bytes", valid))
                sites[pc].append((inst, "buffer_clear", None))
            else:
                sites[pc].append((inst, c.name, _const(c.args[2])))
            if c.name == "static_header":
                valid = pc in headers and _const(c.args[2]) == code[pc].args[0]
                checks.append((f"{fn.name}/{pc}/literal-header", valid))
                if pc in headers:
                    checks.append((f"{fn.name}/{pc}/header-continuation", _table_resume(fn, inst, 0, headers[pc][0])))
                covered.add(inst)
            if c.name == "row_dispatch":
                checks.append((f"{fn.name}/{pc}/fused-capture-plan", pc in dispatches and _const(c.args[3]) == pc))
        for inst, c in fn.calls.items():
            if c.name == "reflex_return":
                site = fn.sites.get(inst)
                pc = site[1] if site and site[0] == fid else -1
                checks.append(
                    (
                        f"{fn.name}/{pc}/reflex-capture-plan",
                        pc >= 0
                        and code[pc].op == "DISPATCH_DEVICE"
                        and _const(c.args[2]) == code[pc].args[0]
                        and _signed(c.args[3]) == (pc if pc in dispatches else -1),
                    )
                )
        for inst, site in fn.sites.items():
            if inst.opcode == "store" and site and site[0] == fid:
                val, ptr = _ops(inst)
                col = _slot_column(fn, ptr, 9) if str(val.type) == "double" else None
                if col is not None:
                    sites[site[1]].append((inst, "buffer_store", col))
        _call_prologue(program, fid, fn, checks)
        _table_effects(fn, program, fid, code, sites, covered, checks)
        for native, planned in ((False, False), (True, False), (True, True)):
            edges = _capability_edges(fn, {10: native, 15: planned})
            live = _reachable(fn.entry, edges)
            mode = "planned" if planned else "native" if native else "boxed"
            for pc in headers:
                matching = [i for i, kind, _ in sites[pc] if kind == "static_header" and fn.at[i] in live]
                checks.append((f"{fn.name}/{mode}/{pc}/header-capability", bool(matching) == planned))
            for pc, (width, eligible) in plans.items():
                end = next(j for j in range(pc + 1, len(code)) if code[j].op == "ROW_YIELD")
                fused = eligible and planned
                label = f"{fn.name}/{mode}/row-{pc}"
                req = []
                if native:
                    req.append((pc, {"buffer_clear"}, None))
                if not fused:
                    req.append((pc, {"param_begin_row"}, None))
                for point, kinds, col in _row_requirements(enumerate(code[pc + 1 : end + 1], pc + 1)):
                    op = code[point].op
                    if fused and op in {"EVAL_CAPTURE", "CAPTURE_APPLY"}:
                        continue
                    if fused and op == "DISPATCH_DEVICE":
                        kinds = {"row_dispatch"}
                    req.append((point, kinds, col))
                observed = {}
                for ix, (point, kinds, col) in enumerate(req[:-1]):
                    count = 0
                    for inst, kind, arg in sites[point]:
                        if fn.at[inst] not in live or kind not in kinds:
                            continue
                        if col is not None:
                            checks.append((f"{label}/{point}/{kind}/column", arg == col))
                        covered.add(inst)
                        observed[inst] = ix
                        count += 1
                    checks.append((f"{label}/{point}/{'-'.join(sorted(kinds))}", count > 0))
                for point in range(pc, end):
                    for inst, kind, _ in sites[point]:
                        if fn.at[inst] in live and kind not in {"numeric_row", "numeric_table"}:
                            observed.setdefault(inst, len(req) + 1)
                for inst in fn.defs:
                    if (
                        inst.opcode == "store"
                        and _const(_ops(inst)[0]) == end + 1
                        and _frame_field(fn, _ops(inst)[1], 0)
                    ):
                        observed[inst] = len(req) - 1
                starts = [i for i, ix in observed.items() if ix == 0]
                checks.append(_row_path(fn, edges, starts, observed, req, code, pc, end, label + "/order"))
        for pc, events in sites.items():
            for inst, name, _ in events:
                checks.append((f"{fn.name}/{pc}/owned-{name}", inst in covered))
    return _site_claim(
        "llvm.effect_order",
        checks,
        "Per-capability buffer clears, first-device row observations, successful aggregate and fallback edges",
    )


def _data_depends(f, value, target):
    todo = [value]
    seen = set()
    while todo:
        v = todo.pop()
        if v == target:
            return True
        if v in seen:
            continue
        seen.add(v)
        i = f.defs.get(v)
        if i is not None and i.opcode in {"icmp", "and", "or", "xor", "select", "zext", "trunc"}:
            todo.extend(i.operands)
    return False


def _stop_cuts(f):
    """Recognize an actual atomic access to *rt.stop_flag with a poll on stop."""
    cuts = set()
    checks = []
    for inst in f.defs:
        if inst.opcode != "load" or "load atomic i32" not in str(inst):
            continue
        pointer = f.defs.get(_ops(inst)[0])
        if pointer is None or pointer.opcode != "load":
            continue
        field = f.ptr_field(_ops(pointer)[0])
        if field not in {(0, 3), ((2 + len(OPERATIONS)) * f.module.ptrsize,)}:
            continue
        b = f.at[inst]
        considered = []
        for src, (cond, yes, no) in f.branch.items():
            if src != b or not _data_depends(f, cond, inst):
                continue
            # In both raw and optimized IR a nonzero stop flag takes the edge
            # that calls the host (which raises the real BudgetExceeded).
            cmp = f.defs.get(cond)
            if cmp is not None and cmp.opcode == "icmp" and _ops(cmp)[0] == inst and _const(_ops(cmp)[1]) == 0:
                target = yes if "icmp ne " in str(cmp) else no if "icmp eq " in str(cmp) else None
                considered.append(any(c.name == "budget_check" and f.at[i] == target for i, c in f.calls.items()))
        if any(considered):
            cuts.add(b)
        checks.append((f"{f.name}/{b}/atomic-stop", z.IntVal(sum(considered)) >= 1))
    return cuts, checks


def _cursor_rank(f, fid, pc, count, cuts):
    """Find the concrete modulo increment, old-cursor load, and checked zero edge."""
    if count < 1:
        return set(), []
    index = z.BitVec("scheduler_cursor", 32)
    checks = []
    cut_writes = set()
    for write in f.defs:
        if write.opcode != "store":
            continue
        val, ptr = _ops(write)
        if not _frame_field(f, ptr, 2):
            continue
        if f.sites.get(write) != (fid, pc):
            continue
        seen_loads = set()

        def arithmetic(v):
            c = _const(v)
            if c is not None:
                return z.BitVecVal(c, 32)
            ins = f.defs.get(v)
            if ins is None:
                return None
            if ins.opcode == "load" and _frame_field(f, _ops(ins)[0], 2):
                seen_loads.add(ins)
                return index
            if ins.opcode not in {"and", "xor", "add", "urem"}:
                return None
            a, b = [arithmetic(x) for x in ins.operands]
            if a is None or b is None:
                return None
            return {"and": lambda: a & b, "xor": lambda: a ^ b, "add": lambda: a + b, "urem": lambda: z.URem(a, b)}[
                ins.opcode
            ]()

        updated = arithmetic(val)
        if updated is None:
            continue
        guards = set()
        for branch, (cond, yes, no) in f.branch.items():
            comparison = f.defs.get(cond)
            if comparison is None or comparison.opcode != "icmp":
                continue
            v, zero = _ops(comparison)
            load = f.defs.get(v)
            one_child_cursor = (
                count == 1 and load is not None and load.opcode == "load" and _frame_field(f, _ops(load)[0], 2)
            )
            if _const(zero) != 0 or (v not in seen_loads and not one_child_cursor):
                continue
            checked = yes if "icmp eq " in str(comparison) else no if "icmp ne " in str(comparison) else None
            if checked is None:
                continue
            # The zero edge cannot reach the cursor write without a checkpoint.
            place = f.at[write]
            # Every revisit of this update needs a fresh test of the cursor.
            # With a zero cursor the next write first passes a checked block.
            revisit = any(place in _reachable(dst, f.edges, cuts | {branch}) for dst in f.edges[place])
            if branch in f.doms[place] and not revisit and place not in _reachable(checked, f.edges, cuts):
                guards.add(branch)
        if guards or count == 1 and f.at[write] in cuts:
            cut_writes.add(f.at[write])
            checks.append(
                (
                    f"{f.name}/{f.at[write]}/scheduler-rank",
                    z.Implies(z.ULT(index, count), updated == z.URem(index + 1, z.BitVecVal(count, 32))),
                )
            )
    return cut_writes, checks


def _resume_targets(f, program, fid, cuts):
    code = program.functions[fid].code
    suspend_sites = program.functions[fid].idle_backedges() if fid else {}
    expected = {0, *suspend_sites.values()}
    for pc, ins in enumerate(code):
        if ins.op in {"DISPATCH_DEVICE", "PAR_STEP", "ROW_YIELD"}:
            dest = pc + 1 if ins.op == "ROW_YIELD" else pc
            expected.add(dest)
            suspend_sites[pc] = dest
    starts = {}
    end = f.blocks[f.entry][-1]
    raw = _ops(end)
    if end.opcode == "switch":
        source = f.defs.get(raw[0])
        if source is not None and source.opcode == "load" and _frame_field(f, _ops(source)[0], 0):
            blocks = [arg for arg in raw[2:] if arg.value_kind.name == "basic_block"]
            starts = {int(case): bb.name for case, bb in zip(re.findall(r"i32 (-?\d+), label", str(end)), blocks)}
    elif f.entry in f.branch:
        cond, yes, no = f.branch[f.entry]
        cmp = f.defs.get(cond)
        if cmp is not None and cmp.opcode == "icmp":
            val, c = _ops(cmp)
            load = f.defs.get(val)
            if load is not None and load.opcode == "load" and _frame_field(f, _ops(load)[0], 0) and _const(c) == 0:
                starts[0] = yes if "icmp eq " in str(cmp) else no
    checks = [(f"{f.name}/entry-resume-PCs", z.IntVal(int(starts.keys() == expected)) == 1)]
    for pc, block in starts.items():
        checks.append((f"{f.name}/resume-{pc}/{block}", z.BoolVal(block.startswith(f"pc_{pc}_"))))
    # A program with no source blocks runs one unrepeatable root entry.
    if 0 in starts and (fid != 0 or program.matrices):
        unpolled = _reachable(starts[0], f.edges, cuts)
        dangerous = {f.at[i] for i, c in f.calls.items() if not c.name.startswith("llvm.")}
        dangerous.update(b for b in f.blocks if f.blocks[b][-1].opcode == "ret")
        checks.append((f"{f.name}/fresh-entry-check", z.IntVal(len(unpolled & dangerous)) == 0))
    stores = set()
    for i in f.defs:
        if i.opcode != "store" or not _frame_field(f, _ops(i)[1], 0):
            continue
        site = f.sites.get(i)
        pc = site[1] if site and site[0] == fid else -1
        val = _const(_ops(i)[0])
        stores.add(pc)
        checks.append(
            (
                f"{f.name}/{f.at[i]}/saved-PC",
                z.And(
                    z.IntVal(int(pc in suspend_sites)) == 1,
                    z.IntVal(val if val is not None else -2) == suspend_sites.get(pc, -3),
                ),
            )
        )
    checks.append((f"{f.name}/suspend-coverage", z.IntVal(int(stores == suspend_sites.keys())) == 1))
    return checks


def _selected_function(f, inst, ptr, target):
    """Require actual frame.func_id selection, before or after dispatcher inlining."""
    place = f.at[inst]
    for b in f.doms[place]:
        end = f.blocks[b][-1]
        if end.opcode == "switch":
            raw = _ops(end)
            load = f.defs.get(raw[0])
            if load is None or load.opcode != "load" or not _frame_field(f, _ops(load)[0], 1, ptr):
                continue
            blocks = [arg for arg in raw[2:] if arg.value_kind.name == "basic_block"]
            cases = list(zip(map(int, re.findall(r"i32 (-?\d+), label", str(end))), blocks))
            for case, block in cases:
                if (
                    case == target
                    and raw[1] != block
                    and sum(dst == block for _, dst in cases) == 1
                    and f.edge_dominates(b, block.name, place)
                ):
                    return True
        if b in f.branch:
            cond, yes, no = f.branch[b]
            cmp = f.defs.get(cond)
            if cmp is None or cmp.opcode != "icmp":
                continue
            lhs, rhs = _ops(cmp)
            load = f.defs.get(lhs)
            choice = yes if "icmp eq " in str(cmp) else no if "icmp ne " in str(cmp) else None
            if (
                choice
                and load is not None
                and load.opcode == "load"
                and _frame_field(f, _ops(load)[0], 1, ptr)
                and _const(rhs) == target
                and f.edge_dominates(b, choice, place)
            ):
                return True
    return False


def _budget_checks(program, graph):
    checks = []
    for f in graph.fns.values():
        cuts = {f.at[i] for i, c in f.calls.items() if c.name in {"budget_check", "eval_step"}}
        # A delegated step enters a fresh checked frame or resumes strictly
        # below the current frame in the host-owned, depth-bounded child tree.
        step_calls = {f.at[i] for i, c in f.calls.items() if re.fullmatch(r"mt_step(?:_\d+)?", c.name)}
        stock, polls = _stop_cuts(f)
        cuts |= stock
        checks.extend(polls)
        fidmatch = re.fullmatch(r"mt_step_(\d+)", f.name)
        if fidmatch:
            fid = int(fidmatch[1])
            code = program.functions[fid].code
            checks.extend(_resume_targets(f, program, fid, cuts))
            calls_by_site = defaultdict(list)
            for inst, c in f.calls.items():
                if c.name == "budget_check":
                    calls_by_site[f.sites.get(inst)].append(c)
            for pc, ins in enumerate(code):
                if ins.op == "BUDGET_CHECK":
                    target = (ins.args or (0,))[0]
                    calls = calls_by_site[fid, pc]
                    checks.append(
                        (f"{f.name}/checkpoint-{pc}", z.IntVal(sum(_const(c.args[2]) == target for c in calls)) >= 1)
                    )
                elif ins.op == "PAR_STEP":
                    sites, claims = _cursor_rank(f, fid, pc, len(ins.args[0]), cuts)
                    cuts |= sites
                    checks.extend(claims)
        for i, c in f.calls.items():
            if f.at[i] not in step_calls or not re.fullmatch(r"mt_step(?:_\d+)?", c.name):
                continue
            ptr = c.args[1]
            if f.name == "mt_run":
                init = f.defs.get(ptr)
                valid = c.name == "mt_step_0" and init is not None and init.opcode == "alloca"
                # A second top-level visit requires exactly the yielded status.
                valid = valid and any(
                    (cmp := f.defs.get(cond)) is not None
                    and cmp.opcode == "icmp"
                    and _ops(cmp)[0] == i
                    and _const(_ops(cmp)[1]) == 1
                    and ((yes == f.at[i] and "icmp eq " in str(cmp)) or (no == f.at[i] and "icmp ne " in str(cmp)))
                    for cond, yes, no in f.branch.values()
                )
            elif f.name == "mt_step":
                valid = ptr == f.args[1] and c.name != "mt_step"
            else:
                valid = _child_pointer(f, ptr)
            if f.name != "mt_run" and c.name != "mt_step":
                valid = valid and _selected_function(f, i, ptr, int(c.name.rsplit("_", 1)[1]))
            checks.append((f"{f.name}/{f.at[i]}/callee-frame", z.IntVal(int(valid)) == 1))
        cuts |= step_calls
        # Blocks without checkpoints form a finite graph. A nonempty set in
        # which every member has a successor in the set witnesses a cycle.
        remaining = {b for b in f.blocks if b not in cuts}
        forward = {b: [d for d in f.edges[b] if d in remaining] for b in remaining}
        # Linear leaf deletion computes a ranking candidate. Check its strict
        # increase on *each actual edge* in Z3 (a bad rank exposes the edge).
        indegree = {b: 0 for b in remaining}
        for ds in forward.values():
            for dst in ds:
                indegree[dst] += 1
        ready = [b for b in remaining if indegree[b] == 0]
        rank = {}
        while ready:
            b = ready.pop()
            rank[b] = len(rank)
            for dst in forward[b]:
                indegree[dst] -= 1
                if indegree[dst] == 0:
                    ready.append(dst)
        for b, ds in forward.items():
            for dst in ds:
                checks.append((f"{f.name}/{b}->{dst}", z.IntVal(rank.get(b, -1)) < rank.get(dst, -1)))
    return _site_claim(
        "llvm.budget_cycles",
        checks,
        "Optimized CFG checkpoint cuts, checked fresh frame entries, scheduler and child-depth ranks",
    )


def _descriptor_bytes(module, export):
    """Follow the actual returned constant GEP, including its ABI length prefix."""
    entries = [fn for fn in module.functions if fn.name == export and not fn.is_declaration]
    if len(entries) != 1:
        return None
    code = [instruction for block in entries[0].blocks for instruction in block.instructions]
    if len(code) != 1 or code[0].opcode != "ret" or len(_ops(code[0])) != 1:
        return None
    operand = str(_ops(code[0])[0])
    # LLVM canonicalizes the array GEP to an i8 GEP at higher opt levels.
    ptr = re.fullmatch(r"ptr getelementptr(?: inbounds| nuw| nusw)* "
                       r"\((\[\d+ x i8\]|i8), ptr @(mt_str_\d+), (i\d+ 0, )?i\d+ 4\)", operand)
    if ptr is None or (ptr[1] == "i8") == bool(ptr[3]):
        return None
    global_value = next((v for v in module.global_variables if v.name == ptr[2]), None)
    literal = re.fullmatch(r'@mt_str_\d+ = private (?:unnamed_addr )?constant \[(\d+) x i8\] c"(.*)"(?:, align \d+)?',
                           str(global_value))
    if not literal:
        return None
    raw = re.sub(rb"\\([0-9A-Fa-f]{2}|\\)",
                 lambda m: b"\\" if m[1] == b"\\" else bytes([int(m[1], 16)]), literal[2].encode())
    if len(raw) != int(literal[1]) or len(raw) < 5 or int.from_bytes(raw[:4], "little") != len(raw)-5 or raw[-1]:
        return None
    return raw[4:-1]


def _graph_integrity(program, module):
    if not (program.gain_graphs or program.graph_controls):
        return []
    checks = []
    for name, descriptor in (("mt_program_json", program.serialized), ("mt_edge_schema", program.edge_schema)):
        expected = descriptor.encode()
        actual = _descriptor_bytes(module, name)
        checks.append((name + "/constant return", actual is not None))
        if actual is not None:
            # Compare exact byte strings. Avoid building a solver term per byte
            # for multi-MiB descriptors. A differing byte gives a concrete site.
            checks.append((name + "/size", z.IntVal(len(actual)) == len(expected)))
            mismatch = next((i for i, (a, b) in enumerate(zip(actual, expected)) if a != b), None)
            if mismatch is not None:
                checks.append((f"{name}/byte {mismatch}", z.IntVal(actual[mismatch]) == expected[mismatch]))
            else:
                checks.append((name + "/content", actual == expected))
    return [_site_claim("llvm.graph_descriptor_integrity", checks,
                        "Actual optimized constant returns, offsets, lengths and bytes versus verified MT-CIR")]


def verify_llvm(program, module):
    """Check the exact ModuleRef passed to emission, at its selected optimization level."""
    from .llvm_ssa import ssa_checks

    graph = Graph(module)
    return [
        *_graph_integrity(program, module),
        _budget_checks(program, graph),
        _fp_checks(graph),
        _effect_checks(program, graph),
        _unwind_checks(graph),
        *ssa_checks(program, graph),
    ]
