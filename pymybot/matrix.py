"""The .mt character grammar and its ordered matrix/block representation."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import re

from .compiler.lexer import Lexeme, scan
from .errors import ScriptError

MAX_BLOCK_DEPTH = 32
MAX_SCRIPT_BYTES = 8 * 1024 * 1024
_STRUCT = re.compile(r"Struct\(([A-Za-z_][A-Za-z_0-9]*)\)\Z")
_REFLEX = re.compile(r"Reflex\(([A-Za-z_][A-Za-z_0-9-]*)\)\Z")


_GRAPH = re.compile(r"(GainGraph|GraphControl)\(([A-Za-z_][A-Za-z_0-9-]*)\)\Z")


def _graph_id(name: str, kind: str) -> str | None:
    if name == kind or name.startswith(kind + "("):
        match = _GRAPH.fullmatch(name)
        if match is None:
            raise ScriptError(f"Expected @{kind}(identifier) without whitespace")
        return match[2]
    return None


def gain_graph_name(name: str) -> str | None:
    return _graph_id(name, "GainGraph")


def graph_control_name(name: str) -> str | None:
    return _graph_id(name, "GraphControl")


def graph_name(name: str) -> str | None:
    return gain_graph_name(name) or graph_control_name(name)


def reflex_name(name: str) -> str | None:
    if name == "Reflex" or name.startswith("Reflex("):
        match = _REFLEX.fullmatch(name)
        if match is None:
            raise ScriptError("Expected @Reflex(identifier) without whitespace")
        return match[1]
    return None


def struct_name(name: str) -> str | None:
    if name == "Struct" or name.startswith("Struct("):
        match = _STRUCT.fullmatch(name)
        if match is None:
            raise ScriptError("Expected @Struct(identifier) without whitespace")
        return match[1]
    return None


def struct_json(value) -> str:
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > MAX_BLOCK_DEPTH:
            raise ScriptError("Struct JSON exceeds maximum nesting depth")
        if isinstance(item, dict):
            if not all(isinstance(key, str) for key in item):
                raise ScriptError("Struct JSON object keys must be strings")
            pending.extend((key, depth + 1) for key in item)
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeError:
                raise ScriptError("Struct JSON strings must be valid UTF-8") from None
        elif type(item) in {int, float}:
            try:
                finite = math.isfinite(item)
            except OverflowError:
                finite = False
            if not finite:
                raise ScriptError("Struct JSON numbers must be finite")
        elif item is not None and type(item) is not bool:
            raise ScriptError("Struct values must be JSON-compatible")
    encoded = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    if len(encoded) > MAX_SCRIPT_BYTES:
        raise ScriptError("Struct JSON exceeds the byte limit")
    return encoded


def parse_struct_json(text: str) -> str:
    def constant(_):
        raise ScriptError("Struct JSON does not accept NaN or Infinity")

    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ScriptError("Struct JSON has duplicate object keys")
            result[key] = value
        return result

    try:
        value = json.loads(text, parse_constant=constant, object_pairs_hook=object_pairs)
    except (ValueError, RecursionError) as exc:
        raise ScriptError("Invalid Struct JSON") from exc
    return struct_json(value)


def is_control(name: str) -> bool:
    name = name.strip()
    return name in {"if", "while"} or name.startswith(("if(", "while("))


def is_parallel(name: str) -> bool:
    """A cooperative parallel block: its child blocks advance one row per round."""
    return name.strip() in {"Parallel", "parallel"}


@dataclass
class Matrix:
    name: str
    rows: list[list[str]] = field(default_factory=list)
    children: list[Matrix] = field(default_factory=list)
    json_text: str | None = None

    def __post_init__(self) -> None:
        if self.rows and any(len(row) != len(self.rows[0]) for row in self.rows):
            raise ScriptError(f"@{self.name}: every row must match the header column count")

    @property
    def header(self) -> list[str]:
        return self.rows[0] if self.rows else []

    @property
    def data(self) -> list[list[str]]:
        return self.rows[1:]

    def inherited(self, row: int, col: int) -> str:
        if row < 0 or col < 0 or row >= len(self.rows) or col >= len(self.rows[row]):
            raise ScriptError(f"Matrix access out of bounds: row={row} col={col}")
        # Rows are public and may be edited by hot SQL; do not cache stale values.
        while row > 1 and self.rows[row][col] == "-":
            row -= 1
        return self.rows[row][col]

    def require_col(self, name: str) -> int:
        try:
            return self.header.index(name)
        except ValueError:
            raise ScriptError(f"@{self.name} has no '{name}' column") from None


def split_action_column(text: str) -> tuple[str, str]:
    depth, quoted, escaped = 0, False, False
    separators = []
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"' and depth:
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "." and depth == 0:
            separators.append(index)
    if depth or quoted or len(separators) != 1:
        raise ScriptError(f"Action column {text[:160]!r}: expected <device>.<param>")
    index = separators[0]
    device, param = text[:index], text[index + 1:]
    if not device or not param:
        raise ScriptError("Action column requires a nonempty device and parameter")
    return device, param


@dataclass
class _Frame:
    matrix: Matrix
    header_token: Lexeme
    pending: list[list[str]] = field(default_factory=list)
    cells: list[str] = field(default_factory=list)
    row_tokens: list[list[Lexeme]] = field(default_factory=list)
    cell_tokens: list[Lexeme] = field(default_factory=list)
    json_token: Lexeme | None = None

    def line(self, token: Lexeme, track: bool) -> None:
        if not self.cells:
            return
        if is_parallel(self.matrix.name):
            raise ScriptError("@Parallel takes child blocks such as @Action, not its own matrix rows")
        if self.pending and len(self.pending[0]) != len(self.cells):
            raise ScriptError(f"Matrix line {token.line}: got {len(self.cells)} cells, expected "
                              f"{len(self.pending[0])} (header column count)")
        self.pending.append(self.cells)
        self.cells = []
        if track:
            self.row_tokens.append(self.cell_tokens)
            self.cell_tokens = []

    def flush(self, annotations, *, nested: bool) -> None:
        if self.cells:
            raise ScriptError("Data row must end with ';' before an @ block boundary")
        if not self.pending:
            return
        if nested or self.matrix.children or is_control(self.matrix.name) or reflex_name(self.matrix.name) is not None:
            implicit = Matrix("Action", self.pending)
            self.matrix.children.append(implicit)
            if annotations is not None:
                annotations[id(implicit)] = (None, self.row_tokens, None, None)
            self.row_tokens = []
        else:
            self.matrix.rows = self.pending
        self.pending = []


def parse_matrices(text: str, *, _annotations: dict | None = None) -> list[Matrix]:
    """Parse .mt source. Pass through the same scanner for source-mapped and runtime parsing."""
    stack: list[_Frame] = []
    out: list[Matrix] = []
    for token in scan(text):
        if token.kind == "header":
            name = token.text
            if name == "Trigger" or name.startswith("Trigger("):
                raise ScriptError("@Trigger is not supported; call @Reflex(name) from @Action")
            if graph_name(name) is not None and stack:
                raise ScriptError("@GainGraph and @GraphControl definitions may only appear at the top level")
            if reflex_name(name) is not None and stack:
                raise ScriptError("@Reflex definitions may only appear at the top level")
            if stack:
                parent = stack[-1]
                if not (parent.matrix.name == "Action" or is_control(parent.matrix.name)
                        or is_parallel(parent.matrix.name) or reflex_name(parent.matrix.name) is not None):
                    raise ScriptError(f"Line {token.line}: leaf @{parent.matrix.name} "
                                      f"cannot contain nested @{name[:160]}")
                parent.flush(_annotations, nested=True)
            if len(stack) >= MAX_BLOCK_DEPTH:
                raise ScriptError(f"Block nesting depth exceeds {MAX_BLOCK_DEPTH}")
            stack.append(_Frame(Matrix(name), token))
        elif not stack:
            if token.kind == "close":
                raise ScriptError(f"Line {token.line}: extra '@', no block to close")
            raise ScriptError(f"Line {token.line}: token outside an @ block")
        elif token.kind == "close":
            frame = stack.pop()
            frame.flush(_annotations, nested=False)
            if _annotations is not None:
                _annotations[id(frame.matrix)] = (frame.header_token, frame.row_tokens, frame.json_token, token)
            (stack[-1].matrix.children if stack else out).append(frame.matrix)
        elif token.kind == "json":
            stack[-1].matrix.json_text = parse_struct_json(token.text)
            if _annotations is not None:
                stack[-1].json_token = token
        elif token.kind == "row_end":
            stack[-1].line(token, _annotations is not None)
        else:
            stack[-1].cells.append(token.text)
            if _annotations is not None:
                stack[-1].cell_tokens.append(token)
    if stack:
        line = text.count("\n") + 1
        raise ScriptError(f"EOF at line {line}: unclosed block @{stack[-1].matrix.name[:160]}")
    return out
