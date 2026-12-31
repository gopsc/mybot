from __future__ import annotations

import copy
import ctypes
import json
import math
import re
import threading
import time
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Callable

from .errors import BudgetExceeded, DriverError, DriverNotReady, ScriptError
from .expr import Expression, check_binding_name, expr_body, parse_number, render, select_member
from .matrix import struct_json


IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
FLOW = re.compile(r"(controller|trigger)[0-9]*\Z")
_local = threading.local()
_MISSING = object()


def safe_ident(name: str) -> str:
    if not isinstance(name, str) or not IDENT.fullmatch(name):
        raise ScriptError(f"Unsafe identifier: {name!r}")
    return name


def parse_digits(raw, *, name, column):
    """Parse the optional 0..15 digit columns shared by @Vars (``-`` means unset)."""
    if raw is None:
        return None
    raw = str(raw).strip()
    if raw in {"-", ""}:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ScriptError(f"@Vars '{name}' {column} must be an integer from 0 to 15") from None
    if not 0 <= value <= 15:
        raise ScriptError(f"@Vars '{name}' {column} must be an integer from 0 to 15")
    return value


def round_half_up(value: float, digits: int) -> float:
    """Round half away from zero on the shortest decimal form: 2.675 -> 2.68, not 2.67."""
    try:
        quantum = Decimal(1).scaleb(-digits)
        return float(Decimal(repr(value)).quantize(quantum, rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, OverflowError):
        scaled = value * 10.0 ** digits
        if not math.isfinite(scaled):
            return value
        return math.copysign(math.floor(abs(scaled) + 0.5), value) / 10.0 ** digits


class NativeStopEvent(threading.Event):
    """A threading.Event whose aligned stop word can also be read by native code."""

    def __init__(self):
        super().__init__()
        self.native_flag = ctypes.c_uint32()
        self._writers = threading.RLock()

    def set(self):
        with self._writers:
            self.native_flag.value = 1
            super().set()

    def clear(self):
        with self._writers:
            super().clear()
            self.native_flag.value = 0


class Budget:
    def __init__(self, stop_event=None, timeout=None, cancel=None):
        self.stop_event = stop_event if stop_event is not None else NativeStopEvent()
        # Per-request cancellation; unlike stop_event it does not stop daemons.
        self.cancel = cancel
        self.deadline = time.monotonic() + timeout if timeout and timeout > 0 else None

    def check(self):
        if self.stop_event.is_set() or (self.cancel is not None and self.cancel.is_set()):
            raise BudgetExceeded("Stop requested; halting hardware dispatch")
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise BudgetExceeded("Action script execution timed out")


_NATIVE_BUDGET_CHECK = Budget.check
_NATIVE_EVENT_CHECK = NativeStopEvent.is_set


@contextmanager
def depth_guard(label):
    depth = getattr(_local, label, 0)
    if depth >= 32:
        raise ScriptError(f"Circular {label} reference or nesting exceeds 32 levels")
    setattr(_local, label, depth + 1)
    try:
        yield depth
    finally:
        # Count open guards instead of restoring the entry depth: @Parallel
        # suspends a branch inside a reflex call while a sibling enters its own,
        # so exits are not LIFO and the entry value leaked a level per round (a
        # recursion-free script then failed with the circular-reference error).
        # Sibling branches count toward the same limit, like the block depth.
        setattr(_local, label, max(0, getattr(_local, label, 1) - 1))


def ensure_ok(result, context="driver"):
    if not isinstance(result, dict) or not result:
        raise DriverError(f"{context}: expected a non-empty result table")
    status = result.get("result")
    if "result" in result and not isinstance(status, str):
        raise DriverError(f"{context}: result must be a string")
    if isinstance(status, str) and status.strip() == "ERR":
        error = DriverNotReady if result.get("code") == "NOT_READY" else DriverError
        raise error(f"{context}: {result.get('message', 'driver returned ERR')}")
    if status is not None and status.strip() != "OK":
        raise DriverError(f"{context}: unknown result status {status!r}")
    return result


class Variable:
    kind = "variable"

    def __init__(self, name):
        self.name = safe_ident(name)
        if self.kind in {"alias", "vars", "struct"}:
            check_binding_name(name)

    def build(self):
        pass

    def destroy(self):
        pass

    def read(self):
        return self.play({})


class Alias(Variable):
    kind = "alias"

    def __init__(self, name, value):
        super().__init__(name)
        self.value = str(value)

    def play(self, params):
        return self.value


class Number(Variable):
    kind = "vars"

    def __init__(self, name, value, resolver: Callable | None = None, precision=None, round_to=None):
        super().__init__(name)
        self.precision = parse_digits(precision, name=name, column="precision")
        self.round_to = parse_digits(round_to, name=name, column="round")
        self.resolver = resolver
        self.expression = None
        self._raw = value
        self._text = _MISSING
        self._literal = None
        if type(value) is float and math.isfinite(value):
            self._literal = value
        elif type(value) is int and value.bit_length() <= 1023:
            self._literal = float(value)
        else:
            self.value = str(value)
            body = expr_body(self.value)
            self.expression = Expression(body) if body is not None else None
        self._cached_digits = None
        self._rounded = self._literal
        if self.expression is None and (self._literal is None or self.round_to is not None
                                        or type(self) is not Number or getattr(_local, "numeric", 0) >= 32):
            self.numeric()

    @property
    def value(self):
        if self._text is _MISSING:
            self._text = str(self._raw)
        return self._text

    @value.setter
    def value(self, text):
        self._text = text
        self._raw = text
        self._literal = None
        self._rounded = None

    def _literal_number(self):
        # Assignment to value clears both caches. A round column edit only
        # invalidates the rounded result, leaving the parsed Float64 available.
        if self._rounded is not None and self._cached_digits == self.round_to:
            return self._rounded
        if self._literal is None:
            self._literal = parse_number(self.value)
        number = self._literal
        self._rounded = round_half_up(number, self.round_to) if self.round_to is not None else number
        self._cached_digits = self.round_to
        return self._rounded

    def numeric(self):
        return self._numeric(None)

    def _numeric(self, evaluate):
        """An optional native evaluator inherits this binding's resolver and depth guard."""
        with depth_guard("numeric"):
            try:
                if self.expression is None:
                    return self._literal_number()
                if evaluate is None:
                    value = self.expression.evaluate(self.resolver)
                else:
                    value = evaluate(self.expression, self.resolver)
            except (TypeError, ValueError) as exc:
                raise ScriptError(f"@Vars '{self.name}' is not numeric: {self.value}") from exc
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ScriptError(f"@Vars '{self.name}' must be a finite number")
            number = float(value)
            return round_half_up(number, self.round_to) if self.round_to is not None else number

    def format(self, value=None):
        number = self.numeric() if value is None else float(value)
        if self.precision is None:
            return render(number)
        text = format(number, f".{self.precision}f")
        return text[1:] if text.startswith("-0") and float(text) == 0 else text

    def play(self, params):
        return self.format()


_NATIVE_NUMBER_READ = Number.numeric
_NATIVE_NUMBER_READ_IMPL = Number._numeric


class Struct(Variable):
    kind = "struct"

    def __init__(self, name, value):
        super().__init__(name)
        self.value = json.loads(struct_json(value))

    def play(self, params):
        return self.value

    def updated(self, keys, value):
        candidate = copy.deepcopy(self.value)
        if keys:
            parent = candidate
            for key in keys[:-1]:
                parent = select_member(parent, key)
            select_member(parent, keys[-1])
            parent[keys[-1]] = value
        else:
            candidate = value
        return Struct(self.name, candidate)


def _claim_override(get, flow_refs, name, variable, shadow_struct):
    """Shared override validation for the registry and its branch forks."""
    safe_ident(name)
    if name in flow_refs:
        raise ScriptError(f"Cannot override '{name}': referenced by controller/trigger")
    existing = get(name)
    if existing is not None and existing.kind not in {"alias", "vars", "struct"}:
        raise ScriptError(f"Cannot override hardware variable '{name}' with a session scalar")
    if (not shadow_struct and existing is not None and existing.kind == "struct"
            and variable.kind != "struct"):
        raise ScriptError(f"Cannot replace Struct '{name}' with another variable type")


class _BindingVersions:
    # A fork reads its parent live. Share one monotonic mutation counter across
    # that tree so a cached target can check all ancestors in constant time.
    @property
    def binding_version(self):
        return self._clock[0]


class Registry(_BindingVersions):
    # Drivers and their metadata keep this registry by reference. Each thread
    # sees the same base devices, never another MT invocation's local bindings.
    @property
    def _overrides(self):
        if not hasattr(self._sessions, "overrides"):
            self._sessions.overrides = {}
        return self._sessions.overrides

    @_overrides.setter
    def _overrides(self, values):
        self._sessions.overrides = values

    def __init__(self):
        self._base = {}
        self._sessions = threading.local()
        self._clock = [0]
        self.flow_refs = set()

    def get(self, name, default=None):
        return self._overrides.get(name, self._base.get(name, default))

    def require(self, name):
        value = self.get(name)
        if value is None:
            raise ScriptError(f"Hardware variable '{name}' is not defined")
        return value

    def __contains__(self, name):
        return self.get(name) is not None

    def __len__(self):
        return len(dict(self.items()))

    def __iter__(self):
        return iter(dict(self.items()))

    def __getitem__(self, name):
        return self.require(name)

    def items(self):
        return (self._base | self._overrides).items()

    def values(self):
        return (self._base | self._overrides).values()

    def add(self, variable):
        if variable.name in self:
            raise ScriptError(f"Duplicate hardware variable name '{variable.name}'")
        self._base[variable.name] = variable
        self._clock[0] += 1

    def remove(self, name):
        self._clock[0] += 1
        self._overrides.pop(name, None)
        return self._base.pop(name)

    def override(self, name, variable, *, shadow_struct=False):
        _claim_override(self.get, self.flow_refs, name, variable, shadow_struct)
        self._overrides[name] = variable
        self._clock[0] += 1

    def fork(self):
        """A branch-local view for @Parallel: reads fall back, writes stay local."""
        return _Fork(self)

    def absorb(self, fork):
        """Merge a finished branch's writes back into this scope."""
        self._overrides.update(fork._overrides)
        self._clock[0] += 1

    @contextmanager
    def scope(self, names):
        """Restore only the named overrides on exit; other captures persist.

        Block-local declarations use this so a nested scope can shadow an outer
        name without rolling back captures written to unrelated variables.
        """
        saved = {name: self._overrides.get(name, _MISSING) for name in set(names)}
        try:
            yield self
        finally:
            self._clock[0] += 1
            for name, value in saved.items():
                if value is _MISSING:
                    self._overrides.pop(name, None)
                else:
                    self._overrides[name] = value

    @contextmanager
    def session(self):
        previous = self._overrides.copy()
        try:
            yield self
        finally:
            self._overrides = previous
            self._clock[0] += 1

    def resolve(self, name):
        var = self.require(name)
        if var.kind == "vars":
            return var.numeric()
        if var.kind in {"alias", "struct"}:
            return var.read()
        raise ScriptError(f"Expression identifier '{name}' is not an @Vars/@Alias/@Struct variable")

    def resolve_number(self, name):
        var = self.require(name)
        if var.kind == "struct":
            return var.read()
        if var.kind != "vars":
            raise ScriptError(f"Expression identifier '{name}' must be an @Vars number or @Struct value")
        return var.numeric()


class _Fork(_BindingVersions):
    """Branch-local registry view used by @Parallel.

    Reads fall through to the parent and writes stay here until the branch
    finishes, when the scheduler merges them back with ``absorb``. Two branches
    therefore never see each other's Reflex parameters or captures mid-run,
    while drivers, daemons and outer values stay visible.
    """

    def __init__(self, parent):
        self._parent = parent
        self._overrides = {}
        self._clock = parent._clock
        self.flow_refs = parent.flow_refs

    def get(self, name, default=None):
        if name in self._overrides:
            return self._overrides[name]
        return self._parent.get(name, default)

    def require(self, name):
        value = self.get(name)
        if value is None:
            raise ScriptError(f"Hardware variable '{name}' is not defined")
        return value

    def __contains__(self, name):
        return self.get(name) is not None

    def __len__(self):
        return len(dict(self.items()))

    def __iter__(self):
        return iter(dict(self.items()))

    def __getitem__(self, name):
        return self.require(name)

    def items(self):
        merged = dict(self._parent.items())
        merged.update(self._overrides)
        return merged.items()

    def values(self):
        return dict(self.items()).values()

    def add(self, variable):
        self._parent.add(variable)

    @contextmanager
    def scope(self, names):
        saved = {name: self._overrides.get(name, _MISSING) for name in set(names)}
        try:
            yield self
        finally:
            self._clock[0] += 1
            for name, value in saved.items():
                if value is _MISSING:
                    self._overrides.pop(name, None)
                else:
                    self._overrides[name] = value

    @contextmanager
    def session(self):
        previous = self._overrides.copy()
        try:
            yield self
        finally:
            self._overrides = previous
            self._clock[0] += 1

    def override(self, name, variable, *, shadow_struct=False):
        _claim_override(self.get, self.flow_refs, name, variable, shadow_struct)
        self._overrides[name] = variable
        self._clock[0] += 1

    def fork(self):
        return _Fork(self)

    def absorb(self, fork):
        self._overrides.update(fork._overrides)
        self._clock[0] += 1

    def resolve(self, name):
        var = self.require(name)
        if var.kind == "vars":
            return var.numeric()
        if var.kind in {"alias", "struct"}:
            return var.read()
        raise ScriptError(f"Expression identifier '{name}' is not an @Vars/@Alias/@Struct variable")

    def resolve_number(self, name):
        var = self.require(name)
        if var.kind == "struct":
            return var.read()
        if var.kind != "vars":
            raise ScriptError(f"Expression identifier '{name}' must be an @Vars number or @Struct value")
        return var.numeric()


class Metadata:
    def __init__(self, table, row, registry):
        self.table = table
        self.row = row
        self.registry = registry
        self.static = {}
        self.references = []
        self.expressions = []

    def seed(self):
        for j, column in enumerate(self.table.header):
            value = self.table.inherited(self.row, j)
            if column == "name" or FLOW.fullmatch(column) or value == "-":
                continue
            body = expr_body(value)
            if body is not None:
                expression = Expression(body)
                for name in expression.identifiers:
                    self.registry.require(name)
                self.expressions.append((column, expression))
            elif value.startswith("$"):
                name = value[1:]
                self.registry.require(name)
                self.references.append((column, name))
            else:
                self.static[column] = value

    def collect(self, for_destroy=False, *, for_build=False, budget=None):
        with depth_guard("metadata"):
            result = self.static.copy()
            for column, expression in self.expressions:
                try:
                    value = expression.evaluate(self.registry.resolve_number)
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        raise ScriptError("Metadata expression must produce a number")
                    result[column] = render(value)
                except Exception:
                    if not for_destroy:
                        raise
            for column, name in self.references:
                try:
                    target = self.registry.require(name)
                    value = (target.read(budget=budget) if budget is not None and isinstance(target, DriverVariable)
                             else target.read())
                    if target.kind in {"vars", "alias"}:
                        result[column] = value
                    elif isinstance(value, dict):
                        result.update(ensure_ok(value, f"read {name}"))
                    else:
                        raise ScriptError(f"'${name}' returned a scalar; only @Vars/@Alias can fill a column")
                except DriverNotReady:
                    # Snapshot consumers can initialize before the first sample exists.
                    if not for_build and not for_destroy:
                        raise
                except Exception:
                    if not for_destroy:
                        raise
            return result


class DriverVariable(Variable):
    def __init__(self, name, path, metadata, controllers, triggers, runtime_factory):
        super().__init__(name)
        self.path = path
        self.kind = "python" if path.suffix == ".py" else "lua"
        self.metadata = metadata
        self.controllers = controllers
        self.triggers = triggers
        self.runtime_factory = runtime_factory
        self.runtime = None
        self._budgets = threading.local()
        self._call_lock = threading.RLock()

    @property
    def budget(self):
        return getattr(self._budgets, "current", None)

    @budget.setter
    def budget(self, budget):
        self._budgets.current = budget

    def _invoke(self, operation, data, budget):
        # Resolve references and controller/trigger chains outside this lock:
        # a driver must never hold one device lock while waiting for another.
        contended = not self._call_lock.acquire(blocking=False)
        if contended:
            while not self._call_lock.acquire(timeout=0.025):
                if budget is not None:
                    budget.check()
        try:
            # Metadata reads or triggers may have blocked since play() checked
            # cancellation, even if the device lock itself was uncontended.
            if budget is not None:
                budget.check()
            if self.runtime is None:
                raise DriverError(f"'{self.name}' not built or already destroyed")
            if operation == "read" and not self.runtime.has_function("read"):
                operation = "call"
            return self.runtime.call(operation, data, budget=budget)
        finally:
            self._call_lock.release()

    def build(self):
        self.runtime = self.runtime_factory()
        self.runtime.load(self.path)
        ensure_ok(self.runtime.call("build", self.metadata.collect(for_build=True)), f"build {self.name}")

    def play(self, params):
        if self.runtime is None:
            raise DriverError(f"'{self.name}' not built or already destroyed")
        if self.budget:
            self.budget.check()
        with depth_guard("call") as depth:
            metadata = self.metadata.collect()
            if depth == 0:
                reserved = set(metadata) | {"mode", "result", "message"} | {t.name for t in self.triggers}
                overlap = reserved & params.keys()
                if overlap:
                    raise ScriptError(f"Action parameters overwrite reserved metadata: {', '.join(sorted(overlap))}")
            data = metadata | params
            for target in self.triggers:
                data[target.name] = ensure_ok(target.play({}), f"trigger {target.name}")
            result = ensure_ok(self._invoke("call", data, self.budget), f"call {self.name}")
            if self.controllers:
                payload = metadata | result
                for target in self.controllers:
                    if self.budget:
                        self.budget.check()
                    result = ensure_ok(target.play(payload.copy()), f"controller {target.name}")
            return result

    def read(self, *, budget=None):
        if self.runtime is None:
            raise DriverError(f"'{self.name}' not built or already destroyed")
        budget = budget if budget is not None else self.budget
        data = self.metadata.collect(budget=budget)
        return self._invoke("read", data, budget)

    def has_safe(self):
        return self.runtime is not None and self.runtime.has_function("safe")

    def safe(self, reason="operator", *, timeout=2.0):
        """Best-effort safe-state hook; absent safe() is a no-op.

        A fresh budget deliberately ignores the latched stop_event: the hook is
        how a driver reaches a safe state after a stop was requested. It still
        expires cooperatively, and cannot interrupt a blocking native call.
        """
        if self.runtime is None or not self.runtime.has_function("safe"):
            return
        budget = Budget(timeout=max(0.1, float(timeout)))
        data = self.metadata.collect(for_destroy=True, budget=budget)
        data["mode"] = "safe"
        data.setdefault("reason", str(reason)[:256])
        result = self.runtime.call("safe", data, budget=budget)
        ensure_ok(result, f"safe {self.name}")

    def destroy(self):
        if self.runtime is None:
            return
        runtime, self.runtime = self.runtime, None
        try:
            if runtime.has_function("destroy"):
                budget = Budget(timeout=30)
                data = self.metadata.collect(for_destroy=True, budget=budget)
                ensure_ok(runtime.call("destroy", data, budget=budget), f"destroy {self.name}")
        finally:
            runtime.close()
