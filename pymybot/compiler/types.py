"""Concrete and abstract type rules shared by the source AST and static checker."""
from __future__ import annotations

KINDS = frozenset({"number", "text", "boolean", "object", "array", "null"})
SCALARS = frozenset({"text", "number", "boolean"})
NAMES = frozenset({"text", "number"})


def operator_type(op: str, left: str, right: str | None = None) -> str | None:
    """Partial typing relation for concrete JSON tags; None denotes no typing rule."""
    if op in {"positive", "negate"}:
        return "number" if left == "number" and right is None else None
    if op == "not":
        return "boolean" if left == "boolean" and right is None else None
    if op in {"&&", "||"}:
        return "boolean" if left == right == "boolean" else None
    if op in {"==", "!="}:
        return "boolean" if left == right and left in SCALARS else None
    if op == "+" and left in SCALARS and right in SCALARS and "text" in (left, right):
        return "text"
    if left == right == "number":
        if op in {"<", "<=", ">", ">="}:
            return "boolean"
        if op in {"+", "-", "*", "/", "%"}:
            return "number"
    return None


def operator_results(op, left, right=(None,)):
    return frozenset(t for a in left for b in right if (t := operator_type(op, a, b)) is not None)
