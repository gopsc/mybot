"""In-process execution of capture-free numeric tables with one host entry."""
import ctypes as ct

from ..actions import _SCALARS
from ..errors import ScriptError
from ..hardware import Registry


def numeric_table(self, f, table_id, width, data, row_count):
    # A custom checker observes each source checkpoint. The single-row hook
    # replays those calls and the scheduler owns all yields outside the root.
    registry = f.runner.registry
    if self.runtime.custom_budget or type(registry) is not Registry or any(
        target.reflex is not None or target.name in f.runner.graphs for target in f.devices.values()
    ):
        return 2
    cells = memoryview((ct.c_double * (width * row_count)).from_address(data)).cast("B").cast("d")
    budget = f.runner.budget
    add, ensure = f.sink.add, f.runner._ensure_result
    row = 0
    try:
        if width == 1:
            target, param = f.columns[0]
            device = target.name
            version = -1
            for row, value in enumerate(cells):
                if budget.stop_event.is_set() or budget.deadline is not None or budget.cancel is not None:
                    budget.check()
                if version != registry.binding_version:
                    variable = registry.require(device)
                    version = registry.binding_version
                if variable.kind in _SCALARS:
                    raise ScriptError(f"@Action target '{device}' must be a driver, daemon or reflex")
                add(ensure(variable.play({param: value}), device))
                if budget.stop_event.is_set() or budget.deadline is not None or budget.cancel is not None:
                    budget.check()
        else:
            # Resolve a later target only when earlier effects have completed.
            # A play callback may itself replace a target in the registry.
            plans = [(target.name, tuple((i, f.columns[i][1]) for i in target.indices))
                     for target in f.devices.values()]
            bindings = {}
            for row in range(row_count):
                offset = row * width
                for device, columns in plans:
                    budget.check()
                    version = registry.binding_version
                    if device not in bindings or bindings[device][0] != version:
                        bindings[device] = version, registry.require(device)
                    variable = bindings[device][1]
                    if variable.kind in _SCALARS:
                        raise ScriptError(f"@Action target '{device}' must be a driver, daemon or reflex")
                    params = {name: cells[offset + i] for i, name in columns}
                    add(ensure(variable.play(params), device))
                    budget.check()
    except BaseException:
        f.frame.row = row
        raise
    finally:
        if self.names:
            self.advance_generation()
    f.frame.row = row_count
    return 0


def numeric_row(self, f, width, data, first, checked_prefix):
    """Dispatch one scheduler quantum, retaining all custom-budget checkpoints."""
    if f.trajectory is None:
        f.trajectory = all(target.reflex is None and target.name not in f.runner.graphs for target in f.devices.values())
    if not f.trajectory:
        return 2
    budget = f.runner.budget
    if not checked_prefix:
        budget.check()

    if width == 1:
        target, param = f.columns[0]
        if not checked_prefix:
            budget.check()
        if not checked_prefix or budget.deadline is not None or budget.cancel is not None or budget.stop_event.is_set():
            budget.check()
        # The header already bound this target. User drivers can change a
        # registry between yields or edit the current object in place.
        variable = target.variable
        if variable is None or target.version != f.runner.registry.binding_version:
            variable = self.driver(f, target)
        if variable.kind in _SCALARS:
            raise ScriptError(f"@Action target '{target.name}' must be a driver, daemon or reflex")
        f.sink.add(f.runner._ensure_result(variable.play({param: first}), target.name))
        if self.names:
            self.after_driver(f)
        if not checked_prefix or budget.deadline is not None or budget.cancel is not None:
            budget.check()
        return 0

    cells = ct.cast(data, ct.POINTER(ct.c_double))
    for i, (target, param) in enumerate(f.columns):
        budget.check()
        target.params[param] = cells[i]
    for target in f.devices.values():
        budget.check()
        variable = self.driver(f, target)
        if variable.kind in _SCALARS:
            raise ScriptError(f"@Action target '{target.name}' must be a driver, daemon or reflex")
        f.sink.add(f.runner._ensure_result(variable.play(target.params.copy()), target.name))
        if self.names:
            self.after_driver(f)
        budget.check()
    return 0
