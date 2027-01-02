"""Immutable source tree with a lossless bridge to the public Matrix API."""
from __future__ import annotations

from dataclasses import dataclass

from ..errors import ScriptError
from ..expr import Expression, Reference, _DECIMAL, _HEX, _kind, expr_body
from ..matrix import Matrix, is_control, parse_matrices, split_action_column
from .lexer import SourceMap, Span
from .types import KINDS, operator_results


@dataclass(frozen=True, slots=True)
class ExprNode:
    kind: str
    span: Span
    value: str | float | bool | None
    children: tuple[ExprNode, ...]
    result_types: frozenset[str]


@dataclass(frozen=True, slots=True)
class Token:
    kind: str
    text: str
    span: Span
    expressions: tuple[ExprNode, ...] = ()


@dataclass(frozen=True, slots=True)
class Block:
    name: str
    span: Span
    header: Token | None  # An implicit Action has only a table header.
    rows: tuple[tuple[Token, ...], ...]
    children: tuple[Block, ...]
    json: Token | None
    json_text: str | None  # Checked, compact representation, preserves key order.

    def to_matrix(self) -> Matrix:
        return Matrix(self.name, [[cell.text for cell in row] for row in self.rows],
                      [child.to_matrix() for child in self.children], self.json_text)


@dataclass(frozen=True, slots=True)
class Document:
    blocks: tuple[Block, ...]

    def to_matrices(self) -> list[Matrix]:
        return [block.to_matrix() for block in self.blocks]

    @classmethod
    def from_matrices(cls, matrices: list[Matrix]) -> Document:
        """Synthesized spans refer to the expanded, canonical source."""
        from .canonical import freeze_matrices

        return parse_source(freeze_matrices(matrices))


def operands(node) -> tuple:
    if node[0] in {"literal", "variable"}:
        return ()
    if node[0] in {"field", "negate", "positive", "not"}:
        return (node[1],)
    return (node[1], node[2])


def postorder(root):
    stack = [(root, False)]
    while stack:
        node, ready = stack.pop()
        if ready:
            yield node
        else:
            stack.append((node, True))
            stack.extend((child, False) for child in reversed(operands(node)))


def _expression(text, offset, source, *, reference=False):
    locations = {}
    parser = Reference if reference else Expression
    root = parser(text, locations=locations, compat=False)._root
    nodes = {}
    for node in postorder(root):
        start, end = locations[id(node)]
        op = node[0]
        value = node[1] if op in {"literal", "variable"} else node[2] if op == "field" else None
        children = tuple(nodes[id(child)] for child in operands(node))
        if op == "literal":
            tags = frozenset({_kind(value)})
        elif op == "variable":
            tags = KINDS
        elif op == "field":
            tags = KINDS if "object" in children[0].result_types else frozenset()
        elif op == "index":
            tags = (KINDS if "array" in children[0].result_types and "number" in children[1].result_types
                    else frozenset())
        else:
            tags = operator_results(op, *(child.result_types for child in children))
        nodes[id(node)] = ExprNode(op, source.span(offset + start, offset + end), value, children, tags)
    return nodes[id(root)]


def _cell(token, source, block_name, row):
    raw = token.text
    kind = "identifier"
    exprs = []
    offset = token.start
    if row == 0:
        kind = "column"
        if block_name == "Action":
            device, param = split_action_column(raw)
            for part, pos in ((device, offset), (param, offset + len(device) + 1)):
                if expr_body(part) is not None:
                    exprs.append(_expression(part[2:-1], pos + 2, source))
    elif expr_body(raw) is not None and block_name != "Alias":
        kind = "expression"
        exprs.append(_expression(raw[2:-1], offset + 2, source))
    elif block_name == "Action" and raw.startswith("$"):
        kind = "capture"
        target, sep, path = raw[1:].partition("=")
        if not sep or not all(path.split(".")):
            raise ScriptError("Invalid @Action capture: expected $target=field.path")
        exprs.append(_expression(target, offset + 1, source, reference=True))
    elif raw == "-":
        kind = "inherit"
    elif raw == "?":
        kind = "echo"
    elif _HEX.fullmatch(raw):
        kind = "hex"
    elif _DECIMAL.fullmatch(raw[1:] if raw[:1] in {"+", "-"} else raw):
        kind = "decimal"
    elif raw.startswith('"'):
        kind = "quoted"
    return Token(kind, raw, source.span(token.start, token.end), tuple(exprs))


def parse_source(text: str) -> Document:
    """Parse well-formed source, retaining spans in the original UTF-8 text."""
    marks = {}
    matrices = parse_matrices(text, _annotations=marks)
    source = SourceMap(text)

    def build(matrix: Matrix) -> Block:
        opening, rows, payload, closing = marks[id(matrix)]
        head = None
        if opening is not None:
            exprs = ()
            if is_control(matrix.name) and "(" in matrix.name and matrix.name.endswith(")"):
                start = matrix.name.index("(") + 1
                exprs = (_expression(matrix.name[start:-1], opening.start + 1 + start, source),)
            head = Token("header", opening.text, source.span(opening.start, opening.end), exprs)
        span = source.span(opening.start, closing.end) if opening else source.span(rows[0][0].start, rows[-1][-1].end)
        raw = Token("json", payload.text, source.span(payload.start, payload.end)) if payload else None
        cells = tuple(tuple(_cell(item, source, matrix.name, i) for item in row)
                      for i, row in enumerate(rows))
        return Block(matrix.name, span, head, cells, tuple(build(c) for c in matrix.children), raw, matrix.json_text)

    return Document(tuple(build(matrix) for matrix in matrices))
