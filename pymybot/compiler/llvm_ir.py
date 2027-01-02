"""Verified LLVM lowering. Runtime calls are opaque and have unrestricted effects."""
from __future__ import annotations

import json
import sys

from llvmlite import binding, ir

from ..errors import ScriptError
from ..expr import expr_body
from .abi import ABI_VERSION, OPERATIONS
from .optimizations import fold_constants
from .native_ssa import specialize
from .sema import scalar_type_hints

I = ir.IntType(32)
D = ir.DoubleType()
C = ir.IntType(8)
P = C.as_pointer()
ZERO = ir.Constant(I, 0)
ONE = ir.Constant(I, 1)
NULL = ir.Constant(P, None)


def target_machine(target=None, opt=2):
    if opt not in range(4):
        raise ScriptError("LLVM optimization level must be 0..3")
    binding.initialize_all_targets()
    binding.initialize_all_asmprinters()
    triple = target or binding.get_default_triple()
    try:
        platform = binding.get_triple_parts(triple)
        options = {}
        if platform.Arch == "riscv64" and platform.OS == "linux" and platform.Env in {"gnu", "musl"}:
            # The mainstream RV64 Linux C ABI passes double arguments in FP registers.
            options = {"features": "+m,+a,+f,+d,+c", "abiname": "lp64d"}
        return binding.Target.from_triple(triple).create_target_machine(opt=opt, reloc="pic", **options)
    except RuntimeError as exc:
        raise ScriptError(f"Unsupported LLVM target {triple}: {exc}") from exc


class _Emitter:
    def __init__(self, program, triple, machine, opt, fuse_tables, *, path_depth=False, action_yield=False,
                 timer_wait=False):
        self.timer_wait = timer_wait
        self.action_yield = action_yield
        self.path_depth = path_depth
        self.fuse_tables = fuse_tables
        self.opt = opt
        self.program = program
        self.names = program.scalar_slots
        self.hints = scalar_type_hints(program)
        self.expression_ids = {body: i for i, body in enumerate(program.expressions)}
        self.ssa = {}
        self.numeric_parameters = dict(program.numeric_parameters)
        self.module = m = ir.Module(name="matrix_actions", context=ir.Context())
        m.triple = triple
        m.data_layout = str(machine.target_data)
        self.frame = m.context.get_identified_type("mt_frame")
        fp = self.frame.as_pointer()
        self.val = m.context.get_identified_type("mt_val")
        self.val.set_body(I, I, D)
        vp = self.val.as_pointer()
        self.frame.set_body(I, I, I, I, I, fp, fp.as_pointer(), I, vp, vp, I, I)
        self.rt = m.context.get_identified_type("mt_rt")
        rp = self.rt.as_pointer()
        self.callback = ir.FunctionType(I, (rp, fp, I, I, P, P, D, D.as_pointer())).as_pointer()
        self.rt.set_body(I, P, ir.ArrayType(self.callback, len(OPERATIONS)), I.as_pointer(), ir.IntType(64),
                         I, I, I, I, C, C, I, I, vp, I, C)
        self.step_type = ir.FunctionType(I, (rp, fp))
        self.step = ir.Function(m, self.step_type, name="mt_step")
        self.step.linkage = "internal"
        self.functions = [ir.Function(m, self.step_type, name=f"mt_step_{i}") for i in range(len(program.functions))]
        for f in self.functions:
            f.linkage = "internal"
            f.attributes.add("noinline")
        self.strings = {}
        self.expressions = {}
        self.captures = {}
        self.tables = []
        for idx, rows in enumerate(program.tables):
            flat = [ir.Constant(D, x) for row in rows for x in row]
            array = ir.ArrayType(D, len(flat))
            const = ir.GlobalVariable(m, array, name=f"mt_trajectory_{idx}")
            const.linkage, const.global_constant, const.unnamed_addr = "private", True, True
            const.initializer = ir.Constant(array, flat)
            self.tables.append(const)
        # Native hosts can inspect declarations (including Struct JSON) and
        # function/symbol metadata before execution.
        desc = self.string(program.to_json())
        meta = ir.Function(m, ir.FunctionType(P, ()), name="mt_program_json")
        ir.IRBuilder(meta.append_basic_block("entry")).ret(desc)
        edge = ir.Function(m, ir.FunctionType(P, ()), name="mt_edge_schema")
        ir.IRBuilder(edge.append_basic_block("entry")).ret(self.string(program.edge_schema))

    def string(self, value):
        if value is None:
            return NULL
        if value not in self.strings:
            encoded = value.encode("utf-8")
            data = len(encoded).to_bytes(4, "little") + encoded + b"\0"
            array = ir.ArrayType(C, len(data))
            const = ir.GlobalVariable(self.module, array, name=f"mt_str_{len(self.strings)}")
            const.linkage, const.global_constant, const.unnamed_addr = "private", True, True
            const.initializer = ir.Constant(array, bytearray(data))
            self.strings[value] = const.gep((ZERO, ir.Constant(I, 4)))
        return self.strings[value]

    def expression(self, body):
        if body not in self.expressions:
            fn = ir.Function(self.module, self.step_type, name=f"mt_expr_{len(self.expressions)}")
            fn.linkage = "internal"
            fn.attributes.add("noinline")
            self.expressions[body] = fn
            e = _Code(self, fn, fid=-1)
            e.pc = self.expression_ids[body]
            try:
                tree = self.program.expressions[body].tree()
            except ScriptError as exc:
                e.call("set_error", s=str(exc))
            else:
                e.call("expr_begin")
                e.expression(tree)
                e.call("expr_end")
            e.b.ret(ZERO)
            e.finish()
        return self.expressions[body]

    def capture(self, raw):
        if raw in self.captures:
            return self.captures[raw]
        spec = self.program.captures[raw]
        if spec.error is not None:
            raise ScriptError(spec.error)
        fn = None
        if spec.selectors:
            fn = ir.Function(self.module, self.step_type, name=f"mt_capture_{len(self.captures)}")
            fn.linkage = "internal"
            e = _Code(self, fn)
            e.call("expr_begin", a=1)
            for op, key in spec.selectors:
                if op == "index":
                    e.expression(key.tree())
                    e.call("capture_key", a=1)
                else:
                    e.call("capture_key", s=key)
            e.call("expr_end")
            e.b.ret(ZERO)
            e.finish()
        self.captures[raw] = (fn, spec.name, spec.path)
        return self.captures[raw]

    def specialization(self, body):
        if body in self.ssa:
            return self.ssa[body]
        graph = self.program.expressions[body]
        plan = specialize(graph, self.hints)
        if plan is None:
            self.ssa[body] = None
            return None
        idx = self.expression_ids[body]
        fn = ir.Function(self.module, ir.FunctionType(I, (*self.step_type.args, D.as_pointer())),
                         name=f"mt_ssa_{idx}")
        fn.linkage = "internal"
        fn.attributes.add("noinline")
        code = _Code(self, fn, fid=-2)
        code.pc = idx
        code.ssa_expression(body, graph, plan, idx)
        self.ssa[body] = fn, plan.kinds[-1]
        return self.ssa[body]

    def vars_evaluator(self):
        # Called recursively by a host reading a lazy Number. The caller owns
        # the operand stack, the numeric resolver, and the active eval budget.
        typ = ir.FunctionType(I, (*self.step_type.args, I))
        dispatcher = ir.Function(self.module, typ, name="mt_eval_vars")
        rt, frame, number = dispatcher.args
        b = ir.IRBuilder(dispatcher.append_basic_block("select"))
        invalid = dispatcher.append_basic_block("unknown_evaluator")
        switch = b.switch(number, invalid)
        for body, idx in self.program.lazy_evaluators.items():
            fn = ir.Function(self.module, self.step_type, name=f"mt_vars_{idx}")
            fn.linkage = "internal"
            code = _Code(self, fn)
            try:
                root = self.program.expressions[body].tree()
            except ScriptError as exc:
                code.call("set_error", s=str(exc))
            else:
                code.expression(root)
            code.b.ret(ZERO)
            # Propagate the error to the enclosing var_read. Lexical unwind is
            # the responsibility of that action, after its operand frame returns.
            code.b.position_at_end(code.fail)
            code.b.ret(code.b.load(code.err))
            branch = dispatcher.append_basic_block(f"evaluate_{idx}")
            switch.add_case(_int(idx), branch)
            b.position_at_end(branch)
            b.ret(b.call(fn, (rt, frame)))
        b.position_at_end(invalid)
        b.ret(_int(-1))

    def emit(self):
        self.vars_evaluator()
        for i, fn in enumerate(self.functions):
            _Code(self, fn, fid=i).function(self.program.functions[i])
        rt, frame = self.step.args
        b = ir.IRBuilder(self.step.append_basic_block("select"))
        invalid = self.step.append_basic_block("invalid_function")
        switch = b.switch(b.load(b.gep(frame, (ZERO, ONE))), invalid)
        for i, fn in enumerate(self.functions):
            block = self.step.append_basic_block(f"function_{i}")
            switch.add_case(ir.Constant(I, i), block)
            b.position_at_end(block)
            b.ret(b.call(fn, (rt, frame)))
        b.position_at_end(invalid)
        b.ret(ir.Constant(I, -1))

        run = ir.Function(self.module, ir.FunctionType(I, (self.rt.as_pointer(),)), name="mt_run")
        rt, = run.args
        b = ir.IRBuilder(run.append_basic_block("entry"))
        frame = b.alloca(self.frame, name="main_frame")
        b.store(ir.Constant(self.frame, None), frame)
        check = run.append_basic_block("abi")
        loop = run.append_basic_block("resume")
        done = run.append_basic_block("exit")
        invalid = run.append_basic_block("invalid_abi")
        b.cbranch(b.icmp_unsigned("==", rt, ir.Constant(rt.type, None)), invalid, check)
        b.position_at_end(check)
        version = b.load(b.gep(rt, (ZERO, ZERO)))
        b.cbranch(b.icmp_unsigned("==", version, ir.Constant(I, ABI_VERSION)), loop, invalid)
        b.position_at_end(invalid)
        b.ret(ir.Constant(I, 4))
        b.position_at_end(loop)
        status = b.call(self.functions[0], (rt, frame))
        b.cbranch(b.icmp_signed("==", status, ONE), loop, done)
        b.position_at_end(done)
        for field, initial in ((5, -1), (6, 0), (7, 0), (14, 0)):
            b.store(_int(initial), b.gep(rt, (ZERO, _int(field))))
        b.ret(b.neg(status))
        # Translation validation examines every declared function, including
        # unreachable Reflex bodies. Keep their identities through LLVM DCE.
        retained = [*self.functions, *(item[0] for item in self.ssa.values() if item is not None)]
        used_type = ir.ArrayType(P, len(retained))
        used = ir.GlobalVariable(self.module, used_type, name="llvm.compiler.used")
        used.linkage = "appending"
        used.section = "llvm.metadata"
        used.initializer = ir.Constant(used_type, [fn.bitcast(P) for fn in retained])
        entries = [*self.strings.values(), NULL]
        array = ir.ArrayType(P, len(entries))
        table = ir.GlobalVariable(self.module, array, name="mt_string_table")
        table.global_constant = True
        table.initializer = ir.Constant(array, entries)


def _int(x):
    return ir.Constant(I, x) if isinstance(x, int) else x


class _Code:
    def __init__(self, emitter, fn, fid=-1):
        self.e, self.fn = emitter, fn
        self.fid, self.pc = fid, -1
        self.rt, self.frame = fn.args[:2]
        self.b = b = ir.IRBuilder(fn.append_basic_block("entry"))
        self.out = b.alloca(D, _int(2), "out")
        self.err = b.alloca(I, name="status")
        self.fail = fn.append_basic_block("unwind")

    def finish(self):
        self.b.position_at_end(self.fail)
        # Idempotent recursive cleanup for active sessions, scopes and forks.
        self.raw("unwind")
        self.b.ret(self.b.load(self.err))

    def field(self, index, frame=None):
        return self.b.gep(self.frame if frame is None else frame, (ZERO, _int(index)))

    def raw(self, op, a=0, b=0, s=None, t=None, x=0.0):
        builder = self.b
        slot = builder.gep(self.rt, (ZERO, _int(2), _int(OPERATIONS.index(op))))
        result = builder.call(builder.load(slot),
                            (self.rt, self.frame, _int(a), _int(b), self.e.string(s), self.e.string(t),
                             ir.Constant(D, x) if isinstance(x, (int, float)) else x, self.out),
                            name="mt_rt_" + op)

        return self.tag(result, "mt.site", self.fid, self.pc)

    def tag(self, instruction, name, *indices):
        instruction.set_metadata(name, self.e.module.add_metadata([_int(i) for i in indices]))
        return instruction

    def rtfield(self, index):
        return self.b.gep(self.rt, (ZERO, _int(index)))

    def enabled(self, index):
        value = self.b.load(self.rtfield(index))
        return self.b.icmp_unsigned("!=", value, ir.Constant(C, 0))

    def checked(self, status):
        b = self.b
        b.store(status, self.err)
        ok = self.fn.append_basic_block("ok")
        b.cbranch(b.icmp_signed("<", status, ZERO), self.fail, ok)
        b.position_at_end(ok)
        return status

    def call(self, op, *args, **kwargs):
        return self.checked(self.raw(op, *args, **kwargs))

    def budget(self, column=0, native_only=False):
        b = self.b
        slow = self.fn.append_basic_block("poll_budget")
        done = self.fn.append_basic_block("budget_ok")
        if not native_only:
            fast = self.fn.append_basic_block("native_budget")
            b.cbranch(self.enabled(9), slow, fast)
            b.position_at_end(fast)
        flag = b.load(self.rtfield(3))
        stop = b.load_atomic(flag, "monotonic", 4, name="stop_flag")
        deadline = self.fn.append_basic_block("deadline")
        b.cbranch(b.icmp_unsigned("!=", stop, ZERO), slow, deadline)
        b.position_at_end(deadline)
        ticks = b.sub(b.load(self.rtfield(8)), ONE)
        b.store(ticks, self.rtfield(8))
        expired = b.and_(b.icmp_unsigned("!=", b.load(self.rtfield(4)), ir.Constant(ir.IntType(64), 0)),
                         b.icmp_signed("<=", ticks, ZERO))
        b.cbranch(expired, slow, done)
        b.position_at_end(slow)
        b.store(_int(32), self.rtfield(8))
        self.checked(self.raw("budget_check", column))
        b.branch(done)
        b.position_at_end(done)

    def steps(self, count=1, native_only=False):
        b = self.b
        done = self.fn.append_basic_block("after_steps")
        if not native_only:
            custom = self.fn.append_basic_block("custom_steps")
            fast = self.fn.append_basic_block("native_steps")
            b.cbranch(self.enabled(9), custom, fast)
            b.position_at_end(custom)
            self.checked(self.raw("eval_step", count))
            b.branch(done)
            b.position_at_end(fast)
        steps = b.load(self.rtfield(5))
        guarded = self.fn.append_basic_block("spend_steps")
        b.cbranch(b.icmp_signed(">=", steps, ZERO), guarded, done)
        b.position_at_end(guarded)
        new = b.sub(steps, _int(count))
        exhausted = b.icmp_signed("<", new, ZERO)
        b.store(b.select(exhausted, ZERO, new), self.rtfield(5))
        self.guard(exhausted, "Expression evaluation exceeded the step budget")
        self.budget(native_only=True)
        b.branch(done)
        b.position_at_end(done)

    def native_depth(self, enter, *, reflex=False):
        # The JIT host knows the parent activation of each suspended branch.
        # The shared ABI depth counters cannot represent that tree.
        if self.e.path_depth:
            if not reflex:
                self.call("depth_enter" if enter else "depth_leave")
            return
        b = self.b
        slow = self.fn.append_basic_block("host_depth")
        fast = self.fn.append_basic_block("native_depth")
        done = self.fn.append_basic_block("depth_ok")
        b.cbranch(self.enabled(10), fast, slow)
        b.position_at_end(slow)
        if not reflex:
            self.call("depth_enter" if enter else "depth_leave")
        b.branch(done)
        b.position_at_end(fast)
        field = self.rtfield(7 if reflex else 6)
        depth = b.load(field)
        if enter:
            if reflex:
                self.guard(b.icmp_signed(">=", depth, _int(32)), "Circular reflex reference or nesting exceeds 32 levels")
            else:
                self.guard(b.icmp_signed(">", depth, _int(32)), "Execution block nesting exceeds depth limit")
        b.store(b.add(depth, _int(1 if enter else -1)), field)
        b.branch(done)
        b.position_at_end(done)

    def guard(self, bad, message):
        b = self.b
        error = self.fn.append_basic_block("error")
        ok = self.fn.append_basic_block("valid")
        b.cbranch(bad, error, ok)
        b.position_at_end(error)
        b.store(self.raw("set_error", s=message), self.err)
        b.branch(self.fail)
        b.position_at_end(ok)

    def expression(self, tree):
        # Explicit work stack also handles expressions at the parser's depth limit.
        b = self.b
        folds = fold_constants(tree) if self.e.opt else {}
        work = [("visit", tree)]
        while work:
            task, node = work.pop()
            if task == "join":
                b.branch(node)
                b.position_at_end(node)
                continue
            op = node[0]
            folded = folds.get(id(node))
            if task == "visit" and folded is not None and folded.steps > 1:
                self.steps(folded.steps)
                self.push(ir.Constant(D, folded.value))
                continue
            self.steps()
            if task == "visit":
                if op == "literal":
                    if isinstance(node[1], str):
                        self.call("push_text", s=node[1], a=len(node[1].encode()))
                    elif isinstance(node[1], bool):
                        self.push(ir.Constant(ir.IntType(1), node[1]), logical=True)
                    else:
                        self.push(ir.Constant(D, node[1]))
                elif op == "variable":
                    self.call("var_read", s=node[1])
                else:
                    work.extend([("left", node), ("visit", node[1])])
            elif task == "left":
                if op == "field":
                    self.call("select_field", s=node[2])
                elif op in {"negate", "positive"}:
                    self.unary("+" if op == "positive" else "-")
                elif op == "not":
                    self.unary("!")
                elif op in {"&&", "||"}:
                    truth = self.unary(op)
                    rhs = self.fn.append_basic_block("rhs")
                    join = self.fn.append_basic_block("short_circuit")
                    b.cbranch(b.icmp_signed("==", truth, ONE if op == "||" else ZERO), join, rhs)
                    b.position_at_end(rhs)
                    self.drop()
                    work.extend([("join", join), ("right", node), ("visit", node[2])])
                else:
                    work.extend([("right", node), ("visit", node[2])])
            elif op == "index":
                self.call("select_index")
            elif op in {"&&", "||"}:
                self.unary(op)
            else:
                self.binary(op)

    def ssa_expression(self, body, graph, plan, expr_id):
        from .ast import postorder

        b = self.b
        slow = self.fn.append_basic_block("fallback")
        fast = self.fn.append_basic_block("check_slots")
        b.cbranch(b.and_(self.enabled(10), b.not_(self.enabled(9))), fast, slow)
        b.position_at_end(slow)
        b.ret(_int(2))
        b.position_at_end(fast)
        inputs = {}
        for name in plan.inputs:
            index = self.e.names[name]
            slot = b.gep(b.load(self.field(8)), (_int(index),))
            current = b.load(b.gep(slot, (ZERO, ONE)))
            probe = self.fn.append_basic_block("probe_number")
            ready = self.fn.append_basic_block("slot_ready")
            b.cbranch(b.icmp_signed("==", current, b.load(self.rtfield(12))), ready, probe)
            b.position_at_end(probe)
            self.call("slot_probe", index)
            b.branch(ready)
            b.position_at_end(ready)
            available = self.fn.append_basic_block("numeric_slot")
            logical = self.e.hints.get(name) == "boolean"
            tag = _int(2) if logical else ONE
            b.cbranch(b.icmp_unsigned("==", b.load(b.gep(slot, (ZERO, ZERO))), tag), available, slow)
            b.position_at_end(available)
            value = b.load(b.gep(slot, (ZERO, _int(2))))
            inputs[name] = b.fcmp_ordered("!=", value, ir.Constant(D, 0)) if logical else value
        self.budget(native_only=True)
        b.store(b.load(self.rtfield(11)), self.rtfield(5))
        tree = graph.tree()
        registers = {id(node): i for i, node in enumerate(postorder(tree))}
        values = {}
        folds = fold_constants(tree) if self.e.opt else {}
        work = [("visit", tree)]
        while work:
            phase, node = work.pop()
            reg = registers[id(node)]
            op = node[0]
            if phase == "visit":
                fold = folds.get(id(node))
                if fold is not None and fold.steps > 1:
                    self.steps(fold.steps, native_only=True)
                    values[reg] = ir.Constant(D, fold.value)
                    continue
            self.steps(native_only=True)
            if phase == "visit":
                if op == "literal":
                    values[reg] = ir.Constant(ir.IntType(1) if isinstance(node[1], bool) else D, node[1])
                elif op == "variable":
                    values[reg] = inputs[node[1]]
                else:
                    work.extend([("left", node), ("visit", node[1])])
                continue
            left = values[registers[id(node[1])]]
            if phase == "left":
                if op in {"not", "positive", "negate"}:
                    result = b.not_(left) if op == "not" else b.fneg(left) if op == "negate" else left
                else:
                    if op in {"&&", "||"}:
                        rhs = self.fn.append_basic_block("logical_rhs")
                        join = self.fn.append_basic_block("logical_result")
                        values[("join", reg)] = b.block, join
                        b.cbranch(left, rhs if op == "&&" else join, join if op == "&&" else rhs)
                        b.position_at_end(rhs)
                    work.extend([("right", node), ("visit", node[2])])
                    continue
            else:
                right = values[registers[id(node[2])]]
                if op in {"&&", "||"}:
                    bypass, join = values.pop(("join", reg))
                    end = b.block
                    b.branch(join)
                    b.position_at_end(join)
                    result = b.phi(left.type)
                    result.add_incoming(left, bypass)
                    result.add_incoming(right, end)
                elif op in {"==", "!=", "<", "<=", ">", ">="}:
                    result = b.fcmp_ordered(op, left, right) if left.type == D else b.icmp_unsigned(op, left, right)
                else:
                    if op in {"/", "%"}:
                        self.guard(b.fcmp_ordered("==", right, ir.Constant(D, 0.0)),
                                   "expression division by zero" if op == "/" else "expression modulo by zero")
                    method = {"+": b.fadd, "-": b.fsub, "*": b.fmul, "/": b.fdiv, "%": b.frem}[op]
                    result = method(left, right)
                    finite = b.and_(b.fcmp_ordered("<=", result, ir.Constant(D, sys.float_info.max)),
                                    b.fcmp_ordered(">=", result, ir.Constant(D, -sys.float_info.max)))
                    self.guard(b.not_(finite), "expression evaluates to a non-finite value")
            values[reg] = result
            if isinstance(result, ir.Instruction):
                self.tag(result, "mt.reg", expr_id, reg)
        result = values[len(graph.registers)-1]
        if plan.kinds[-1] == "boolean":
            result = b.uitofp(result, D)
        self.tag(b.store(result, self.fn.args[2]), "mt.root", expr_id, len(graph.registers)-1)
        b.store(_int(-1), self.rtfield(5))
        b.ret(ZERO)
        self.finish()

    def row_number(self, col, value, source=-1):
        b = self.b
        ptr = b.gep(b.load(self.field(9)), (_int(col),))
        b.store(ONE, b.gep(ptr, (ZERO, ZERO)))
        b.store(_int(source), b.gep(ptr, (ZERO, ONE)))
        self.tag(b.store(value, b.gep(ptr, (ZERO, _int(2)))), "mt.site", self.fid, self.pc)

    def expression_site(self, body, col, yes, no=None):
        b = self.b
        candidate = self.e.specialization(body)
        expected = "number" if col is not None else "boolean"
        if candidate is not None and candidate[1] == expected:
            evaluate = self.fn.append_basic_block("accept_ssa")
            fallback = self.fn.append_basic_block("dynamic_expression")
            status = self.checked(b.call(candidate[0], (self.rt, self.frame, self.out)))
            b.cbranch(b.icmp_signed("==", status, ZERO), evaluate, fallback)
            b.position_at_end(evaluate)
            value = b.load(self.out)
            if no is None:
                self.row_number(col, value, self.e.names.get(body.strip(), -1))
                b.branch(yes)
            else:
                b.cbranch(b.fcmp_ordered("!=", value, ir.Constant(D, 0.0)), yes, no)
            b.position_at_end(fallback)
        self.checked(b.call(self.e.expression(body), (self.rt, self.frame)))
        if no is None:
            self.call("param_set_value", col, s=body)
            b.branch(yes)
        else:
            truth = self.call("condition")
            b.cbranch(b.icmp_signed("==", truth, ONE), yes, no)

    def literal_param(self, col, value):
        b = self.b
        native = self.fn.append_basic_block("row_slot")
        regular = self.fn.append_basic_block("host_param")
        join = self.fn.append_basic_block("parameter_ready")
        b.cbranch(self.enabled(10), native, regular)
        b.position_at_end(native)
        self.row_number(col, value)
        b.branch(join)
        b.position_at_end(regular)
        self.call("param_set_f64", col, x=value)
        b.branch(join)
        b.position_at_end(join)

    def push(self, value, logical=False):
        """Append to the contiguous native numeric suffix of the operand stack."""
        b = self.b
        regular = self.fn.append_basic_block("boxed_operand")
        fast = self.fn.append_basic_block("native_operand")
        done = self.fn.append_basic_block("operand_ready")
        b.cbranch(self.enabled(10), fast, regular)
        b.position_at_end(fast)
        top = b.load(self.rtfield(14))
        slot = b.gep(b.load(self.rtfield(13)), (top,))
        b.store(_int(2 if logical else 1), b.gep(slot, (ZERO, ZERO)))
        b.store(b.uitofp(value, D) if logical else value, b.gep(slot, (ZERO, _int(2))))
        b.store(b.add(top, ONE), self.rtfield(14))
        b.branch(done)
        b.position_at_end(regular)
        if logical:
            self.call("push_bool", a=b.zext(value, I))
        else:
            self.call("push_f64", x=value)
        b.branch(done)
        b.position_at_end(done)

    def unary(self, op):
        """Use the native numeric suffix when the top tag satisfies this unary operation."""
        b = self.b
        inspect = self.fn.append_basic_block("inspect_unary")
        fast = self.fn.append_basic_block("native_unary")
        regular = self.fn.append_basic_block("host_unary")
        join = self.fn.append_basic_block("unary_result")
        top = b.load(self.rtfield(14))
        b.cbranch(b.and_(self.enabled(10), b.icmp_signed(">", top, ZERO)), inspect, regular)
        b.position_at_end(inspect)
        slot = b.gep(b.load(self.rtfield(13)), (b.sub(top, ONE),))
        logical = op in {"!", "&&", "||"}
        tag = b.load(b.gep(slot, (ZERO, ZERO)))
        b.cbranch(b.icmp_unsigned("==", tag, _int(2 if logical else 1)), fast, regular)
        b.position_at_end(fast)
        number = b.gep(slot, (ZERO, _int(2)))
        x = b.load(number)
        truth = ZERO
        if logical:
            boolean = b.fcmp_ordered("!=", x, ir.Constant(D, 0))
            truth = b.zext(boolean, I)
            if op == "!":
                b.store(b.uitofp(b.not_(boolean), D), number)
        elif op == "-":
            b.store(b.fneg(x), number)
        b.branch(join)
        b.position_at_end(regular)
        if logical:
            rc = self.call("logical_value", a=int(op == "!"), s=op)
        else:
            self.call("negate_value", a=int(op == "+"))
            rc = ZERO
        host_end = b.block
        b.branch(join)
        b.position_at_end(join)
        if logical:
            result = b.phi(I)
            result.add_incoming(truth, fast)
            result.add_incoming(rc, host_end)
            return result
        return None

    def drop(self):
        b = self.b
        top = b.load(self.rtfield(14))
        fast = self.fn.append_basic_block("discard_native")
        regular = self.fn.append_basic_block("discard_boxed")
        done = self.fn.append_basic_block("discarded")
        b.cbranch(b.and_(self.enabled(10), b.icmp_signed(">", top, ZERO)), fast, regular)
        b.position_at_end(fast)
        b.store(b.sub(top, ONE), self.rtfield(14))
        b.branch(done)
        b.position_at_end(regular)
        self.call("drop_value")
        b.branch(done)
        b.position_at_end(done)

    def binary(self, op):
        b = self.b
        probe = self.fn.append_basic_block("operand_tags")
        boxed = self.fn.append_basic_block("host_pair")
        take = self.fn.append_basic_block("take_native_pair")
        native = self.fn.append_basic_block("float64")
        dynamic = self.fn.append_basic_block("scalar")
        join = self.fn.append_basic_block("result")
        top = b.load(self.rtfield(14))
        b.cbranch(b.and_(self.enabled(10), b.icmp_signed(">=", top, _int(2))), probe, boxed)
        b.position_at_end(probe)
        stack = b.load(self.rtfield(13))
        base = b.sub(top, _int(2))
        lp = b.gep(stack, (base,))
        rp = b.gep(stack, (b.sub(top, ONE),))
        lt, rt = b.load(b.gep(lp, (ZERO, ZERO))), b.load(b.gep(rp, (ZERO, ZERO)))
        valid = b.icmp_unsigned("==", lt, rt) if op in {"==", "!="} else b.and_(
            b.icmp_unsigned("==", lt, ONE), b.icmp_unsigned("==", rt, ONE))
        b.cbranch(valid, take, boxed)
        b.position_at_end(take)
        b.store(b.load(b.gep(lp, (ZERO, _int(2)))), self.out)
        b.store(b.load(b.gep(rp, (ZERO, _int(2)))), b.gep(self.out, (ONE,)))
        b.store(base, self.rtfield(14))
        b.branch(native)
        b.position_at_end(boxed)
        pair = self.call("number_pair")
        b.cbranch(b.icmp_signed("==", pair, ONE), native, dynamic)
        b.position_at_end(dynamic)
        self.call("binary_value", s=op)
        b.branch(join)
        b.position_at_end(native)
        left = b.load(self.out)
        right = b.load(b.gep(self.out, (ONE,)))
        if op in {"==", "!=", "<", "<=", ">", ">="}:
            value = b.fcmp_ordered(op, left, right)
            self.push(value, logical=True)
        else:
            if op in {"/", "%"}:
                self.guard(b.fcmp_ordered("==", right, ir.Constant(D, 0.0)),
                           "expression division by zero" if op == "/" else "expression modulo by zero")
            method = {"+": b.fadd, "-": b.fsub, "*": b.fmul, "/": b.fdiv, "%": b.frem}[op]
            value = method(left, right)
            maximum = sys.float_info.max
            finite = b.and_(b.fcmp_ordered("<=", value, ir.Constant(D, maximum)),
                            b.fcmp_ordered(">=", value, ir.Constant(D, -maximum)))
            self.guard(b.not_(finite), "expression evaluates to a non-finite value")
            self.push(value)
        b.branch(join)
        b.position_at_end(join)

    def function(self, function):
        b = self.b
        code = function.code
        blocks = [self.fn.append_basic_block(f"pc_{i}_{ins.op.lower()}") for i, ins in enumerate(code)]
        invalid = self.fn.append_basic_block("invalid_pc")
        # Each invocation runs only until the next suspension. A loop whose
        # header ran in this invocation has not yielded yet on its backedge.
        idle_edges = function.idle_backedges() if self.fid else {}
        entered = {}
        for header in idle_edges.values():
            entered[header] = b.alloca(I, name="loop_entered")
            b.store(ZERO, entered[header])
        # Each resume starts fresh. A returning child reports whether it already
        # yielded; remember this through any remaining targets in the same row.
        self.coalesce = None
        if self.e.action_yield and self.fid and self.e.program.reflexes:
            self.coalesce = b.alloca(I, name="reflex_yielded")
            b.store(ZERO, self.coalesce)
        switch = b.switch(b.load(self.field(0)), invalid)
        resumes = {0, *entered}
        for i, ins in enumerate(code):
            if ins.op == "ROW_YIELD":
                resumes.add(i + 1)
            if ins.op in {"DISPATCH_DEVICE", "PAR_STEP"}:
                resumes.add(i)
        for pc in sorted(resumes):
            switch.add_case(_int(pc), blocks[pc])
        b.position_at_end(invalid)
        b.store(self.raw("set_error", s="Invalid MT coroutine PC"), self.err)
        b.branch(self.fail)
        headers, rows, dispatches = self.e.program.row_plans[self.fid]
        table_rows = {}
        tables_at_begin = {}
        width, planned = 0, False
        for end, ins in enumerate(code):
            if self.e.fuse_tables and not self.e.timer_wait and ins.op == "TABLE_NEXT":
                start = ins.args[0]
                tid = code[start + 3].args[1]  # first EVAL_TABLE
                table_rows[start] = (tid, end - 1)
                tables_at_begin[start - 1] = (tid, end + 1)
        for pc, ins in enumerate(code):
            b.position_at_end(blocks[pc])
            self.pc = pc
            if pc in entered:
                b.store(ONE, entered[pc])
            if pc in table_rows:
                tid, row_yield = table_rows[pc]
                self.trajectory_row(tid, blocks[row_yield])
            op, args = ins.op, ins.args
            if op == "HEADER_BEGIN":
                width = len(self.e.program.blocks[args[0]].header)
                if pc in headers:
                    end, _ = headers[pc]
                    with b.if_then(self.enabled(15)):
                        if self.e.program.simple_reflexes.get(self.fid, (None, None))[1] == args[0]:
                            with b.if_then(b.icmp_unsigned("!=", b.load(self.field(11)), _int(args[0] + 1))):
                                self.call("static_header", args[0])
                        else:
                            self.call("static_header", args[0])
                        b.branch(blocks[end])
                self.simple(op, args)
            elif op == "ROW_BEGIN":
                planned = rows.get(pc, (width, False))[1]
                with b.if_then(self.enabled(10)):
                    buf = b.bitcast(b.load(self.field(9)), P)
                    memset = self.e.module.declare_intrinsic("llvm.memset", [P, I])
                    call = b.call(memset, (buf, ir.Constant(C, 0), _int(16 * width), ir.Constant(ir.IntType(1), 0)))
                    self.tag(call, "mt.site", self.fid, self.pc)
                self.legacy_only("param_begin_row", (), planned)
            elif op == "JUMP":
                if pc in idle_edges:
                    idle = self.fn.append_basic_block("idle_iteration")
                    b.cbranch(b.icmp_unsigned("!=", b.load(entered[args[0]]), ZERO), idle, blocks[args[0]])
                    b.position_at_end(idle)
                    self.suspend(args[0])
                else:
                    b.branch(blocks[args[0]])
            elif op == "BRANCH_COND":
                self.expression_site(args[0], None, blocks[pc+1], blocks[args[1]])
            elif op == "EVAL_EXPR":
                self.expression_site(args[1], args[0], blocks[pc+1])
            elif op == "PARAM_SET":
                pass  # Committed by the preceding evaluator.
            elif op == "TABLE_BEGIN":
                b.store(ZERO, self.field(4))
                if self.fid == 0 and pc in tables_at_begin:
                    tid, end = tables_at_begin[pc]
                    self.trajectory_table(tid, blocks[end])
            elif op == "TABLE_NEXT":
                index = b.add(b.load(self.field(4)), ONE)
                b.store(index, self.field(4))
                b.cbranch(b.icmp_signed("<", index, _int(args[1])), blocks[args[0]], blocks[pc+1])
            elif op == "EVAL_TABLE":
                col, tid = args
                idx = b.add(b.mul(b.load(self.field(4)), _int(len(self.e.program.tables[tid][0]))), _int(col))
                self.literal_param(col, b.load(b.gep(self.e.tables[tid], (ZERO, idx))))
            elif op == "EVAL_F64":
                self.literal_param(args[0], ir.Constant(D, args[1]))
            elif op == "DISPATCH_DEVICE":
                self.dispatch(pc, args[0], blocks[pc+1], pc in dispatches)
            elif op == "CAPTURE_APPLY":
                self.legacy_only("capture_apply", args, planned)
            elif op == "EVAL_CAPTURE" and planned:
                with b.if_then(b.not_(self.enabled(15))):
                    self.simple(op, args)
            elif op == "PAR_STEP":
                self.parallel(pc, len(args[0]), blocks[pc+1])
            elif op == "ROW_YIELD":
                if self.coalesce is not None:
                    # Save the row boundary even when continuing in this step.
                    self.save_pc(pc + 1)
                    skip = b.icmp_unsigned("!=", b.load(self.coalesce), ZERO)
                    b.store(ZERO, self.coalesce)
                    with b.if_then(skip):
                        b.branch(blocks[pc + 1])
                    b.ret(ONE)
                else:
                    self.suspend(pc + 1)
            elif op in {"REFLEX_RET", "RETURN"}:
                b.ret(ZERO)
            else:
                self.simple(op, args)
            if not b.block.is_terminated:
                b.branch(blocks[pc+1])
        self.finish()

    def legacy_only(self, op, args, planned):
        if planned:
            with self.b.if_then(self.b.not_(self.enabled(15))):
                self.call(op, *args)
        else:
            self.call(op, *args)

    def simple(self, op, args):
        direct = {"BUDGET_CHECK": "budget_check", "DEPTH_ENTER": "depth_enter", "DEPTH_LEAVE": "depth_leave",
                  "SCOPE_POP": "scope_pop", "SESSION_POP": "session_pop", "REFLEX_BIND": "reflex_bind",
                  "HEADER_BEGIN": "header_begin", "ROW_BEGIN": "param_begin_row", "CAPTURE_APPLY": "capture_apply",
                  "EVAL_ECHO": "mark_echo", "EVAL_INHERIT": "param_inherit", "PAR_ABSORB": "fork_close"}
        if op == "BUDGET_CHECK":
            self.budget(*args)
        elif op in {"DEPTH_ENTER", "DEPTH_LEAVE"}:
            self.native_depth(op == "DEPTH_ENTER")
        elif op == "REFLEX_BIND" and self.fid in self.e.program.simple_reflexes:
            with self.b.if_then(self.b.icmp_unsigned("==", self.b.load(self.field(10)), ZERO)):
                self.call("reflex_bind")
        elif op == "SESSION_POP":
            if self.fid in self.e.program.simple_reflexes:
                with self.b.if_then(self.b.icmp_unsigned("==", self.b.load(self.field(10)), ZERO)):
                    self.call("session_pop")
            else:
                self.call("session_pop")
            self.native_depth(False, reflex=True)
        elif op in direct:
            self.call(direct[op], *args)
        elif op.startswith("DECL_"):
            self.call("declare", args[0])
        elif op in {"SCOPE_PUSH", "RUN_ENTER"}:
            program = self.e.program
            targets = len(program.reflexes) + len(program.gain_graphs) + len(program.graph_controls)
            self.call("scope_push" if op == "SCOPE_PUSH" else "run_enter",
                      b=targets if op == "RUN_ENTER" else 0, s=json.dumps(args[0]),
                      t=json.dumps(args[1]) if op == "SCOPE_PUSH" else None)
        elif op == "SESSION_PUSH":
            self.native_depth(True, reflex=True)
            if self.fid in self.e.program.simple_reflexes:
                with self.b.if_then(self.b.icmp_unsigned("==", self.b.load(self.field(10)), ZERO)):
                    self.call("session_push", args[0], s=json.dumps(args[1]))
            else:
                self.call("session_push", args[0], s=json.dumps(args[1]))
        elif op == "HEADER_RESOLVE":
            col, device, param, active = args
            if (body := expr_body(device)) is not None:
                self.checked(self.b.call(self.e.expression(body), (self.rt, self.frame)))
            self.call("resolve_device", col, self.e.program.symbols.get(device, -1), s=device,
                      t=self.e.numeric_parameters.get(param), x=int(param in self.e.numeric_parameters))
            if (body := expr_body(param)) is not None:
                self.checked(self.b.call(self.e.expression(body), (self.rt, self.frame)))
            # A zero high field denotes a dynamic parameter expression.
            flags = ((self.e.program.symbols.get(param, -1) + 1) << 1) | int(active)
            self.call("resolve_header", col, flags, device, param)
        elif op == "EVAL_CAPTURE":
            try:
                fn, name, path = self.e.capture(args[1])
            except ScriptError as exc:
                self.call("set_error", s=str(exc))
            else:
                if fn is not None:
                    self.checked(self.b.call(fn, (self.rt, self.frame)))
                self.call("capture_freeze", args[0], s=name, t=path)
        elif op == "PAR_FORK":
            self.call("fork_push", len(args[0]), s=json.dumps(args[0]))
        elif op == "ERROR":
            self.call("set_error", s=args[0])
        else:
            raise ValueError(f"Unknown CIR instruction {op}")

    def save_pc(self, pc):
        self.tag(self.b.store(_int(pc), self.field(0)), "mt.site", self.fid, self.pc)

    def suspend(self, pc):
        self.save_pc(pc)
        self.b.ret(ONE)

    def dispatch(self, pc, col, done, planned):
        b = self.b
        childp = self.field(5)
        started = self.fn.append_basic_block("dispatch")
        step = self.fn.append_basic_block("reflex_call")
        suspend = self.fn.append_basic_block("suspend_call")
        finish = self.fn.append_basic_block("reflex_return")
        child = b.load(childp)
        null = ir.Constant(child.type, None)
        b.cbranch(b.icmp_unsigned("==", child, null), started, step)
        b.position_at_end(started)
        def issue(op, *args):
            status = self.call(op, *args)
            if self.e.timer_wait and self.fid:
                with b.if_then(b.icmp_signed("==", status, _int(2))):
                    b.branch(suspend)

        if planned:
            with b.if_else(self.enabled(15)) as (yes, no):
                with yes:
                    issue("row_dispatch", col, pc)
                with no:
                    issue("dispatch_device", col)
        else:
            issue("dispatch_device", col)
        b.cbranch(b.icmp_unsigned("==", b.load(childp), null), done, step)
        b.position_at_end(step)
        status = self.checked(b.call(self.e.step, (self.rt, b.load(childp))))
        b.cbranch(b.icmp_signed("==", status, ONE), suspend, finish)
        b.position_at_end(suspend)
        self.suspend(pc)
        b.position_at_end(finish)
        returned = self.call("reflex_return", col, pc if planned else -1)
        if self.coalesce is not None:
            b.store(b.or_(b.load(self.coalesce), returned), self.coalesce)
        b.branch(done)

    def trajectory_table(self, tid, done):
        b = self.b
        rows = self.e.program.tables[tid]
        slot = b.load(b.gep(self.rt, (ZERO, _int(2), _int(OPERATIONS.index("numeric_table")))))
        with b.if_then(b.icmp_unsigned("!=", slot, ir.Constant(slot.type, None))):
            origin = b.gep(self.e.tables[tid], (ZERO, ZERO))
            effect = b.call(slot, (self.rt, self.frame, _int(tid), _int(len(rows[0])),
                                  b.bitcast(origin, P), NULL, ir.Constant(D, len(rows)), self.out))
            status = self.checked(self.tag(effect, "mt.site", self.fid, self.pc))
            with b.if_then(b.icmp_signed("==", status, ZERO)):
                b.branch(done)

    def trajectory_row(self, tid, done):
        # The optional fused host call performs the same per-row, cell and
        # device checks. Hosts without it use the ordinary generated row CFG.
        b = self.b
        width = len(self.e.program.tables[tid][0])
        slot = b.load(b.gep(self.rt, (ZERO, _int(2), _int(OPERATIONS.index("numeric_row")))))
        fast = self.fn.append_basic_block("trajectory_row")
        ordinary = self.fn.append_basic_block("ordinary_row")
        b.cbranch(b.icmp_unsigned("==", slot, ir.Constant(slot.type, None)), ordinary, fast)
        b.position_at_end(fast)
        checked_prefix = NULL
        if width == 1:
            # Row and cell checkpoints precede the borrowed single value. Hosts
            # with a custom budget retain the exact per-checkpoint callback path.
            native = self.fn.append_basic_block("trajectory_checks")
            ready = self.fn.append_basic_block("trajectory_dispatch")
            native_budget = b.not_(self.enabled(9))
            b.cbranch(native_budget, native, ready)
            b.position_at_end(native)
            self.budget(native_only=True)
            self.budget(native_only=True)
            b.branch(ready)
            b.position_at_end(ready)
            checked_prefix = b.select(native_budget, self.e.string("checked"), NULL)
        pos = b.mul(b.load(self.field(4)), _int(width))
        ptr = b.gep(self.e.tables[tid], (ZERO, pos))
        effect = b.call(slot, (self.rt, self.frame, _int(tid), _int(width), b.bitcast(ptr, P),
                               checked_prefix, b.load(ptr), self.out))
        rc = self.checked(self.tag(effect, "mt.site", self.fid, self.pc))
        if width == 1:
            completed = self.fn.append_basic_block("trajectory_completed")
            post = self.fn.append_basic_block("trajectory_postcheck")
            b.cbranch(b.icmp_signed("==", rc, ZERO), completed, ordinary)
            b.position_at_end(completed)
            inline_post = b.and_(native_budget, b.icmp_signed("==", b.load(self.rtfield(4)), ir.Constant(ir.IntType(64), 0)))
            b.cbranch(inline_post, post, done)
            b.position_at_end(post)
            self.budget(native_only=True)
            b.branch(done)
        else:
            b.cbranch(b.icmp_signed("==", rc, ZERO), done, ordinary)
        b.position_at_end(ordinary)

    def parallel(self, pc, count, done):
        b = self.b
        loop = self.fn.append_basic_block("round_robin")
        visit = self.fn.append_basic_block("next_branch")
        step = self.fn.append_basic_block("branch_step")
        absorb = self.fn.append_basic_block("absorb")
        suspend = self.fn.append_basic_block("suspend_group")
        round_check = self.fn.append_basic_block("round_check")
        active = self.fn.append_basic_block("active_group")
        resumed = self.fn.append_basic_block("resumed_branch")
        advance = self.fn.append_basic_block("advance_branch")
        b.branch(loop)
        b.position_at_end(loop)
        b.cbranch(b.icmp_unsigned("==", b.load(self.field(3)), ZERO), done, active)
        b.position_at_end(active)
        i = b.load(self.field(2))
        b.cbranch(b.icmp_unsigned("==", i, ZERO), round_check, visit)
        b.position_at_end(round_check)
        self.budget()
        b.branch(visit)
        b.position_at_end(visit)
        self.tag(b.store(b.urem(b.add(i, ONE), _int(count)), self.field(2)), "mt.site", self.fid, self.pc)
        child = b.load(b.gep(b.load(self.field(6)), (i,)))
        b.cbranch(b.icmp_unsigned("==", child, ir.Constant(child.type, None)), loop, step)
        b.position_at_end(step)
        # On first entry the branch function owns the per-live-branch check.
        b.cbranch(b.icmp_unsigned("==", b.load(self.field(0, frame=child)), ZERO), advance, resumed)
        b.position_at_end(resumed)
        self.budget()
        b.branch(advance)
        b.position_at_end(advance)
        status = self.checked(b.call(self.e.step, (self.rt, child)))
        b.cbranch(b.icmp_signed("==", status, ONE), suspend, absorb)
        b.position_at_end(absorb)
        self.call("fork_absorb", i)
        b.branch(loop)
        b.position_at_end(suspend)
        self.suspend(pc)


def build_module(program, target=None, opt=2, *, fuse_tables=True, path_depth=False, action_yield=False,
                 timer_wait=False):
    triple = target or binding.get_default_triple()
    machine = target_machine(triple, opt)
    emitter = _Emitter(program, triple, machine, opt, fuse_tables, path_depth=path_depth,
                       action_yield=action_yield, timer_wait=timer_wait)
    emitter.emit()
    module = binding.parse_assembly(str(emitter.module))
    module.verify()
    if opt:
        opts = binding.PipelineTuningOptions(speed_level=opt)
        with binding.create_pass_builder(machine, opts) as passes:
            with passes.getModulePassManager() as manager:
                manager.run(module, passes)
        module.verify()
    return module
