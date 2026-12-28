"""Ordered action dispatch, captures, conditions, and scoped Reflex calls."""
from __future__ import annotations

import json
import math
import re
from collections import deque
from time import monotonic

from .errors import ScriptError
from .expr import Expression, Reference, evaluation_guard, expr_body, parse_number, render
from .graph_runtime import GraphDefinitions, GraphSession, declarations
from .hardware import Alias, Number, Struct, _local, depth_guard, parse_digits
from .matrix import MAX_BLOCK_DEPTH, Matrix, graph_name, is_control, is_parallel, reflex_name, split_action_column, struct_name
from .receipt_size import compact_json_size
from .security import MAX_BODY, dumps

_SAFE_IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_MISSING_VARIABLE = re.compile(r"Hardware variable '([^']+)' is not defined")
_SCALARS = {"alias", "vars", "struct"}
_SCALAR_LABELS = {"alias": "@Alias", "vars": "@Vars", "struct": "@Struct"}
MAX_OUTPUT_BYTES = MAX_BODY
MAX_OUTPUTS = 10_000


class _OutputCollector:
    def __init__(self, limit=None, max_items=None):
        self.limit = MAX_OUTPUT_BYTES if limit is None else limit
        self.max_items = MAX_OUTPUTS if max_items is None else max_items
        self.items: list[dict] = []
        self.size = 0

    def add(self, value):
        size = compact_json_size(value)
        if len(self.items) >= self.max_items:
            raise ScriptError(f"Action output budget exceeded: more than {self.max_items} "
                              "results; remaining actions were not run")
        if self.size + size > self.limit:
            raise ScriptError(f"Action output budget exceeded: {self.size + size} bytes "
                              f"> {self.limit}; remaining actions were not run")
        self.size += size
        self.items.append(value)


class _CallSink:
    """Collector handed to a Reflex body that also remembers that call's last result.

    The shared collector receives every item in execution order; ``last`` is the
    final result produced inside this call, so an interleaved branch cannot make
    another branch's receipt look like ours.
    """

    def __init__(self, outputs):
        self._outputs = outputs
        self.last = None

    def add(self, value):
        self._outputs.add(value)
        self.last = value

    @property
    def items(self):
        return self._outputs.items


MAX_LIVE_BRANCHES = 64
MAX_LIVE_BLOCKS = 256


def check_parallel_depth(mode):
    if mode not in ("shared", "path"):
        raise ScriptError("parallel_depth must be 'shared' or 'path'")


def check_parallel_yield(mode):
    if mode not in ("row", "action"):
        raise ScriptError("parallel_yield must be 'row' or 'action'")


def check_parallel_wait(mode):
    if mode not in ("blocking", "timer"):
        raise ScriptError("parallel_wait must be 'blocking' or 'timer'")


class _TimerWaits:
    """One pending software timer per leaf. Only park the host if all leaves wait."""
    def __init__(self, budget):
        self.budget = budget
        self.leaves = 1
        self.pending = {}

    def play(self, variable, params):
        from .hardware import DriverVariable
        from .runtime import LuaState
        if not (isinstance(variable, DriverVariable) and variable.metadata.table.name == "Timer"
                and isinstance(variable.runtime, LuaState) and not variable.controllers and not variable.triggers
                and not variable.metadata.references and not variable.metadata.expressions
                and variable.budget is self.budget):
            return variable.play(params), None
        # Run validation, rounding and receipt generation in the real Timer.lua.
        # Only its own HAL sleep is deferred, never an unrelated device's call.
        from types import SimpleNamespace
        timer = SimpleNamespace(runtime=variable.runtime, milliseconds=0.0)
        previous = getattr(self.budget, "deferred_timer", None)
        self.budget.deferred_timer = timer
        try:
            result = variable.play(params)
        finally:
            self.budget.deferred_timer = previous
        if not timer.milliseconds:
            return result, None
        token = object()
        self.pending[token] = monotonic() + timer.milliseconds / 1000
        return result, token

    def ready(self, token):
        budget = self.budget
        while True:
            budget.check()
            now = monotonic()
            if now >= self.pending[token]:
                del self.pending[token]
                return True
            if len(self.pending) < self.leaves:
                return False
            wake = min(self.pending.values())
            if wake <= now:
                return False  # another branch is ready
            if budget.deadline is not None:
                wake = min(wake, budget.deadline)
            delay = max(0, wake - now)
            budget.stop_event.wait(min(delay, 0.025) if budget.cancel is not None else delay)


class ActionRunner:
    def __init__(self, registry, budget, *, echo=True, reflexes=None, parallel_depth="shared",
                 parallel_yield="row", parallel_wait="blocking"):
        check_parallel_wait(parallel_wait)
        self.parallel_wait = parallel_wait
        self.timers = _TimerWaits(budget) if parallel_wait == "timer" else None
        check_parallel_depth(parallel_depth)
        check_parallel_yield(parallel_yield)
        self.parallel_yield = parallel_yield
        self.parallel_depth = parallel_depth
        self.live_branches = 0
        self.live_blocks = 0
        self.registry = registry
        self.budget = budget
        self.echo = echo
        self.graphs = GraphSession()
        self._reflex_actions: dict[str, Matrix] = {}
        if reflexes:
            self._install_library(reflexes)
        self._execution_depth = 0
        self._yield_epoch = 0

    def _install_library(self, public):
        self._reflex_actions = {name: m for name, m in public.items() if reflex_name(m.name)}
        self.graphs = GraphDefinitions(*declarations(public.values())).start(self.registry)

    def _prepare_scalars(self, matrices: list[Matrix], *, local=False):
        """Validate and build declarations without touching the registry.

        Returning the prepared list lets a nested block snapshot exactly the
        names it declares, then apply them atomically inside that scope.
        """
        declared = set()
        prepared = []
        for matrix in matrices:
            self.budget.check()
            name = struct_name(matrix.name)
            if name is not None:
                if name in declared:
                    raise ScriptError(f"Duplicate Struct variable '{name}'")
                existing = self.registry.get(name)
                if local:
                    if existing is not None and existing.kind not in {"alias", "vars", "struct"}:
                        raise ScriptError(
                            f"Local declaration '{name}' cannot replace a driver, daemon or flow reference")
                elif existing is not None:
                    raise ScriptError(f"Duplicate Struct variable '{name}'")
                declared.add(name)
                prepared.append((name, Struct(name, json.loads(matrix.json_text))))
                continue
            if matrix.name not in {"Alias", "Vars"}:
                continue
            field = "alias" if matrix.name == "Alias" else "value"
            if "name" not in matrix.header or field not in matrix.header:
                raise ScriptError(f"{matrix.name} requires name/{field} columns")
            for i in range(1, len(matrix.rows)):
                self.budget.check()
                name = matrix.rows[i][matrix.header.index("name")]
                if name in declared:
                    raise ScriptError(f"Duplicate session variable '{name}'")
                declared.add(name)
                existing = self.registry.get(name)
                if local:
                    if existing is not None and existing.kind not in {"alias", "vars", "struct"}:
                        raise ScriptError(
                            f"Local declaration '{name}' cannot replace a driver, daemon or flow reference")
                elif matrix.name == "Vars" and existing is not None:
                    raise ScriptError(f"@Vars '{name}' cannot override a structure variable")
                value = matrix.inherited(i, matrix.header.index(field))
                if matrix.name == "Alias":
                    variable = Alias(name, value)
                else:
                    precision = parse_digits(
                        matrix.inherited(i, matrix.header.index("precision")) if "precision" in matrix.header else None,
                        name=name, column="precision")
                    round_to = parse_digits(
                        matrix.inherited(i, matrix.header.index("round")) if "round" in matrix.header else None,
                        name=name, column="round")
                    variable = Number(name, value, self.registry.resolve_number,
                                      precision=precision, round_to=round_to)
                prepared.append((name, variable))
        return prepared

    def _apply_scalars(self, prepared, *, local=False):
        for name, variable in prepared:
            self.budget.check()
            if name in self.graphs:
                raise ScriptError(f"Cannot shadow graph declaration '{name}'")
            self.registry.override(name, variable, shadow_struct=local)

    def declare_scalars(self, matrices: list[Matrix], *, local=False):
        self._apply_scalars(self._prepare_scalars(matrices, local=local), local=local)

    def _value(self, expression: Expression):
        self.budget.check()
        with evaluation_guard(self.budget.check):
            return expression.evaluate(self.registry.resolve)

    def _value_json(self, expression: Expression):
        self.budget.check()
        with evaluation_guard(self.budget.check):
            return expression.evaluate_value(self.registry.resolve)

    def _parameter_value(self, text: str):
        return self._parameter_result(self._value_json(Expression(expr_body(text))))

    @staticmethod
    def _parameter_result(value):
        if value is None:
            raise ScriptError("@Action $(...) cannot produce null; select a non-null field")
        if isinstance(value, bool):
            raise ScriptError("@Action $(...) cannot produce a boolean result; use an @if condition")
        return value

    def _device(self, text: str) -> str:
        """Resolve the ``<device>`` half of an action column.

        A bare name is always the literal hardware or Reflex name; a scalar in
        that position is refused instead of being followed, so a declaration
        that happens to share a device's name can never retarget the column.
        Write ``$(alias)`` to resolve a device through an ``@Alias``.
        """
        if expr_body(text) is None:
            variable = self.registry.get(text)
            if variable is None or variable.kind not in _SCALARS:
                return text
            hint = (f"write $({text}).<parameter>" if variable.kind == "alias"
                    else "use a literal device name or a $(...) expression")
            raise ScriptError(f"{_SCALAR_LABELS[variable.kind]} '{text}' cannot name an @Action device "
                              f"directly; {hint}")
        return self._device_result(self._parameter_value(text))

    def _device_result(self, value):
        if isinstance(value, (dict, list)):
            raise ScriptError("Action device expression must be text, not a Struct/object/array")
        name = render(value)
        variable = self.registry.get(name)
        if variable is not None and variable.kind in _SCALARS:
            raise ScriptError(f"Action device expression resolved to scalar '{name}'; "
                              "aliases support only one level of indirection")
        return name

    def _param(self, text: str) -> str:
        if expr_body(text) is not None:
            value = self._parameter_value(text)
            if isinstance(value, (dict, list)):
                raise ScriptError("Action parameter name expression must be text, not a Struct/object/array")
            return render(value)
        variable = self.registry.get(text)
        return render(variable.read()) if variable is not None and variable.kind in _SCALARS else text

    def _capture(self, text: str) -> tuple[str, tuple, str] | None:
        if not text.startswith("$") or text.startswith("$("):
            return None
        target, equals, path = text[1:].partition("=")
        if not equals:
            raise ScriptError("Invalid @Action capture: expected $target=field.path")
        reference = Reference(target)
        if not path or any(not part for part in path.split(".")):
            raise ScriptError("Capture field path must have nonempty dot-separated segments")
        with evaluation_guard(self.budget.check):
            keys = reference.resolve_path(self.registry.resolve)
        return reference.name, keys, path

    def _apply_capture(self, result: dict, var: str, keys: tuple, path: str) -> None:
        value = result
        for segment in path.split("."):
            if not isinstance(value, dict) or segment not in value:
                raise ScriptError(f"Capture ${var}={path}: field '{segment}' absent or parent is not an object")
            value = value[segment]
        if var in self.graphs:
            raise ScriptError(f"Cannot capture into graph declaration '{var}'")
        existing = self.registry.get(var)
        numeric = isinstance(value, (float, int)) and not isinstance(value, bool)
        if keys and (existing is None or existing.kind != "struct"):
            raise ScriptError("Capture member assignment requires a declared @Struct")
        if existing is not None:
            if existing.kind == "struct":
                variable = existing.updated(keys, value)
            elif existing.kind == "vars":
                if not numeric:
                    raise ScriptError(f"Capture target @Vars '{var}' requires a numeric field")
                if type(value) is not float or not math.isfinite(value):
                    render(value)
                variable = Number(var, float(value), precision=getattr(existing, "precision", None),
                                  round_to=getattr(existing, "round_to", None))
            elif existing.kind == "alias":
                variable = Alias(var, render(value))
            else:
                raise ScriptError(f"Cannot capture into driver/daemon '{var}'; target must be @Vars/@Alias")
        elif numeric:
            if type(value) is not float or not math.isfinite(value):
                render(value)
            variable = Number(var, float(value))
        elif isinstance(value, str):
            variable = Alias(var, value)
        elif isinstance(value, (dict, list)):
            variable = Alias(var, render(value))
        else:
            raise ScriptError(f"Cannot infer capture type for '{var}'; declare @Alias for bool fields")
        self.registry.override(var, variable)

    @staticmethod
    def _ensure_result(value, device: str) -> dict:
        if not isinstance(value, dict) or not value:
            raise ScriptError(f"Hardware '{device}' returned a non-table or empty table")
        if "result" in value:
            result = value["result"]
            if not isinstance(result, str) or result.strip() != "OK":
                raise ScriptError(f"Hardware '{device}' failed: {value.get('message', result)!r}")
        return value

    def dispatch(self, matrix: Matrix, outputs=None) -> list[dict]:
        """Dispatch a plain action matrix, also used by hot SQL and Reflex."""
        steps = self._dispatch_steps(matrix, outputs)
        while True:
            try:
                next(steps)
            except StopIteration as stop:
                return stop.value

    def _dispatch_steps(self, matrix: Matrix, outputs=None):
        """Dispatch one row per step so @Parallel can interleave branches."""
        self.budget.check()
        sink = outputs if outputs is not None else _OutputCollector()
        if matrix.children or is_control(matrix.name) or is_parallel(matrix.name):
            raise ScriptError("dispatch expects a plain action matrix, not a control block")
        columns: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        order: list[str] = []
        phase_devices: set[str] = set()
        reflex_targets: dict[str, Matrix] = {}
        for col, head in enumerate(matrix.header):
            self.budget.check()
            raw_device, raw_param = split_action_column(head)
            device = self._device(raw_device)
            action = self._reflex_action(device) if self.registry.get(device) is None else None
            if action is not None:
                reflex_targets[device] = action
            literal = action is not None or device in self.graphs
            param = raw_param if literal and expr_body(raw_param) is None else self._param(raw_param)
            if device in self.graphs and not _SAFE_IDENT.fullmatch(param):
                raise ScriptError("Graph parameter names must be safe identifiers")
            if action is not None and not _SAFE_IDENT.fullmatch(param):
                raise ScriptError("Reflex parameter names must be safe identifiers")
            if (device, param) in seen:
                raise ScriptError(f"Action column {head!r} duplicates target {device}.{param}")
            seen.add((device, param))
            columns.append((device, param))
            if device not in order:
                order.append(device)
            if any(row[col] not in {"-", ""} for row in matrix.data):
                phase_devices.add(device)
        previous = ["-"] * len(columns)
        cache: list[tuple[str, Expression] | None] = [None] * len(columns)
        coalesce = self.parallel_yield == "action" and len(reflex_targets) == len(order)
        for row_index, row in enumerate(matrix.data, 1):
            before = self._yield_epoch
            self.budget.check()
            if len(row) != len(columns):
                raise ScriptError(f"Action row {row_index} does not match header column count")
            parameters: dict[str, dict] = {}
            captures: dict[str, list[tuple[str, tuple, str]]] = {}
            echoes: set[str] = set()
            # Entire row is evaluated before ANY device plays. Captured values
            # become visible to subsequent rows/blocks, never same-row cells.
            for col, raw in enumerate(row):
                self.budget.check()
                device, param = columns[col]
                raw = previous[col] if raw == "-" else raw
                previous[col] = raw
                if raw == "-" and device in phase_devices:
                    continue
                if raw == "?":
                    # '?' sends no parameter; the call's result is echoed live.
                    echoes.add(device)
                    continue
                body = expr_body(raw)
                if body is not None:
                    if cache[col] is None or cache[col][0] != body:
                        cache[col] = (body, Expression(body))
                    value = self._value_json(cache[col][1])
                    if value is None:
                        raise ScriptError("@Action cell $(...) cannot produce null; select a non-null field")
                    if isinstance(value, bool):
                        raise ScriptError("@Action cell $(...) cannot produce a boolean result")
                    if isinstance(value, (dict, list)):
                        if device in reflex_targets:
                            raise ScriptError(
                                f"Reflex argument '{param}' must be a scalar, not a Struct/object/array")
                        if device not in self.graphs:
                            value = render(value)
                    # Display precision must not turn numeric Reflex arguments into text.
                    variable = self.registry.get(body.strip())
                    if (device not in reflex_targets and device not in self.graphs and isinstance(value, float)
                            and isinstance(variable, Number) and variable.precision is not None):
                        value = variable.format(value)
                elif capture := self._capture(raw):
                    captures.setdefault(device, []).append(capture)
                    continue
                else:
                    value = 0.0 if raw == "-" else parse_number(raw)
                parameters.setdefault(device, {})[param] = value
            for device in order:
                self.budget.check()
                action = reflex_targets.get(device)
                graph = device in self.graphs
                if action is None and not graph:
                    variable = self.registry.require(device)
                    if variable.kind in _SCALARS:
                        raise ScriptError(f"@Action target '{device}' must be a driver, daemon or reflex")
                if device not in parameters and device not in captures and device not in echoes:
                    continue
                if action is not None:
                    result = yield from self._call_reflex_steps(action, parameters.get(device, {}), sink)
                elif graph:
                    value = self.graphs.call(device, parameters.get(device, {}), self.budget.check)
                    result = self._ensure_result(value, device)
                elif self.timers is not None and self.live_branches:
                    value, token = self.timers.play(variable, parameters.get(device, {}))
                    result = self._ensure_result(value, device)
                    if token is not None:
                        try:
                            while not self.timers.ready(token):
                                yield
                        finally:
                            self.timers.pending.pop(token, None)
                else:
                    result = self._ensure_result(variable.play(parameters.get(device, {})), device)
                for var, keys, path in captures.get(device, []):
                    self._apply_capture(result, var, keys, path)
                if graph and device not in echoes and device not in self.graphs.definitions.trace:
                    call = sink
                    while isinstance(call, _CallSink):
                        call.last = result
                        call = call._outputs
                elif action is None:
                    sink.add(result)
                if self.echo and device in echoes:
                    print(dumps(result), flush=True)
                self.budget.check()
            if not coalesce or before == self._yield_epoch:
                self._yield_epoch += 1
                yield
        return sink.items

    @staticmethod
    def _condition(matrix: Matrix) -> Expression:
        name = matrix.name.strip()
        keyword = "while" if name == "while" or name.startswith("while(") else "if"
        if not name.startswith(keyword + "(") or not name.endswith(")"):
            raise ScriptError(f"@{keyword} requires a closed condition without spaces: @{keyword}(x>0)")
        if not name[len(keyword) + 1:-1].strip():
            raise ScriptError(f"@{keyword}() has an empty condition")
        if matrix.rows:
            raise ScriptError("Control block body must be represented by children, not matrix rows")
        return Expression(name[len(keyword) + 1:-1])

    def _test_condition(self, expression: Expression) -> bool:
        value = self._value(expression)
        if not isinstance(value, bool):
            raise ScriptError("@if/@while condition must be logical; no implicit truth conversion")
        return value

    def _sequence(self, matrices: list[Matrix], outputs: _OutputCollector, depth: int = 0,
                  *, scope: bool = False) -> bool:
        steps = self._steps(matrices, outputs, depth, scope=scope)
        while True:
            try:
                next(steps)
            except StopIteration as stop:
                return bool(stop.value)

    def _steps(self, matrices: list[Matrix], outputs: _OutputCollector, depth: int = 0,
               *, scope: bool = False):
        """Run blocks, yielding after every dispatched row.

        The generator form is what lets @Parallel advance several branches one
        row at a time; draining it is exactly the old sequential behaviour.
        """
        if self._execution_depth > MAX_BLOCK_DEPTH:
            raise ScriptError("Execution block nesting exceeds depth limit")
        if self.parallel_depth == "path" and self.live_blocks >= MAX_LIVE_BLOCKS:
            raise ScriptError(f"Parallel live block limit exceeded ({MAX_LIVE_BLOCKS})")
        self.live_blocks += 1
        self._execution_depth += 1
        try:
            prepared = []
            if scope and any(struct_name(matrix.name) is not None or matrix.name.strip() in {"Alias", "Vars"}
                            for matrix in matrices):
                prepared = self._prepare_scalars(matrices, local=True)
            if prepared:
                with self.registry.scope(name for name, _ in prepared):
                    self._apply_scalars(prepared, local=True)
                    return (yield from self._body_steps(matrices, outputs, depth))
            return (yield from self._body_steps(matrices, outputs, depth))
        finally:
            self._execution_depth -= 1
            self.live_blocks -= 1

    def _body_steps(self, matrices: list[Matrix], outputs: _OutputCollector, depth: int):
        actionable = False
        for matrix in matrices:
            self.budget.check()
            name = matrix.name.strip()
            if name == "Action":
                actionable = True
                if matrix.children:
                    yield from self._steps(matrix.children, outputs, depth + 1, scope=True)
                else:
                    yield from self._dispatch_steps(matrix, outputs)
            elif is_control(name):
                actionable = True
                condition = self._condition(matrix)
                if name.startswith("if("):
                    if self._test_condition(condition):
                        yield from self._steps(matrix.children, outputs, depth + 1, scope=True)
                else:
                    while True:
                        self.budget.check()
                        if not self._test_condition(condition):
                            break
                        before = self._yield_epoch
                        yield from self._steps(matrix.children, outputs, depth + 1, scope=True)
                        # Without a row, a polling branch can starve its writer.
                        if before == self._yield_epoch:
                            self._yield_epoch += 1
                            yield
            elif is_parallel(name):
                actionable = True
                yield from self._parallel_steps(matrix, outputs, depth)
            elif graph_name(name) is not None:
                if depth:
                    raise ScriptError("Graph declarations may only appear at the top level")
            elif name in {"Alias", "Vars"} or struct_name(name) is not None or reflex_name(name) is not None:
                # Declarations are hoisted into this body's scope above; Reflex
                # definitions are collected by run() before execution starts.
                continue
            else:
                raise ScriptError(f"Unsupported action block @{name[:160]}; Include/Merge/Replay must be expanded first")
        return actionable

    def _path_steps(self, steps):
        # Save both counters across suspension, including generator.close().
        block, reflex = self._execution_depth, getattr(_local, "reflex", 0)
        try:
            while True:
                parent = self._execution_depth, getattr(_local, "reflex", 0)
                self._execution_depth, _local.reflex = block, reflex
                try:
                    next(steps)
                except StopIteration:
                    return
                finally:
                    block, reflex = self._execution_depth, _local.reflex
                    self._execution_depth, _local.reflex = parent
                yield
        finally:
            parent = self._execution_depth, getattr(_local, "reflex", 0)
            self._execution_depth, _local.reflex = block, reflex
            try:
                steps.close()
            finally:
                self._execution_depth, _local.reflex = parent

    def _parallel_steps(self, matrix: Matrix, outputs: _OutputCollector, depth: int):
        """Advance every child block one row per round, in source order.

        Each branch runs in its own registry fork, so two Reflex calls cannot
        clobber each other's parameters mid-step; a finished branch's writes are
        merged back in completion order, which keeps the receipt deterministic.
        """
        if matrix.rows:
            raise ScriptError("@Parallel takes child blocks such as @Action, not its own matrix rows")
        if not matrix.children:
            raise ScriptError("@Parallel needs at least one child block")
        base = self.registry
        graphs = self.graphs
        per_path = self.parallel_depth == "path"
        if per_path and self.live_branches + len(matrix.children) > MAX_LIVE_BRANCHES:
            raise ScriptError(f"Live parallel branch limit exceeded ({MAX_LIVE_BRANCHES})")
        alive = deque()
        if self.timers is not None:
            self.timers.leaves -= 1
        try:
            for child in matrix.children:
                steps = self._steps([child], outputs, depth + 1, scope=True)
                alive.append((base.fork(), graphs.fork(), self._path_steps(steps) if per_path else steps))
                self.live_branches += 1
                if self.timers is not None:
                    self.timers.leaves += 1
            while alive:
                self.budget.check()
                # Visit exactly the branches alive at the start of this round.
                # Keep the current generator queued until it returns or yields.
                for _ in range(len(alive)):
                    self.budget.check()
                    view, engines, branch = alive[0]
                    self.registry, self.graphs = view, engines
                    try:
                        next(branch)
                    except StopIteration:
                        base.absorb(view)
                        graphs.absorb(engines)
                        alive.popleft()
                        self.live_branches -= 1
                        if self.timers is not None:
                            self.timers.leaves -= 1
                        continue
                    finally:
                        self.registry, self.graphs = base, graphs
                    alive.rotate(-1)
                    yield
        finally:
            self.live_branches -= len(alive)
            if self.timers is not None:
                self.timers.leaves += 1 - len(alive)
            for _view, _engines, branch in alive:
                branch.close()

    def _reflex_action(self, name: str) -> Matrix | None:
        return self._reflex_actions.get(name)

    def _call_reflex_steps(self, action: Matrix, args: dict, outputs):
        self.budget.check()
        sink = _CallSink(outputs)
        with depth_guard("reflex"):
            bindings = {}
            for key, value in args.items():
                self.budget.check()
                if not _SAFE_IDENT.fullmatch(key):
                    raise ScriptError("Reflex parameter names must be safe identifiers")
                if key in self.graphs:
                    raise ScriptError(f"Reflex argument '{key}' cannot replace a graph declaration")
                existing = self.registry.get(key)
                if existing is not None and existing.kind not in {"alias", "vars", "struct"}:
                    raise ScriptError(f"Reflex argument '{key}' cannot replace a driver, daemon or flow reference")
                bindings[key] = Alias(key, value) if isinstance(value, str) else Number(key, value)
            with self.registry.session():
                self.declare_scalars(action.children, local=True)
                for key, variable in bindings.items():
                    self.registry.override(key, variable, shadow_struct=True)
                try:
                    yield from self._steps(action.children, sink)
                except ScriptError as exc:
                    wrapped = self._reflex_error(exc, action, bindings)
                    if wrapped is exc:
                        raise
                    raise wrapped from exc
            return sink.last if sink.last is not None else {"result": "OK"}

    @staticmethod
    def _reflex_error(exc, action, bindings):
        """Name the reflex and call-site parameters behind an undefined variable.

        Reflex parameters bind by the name written at the call site, so
        ``Move.st`` does not satisfy ``$(ST)`` in the body. Without the reflex
        name and the bound names, the bare "Hardware variable 'ST' is not
        defined" looks like a missing SQL declaration.
        """
        match = _MISSING_VARIABLE.match(str(exc))
        if match is None or getattr(exc, "reflex_context", False):
            return exc
        name = reflex_name(action.name) or "?"
        missing = match.group(1)
        suggestion = {key.lower(): key for key in bindings}.get(missing.lower())
        if suggestion is not None:
            detail = (f"its body references $({missing}) but the call bound '{suggestion}' "
                      f"(reflex parameter names are case-sensitive); pass '{name}.{missing}', "
                      f"or change the body to $({suggestion})")
        else:
            bound = ", ".join(sorted(bindings)) or "no parameters"
            detail = (f"its body references $({missing}) but parameter names are case-sensitive; "
                      f"this call bound: {bound}")
        wrapped = ScriptError(f"{exc}; reflex '{name}': {detail}")
        wrapped.reflex_context = True
        return wrapped

    def invoke_reflex(self, name, public):
        """Invoke a structure entry with no arguments, never a library's top-level actions."""
        self._install_library(public)
        steps = self._call_reflex_steps(self._reflex_actions[name], {}, _OutputCollector())
        while True:
            try:
                next(steps)
            except StopIteration as stop:
                return stop.value

    def run(self, matrices: list[Matrix]) -> list[dict]:
        """Execute registered matrices; caller owns the enclosing run session."""
        self._reflex_actions = {}
        for matrix in matrices:
            self.budget.check()
            name = reflex_name(matrix.name)
            if name is not None:
                if name in self._reflex_actions:
                    raise ScriptError(f"Duplicate Reflex definition '{name}'")
                self._reflex_actions[name] = matrix
        self.graphs = GraphDefinitions(*declarations(matrices)).start(self.registry)
        try:
            outputs = _OutputCollector()
            if not self._sequence(matrices, outputs):
                raise ScriptError("No @Action matrix found in the script")
            return outputs.items
        finally:
            self.graphs = GraphSession()
