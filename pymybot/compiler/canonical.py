"""Freeze a Matrix sequence for approval, transport or source-mapped inspection."""
from __future__ import annotations

from ..matrix import MAX_BLOCK_DEPTH, Matrix, is_control, parse_matrices, reflex_name
from ..security import MAX_BODY, SecurityError, checked_text


def freeze_matrices(matrices: list[Matrix]) -> str:
    lines = []
    size = 0

    def append(line):
        nonlocal size
        size += len(line.encode("utf-8"))
        if size > MAX_BODY:
            raise SecurityError(f"Input exceeds the {MAX_BODY} byte limit")
        lines.append(line)

    def write(seq, depth=0, *, implicit=False):
        if (implicit and len(seq) == 1 and seq[0].name == "Action"
                and seq[0].rows and not seq[0].children):
            for row in seq[0].rows:
                append(" ".join(row) + ";\n")
            return
        for matrix in seq:
            if matrix.name.strip() in {"Include", "Merge", "Replay"}:
                raise SecurityError("Unexpanded file directive")
            if depth >= MAX_BLOCK_DEPTH:
                raise SecurityError(f"Block nesting depth exceeds {MAX_BLOCK_DEPTH}")
            append("@" + matrix.name + "\n")
            if matrix.json_text is not None:
                append(matrix.json_text + "\n")
            else:
                for row in matrix.rows:
                    append(" ".join(row) + ";\n")
            write(matrix.children, depth + 1, implicit=is_control(matrix.name) or reflex_name(matrix.name) is not None)
            append("@\n")

    write(matrices)
    frozen = checked_text("".join(lines))
    if parse_matrices(frozen) != matrices:
        raise SecurityError("Cannot losslessly freeze action script")
    return frozen
