"""Budget-preserving numeric folds and forwarding of immutable scalar reads."""
from __future__ import annotations

from dataclasses import dataclass
import math
import operator

from ..hardware import Number, Registry, _Fork
from .ast import postorder


@dataclass(frozen=True, slots=True)
class Fold:
    value: float
    steps: int


_ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul}


def fold_constants(root):
    """Maximal numeric literal subtrees may use one constant and the original step count."""
    values = {}
    for node in postorder(root):
        op = node[0]
        if op == "literal" and type(node[1]) is float:
            values[id(node)] = Fold(node[1], 1)
        elif op in _ARITHMETIC:
            left, right = values.get(id(node[1])), values.get(id(node[2]))
            if left is not None and right is not None:
                value = _ARITHMETIC[op](left.value, right.value)
                if math.isfinite(value):
                    values[id(node)] = Fold(value, 3 + left.steps + right.steps)
    return values


class ScalarLoads:
    """Cache a successful literal Number value within a read-only interval."""

    def __init__(self):
        self.values = {}

    def invalidate(self):
        self.values.clear()

    def resolve(self, registry, name):
        if type(registry) not in {Registry, _Fork}:
            return registry.resolve(name)
        binding = registry.get(name)
        if type(binding) is not Number or binding.expression is not None:
            return registry.resolve(name)
        # Overlays can change visibility on a scope switch or early completion.
        # Keep identity and source digits in the key even within the same row.
        key = (binding, binding.value, binding.round_to)
        if key not in self.values:
            self.values[key] = registry.resolve(name)
        return self.values[key]
