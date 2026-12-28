"""Sandboxed content inclusion and phase-based .mt matrix merging."""
from __future__ import annotations

import logging
import os
import re
import stat
from pathlib import Path, PureWindowsPath

from .errors import ScriptError
from .expr import Expression, expr_body
from .matrix import (Matrix, graph_name, is_control, is_parallel, parse_matrices, reflex_name, split_action_column,
                     struct_name)

MAX_INCLUDES = 32
MAX_INCLUDE_DEPTH = 32
MAX_INCLUDE_BYTES = 8 * 1024 * 1024
MAX_PATH_CHARS = 4096
MAX_PHASE = 100_000
MAX_MERGED_ROWS = 20_000
MAX_MERGED_CELLS = 200_000
# Included scripts may hold data the caller should not see echoed back through an
# error message, so the parse detail is opt-in for the file's own author.
DETAIL_ENV = "MYBOT_INCLUDE_DETAIL"
_LINE = re.compile(r"(?i)\bline[ ]?(\d+)\b")
_LOG = logging.getLogger(__name__)


def _parse_detail_enabled() -> bool:
    return os.environ.get(DETAIL_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _line_hint(exc: BaseException) -> str:
    """Position of a parse failure, which leaks no file content."""
    match = _LINE.search(str(exc))
    return f" (line {match.group(1)})" if match else ""


def _scalar_merge(a: Matrix, b: Matrix) -> Matrix:
    if a.header != b.header:
        raise ScriptError(f"{a.name} matrix header differs across merged scripts")
    index = a.require_col("name")
    seen: set[str] = set()
    rows = [a.header[:]]
    for row in a.data + b.data:
        if row[index] in seen:
            raise ScriptError(f"duplicate {a.name} name {row[index]!r} across merged scripts")
        seen.add(row[index])
        rows.append(row[:])
    return Matrix(a.name, rows)


def _fold(matrices: list[Matrix], name: str) -> Matrix | None:
    result = None
    for matrix in matrices:
        if matrix.name.strip() == name:
            result = matrix if result is None else _scalar_merge(result, matrix)
    return result


def _merge(a: Matrix, b: Matrix, phase: int) -> Matrix:
    if a.children or b.children or is_control(a.name) or is_control(b.name):
        raise ScriptError("Cannot merge a control block; operands must be plain matrix tables")
    devices = {split_action_column(head)[0] for head in a.header}
    for head in b.header:
        device = split_action_column(head)[0]
        if device in devices:
            raise ScriptError(f"device '{device}' appears in both scripts")
    na, nb = len(a.data), len(b.data)
    if phase < 0 and nb and -phase >= nb:
        raise ScriptError(f"phase {phase} drops all {nb} rows of merged input")
    if phase < 0 and nb:
        _LOG.warning("Merge phase %s drops the first %s rows of @%s", phase, -phase, b.name)
    total, width = max(na, nb + phase), len(a.header) + len(b.header)
    if total > MAX_MERGED_ROWS or total * width > MAX_MERGED_CELLS:
        raise ScriptError("Merged output exceeds the row/cell limit")
    rows = [a.header + b.header]
    for r in range(1, total + 1):
        left = a.rows[r] if r <= na else ["-"] * len(a.header)
        right = b.rows[r - phase] if 1 <= r - phase <= nb else ["-"] * len(b.header)
        if phase < 0 and nb and r == 1:
            # Seed the first retained row before its inherited sources are lost.
            right = [b.inherited(r - phase, col) for col in range(len(b.header))]
        rows.append(left + right)
    return Matrix(a.name, rows)


class _PathEnv:
    """Values an Include/Merge/Replay path may use before any block is executed.

    Only top-level @Alias literals from the supplied sequence and session
    bindings are visible: declarations inside merged fragments cannot select
    the fragments they are merged from, and @Vars/@Struct values do not exist
    yet.
    """

    def __init__(self, matrices: list[Matrix], bindings=None):
        self.values: dict[str, object] = {}
        self.duplicates: set[str] = set()
        for matrix in matrices:
            if matrix.name.strip() != "Alias" or not matrix.rows:
                continue
            header = matrix.header
            if "name" not in header or "alias" not in header:
                continue  # Declared later with the regular name/alias error.
            name_col, alias_col = header.index("name"), header.index("alias")
            for index, row in enumerate(matrix.data, start=1):
                name = matrix.inherited(index, name_col)
                if name in self.values:
                    self.duplicates.add(name)
                self.values[name] = matrix.inherited(index, alias_col)
        for name, value in (bindings or {}).items():
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                raise ScriptError("Session bindings used in Include/Merge/Replay paths must be text or numbers")
            self.values[name] = value
            self.duplicates.discard(name)

    def resolve(self, name: str):
        if name in self.duplicates:
            raise ScriptError(f"@Alias '{name}' is declared more than once; cannot resolve an Include/Merge/Replay path")
        try:
            return self.values[name]
        except KeyError:
            raise ScriptError(
                f"'{name}' is not available to Include/Merge/Replay paths; "
                "use a top-level @Alias literal or a session binding") from None


def _path_text(matrix: Matrix, text: str, env: _PathEnv) -> str:
    body = expr_body(text)
    if body is None:
        return text.strip()
    directive = matrix.name.strip()
    try:
        value = Expression(body).evaluate(env.resolve)
    except ScriptError as exc:
        raise ScriptError(f"@{directive} path expression failed: {exc}") from None
    if isinstance(value, bool) or not isinstance(value, str):
        raise ScriptError(f"@{directive} path expression must produce text")
    value = value.strip()
    if len(value) > MAX_PATH_CHARS:
        raise ScriptError(f"@{directive} path is too long")
    return value


def _specs(matrix: Matrix, env: _PathEnv) -> list[tuple[str, int]]:
    if not matrix.rows:
        return []
    name = matrix.name.strip()
    allowed = {"path", "phase"} if name == "Merge" else {"path"}
    if any(head not in allowed for head in matrix.header):
        raise ScriptError(f"@{name} columns not supported; only {', '.join(sorted(allowed))}")
    if len(set(matrix.header)) != len(matrix.header):
        raise ScriptError(f"@{name} contains duplicate columns")
    path_col = matrix.require_col("path")
    phase_col = matrix.header.index("phase") if "phase" in matrix.header else None
    specs = []
    for row in range(1, len(matrix.rows)):
        phase = 0
        if phase_col is not None:
            raw = matrix.inherited(row, phase_col).strip()
            if raw != "-":
                if not re.fullmatch(r"[+-]?[0-9]+", raw):
                    raise ScriptError(f"@Merge phase is not an integer (row {row})")
                # Avoid Python's unbounded integer parsing and digit-limit exceptions.
                digits = raw.lstrip("+-").lstrip("0")
                if len(digits) > 6:
                    raise ScriptError(f"@Merge phase out of range +/-{MAX_PHASE}")
                phase = int(("-" if raw.startswith("-") else "") + (digits or "0"))
                if abs(phase) > MAX_PHASE:
                    raise ScriptError(f"@Merge phase out of range +/-{MAX_PHASE}")
        specs.append((_path_text(matrix, matrix.rows[row][path_col].strip(), env), phase))
    return specs


def validate_include_path(requested: str, *, sql: bool = False) -> None:
    """Shared, filesystem-independent check for SQL and MT include paths."""
    kind = ".mt or .sql" if sql else ".mt"
    if not isinstance(requested, str) or not requested or "\0" in requested or "\\" in requested or ":" in requested:
        raise ScriptError(f"Include path must be a relative {kind} path without NUL, ':' or backslashes")
    if len(requested) > MAX_PATH_CHARS:
        raise ScriptError("Include path is too long")
    win = PureWindowsPath(requested)
    if requested.startswith("/") or win.drive or win.root:
        raise ScriptError("Include absolute path rejected")
    if any(part in {"", ".", ".."} for part in requested.split("/")):
        raise ScriptError("Include path must not traverse outside its base or contain empty/dot segments")
    suffixes = (".mt", ".sql") if sql else (".mt",)
    if not requested.endswith(suffixes):
        if sql:
            raise ScriptError("SQL INCLUDE only accepts relative .mt or .sql paths")
        raise ScriptError("Include/Merge/Replay only accepts relative .mt scripts (after evaluating any path expression)")


def public_definitions(tables):
    return {**getattr(tables, "reflexes", {}), **getattr(tables, "graphs", {})}


def with_public_reflexes(matrices, public):
    """Preserve local Reflex precedence. Graph names must be globally unique."""
    if not public:
        return matrices
    local = {reflex_name(matrix.name) for matrix in matrices}
    present = {id(m) for m in matrices}
    return [matrix for name, matrix in public.items()
            if id(matrix) not in present and (name not in local or graph_name(matrix.name))] + list(matrices)


class _Expander:
    def __init__(self, base: Path, bindings=None):
        try:
            self.root = base.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            raise ScriptError("Include base directory does not exist") from None
        if not self.root.is_dir():
            raise ScriptError("Include base must be a directory")
        self.bindings = dict(bindings or {})
        self.count = 0
        self.total_bytes = 0
        self.visited: set[Path] = set()
        self.dependencies: set[Path] = set()

    def path(self, base: Path, requested: str, depth: int, *, sql: bool = False) -> Path:
        self.count += 1
        if self.count > MAX_INCLUDES or depth > MAX_INCLUDE_DEPTH:
            raise ScriptError(f"Include/Merge/Replay exceeds the row/depth limit of {MAX_INCLUDES}")
        validate_include_path(requested, sql=sql)
        path = base.joinpath(*requested.split("/"))
        self.check_path(path)
        self.dependencies.add(path)
        return path

    def check_path(self, path: Path) -> None:
        try:
            relative = path.relative_to(self.root)
            current = self.root
            for part in relative.parts:
                current = current / part
                if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                    raise ScriptError("Include rejected: symbolic link or junction")
            if not path.resolve(strict=True).is_relative_to(self.root):
                raise ScriptError("Include path escapes sandbox")
            if not stat.S_ISREG(path.stat().st_mode):
                raise ScriptError("Include target must be a regular file")
        except ScriptError:
            raise
        except (OSError, RuntimeError, ValueError):
            raise ScriptError(f"Cannot open include file {str(path)[-180:]!r}") from None

    def read_bytes(self, path: Path) -> bytes:
        # Read at most the remaining budget plus one byte, never an unbounded
        # read followed by a size check. No O_NOFOLLOW or other POSIX dependency.
        remaining = min(MAX_INCLUDE_BYTES, MAX_INCLUDE_BYTES - self.total_bytes)
        try:
            before = path.stat()
            with path.open("rb") as stream:
                import os
                opened = os.fstat(stream.fileno())
                self.check_path(path)
                if not stat.S_ISREG(opened.st_mode) or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                    raise ScriptError("Include file changed while opening")
                data = stream.read(remaining + 1)
        except OSError:
            raise ScriptError(f"Cannot read include file {str(path)[-180:]!r}") from None
        if len(data) > remaining:
            raise ScriptError("Included scripts exceed the byte limit")
        self.total_bytes += len(data)
        return data

    def read(self, path: Path) -> list[Matrix]:
        data = self.read_bytes(path)
        try:
            return parse_matrices(data.decode("utf-8"))
        except (UnicodeError, ScriptError) as exc:
            # Content of local files must not be disclosed through parse errors;
            # the position and the opt-in switch are safe, the message is not.
            where = _line_hint(exc)
            if _parse_detail_enabled():
                raise ScriptError(f"Cannot parse included script {str(path)[-180:]!r}{where}: {exc}") from None
            raise ScriptError(
                f"Cannot parse included script {str(path)[-180:]!r}{where}; "
                f"open that file or set {DETAIL_ENV}=1 for the parser message") from None

    def replay(self, path: Path) -> list[Matrix]:
        """Read a replay target, validate it recursively and scope its declarations."""
        seq = self.read(path)
        if not seq:
            raise ScriptError(f"@Replay target {path.name!r} has no executable blocks")

        def validate(blocks: list[Matrix]) -> None:
            for matrix in blocks:
                name = matrix.name.strip()
                declaration = name in {"Alias", "Vars"} or struct_name(matrix.name) is not None
                executable = name == "Action" or is_control(name) or is_parallel(name)
                if (name in {"Include", "Merge", "Replay"}
                        or reflex_name(matrix.name) is not None
                        or not (declaration or executable)):
                    raise ScriptError(
                        f"@Replay target {path.name!r} may contain only executable blocks and declarations "
                        "(@Action, @if, @while, @Parallel, @Alias, @Vars, @Struct); "
                        "@Reflex definitions and file directives are not allowed")
                if matrix.children:
                    validate(matrix.children)

        validate(seq)
        # Top-level declarations in a replayed file belong to that file's own
        # scope. Wrap them in an implicit Action body so the normal lexical
        # scope machinery shadows and restores them without touching the caller.
        if any(matrix.name.strip() in {"Alias", "Vars"} or struct_name(matrix.name) is not None
               for matrix in seq):
            return [Matrix("Action", [], seq)]
        return seq

    def splice(self, seq: list[Matrix], base: Path, depth: int = 0,
               active: frozenset[Path] = frozenset()) -> list[tuple[Matrix, Path]]:
        out = []
        # Each source file resolves its own Include/Replay paths against its own
        # top-level aliases; aliases from included files cannot select the
        # directive that would read them.
        env = _PathEnv(seq, self.bindings)
        for matrix in seq:
            name = matrix.name.strip()
            if name not in {"Include", "Replay"}:
                out.append((matrix, base))
                continue
            for relative, _ in _specs(matrix, env):
                path = self.path(base, relative, depth + 1)
                if name == "Replay":
                    # Replay targets are executable-only and cannot contain
                    # directives, so repetition is safe and needs no active set.
                    out.extend((block, path.parent) for block in self.replay(path))
                    continue
                # Include is textual copy even for *.once.mt; only Merge has
                # once semantics. Repeated non-recursive copies remain legal.
                if path in active:
                    raise ScriptError("Include cycle detected")
                out.extend(self.splice(self.read(path), path.parent, depth + 1, active | {path}))
        return out

    def nested(self, seq: list[Matrix], base: Path, env: _PathEnv, *,
               parent_parallel: bool = False) -> list[Matrix]:
        pending: list[Matrix] = []
        out = []
        for matrix in seq:
            name = matrix.name.strip()
            if name == "Include":
                raise ScriptError("@Include may only appear at the outermost level")
            if name == "Replay":
                if parent_parallel:
                    raise ScriptError("@Replay cannot be a direct child of @Parallel; wrap it in @Action")
                if pending:
                    raise ScriptError("Nested @Merge must be followed by a plain matrix table")
                for relative, _ in _specs(matrix, env):
                    path = self.path(base, relative, 1)
                    out.extend(self.replay(path))
                continue
            if name == "Merge":
                pending.append(matrix)
                continue
            if pending:
                if (is_control(name) or matrix.children or name in {"Alias", "Vars"}
                        or reflex_name(name) is not None or struct_name(name) is not None):
                    raise ScriptError("Nested @Merge must be followed by a plain matrix table")
                for directive in pending:
                    for relative, phase in _specs(directive, env):
                        path = self.path(base, relative, 1)
                        targets = self.read(path)
                        if not targets:
                            raise ScriptError("Nested @Merge target has no matrix")
                        for target in targets:
                            if (target.name.strip() in {"Alias", "Vars", "Include", "Merge", "Replay"}
                                    or reflex_name(target.name) or graph_name(target.name) or struct_name(target.name)):
                                raise ScriptError("Nested @Merge target must contain only plain matrix tables")
                            matrix = _merge(matrix, target, phase)
                pending.clear()
            children = (self.nested(matrix.children, base, env, parent_parallel=is_parallel(name))
                        if matrix.children else [])
            out.append(Matrix(matrix.name, matrix.rows, children, matrix.json_text))
        if pending:
            raise ScriptError("Nested @Merge has no following table to merge into")
        return out

    def fragment(self, path: Path, depth: int, env: _PathEnv) -> dict[str, Matrix | list[Matrix] | None]:
        if path in self.visited:
            if path.name.endswith(".once.mt"):
                _LOG.info("%s already included, skipped (include-once)", path)
                return {}
            raise ScriptError(f"{path.name!r} included more than once (or cycle); use *.once.mt for shared fragments")
        self.visited.add(path)
        seq = self.read(path)
        if not seq:
            raise ScriptError(f"{path.name!r}: no matrix found")
        for matrix in seq:
            if (matrix.name.strip() not in {"Alias", "Vars", "Action", "Merge"}
                    and struct_name(matrix.name) is None):
                raise ScriptError(f"@{matrix.name[:100]} is not supported in @Merge fragments; "
                                  "use @Include for content copying")
        return self.accumulate(seq, path.parent, depth, env)

    def accumulate(self, seq: list[Matrix], base: Path, depth: int, env: _PathEnv, *,
                   origins: list[Path] | None = None) -> dict[str, Matrix | list[Matrix] | None]:
        acc = {name: _fold(seq, name) for name in ("Alias", "Vars")}
        acc["Struct"] = [matrix for matrix in seq if struct_name(matrix.name) is not None]
        if any(matrix.name.strip() == "Action" and matrix.children for matrix in seq):
            raise ScriptError("Top-level @Merge requires a plain @Action matrix, not a nested block")
        acc["Action"] = next((m for m in seq if m.name.strip() == "Action"), None)
        owned: dict[str, set[str]] = {}
        for kind in ("Alias", "Vars"):
            m = acc[kind]
            owned[kind] = {row[m.require_col("name")] for row in m.data} if m else set()
        actions = sum(m.name.strip() == "Action" for m in seq)
        if actions > 1:
            # The MT merge retains only the first Action; surface that lossy rule
            # rather than silently losing a copied action.
            _LOG.warning("Top-level @Merge uses only the first @Action; %s later "
                         "@Action block(s) are discarded", actions - 1)
        for index, matrix in enumerate(seq):
            if matrix.name.strip() != "Merge":
                continue
            origin = origins[index] if origins is not None else base
            for relative, phase in _specs(matrix, env):
                path = self.path(origin, relative, depth + 1)
                parts = self.fragment(path, depth + 1, env)
                acc["Struct"].extend(parts.get("Struct", []))
                for kind in ("Alias", "Vars"):
                    child = parts.get(kind)
                    if child is None:
                        continue
                    index = child.require_col("name")
                    rows = [row[:] for row in child.data if row[index] not in owned[kind]]
                    if len(rows) != len(child.data):
                        _LOG.info("%s: definitions closer to the main script win", path)
                    if rows:
                        filtered = Matrix(kind, [child.header[:]] + rows)
                        acc[kind] = filtered if acc[kind] is None else _scalar_merge(acc[kind], filtered)
                child = parts.get("Action")
                if child is not None:
                    acc["Action"] = child if acc["Action"] is None else _merge(acc["Action"], child, phase)
        return acc

    def run(self, matrices: list[Matrix], *, base=None) -> list[Matrix]:
        base = self.root if base is None else base
        spliced = self.splice(matrices, base)
        # After Include splicing, Merge paths may also use aliases that copied
        # blocks declared. Fragment-owned aliases stay invisible to keep the
        # expansion acyclic.
        env = _PathEnv([matrix for matrix, _ in spliced], self.bindings)
        seq = [Matrix(m.name, m.rows, self.nested(m.children, base, env, parent_parallel=is_parallel(m.name)),
                      m.json_text) for m, base in spliced]
        if not any(m.name.strip() == "Merge" for m in seq):
            return seq
        acc = self.accumulate(seq, base, 0, env, origins=[origin for _, origin in spliced])
        out = [acc[k] for k in ("Alias", "Vars") if acc[k] is not None] + acc["Struct"]
        action = acc["Action"]
        if action is not None and not any(m.name.strip() == "Action" for m in seq):
            out.append(action)
            action = None
        for matrix in seq:
            if matrix.name.strip() in {"Alias", "Vars", "Merge"} or struct_name(matrix.name) is not None:
                continue
            if matrix.name.strip() == "Action":
                if action is not None:
                    out.append(action)
                    action = None
            else:
                out.append(matrix)
        return out


def expand_includes(matrices: list[Matrix], base_dir: Path, bindings=None, *, expander=_Expander) -> list[Matrix]:
    """Expand Include/Replay copies, local nested Merges, then top-level Merge trees."""
    pending = list(matrices)
    while pending:
        matrix = pending.pop()
        if matrix.name.strip() in {"Include", "Merge", "Replay"}:
            return expander(Path(base_dir), bindings).run(matrices)
        pending.extend(matrix.children)
    return matrices  # No file directives: no filesystem access or reordering.
