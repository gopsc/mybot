"""Single-pass scanner shared by the execution parser and the source AST."""
from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
import re

from ..errors import ScriptError

# Offsets in this module are always relative to the original source, including CRLF.
_STRUCT_CLOSE = re.compile(r"^[ \t\r]*(@)[ \t]*(?:#[^\n]*)?\r?(?:\n|$)", re.MULTILINE)
_STRUCT_TAIL = re.compile(r"[ \t\r]*(?:#[^\n]*)?(?:\n|$)")
_QUOTED = re.compile(r'"(?:[^"\\\n]|\\[^\n])*"')
_WORD = re.compile(rf'(?:[^ \t\r\n;#"]+|{_QUOTED.pattern})+')
_NAME = re.compile(rf'(?:[^ \t\r\n#"]+|{_QUOTED.pattern})+')
_SPACE = re.compile(r"[ \t\r\n]+")
_COMMENT = re.compile(r"#[^\n]*(?:\n|$)")


@dataclass(frozen=True, slots=True)
class Span:
    """Half-open UTF-8 byte range; line and Unicode column numbers start at one."""

    start: int
    end: int
    line: int
    column: int
    end_line: int
    end_column: int


class SourceMap:
    def __init__(self, text: str):
        self.lines = array("I", [0])
        self.wide = array("I")
        self.extra = array("I", [0])
        for index, char in enumerate(text):
            if char == "\n":
                self.lines.append(index + 1)
            if ord(char) > 127:
                self.wide.append(index)
                self.extra.append(self.extra[-1] + len(char.encode("utf-8")) - 1)

    def span(self, start: int, end: int) -> Span:
        line = bisect_right(self.lines, start)
        last = bisect_right(self.lines, end)
        return Span(start + self.extra[bisect_left(self.wide, start)],
                    end + self.extra[bisect_left(self.wide, end)],
                    line, start - self.lines[line - 1] + 1,
                    last, end - self.lines[last - 1] + 1)


@dataclass(frozen=True, slots=True)
class Lexeme:
    kind: str
    text: str
    start: int
    end: int
    line: int


def _word_end(text: str, start: int, header: bool) -> int:
    word = (_NAME if header else _WORD).match(text, start)
    end = word.end() if word else start
    # Keep the fast path for ordinary cells. A wrapped expression may also be
    # the parameter in a dynamic column such as motor.$("axis" + n).
    grouped = (text.startswith(("if(", "while("), start) if header else
               text.startswith("$(", start) or text.find(".$(", start, end) >= 0)
    if not grouped or not _SPACE.match(text, end):
        return end
    i, depth = start, 0
    while i < len(text):
        c = text[i]
        if c == '"':
            quoted = _QUOTED.match(text, i)
            if not quoted:
                break  # The caller reports the unterminated quote.
            i = quoted.end()
            continue
        if c == "#" or (not header and c == ";") or (depth <= 0 and c in " \t\r\n"):
            break
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        i += 1
    return i


def scan(text: str) -> Iterator[Lexeme]:
    from ..matrix import MAX_SCRIPT_BYTES, graph_name, struct_name

    if len(text.encode("utf-8")) > MAX_SCRIPT_BYTES:
        raise ScriptError(f"Script exceeds the {MAX_SCRIPT_BYTES} byte limit")
    i = 0
    line = 1
    boundary = True
    while i < len(text):
        if space := _SPACE.match(text, i):
            line += text.count("\n", i, space.end())
            i = space.end()
            continue
        if comment := _COMMENT.match(text, i):
            i = comment.end()
            line += text[i - 1:i] == "\n"
            boundary = True
            continue
        if text[i] == ";":
            yield Lexeme("row_end", ";", i, i + 1, line)
            i += 1
            boundary = True
            continue
        header = boundary and text[i] == "@"
        start = i
        if header:
            i += 1
        end = _word_end(text, i, header)
        if end < len(text) and text[end] == '"':
            quote_line = line + text.count("\n", i, end)
            raise ScriptError(f"Line {quote_line}: unterminated quoted string")
        value = text[i:end]
        i = end
        if not header:
            yield Lexeme("cell", value, start, end, line)
            line += value.count("\n")
            boundary = False
            continue
        yield Lexeme("header" if value else "close", value, start, end, line)
        line += value.count("\n")
        boundary = True
        if struct_name(value) is None and graph_name(value) is None:
            continue
        tail = _STRUCT_TAIL.match(text, i)
        if tail is None:
            raise ScriptError(f"{value.split('(')[0]} JSON must start on the line after its declaration")
        i = tail.end()
        line += text.count("\n", end, i)
        close = _STRUCT_CLOSE.search(text, i)
        if close is None:
            raise ScriptError(f"EOF at line {line + text.count(chr(10), i)}: unclosed block @{value}")
        end = close.start(1)
        yield Lexeme("json", text[i:end], i, end, line)
        line += text.count("\n", i, end)
        yield Lexeme("close", "", end, end + 1, line)
        i = end + 1
