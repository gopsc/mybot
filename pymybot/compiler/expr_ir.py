"""Acyclic expression register graphs; references name earlier result registers."""
from __future__ import annotations

from dataclasses import dataclass

from ..errors import ScriptError
from ..expr import Expression, Reference
from .ast import postorder


# Checked suffixes include type and finite-result checks. Lazy operations name
# their right subgraph but branch around it when the left result suffices.
_BINARY = {"+": "ADD_OR_CONCAT", "-": "SUB_F64", "*": "MUL_F64", "/": "DIV_F64",
           "%": "FMOD_F64", "==": "EQ_SAME_TYPE", "!=": "NE_SAME_TYPE", "<": "LT_F64",
           "<=": "LE_F64", ">": "GT_F64", ">=": "GE_F64", "&&": "AND_LAZY", "||": "OR_LAZY",
           "index": "SELECT_INDEX"}
_UNARY = {"positive": "POS_F64", "negate": "NEG_F64", "not": "NOT_BOOL"}
_BINARY_TREE = {value: key for key, value in _BINARY.items()}
_UNARY_TREE = {value: key for key, value in _UNARY.items()}
_LITERAL = {float: "F64", str: "TEXT", bool: "BOOL"}


@dataclass(frozen=True)
class Values:
    """The last register is the result. A reachable ERROR raises its diagnostic."""
    registers: tuple[tuple, ...]

    @classmethod
    def from_tree(cls, root):
        registers = []
        indices = {}
        for node in postorder(root):
            op = node[0]
            if op == "literal":
                row = (_LITERAL[type(node[1])], node[1])
            elif op == "variable":
                row = ("READ", node[1])
            elif op == "field":
                row = ("SELECT_FIELD", indices[id(node[1])], node[2])
            elif op in _UNARY:
                row = (_UNARY[op], indices[id(node[1])])
            else:
                row = (_BINARY[op], indices[id(node[1])], indices[id(node[2])])
            indices[id(node)] = len(registers)
            registers.append(row)
        return cls(tuple(registers))

    def tree(self):
        """Rebuild evaluation dependencies for the native short-circuit emitter."""
        nodes = []
        for op, *args in self.registers:
            if op == "ERROR":
                raise ScriptError(args[0])
            if op in _LITERAL.values():
                node = ("literal", args[0])
            elif op == "READ":
                node = ("variable", args[0])
            elif op == "SELECT_FIELD":
                node = ("field", nodes[args[0]], args[1])
            elif op in _UNARY_TREE:
                node = (_UNARY_TREE[op], nodes[args[0]])
            else:
                node = (_BINARY_TREE[op], nodes[args[0]], nodes[args[1]])
            nodes.append(node)
        return nodes[-1]


def lower_values(body, compat):
    try:
        return Values.from_tree(Expression(body, compat=compat)._root)
    except ScriptError as exc:
        return Values((("ERROR", str(exc)),))


@dataclass(frozen=True)
class Capture:
    name: str
    path: str
    selectors: tuple
    error: str | None = None

    @property
    def field_keys(self):
        if self.error or any(op == "index" for op, _ in self.selectors):
            return None
        return tuple(key for _, key in self.selectors)

    def serialized(self):
        return [self.name, self.path, [
            ("FIELD", key) if op == "field" else ("INDEX", key.registers)
            for op, key in self.selectors], self.error]


def lower_capture(raw, compat):
    target, sep, path = raw[1:].partition("=")
    try:
        if not sep:
            raise ScriptError("Invalid @Action capture: expected $target=field.path")
        reference = Reference(target, compat=compat)
        if not path or any(not part for part in path.split(".")):
            raise ScriptError("Capture field path must have nonempty dot-separated segments")
        keys = tuple((op, key if op == "field" else Values.from_tree(key)) for op, key in reference._selectors)
        return Capture(reference.name, path, keys)
    except ScriptError as exc:
        return Capture("", "", (), str(exc))
