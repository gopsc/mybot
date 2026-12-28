"""ctypes host for the edge action ABI. One handle and all frames live for one run."""
from __future__ import annotations

import ctypes as ct
import json

from ..actions import ActionRunner, MAX_LIVE_BLOCKS, MAX_LIVE_BRANCHES, _OutputCollector, _SAFE_IDENT, _SCALARS
from ..errors import BudgetExceeded, DriverError, ScriptError
from ..expr import (
    Expression, _array_index, _binary, _checked_value, _evaluation_step, _logical, _numeric, _scalar,
    evaluation_guard, render, select_member,
)
from ..hardware import (
    Alias, Budget, NativeStopEvent, Number, Registry, Struct, _Fork, _local,
    _NATIVE_BUDGET_CHECK, _NATIVE_EVENT_CHECK, _NATIVE_NUMBER_READ, _NATIVE_NUMBER_READ_IMPL,
)
from .. import expr as _expr
from ..matrix import MAX_BLOCK_DEPTH
from ..security import dumps
from .abi import ABI_VERSION, OPERATIONS
from .optimizations import ScalarLoads
from .table_runtime import numeric_row, numeric_table


try:
    from .._native_fastpaths import ABI_VERSION as _NATIVE_ABI_VERSION, callback_addresses
    _NATIVE_ENTRIES = callback_addresses() if _NATIVE_ABI_VERSION == ABI_VERSION else {}
except ImportError:
    _NATIVE_ENTRIES = {}


class NativeValue(ct.Structure):
    _fields_ = [("tag", ct.c_int32), ("source", ct.c_int32), ("number", ct.c_double)]


PV = ct.POINTER(NativeValue)


class Frame(ct.Structure):
    pass


PF = ct.POINTER(Frame)
Frame._fields_ = [("pc", ct.c_int32), ("function", ct.c_int32), ("cursor", ct.c_int32),
                  ("alive", ct.c_int32), ("row", ct.c_int32), ("child", PF),
                  ("children", ct.POINTER(PF)), ("frame_id", ct.c_int32),
                  ("slots", PV), ("row_values", PV),
                  ("prebound", ct.c_int32), ("header_ready", ct.c_int32)]


class Runtime(ct.Structure):
    pass


PR = ct.POINTER(Runtime)
Callback = ct.CFUNCTYPE(ct.c_int32, PR, PF, ct.c_int32, ct.c_int32, ct.c_void_p,
                        ct.c_void_p, ct.c_double, ct.POINTER(ct.c_double))
Runtime._fields_ = [("abi_version", ct.c_int32), ("userdata", ct.c_void_p),
                    ("ops", Callback * len(OPERATIONS)), ("stop_flag", ct.POINTER(ct.c_uint32)),
                    ("deadline_ns", ct.c_int64), ("eval_steps", ct.c_int32), ("exec_depth", ct.c_int32),
                    ("reflex_depth", ct.c_int32), ("countdown", ct.c_int32), ("custom_budget", ct.c_uint8),
                    ("native_values", ct.c_uint8), ("eval_limit", ct.c_int32), ("generation", ct.c_int32),
                    ("operand_stack", PV), ("top", ct.c_int32), ("planned_rows", ct.c_uint8)]
Entry = ct.CFUNCTYPE(ct.c_int32, PR)
EvaluateVars = ct.CFUNCTYPE(ct.c_int32, PR, PF, ct.c_int32)


def read_strings(address):
    ptrs = ct.cast(address, ct.POINTER(ct.c_void_p))
    result = {}
    for ptr in ptrs:
        if not ptr:
            break
        size = int.from_bytes(ct.string_at(ptr - 4, 4), "little")
        result[ptr] = ct.string_at(ptr, size).decode("utf-8")
    return result


class _Activation:
    def __init__(self, frame, runner, sink):
        self.frame = frame
        self.pointer = ct.pointer(frame)
        self.runner = runner
        self.sink = sink
        self.scopes = []
        self.session = None
        self.saved_overrides = None
        self.reflex_depth = False
        self.last = None
        self.plans = {}
        self.depth = 0
        self.base_depth = 0
        self.reflex_level = 0
        self.child = None
        self.children = []
        self.children_array = None
        self.expression = None
        self.values = []
        self.capture_keys = []
        self.numeric_resolvers = []
        self.args = {}
        self.definition = None
        self.prepared = {}
        self.columns = []
        self.seen = set()
        self.devices = {}
        self.result = None
        self.pending_timer = None
        self.trajectory = None


    def add(self, value):
        # Suspended siblings can share an outer call sink. Update each ancestor
        # at the actual output point, preserving the latest receipt in that call.
        sink = self
        while isinstance(sink, _Activation):
            sink.last = value
            sink = sink.parent_sink
        sink.add(value)


class _Host:
    numeric_table = numeric_table
    numeric_row = numeric_row

    def __init__(self, program, runner, evaluator, strings):
        self.eval_vars = EvaluateVars(evaluator) if evaluator and program.lazy_evaluators else None
        self.program, self.runner = program, runner
        self.path_depth = runner.parallel_depth == "path"
        self.timers = runner.timers
        self.live_branches = 0
        self.initial_reflex = getattr(_local, "reflex", 0)
        self.reflexes = dict(program.reflexes)
        self.frames = [None]
        self.released = []
        self.pool = []
        self.observed = {}
        self.header_specs = {fn.code[pc].args[0]: spec for fn, (headers, _, _) in
                             zip(program.functions, program.row_plans) for pc, (_, spec) in headers.items()}
        self.widths = [max((len(program.blocks[ins.args[0]].header) for ins in fn.code
                            if ins.op == "HEADER_BEGIN"), default=0) for fn in program.functions]
        self.names = tuple(program.scalar_slots)
        self.outputs = _OutputCollector()
        self.error = None
        self.depth = 0
        self.loads = ScalarLoads()
        self.strings = strings if strings is not None else {}
        self.descriptors = {}
        entries = tuple(self.thin_entry(name) for name in _NATIVE_ENTRIES)
        self.context = ct.py_object((entries, self)) if entries else None
        context = ct.cast(ct.byref(self.context), ct.c_void_p) if entries else None
        self.callbacks = [Callback(_NATIVE_ENTRIES[name]) if name in _NATIVE_ENTRIES
                          else Callback(self.callback(name)) for name in OPERATIONS]
        self.runtime = Runtime(ABI_VERSION, context, (Callback * len(OPERATIONS))(*self.callbacks))
        budget = runner.budget
        normal = (type(budget) is Budget and getattr(budget.check, "__func__", None) is _NATIVE_BUDGET_CHECK
                  and type(budget.stop_event) is NativeStopEvent and budget.cancel is None
                  and getattr(budget.stop_event.is_set, "__func__", None) is _NATIVE_EVENT_CHECK)
        self.runtime.custom_budget = not normal
        self.runtime.native_values = 1
        self.runtime.planned_rows = normal and type(runner.registry) in (Registry, _Fork)
        if normal:
            self.runtime.stop_flag = ct.pointer(budget.stop_event.native_flag)
            self.runtime.deadline_ns = int(budget.deadline * 1e9) if budget.deadline else 0
        self.runtime.countdown = 32
        self.runtime.generation = 1
        self.runtime.eval_steps = -1
        self.runtime.eval_limit = _expr.MAX_EVAL_STEPS
        self.runtime.operand_stack = (NativeValue * 514)()

    def thin_entry(self, name):
        method = getattr(self, name)
        frames = self.frames
        if name == "numeric_row":
            def row(frame_id, width, data, first, checked):
                try:
                    return method(frames[frame_id], width, data, first, checked)
                except BaseException as exc:
                    return self.callback_error(exc)
            return row

        def pair(frame_id, a, b):
            try:
                return method(frames[frame_id], a, b) or 0
            except BaseException as exc:
                return self.callback_error(exc)
        return pair

    def callback_error(self, exc):
        if self.error is None:
            self.error = exc
        return -3 if isinstance(exc, BudgetExceeded) else -2 if isinstance(exc, DriverError) else -1

    def callback(self, name):
        method = getattr(self, name)
        if name == "numeric_row":
            def fused(rt, pointer, table, width, data, checked_prefix, first, out):
                try:
                    f = self.frames[pointer.contents.frame_id]
                    return method(f, width, data, first, checked_prefix)
                except BaseException as exc:
                    self.error = exc
                    return -3 if isinstance(exc, BudgetExceeded) else -2 if isinstance(exc, DriverError) else -1
            return fused

        if name in {"numeric_table", "static_header", "row_dispatch", "dispatch_device", "capture_apply",
                    "session_push", "session_pop", "reflex_bind", "reflex_return", "slot_probe"}:
            def thin(rt, pointer, a, b, s, t, x, out):
                try:
                    f = self.frames[pointer.contents.frame_id]
                    if name == "numeric_table":
                        return method(f, a, b, s, int(x))
                    if name == "session_push":
                        return method(f, a, b, self.strings.get(s) or self.text(s)) or 0
                    return method(f, a, b) or 0
                except BaseException as exc:
                    if self.error is None:
                        self.error = exc
                    return -3 if isinstance(exc, BudgetExceeded) else -2 if isinstance(exc, DriverError) else -1
            return thin

        consume = name in {"number_pair", "binary_value", "select_field", "select_index", "negate_value",
                           "logical_value", "drop_value", "condition", "push_text", "expr_end", "capture_key",
                           "param_set_value", "resolve_device", "resolve_header"}
        produce = name in {"select_field", "select_index", "binary_value", "negate_value"}
        def invoke(rt, pointer, a, b, s, t, x, out):
            try:
                frame = pointer.contents
                key = frame.frame_id
                f = self.frames[key]
                if f is None:
                    f = _Activation(frame, self.runner, self.outputs)
                    self.frames[key] = f
                    self.buffers(f)
                text = self.text(s, a if name == "push_text" else None)
                if consume and self.runtime.top:
                    self.flush(f)
                result = method(f, a, b, text, self.text(t), x, out)
                if produce and f.values and type(f.values[-1]) in (bool, float):
                    self.push(f, f.values.pop())
                return result or 0
            except BaseException as exc:
                if self.error is None:
                    self.error = exc
                return -3 if isinstance(exc, BudgetExceeded) else -2 if isinstance(exc, DriverError) else -1
        return invoke

    def text(self, ptr, size=None):
        if ptr is None:
            return None
        key = ptr
        if key not in self.strings:
            if size is None:
                size = int.from_bytes(ct.string_at(ptr - 4, 4), "little")
            self.strings[key] = ct.string_at(ptr, size).decode()
        return self.strings[key]

    def descriptor(self, s):
        if s not in self.descriptors:
            self.descriptors[s] = tuple(json.loads(s))
        return self.descriptors[s]

    def buffers(self, f):
        f.frame.slots = (NativeValue * len(self.names))()
        f.row_buffer = (NativeValue * self.widths[f.frame.function])()
        f.frame.row_values = f.row_buffer

    def new(self, function, registry, sink, *, reflex=False):
        if reflex and self.pool:
            f = self.pool.pop()
            f.frame.pc = f.frame.prebound = f.frame.header_ready = 0
            # Different Reflex definitions may need different maximum widths.
            if len(f.row_buffer) < self.widths[function]:
                f.row_buffer = (NativeValue * self.widths[function])()
                f.frame.row_values = f.row_buffer
            f.frame.function = function
            f.runner.registry = registry
            f.definition = None
            f.last = None
        else:
            frame = Frame(function=function)
            f = _Activation(frame, ActionRunner(registry, self.runner.budget), sink)
            self.buffers(f)
        f.parent_sink = sink
        f.sink = f if reflex else sink
        if self.released:
            f.frame.frame_id = self.released.pop()
            self.frames[f.frame.frame_id] = f
        else:
            f.frame.frame_id = len(self.frames)
            self.frames.append(f)
        return f

    def flush(self, f):
        runtime = self.runtime
        for i in range(runtime.top):
            val = runtime.operand_stack[i]
            f.values.append(bool(val.number) if val.tag == 2 else val.number)
        runtime.top = 0

    def push(self, f, value):
        runtime = self.runtime
        if type(value) in (float, bool):
            val = runtime.operand_stack[runtime.top]
            val.tag = 2 if type(value) is bool else 1
            val.number = value
            runtime.top += 1
        else:
            self.flush(f)
            f.values.append(value)

    def slot_probe(self, f, a, *args):
        self.observed[f, a] = None
        self.refresh_slot(f, a)

    def refresh_slot(self, f, a):
        slot = f.frame.slots[a]
        slot.tag = 0
        slot.source = self.runtime.generation
        registry = f.runner.registry
        if type(registry) not in {Registry, _Fork}:
            return
        var = registry.get(self.names[a])
        if (type(var) is Struct and var.kind == "struct" and type(var.value) is bool
                and getattr(var.read, "__func__", None) is Struct.read and getattr(var.play, "__func__", None) is Struct.play):
            slot.number = float(var.value)
            slot.tag = 2
            return
        if (type(var) is Number and var.expression is None and (var._literal is not None or type(var._text) is str)
                and var.kind == "vars" and var.precision is None
                and (var.round_to is None or type(var.round_to) is int and 0 <= var.round_to <= 15)
                and getattr(var.numeric, "__func__", None) is _NATIVE_NUMBER_READ
                and getattr(var._numeric, "__func__", None) is _NATIVE_NUMBER_READ_IMPL):
            try:
                slot.number = var._literal_number()
            except (ScriptError, TypeError, ValueError, OverflowError):
                return
            slot.tag = 1

    def advance_generation(self):
        self.loads.invalidate()
        self.observed.clear()
        if self.runtime.generation == 0x7fffffff:
            for f in (*self.frames, *self.pool):
                if f is not None:
                    for i in range(len(self.names)):
                        f.frame.slots[i].source = 0
            self.runtime.generation = 1
        else:
            self.runtime.generation += 1

    def after_driver(self, f, captures=()):
        # Raw driver callbacks may replace a binding or edit a Number in place.
        # Only probes in the current binding generation can still be live.
        if self.names:
            self.loads.invalidate()
            skip = {self.program.scalar_slots.get(name) for name, _, _ in captures} if captures else ()
            for active, index in self.observed:
                if active is not f or index not in skip:
                    self.refresh_slot(active, index)

    def install_slot(self, f, key, var):
        index = self.program.scalar_slots.get(key)
        if index is None or type(var) is not Number:
            return False
        if self.observed and len(self.frames) > 1:
            for active, other in self.observed:
                if other == index and active is not f:
                    active.frame.slots[index].source = 0
        self.observed[f, index] = None
        self.refresh_slot(f, index)
        return True

    def budget_check(self, f, a, *args):
        if a == 0 or f.columns[a-1][0].first == a-1:
            self.runner.budget.check()

    def run_enter(self, f, *args):
        # Robot.run owns the session, top-level scalars and CLI overrides.
        f.runner.graphs = self.program.graph_definitions.start(f.runner.registry)

    def depth_enter(self, f, *args):
        depth = f.base_depth + f.depth if self.path_depth else self.depth
        if depth > MAX_BLOCK_DEPTH:
            raise ScriptError("Execution block nesting exceeds depth limit")
        if self.path_depth and self.depth >= MAX_LIVE_BLOCKS:
            raise ScriptError(f"Parallel live block limit exceeded ({MAX_LIVE_BLOCKS})")
        self.depth += 1
        f.depth += 1

    def depth_leave(self, f, *args):
        self.depth -= 1
        f.depth -= 1

    def prepare(self, f, indices, body):
        if not indices:
            # A Reflex still checks each child while hoisting its (empty) set
            # of declarations. There are no names or values to prepare.
            for _ in body:
                self.runner.budget.check()
            return []
        matrices = [self.program.blocks[i] for i in indices]
        prepared = f.runner._prepare_scalars(body, local=True)
        # Preserve the interpreter's validate-all-then-install semantics;
        # each declaration instruction takes only its contiguous slice.
        pos = 0
        for idx, matrix in zip(indices, matrices):
            count = len(matrix.data) if matrix.name in {"Vars", "Alias"} else 1
            f.prepared[idx] = prepared[pos:pos+count]
            pos += count
        return [name for name, _ in prepared]

    def scope_push(self, f, a, b, s, t, *args):
        names = self.prepare(f, self.descriptor(s), [self.program.blocks[i] for i in self.descriptor(t)])
        scope = f.runner.registry.scope(names)
        scope.__enter__()
        f.scopes.append(scope)

    def scope_pop(self, f, *args):
        self.advance_generation()
        f.scopes.pop().__exit__(None, None, None)

    def declare(self, f, a, *args):
        self.advance_generation()
        f.runner._apply_scalars(f.prepared.pop(a), local=True)

    def enter_reflex(self, f):
        depth = (self.initial_reflex + f.reflex_level - 1 if self.path_depth
                 else getattr(_local, "reflex", 0))
        if depth >= 32:
            raise ScriptError("Circular reflex reference or nesting exceeds 32 levels")
        if not self.path_depth:
            _local.reflex = depth + 1
            f.reflex_depth = True

    def bind_simple(self, f, block):
        args = f.args
        if len(args) != 1:
            self.session_push(f, block, 0, "[]")
            self.reflex_bind(f)
            return
        key, raw = next(iter(args.items()))
        registry = f.runner.registry
        if type(raw) is not float or key in f.runner.graphs or key in registry.flow_refs or getattr(_local, "numeric", 0) >= 32:
            self.session_push(f, block, 0, "[]")
            self.reflex_bind(f)
            return
        definition = f.definition = self.program.blocks[block]
        self.enter_reflex(f)
        check = self.runner.budget.check
        check()
        existing = registry.get(key)
        if existing is not None and existing.kind not in _SCALARS:
            raise ScriptError(f"Reflex argument '{key}' cannot replace a driver, daemon or flow reference")
        value = Number(key, raw)
        f.saved_overrides = registry._overrides.copy()
        for _ in definition.children:
            check()
        # All name, protected-reference, and replacement checks have succeeded.
        registry._overrides[key] = value
        registry._clock[0] += 1
        self.advance_generation()
        self.install_slot(f, key, value)

    def session_push(self, f, a, b, s, *args):
        f.definition = self.program.blocks[a]
        self.enter_reflex(f)
        f.bindings = {}
        for key, value in f.args.items():
            self.runner.budget.check()
            if key in f.runner.graphs:
                raise ScriptError(f"Reflex argument '{key}' cannot replace a graph declaration")
            existing = f.runner.registry.get(key)
            if existing is not None and existing.kind not in _SCALARS:
                raise ScriptError(f"Reflex argument '{key}' cannot replace a driver, daemon or flow reference")
            f.bindings[key] = Alias(key, value) if isinstance(value, str) else Number(key, value)
        registry = f.runner.registry
        if type(registry) in (Registry, _Fork):
            f.saved_overrides = registry._overrides.copy()
        else:
            f.session = registry.session()
            f.session.__enter__()
        self.prepare(f, self.descriptor(s), f.definition.children)

    def reflex_bind(self, f, *args):
        self.advance_generation()
        for key, value in f.bindings.items():
            f.runner.registry.override(key, value, shadow_struct=True)
            self.install_slot(f, key, value)

    def session_pop(self, f, *args):
        self.advance_generation()
        self.close_session(f)

    def close_session(self, f):
        if f.saved_overrides is not None:
            registry = f.runner.registry
            registry._overrides = f.saved_overrides
            registry._clock[0] += 1
            f.saved_overrides = None
        if f.session is not None:
            f.session.__exit__(None, None, None)
            f.session = None
        if f.reflex_depth:
            _local.reflex -= 1
            f.reflex_depth = False

    def previewable(self, f, plan):
        # This check runs before the first header. Avoid invoking arbitrary
        # Python property getters. A cached literal reflex argument need not
        # resolve its parameter name through the registry.
        _, devices, params = plan
        registry = f.runner.registry
        for name in params:
            if registry.get(name) is not None:
                return False
        for name, target in devices.items():
            var = registry.get(name)
            if var is None:
                if self.reflexes.get(name) != target.reflex:
                    return False
            elif (target.reflex is not None or type(var).__getattribute__ is not object.__getattribute__
                  or type(kind := type(var).__dict__.get("kind")) is not str
                  or kind in _SCALARS or "kind" in getattr(var, "__dict__", {})):
                return False
        return True

    def static_header(self, f, a, *args):
        spec = self.header_specs[a]
        cached = f.plans.get(a)
        if cached is not None and self.previewable(f, cached):
            f.columns, f.devices, _ = cached
            f.trajectory = None
            self.runner.budget.check()
            return
        f.columns, f.devices = [], {}
        f.seen.clear()
        f.trajectory = None
        params = set()
        for col, name, param, active in spec:
            self.runner.budget.check()
            self.resolve_device(f, col, 0, name)
            if f.pending_reflex is None:
                params.add(param)
            self.resolve_header(f, col, 2 | active, name, param)
        candidate = f.columns, f.devices, tuple(params)
        if self.previewable(f, candidate):
            f.plans[a] = candidate
        else:
            f.plans.pop(a, None)

    def header_begin(self, f, a, *args):
        f.trajectory = None
        f.columns = []
        f.seen.clear()
        f.devices = {}

    def resolve_device(self, f, a, b, s, *args):
        registry = f.runner.registry
        if b < 0:
            f.pending_device = f.runner._device_result(f.runner._parameter_result(f.values.pop()))
            variable = registry.get(f.pending_device)
        else:
            variable = registry.get(s)
            if variable is not None and variable.kind in _SCALARS:
                f.runner._device(s)  # raises the interpreter's scalar-device diagnostic
            f.pending_device = s
        f.pending_reflex = self.reflexes.get(f.pending_device) if variable is None else None

    def resolve_header(self, f, a, b, s, t, *args):
        registry = f.runner.registry
        device = f.pending_device
        reflex = f.pending_reflex
        if b >> 1:
            if reflex is not None or device in f.runner.graphs:
                param = t
            elif (variable := registry.get(t)) is None or variable.kind not in _SCALARS:
                param = t
            elif self.eval_vars is not None and self.compiled_number(variable):
                param = variable.format(self.read_number(f, variable))
            else:
                param = render(variable.read())
        else:
            value = f.runner._parameter_result(f.values.pop())
            if isinstance(value, (dict, list)):
                raise ScriptError("Action parameter name expression must be text, not a Struct/object/array")
            param = render(value)
        if device in f.runner.graphs and not _SAFE_IDENT.fullmatch(param):
            raise ScriptError("Graph parameter names must be safe identifiers")
        if reflex is not None and not _SAFE_IDENT.fullmatch(param):
            raise ScriptError("Reflex parameter names must be safe identifiers")
        pair = (device, param)
        if pair in f.seen:
            raise ScriptError(f"Action column {s + '.' + t!r} duplicates target {device}.{param}")
        f.seen.add(pair)
        if device not in f.devices:
            target = f.devices[device] = _Device(device, a, reflex)
            if type(registry) in (Registry, _Fork):
                target.variable = registry.get(device)
                target.version = registry.binding_version
        target = f.devices[device]
        target.active |= bool(b & 1)
        target.indices.append(a)
        f.columns.append((target, param))

    def param_begin_row(self, f, *args):
        for target in f.devices.values():
            target.params = {}
            target.captures.clear()
            target.echo = False
        f.result = None

    def param_set_f64(self, f, a, b, s, t, x, out):
        target, param = f.columns[a]
        target.params[param] = x

    def param_set_value(self, f, a, b, s, *args):
        target, param = f.columns[a]
        value = f.values.pop()
        if value is None:
            raise ScriptError("@Action cell $(...) cannot produce null; select a non-null field")
        if isinstance(value, bool):
            raise ScriptError("@Action cell $(...) cannot produce a boolean result")
        if isinstance(value, (dict, list)):
            if target.reflex is not None:
                raise ScriptError(f"Reflex argument '{param}' must be a scalar, not a Struct/object/array")
            if target.name not in f.runner.graphs:
                value = render(value)
        variable = f.runner.registry.get(s.strip())
        if (target.reflex is None and target.name not in f.runner.graphs and isinstance(value, float)
                and isinstance(variable, Number) and variable.precision is not None):
            value = variable.format(value)
        target.params[param] = value

    def param_inherit(self, f, a, *args):
        target, param = f.columns[a]
        if not target.active:
            target.params[param] = 0.0

    def capture_key(self, f, a, b, s, *args):
        f.capture_keys.append(_array_index(f.values.pop()) if a else s)

    def capture_freeze(self, f, a, b, s, t, *args):
        target, _ = f.columns[a]
        target.captures.append((s, tuple(f.capture_keys), t))
        f.capture_keys.clear()

    def mark_echo(self, f, a, *args):
        f.columns[a][0].echo = True

    def driver(self, f, target):
        registry = f.runner.registry
        if type(registry) in (Registry, _Fork):
            version = registry.binding_version
            if target.version != version or target.variable is None:
                target.variable = registry.require(target.name)
                target.version = version
            return target.variable
        return registry.require(target.name)

    def row_dispatch(self, f, col, pc):
        target = f.columns[col][0]
        target.captures = self.program.row_plans[f.frame.function][2][pc]
        target.echo = False
        if self.dispatch_device(f, col) == 2:
            return 2
        if f.child is None:
            self.capture_apply(f, col)
        target.params = {}
        target.captures = []

    def dispatch_device(self, f, a, *args):
        if not self.runtime.custom_budget:
            self.runner.budget.check()
        target, _ = f.columns[a]
        if f.pending_timer is not None:
            if not self.timers.ready(f.pending_timer):
                return 2
            f.pending_timer = None
            return  # resume capture, never replay the driver
        f.result = None
        if a != target.first:
            return
        graph = target.name in f.runner.graphs
        if target.reflex is None and not graph:
            variable = self.driver(f, target)
            if variable.kind in _SCALARS:
                raise ScriptError(f"@Action target '{target.name}' must be a driver, daemon or reflex")
        parameters = {}
        for col in target.indices:
            param = f.columns[col][1]
            slot = f.row_buffer[col]
            if slot.tag == 1:
                parameters[param] = slot.number
            elif param in target.params:
                parameters[param] = target.params[param]
        target.params = parameters
        if not (target.params or target.captures or target.echo):
            return
        if target.reflex is None:
            if graph:
                value = f.runner.graphs.call(target.name, target.params, self.runner.budget.check)
            elif self.timers is not None and self.live_branches:
                value, f.pending_timer = self.timers.play(variable, target.params)
            else:
                value = variable.play(target.params)
            f.result = f.runner._ensure_result(value, target.name)
            self.after_driver(f, target.captures)
            if f.pending_timer is not None:
                if not self.timers.ready(f.pending_timer):
                    return 2
                f.pending_timer = None
        else:
            child = self.new(target.reflex, f.runner.registry, f.sink, reflex=True)
            child.base_depth = f.base_depth + f.depth
            child.reflex_level = f.reflex_level + 1
            child.runner.graphs = f.runner.graphs
            child.args = target.params
            f.child = child
            f.frame.child = child.pointer
            simple = self.program.simple_reflexes.get(target.reflex)
            if simple is not None and self.runtime.planned_rows and self.runtime.reflex_depth < 32:
                # Replay the declaration-free entry at the parent callback.
                # All source checks preceding the first lexical block are
                # stock checks. Custom observers enter through native child PC 0.
                self.runner.budget.check()
                block, header = simple
                self.bind_simple(child, block)
                child.frame.prebound = 1
                cached = child.plans.get(header)
                if cached and self.previewable(child, cached):
                    child.columns, child.devices, _ = cached
                    child.trajectory = None
                    child.frame.header_ready = header + 1

    def reflex_return(self, f, a, pc, *args):
        if f.child.frame.prebound:
            self.session_pop(f.child)
        # A nonzero child PC proves an earlier suspension, even through nested
        # calls. Only pure Reflex headers can elide the caller's row boundary.
        coalesce = (self.runner.parallel_yield == "action" and f.child.frame.pc != 0
                    and all(target.reflex is not None for target in f.devices.values()))
        last = f.child.sink.last
        f.result = last if last is not None else {"result": "OK"}
        child_id = f.child.frame.frame_id
        self.frames[child_id] = None
        self.released.append(child_id)
        f.child.sink = f.child.parent_sink = None
        f.child.last = None
        # new() rebinds the runner. Don't pin a completed parallel fork (or
        # its argument values) while the activation waits in the reuse pool.
        f.child.runner.registry = None
        f.child.args = {}
        f.child.bindings = {}
        self.pool.append(f.child)
        f.child = None
        f.frame.child = PF()
        if pc >= 0 and self.runtime.planned_rows:
            target = f.columns[a][0]
            target.captures = self.program.row_plans[f.frame.function][2][pc]
            self.capture_apply(f, a)
            target.captures = []
        return int(coalesce)

    def capture_apply(self, f, a, *args):
        target, _ = f.columns[a]
        target.params = {}
        if f.result is None:
            return
        for var, keys, path in target.captures:
            f.runner._apply_capture(f.result, var, keys, path)
            self.loads.invalidate()
            if keys or not self.install_slot(f, var, f.runner.registry.get(var)):
                self.advance_generation()
        if (target.name in f.runner.graphs and not target.echo
                and target.name not in f.runner.graphs.definitions.trace):
            sink = f.sink
            while isinstance(sink, _Activation):
                sink.last = f.result
                sink = sink.parent_sink
        elif target.reflex is None:
            f.sink.add(f.result)
        if target.echo and self.runner.echo:
            print(dumps(f.result), flush=True)
        self.runner.budget.check()

    def fork_push(self, f, a, b, s, *args):
        if self.path_depth and self.live_branches + a > MAX_LIVE_BRANCHES:
            raise ScriptError(f"Live parallel branch limit exceeded ({MAX_LIVE_BRANCHES})")
        f.children = [self.new(idx, f.runner.registry.fork(), f.sink) for idx in self.descriptor(s)]
        self.live_branches += a
        if self.timers is not None:
            self.timers.leaves += a - 1
        for child in f.children:
            child.runner.graphs = f.runner.graphs.fork()
            child.base_depth = f.base_depth + f.depth
            child.reflex_level = f.reflex_level
        f.children_array = (PF * a)(*[ct.pointer(child.frame) for child in f.children])
        f.frame.cursor, f.frame.alive, f.frame.children = 0, a, f.children_array

    def fork_absorb(self, f, a, *args):
        self.advance_generation()
        child = f.children[a]
        f.runner.registry.absorb(child.runner.registry)
        f.runner.graphs.absorb(child.runner.graphs)
        self.frames[child.frame.frame_id] = None
        self.released.append(child.frame.frame_id)
        f.children[a] = None
        f.children_array[a] = PF()
        f.frame.alive -= 1
        self.live_branches -= 1
        if self.timers is not None:
            self.timers.leaves -= 1

    def fork_close(self, f, *args):
        if self.timers is not None:
            self.timers.leaves += 1
        f.children = []
        f.frame.children = ct.POINTER(PF)()
        f.children_array = None

    def unwind(self, f, *args, annotate=True):
        # Each failing LLVM step invokes its own unwind before propagating.
        # Descendants visited recursively may be suspended siblings, not callers.
        if f.child is not None:
            self.unwind(f.child, annotate=False)
            f.child = None
        for child in f.children:
            if child is not None:
                self.unwind(child, annotate=False)
                self.live_branches -= 1
        f.children.clear()
        if f.expression is not None:
            self.expr_end(f)
        while f.scopes:
            self.scope_pop(f)
        self.close_session(f)
        self.depth -= f.depth
        f.depth = 0
        if annotate and isinstance(self.error, ScriptError) and f.definition is not None:
            self.error = f.runner._reflex_error(self.error, f.definition, f.args)

    def set_error(self, f, a, b, s, *args):
        raise ScriptError(s)

    def expr_begin(self, f, a, *args):
        if a == 0:
            self.runner.budget.check()
        f.values.clear()
        f.expression = evaluation_guard(self.runner.budget.check)
        f.expression.__enter__()
        self.runtime.eval_steps = self.runtime.eval_limit

    def expr_end(self, f, *args):
        f.expression.__exit__(None, None, None)
        f.expression = None
        self.runtime.eval_steps = -1

    def eval_step(self, f, a, *args):
        for _ in range(a or 1):
            _evaluation_step()

    def push_f64(self, f, a, b, s, t, x, out):
        f.values.append(x)

    def push_bool(self, f, a, *args):
        f.values.append(bool(a))

    def push_text(self, f, a, b, s, *args):
        f.values.append(s)

    def compiled_number(self, var):
        return (self.eval_vars is not None and type(var) is Number and type(var.expression) is Expression
                and var.expression.body in self.program.lazy_evaluators)

    def read_number(self, f, var):
        def evaluate(expression, resolver):
            self.flush(f)
            saved = f.values
            f.values = []
            f.numeric_resolvers.append(resolver)
            try:
                idx = self.program.lazy_evaluators[expression.body]
                status = self.eval_vars(ct.byref(self.runtime), ct.byref(f.frame), idx)
                if status:
                    error, self.error = self.error, None
                    if error is not None:
                        raise error
                    raise ScriptError(f"Invalid numeric evaluator {idx}")
                self.flush(f)
                return _scalar(f.values.pop())
            finally:
                self.runtime.top = 0
                f.numeric_resolvers.pop()
                f.values = saved
        return var._numeric(evaluate)

    def var_read(self, f, a, b, s, *args):
        state = getattr(_expr._eval_state, "state", None)
        sync = not self.runtime.custom_budget and state is not None and self.runtime.eval_steps >= 0
        if sync:
            state[0] = self.runtime.eval_steps
        try:
            return self.read_value(f, s)
        finally:
            if sync:
                self.runtime.eval_steps = min(self.runtime.eval_steps, state[0])

    def read_value(self, f, s):
        registry = f.runner.registry
        if f.numeric_resolvers:
            # Dependencies resolve through the registry bound at declaration
            # time, even when this read occurs in a different fork.
            resolver = f.numeric_resolvers[-1]
            owner = getattr(resolver, "__self__", None)
            if type(owner) in {Registry, _Fork} and resolver.__func__ is type(owner).resolve_number:
                var = owner.get(s)
                value = self.read_number(f, var) if self.compiled_number(var) else resolver(s)
            else:
                value = resolver(s)
        elif self.eval_vars is not None and type(registry) in {Registry, _Fork} and self.compiled_number(var := registry.get(s)):
            value = self.read_number(f, var)
        else:
            value = self.loads.resolve(registry, s)
        self.push(f, _checked_value(value))

    def select_field(self, f, a, b, s, *args):
        f.values.append(_checked_value(select_member(f.values.pop(), s)))

    def select_index(self, f, *args):
        index = _array_index(f.values.pop())
        f.values.append(_checked_value(select_member(f.values.pop(), index)))

    def number_pair(self, f, a, b, s, t, x, out):
        left, right = f.values[-2:]
        if type(left) is float and type(right) is float:
            out[0], out[1] = left, right
            del f.values[-2:]
            return 1
        return 0

    def binary_value(self, f, a, b, s, *args):
        right, left = f.values.pop(), f.values.pop()
        f.values.append(_checked_value(_binary(s, left, right)))

    def negate_value(self, f, a, *args):
        value = f.values.pop()
        f.values.append(_numeric(value, "+") if a else -_numeric(value, "-"))

    def logical_value(self, f, a, b, s, *args):
        truth = _logical(f.values[-1], s)
        if a:
            f.values[-1] = not truth
        return int(truth)

    def drop_value(self, f, *args):
        f.values.pop()

    def condition(self, f, *args):
        value = _scalar(f.values.pop())
        if not isinstance(value, bool):
            raise ScriptError("@if/@while condition must be logical; no implicit truth conversion")
        return int(value)


class _Device:
    def __init__(self, name, first, reflex):
        self.name, self.first, self.reflex = name, first, reflex
        self.variable, self.version = None, None
        self.indices = []
        self.active = False
        self.params = {}
        self.captures = []
        self.echo = False


def execute(program, address, runner, *, evaluator=None, strings=None):
    """Invoke a verified module; re-raise host errors after native cleanup."""
    if not address:
        raise ScriptError("Missing compiled mt_run entry point")
    previous_graphs = runner.graphs
    host = _Host(program, runner, evaluator, strings)
    try:
        status = Entry(address)(ct.byref(host.runtime))
        if host.error is not None:
            raise host.error
        if status:
            raise ScriptError(f"LLVM action runtime failed with status {status}")
        return host.outputs.items
    finally:
        # ctypes callbacks hold closures over this host. Drop the vtable and
        # those closures promptly (receipts can occupy several MiB).
        runner.graphs = previous_graphs
        host.context = None
        host.runtime = None
        host.callbacks.clear()
        for f in host.frames:
            if f is not None:
                f.sink = f.parent_sink = None
        host.frames.clear()
        if host.timers is not None:
            host.timers.pending.clear()
            host.timers.leaves = 1
        host.pool.clear()
        host.observed.clear()
