"""Static checks over expanded matrices. Driver receipts and computed names stay dynamic."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re

from ..errors import ScriptError
from ..expr import (
    Expression, Reference, _array_index, _binary, _checked_value, _kind, check_binding_name,
    expr_body, parse_number, render, select_member,
)
from ..graph_runtime import GraphDefinitions, declarations
from ..hardware import FLOW, parse_digits, safe_ident
from ..matrix import MAX_BLOCK_DEPTH, Matrix, graph_name, is_control, is_parallel, parse_struct_json, reflex_name, split_action_column, struct_name
from .ast import operands, postorder
from .types import KINDS, NAMES, operator_results
from .types import operator_type as operator_type

_IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*\Z")
_UNKNOWN = object()


@dataclass(frozen=True)
class _Value:
    kinds: frozenset[str]
    literal: object = _UNKNOWN

    @classmethod
    def known(cls, value):
        return cls(frozenset({_kind(value)}), value)

    def require(self, allowed, where):
        if self.kinds.isdisjoint(allowed):
            actual = "/".join(sorted(self.kinds))
            raise ScriptError(f"{where} requires {'/'.join(sorted(allowed))}, got {actual}")


_DYNAMIC = _Value(KINDS)
_NUMBER = _Value(frozenset({"number"}))
_TEXT = _Value(frozenset({"text"}))


def _constant(op, left, right):
    """Refine known, successful reads; leave a failing operation to its runtime guard."""
    if left is _UNKNOWN:
        return _UNKNOWN
    if op in {"positive", "negate"}:
        return left if op == "positive" else -left
    if op == "not":
        return not left
    if op == "||" and left is True:
        return True
    if op == "&&" and left is False:
        return False
    if right is _UNKNOWN:
        return _UNKNOWN
    if op in {"||", "&&"}:
        return right
    # Large computed text stays dynamically resolved. This bounds checker
    # allocation without placing a new limit on a valid runtime string.
    if op == "+" and any(isinstance(v, str) and len(v) > 4096 for v in (left, right)):
        return _UNKNOWN
    try:
        return _checked_value(_binary(op, left, right))
    except ScriptError:
        return _UNKNOWN


@dataclass(frozen=True)
class _Binding:
    kind: str
    value: _Value


class _Checker:
    def __init__(self, matrices, tables, compat, live_scalars=None):
        self.compat = compat
        self.has_schema = tables is not None
        self.reflexes = set()
        self.protected = set()
        self.reserved = {}
        self.captured = set()
        self.call_bindings = set()
        self.dynamic_args = False
        self.base = {}
        scalar_names = {row[t.header.index("name")] for t in (tables or {}).values()
                        if t.name in {"Alias", "Vars"} and "name" in t.header for row in t.data}
        for table in (tables or {}).values():
            if table.name == "Action":
                continue
            index = table.require_col("name")
            for row_no, row in enumerate(table.data, 1):
                name = safe_ident(row[index])
                if table.name in {"Alias", "Vars"}:
                    check_binding_name(name)
                if name in self.base:
                    raise ScriptError(f"Duplicate hardware variable '{name}'")
                if table.name == "Alias":
                    value = table.inherited(row_no, table.require_col("alias"))
                    self.base[name] = _Binding("alias", _Value.known(value))
                elif table.name == "Vars":
                    self.base[name] = _Binding("vars", _NUMBER)
                else:
                    self.base[name] = _Binding("device", _DYNAMIC)
                    self.protected.add(name)
                    if table.name != "Daemon":
                        self.reserved[name] = self.metadata_keys(table, row_no, scalar_names)
        for name, kind, raw in live_scalars or ():
            if kind == "alias":
                value = _Value.known(raw)
            else:
                value = _NUMBER if kind == "vars" else _DYNAMIC
            self.base[name] = _Binding(kind, value)
        for matrix in matrices:
            name = reflex_name(matrix.name)
            if name is not None:
                if name in self.reflexes:
                    raise ScriptError(f"Duplicate Reflex definition '{name}'")
                self.reflexes.add(name)

        definitions = GraphDefinitions(*declarations(matrices))
        self.graphs = definitions.parameters
        self.required = {name: ({"obs"},) for name in definitions.graphs}
        for name, spec in definitions.controls.items():
            self.required[name] = {
                "attitude_force": ({"q_d"},),
                "planar_formation": ({"pose"}, {"states", "root"}),
                "lti_consensus": ({"states"},),
            }[spec["mode"]]
        for name in self.graphs:
            if name in self.base or name in self.protected:
                raise ScriptError(f"Graph declaration '{name}' would shadow a registry binding or flow reference")
            self.protected.add(name)

        # Writes and call arguments may arrive through loops and nested calls.
        # Discard a constant on any possible write, regardless of textual order.
        stack = [(m, 1) for m in matrices]
        while stack:
            matrix, depth = stack.pop()
            # A control at the physical depth limit can produce one implicit table.
            if depth > MAX_BLOCK_DEPTH and not (depth == MAX_BLOCK_DEPTH + 1 and matrix.name == "Action"
                                                and matrix.rows and not matrix.children):
                raise ScriptError("Block nesting depth exceeds 32")
            if any(len(row) != len(matrix.header) for row in matrix.rows):
                raise ScriptError(f"@{matrix.name}: every row must match the header column count")
            stack.extend((child, depth + 1) for child in matrix.children)
            if depth > 1:
                if (name := struct_name(matrix.name)) is not None:
                    self.call_bindings.add(name)
                elif matrix.name in {"Vars", "Alias"} and "name" in matrix.header:
                    self.call_bindings.update(row[matrix.header.index("name")] for row in matrix.data)
            if matrix.name == "Action":
                for head in matrix.header:
                    dev, param = split_action_column(head)
                    if dev in self.reflexes or expr_body(dev) is not None:
                        self.call_bindings.add(param)
                        self.dynamic_args |= expr_body(param) is not None
                for row in matrix.data:
                    for raw in row:
                        if match := re.match(r"\$([A-Za-z_][A-Za-z_0-9]*)", raw):
                            self.captured.add(match[1])
        for name in self.captured & self.base.keys():
            if self.base[name].kind == "alias":
                self.base[name] = _Binding("alias", _TEXT)

    def metadata_keys(self, table, row, scalar_names):
        reserved = {"mode", "result", "message"}
        for col_index, col in enumerate(table.header):
            value = table.inherited(row, col_index)
            if col == "name" or value == "-":
                continue
            if flow := FLOW.fullmatch(col):
                self.protected.add(value)
                if flow[1] == "trigger":
                    reserved.add(value)
            elif value.startswith("$") and expr_body(value) is None:
                # A hardware read merges the receipt keys. Only scalar references
                # guarantee that the metadata contains its own column.
                if value[1:] in scalar_names:
                    reserved.add(col)
            else:
                reserved.add(col)
        return reserved

    def infer(self, root, env, *, in_reflex=False, numeric=False):
        values = {}
        for node in postorder(root):
            op = node[0]
            if op == "literal":
                value = _Value.known(node[1])
            elif op == "variable":
                name = node[1]
                binding = env.get(name)
                if binding is None:
                    if self.has_schema and not in_reflex and name not in self.captured:
                        raise ScriptError(f"Expression identifier '{name}' is not defined")
                    value = _DYNAMIC
                else:
                    if binding.kind == "device":
                        raise ScriptError(f"Expression identifier '{name}' must be a scalar or Struct")
                    if numeric and binding.kind == "alias":
                        raise ScriptError(f"@Vars expression cannot read @Alias '{name}'")
                    value = binding.value
            elif op in {"field", "index"}:
                left = values[id(node[1])]
                left.require({"object"} if op == "field" else {"array"}, op)
                key = node[2]
                if op == "index":
                    index = values[id(key)]
                    index.require({"number"}, "array index")
                    key = _UNKNOWN if index.literal is _UNKNOWN else _array_index(index.literal)
                value = (_DYNAMIC if left.literal is _UNKNOWN or key is _UNKNOWN
                         else _Value.known(select_member(left.literal, key)))
            else:
                args = operands(node)
                left = values[id(args[0])]
                right = values[id(args[1])] if len(args) == 2 else None
                possible = operator_results(op, left.kinds, right.kinds if right else {None})
                if not possible:
                    raise ScriptError(f"Invalid operand types for expression operator '{op}': "
                                      "expected compatible scalar values")
                literal = _constant(op, left.literal, right.literal if right else _UNKNOWN)
                value = _Value(possible) if literal is _UNKNOWN else _Value.known(literal)
            values[id(node)] = value
        return values[id(root)]

    def expr(self, body, env, in_reflex, *, numeric=False):
        return self.infer(Expression(body, compat=self.compat)._root, env, in_reflex=in_reflex, numeric=numeric)

    def declarations(self, seq, env, *, local):
        declared = {}
        deferred = []
        for matrix in seq:
            struct = struct_name(matrix.name)
            if struct is not None:
                if matrix.json_text is None or matrix.children or matrix.rows:
                    raise ScriptError(f"@Struct({struct}) requires a JSON payload")
                parsed = json.loads(parse_struct_json(matrix.json_text))
                rows = [(struct, _Binding("struct", _DYNAMIC if struct in self.captured else _Value.known(parsed)))]
            elif matrix.name in {"Alias", "Vars"}:
                alias = matrix.name == "Alias"
                field = "alias" if alias else "value"
                required = {"name", field}
                allowed = required if alias else required | {"precision", "round"}
                schema = set(matrix.header)
                if not required <= schema <= allowed or len(schema) != len(matrix.header):
                    raise ScriptError(f"@{matrix.name} requires name/{field} columns and a valid unique header")
                rows = []
                for index, row in enumerate(matrix.data, 1):
                    name = safe_ident(row[matrix.require_col("name")])
                    raw = matrix.inherited(index, matrix.require_col(field))
                    if alias:
                        binding = _Binding("alias", _TEXT if name in self.captured else _Value.known(raw))
                    else:
                        for col in ("round", "precision"):
                            if col in schema:
                                parse_digits(matrix.inherited(index, matrix.header.index(col)), name=name, column=col)
                        if expr_body(raw) is None:
                            parse_number(raw)
                        else:
                            deferred.append(raw[2:-1])
                        binding = _Binding("vars", _NUMBER)
                    rows.append((name, binding))
            else:
                continue
            if matrix.children:
                raise ScriptError("Scalar declarations cannot contain child blocks")
            for name, binding in rows:
                check_binding_name(name)
                if name in self.protected:
                    if binding.kind == "struct" and not local:
                        raise ScriptError(f"Duplicate Struct variable '{name}'")
                    raise ScriptError(f"Cannot override hardware variable or protected name '{name}'")
                if name in declared or (not local and name in env and binding.kind != "alias"):
                    raise ScriptError(f"Duplicate declaration '{name}'")
                declared[name] = binding
        env.update(declared)
        return deferred

    def header_part(self, raw, env, in_reflex, *, literal=False, device=False):
        body = expr_body(raw)
        if body is not None:
            value = self.expr(body, env, in_reflex)
            value.require(NAMES, "Action device expression" if device else "Action parameter name expression")
            return render(value.literal) if value.literal is not _UNKNOWN else None
        if not literal and raw in env and env[raw].kind != "device":
            value = env[raw].value
            return render(value.literal) if value.literal is not _UNKNOWN else None
        return raw

    def graph_arguments(self, dev, param, value):
        if param not in self.graphs[dev]:
            raise ScriptError(f"Unknown parameter '{param}' for graph '{dev}'")
        if param == "obs" or (param == "packets" and "obs" in self.graphs[dev]):
            kinds = {"array", "object"}
        elif param in {"q", "q_d", "rate", "rate_d", "states", "root", "pose", "packets"}:
            kinds = {"array"}
        else:
            kinds = {"text" if param == "phase" else "number"}
        value.require(kinds, f"{dev}.{param}")

    def action(self, matrix, env, in_reflex):
        pairs, columns = set(), []
        for head in matrix.header:
            raw_dev, raw_param = split_action_column(head)
            dev = self.header_part(raw_dev, env, in_reflex, literal=True, device=True)
            binding = env.get(dev)
            if binding is not None and binding.kind not in {"device", "dynamic"}:
                if expr_body(raw_dev) is not None:
                    raise ScriptError(f"Action device expression resolved to scalar '{dev}'; "
                                      "aliases support only one level of indirection")
                hint = f"write $({dev}).<parameter>" if binding.kind == "alias" else "use a device name"
                raise ScriptError(f"Scalar '{dev}' cannot name an @Action device directly; {hint}")
            reflex = (binding is None or binding.kind == "dynamic") and dev in self.reflexes
            if dev is not None and self.has_schema and not reflex and dev not in self.graphs and binding is None:
                raise ScriptError(f"Action target '{dev}' is not a registered device or Reflex")
            param = self.header_part(raw_param, env, in_reflex, literal=reflex or dev in self.graphs)
            if dev in self.graphs and param is not None and not _IDENT.fullmatch(param):
                raise ScriptError("Graph parameter names must be safe identifiers")
            if reflex and param is not None and not _IDENT.fullmatch(param):
                raise ScriptError("Reflex parameter names must be safe identifiers")
            if dev is not None and param is not None:
                if (dev, param) in pairs:
                    raise ScriptError(f"Action column {head!r} duplicates target {dev}.{param}")
                pairs.add((dev, param))
            columns.append((dev, param, reflex))

        # A capture or echo has a column label, but sends no parameter under it.
        # A leading dash only sends zero if the entire resolved device is idle.
        active = {columns[i][0] for row in matrix.data for i, raw in enumerate(row) if raw != "-"}
        dynamic = any(dev is None for dev, _, _ in columns)
        graph_columns = [(i, dev, param) for i, (dev, param, _) in enumerate(columns) if dev in self.graphs]
        previous = ["-"] * len(columns)
        for row_num, row in enumerate(matrix.data, 1):
            for col, raw in enumerate(row):
                dev, param, reflex = columns[col]
                value = _NUMBER
                if raw != "-":
                    previous[col] = raw
                try:
                    if raw == "?":
                        continue
                    if raw == "-":
                        if dynamic or dev in active:
                            continue  # inherited active cells are checked at their original occurrence
                    elif expr_body(raw) is not None:
                        value = self.expr(raw[2:-1], env, in_reflex)
                        value.require(NAMES if reflex else NAMES | {"object", "array"}, "Action parameter")
                    elif raw.startswith("$"):
                        target, sep, path = raw[1:].partition("=")
                        if not sep or not all(path.split(".")):
                            raise ScriptError("Invalid capture: expected $target=field.path")
                        ref = Reference(target, compat=self.compat)
                        if ref.name in self.protected:
                            raise ScriptError(f"Cannot capture into protected variable '{ref.name}'")
                        if ref._selectors:
                            binding = env.get(ref.name)
                            if ((binding is None and self.has_schema and not in_reflex)
                                    or (binding and binding.kind not in {"struct", "dynamic"})):
                                raise ScriptError("Capture member assignment requires a declared @Struct")
                            self.infer(ref._root, env, in_reflex=in_reflex)
                        continue
                    else:
                        parse_number(raw)
                    if dev in self.graphs and param is not None:
                        self.graph_arguments(dev, param, value)
                    if param in self.reserved.get(dev, ()):
                        raise ScriptError(f"Action parameter '{param}' overwrites reserved metadata of '{dev}'")
                    if reflex and param is not None:
                        check_binding_name(param)
                        if param in self.protected:
                            raise ScriptError(f"Reflex argument '{param}' cannot replace a protected variable")
                except ScriptError as exc:
                    raise ScriptError(f"Action row {row_num}, column {col + 1}: {exc}") from exc

            if graph_columns and not dynamic:
                # A phase gap suppresses this target entirely. Captures and
                # echoes do invoke it, but do not supply a named parameter.
                sent = {}
                for i, dev, param in graph_columns:
                    raw = previous[i]
                    if raw == "-" and dev in active:
                        continue
                    args = sent.setdefault(dev, set())
                    if raw != "?" and (not raw.startswith("$") or expr_body(raw) is not None):
                        args.add(param)
                for dev, args in sent.items():
                    if None in args:
                        continue  # Computed key, guarded on dispatch.
                    for choices in self.required[dev]:
                        if args.isdisjoint(choices):
                            required = " or ".join(sorted(choices))
                            raise ScriptError(f"Action row {row_num}: '{dev}' requires {required}")

    def sequence(self, seq, inherited, *, local=False, in_reflex=False, arguments=False, bindings=None):
        env = inherited.copy()
        deferred = self.declarations(seq, env, local=local)
        for name, raw in (bindings or {}).items():
            safe_ident(name)
            check_binding_name(name)
            if name in self.protected:
                raise ScriptError(f"Cannot override hardware variable or protected name '{name}'")
            if name in env and env[name].kind == "struct":
                raise ScriptError(f"Cannot replace Struct '{name}' with a session binding")
            try:
                if expr_body(str(raw)) is None:
                    parse_number(str(raw))
                else:
                    body = str(raw)[2:-1]
                    Expression(body, compat=self.compat)
                    deferred.append(body)
                env[name] = _Binding("vars", _NUMBER)
            except ScriptError:
                env[name] = _Binding("alias", _TEXT if name in self.captured else _Value.known(str(raw)))
        if arguments:
            for name in (set(env) if self.dynamic_args else self.call_bindings & env.keys()):
                if name not in self.protected:
                    env[name] = _Binding("dynamic", _DYNAMIC)
        for body in deferred:
            self.expr(body, env, in_reflex, numeric=True).require({"number"}, "@Vars expression")
        executable = False
        for matrix in seq:
            name = matrix.name
            if name == "Action":
                executable = True
                if matrix.children:
                    if matrix.rows:
                        raise ScriptError("@Action mixes lowered children and raw rows")
                    self.sequence(matrix.children, env, local=True, in_reflex=in_reflex)
                else:
                    self.action(matrix, env, in_reflex)
            elif is_control(name):
                executable = True
                start = name.find("(")
                if start < 0 or not name.endswith(")") or matrix.rows:
                    raise ScriptError("Expected @if(condition) or @while(condition) and a block body")
                self.expr(name[start + 1:-1], env, in_reflex).require({"boolean"}, "@if/@while condition")
                self.sequence(matrix.children, env, local=True, in_reflex=in_reflex)
            elif is_parallel(name):
                executable = True
                if matrix.rows or not matrix.children:
                    raise ScriptError("@Parallel requires at least one child block and accepts no raw rows")
                for branch in matrix.children:
                    self.sequence([branch], env, local=True, in_reflex=in_reflex)
            elif graph_name(name) is not None:
                if local:
                    raise ScriptError("@GainGraph and @GraphControl require a top-level declaration")
            elif reflex_name(name) is not None:
                if local or matrix.rows:
                    raise ScriptError("@Reflex definitions require a top-level block body")
                self.sequence(matrix.children, env, local=True, in_reflex=True, arguments=True)
            elif name not in {"Alias", "Vars"} and struct_name(name) is None:
                raise ScriptError(f"Unsupported action block @{name[:120]}; expand Include/Merge/Replay before checking")
        return executable


def check_matrices(matrices: list[Matrix], tables=None, bindings=None, *, compat=False, library=False, live_scalars=None) -> None:
    """Validate expanded matrices and optional SQL tables without activating devices.

    Pass compat=True to check expressions with the execution parser's legacy unary
    parity rules. Unresolved receipt types require the corresponding runtime guards.
    """
    if not library:
        from ..include import public_definitions, with_public_reflexes
        matrices = with_public_reflexes(matrices, public_definitions(tables))
    checker = _Checker(matrices, tables, compat, live_scalars)
    if not checker.sequence(matrices, checker.base, bindings=bindings) and not library:
        raise ScriptError("No @Action matrix or executable control block found in the script")


def scalar_type_hints(program):
    """Static scalar kinds used for speculative SSA input guards.

    Bindings may change through arguments, captures or lexical overrides. A
    runtime slot tag validates each predicted kind before evaluating the graph.
    """
    hints = {}
    for block in program.blocks:
        if block.name in {"Vars", "Alias"} and "name" in block.header:
            col = block.header.index("name")
            for row in block.data:
                hints[row[col]] = "number" if block.name == "Vars" else "text"
        elif (name := struct_name(block.name)) is not None and block.json_text in {"true", "false"}:
            hints[name] = "boolean"
    return hints
