"""Admission and run-local state shared by the MT interpreter and JIT host."""
from __future__ import annotations

from copy import deepcopy
import json

from .errors import ScriptError
from .matrix import gain_graph_name, graph_control_name, parse_struct_json, reflex_name


def declarations(matrices):
    """Collect declaration text independently of source order or hardware activation."""
    graphs, controls = {}, {}
    for matrix in matrices:
        graph = gain_graph_name(matrix.name)
        name = graph or graph_control_name(matrix.name)
        if name is None:
            continue
        if name in graphs or name in controls:
            raise ScriptError(f"Duplicate graph declaration '{name}'")
        if matrix.json_text is None or matrix.rows or matrix.children:
            raise ScriptError(f"@{matrix.name} requires a JSON payload")
        target = graphs if graph else controls
        target[name] = parse_struct_json(matrix.json_text)
    if graphs or controls:
        for matrix in matrices:
            name = reflex_name(matrix.name)
            if name in graphs or name in controls:
                raise ScriptError(f"Duplicate Reflex and graph definition '{name}'")
    return tuple(graphs.items()), tuple(controls.items())


class GraphDefinitions:
    """All static checks run before the first engine can be created."""

    def __init__(self, graphs=(), controls=()):
        self.graphs = {name: json.loads(raw) for name, raw in graphs}
        self.controls = {name: json.loads(raw) for name, raw in controls}
        self.analyses = {}
        self.parameters = {}
        self.trace = set()
        if not graphs and not controls:
            return
        from .gain_graph import GRAPH_PARAMS, CONTROL_PARAMS, analyze_gain_graph, validate_graph_control

        for name, spec in (*self.graphs.items(), *self.controls.items()):
            try:
                if not isinstance(spec, dict):
                    raise ValueError("expected a JSON object")
                if name in self.graphs:
                    self.analyses[name] = analyze_gain_graph(spec)
                    self.parameters[name] = GRAPH_PARAMS
                else:
                    validate_graph_control(spec, self.analyses)
                    self.parameters[name] = CONTROL_PARAMS[spec["mode"]]
            except (ArithmeticError, KeyError, TypeError, ValueError) as exc:
                raise ScriptError(f"Invalid graph declaration '{name}': {exc}") from exc
            if spec.get("trace"):
                self.trace.add(name)

    def descriptors(self):
        if not self.parameters:
            return {}
        return {"gain_graphs": self.graphs, "graph_controls": self.controls,
                "graph_analysis": {name: a.edge_descriptor() for name, a in self.analyses.items()}}

    def start(self, registry):
        for name in self.parameters:
            if registry.get(name) is not None or name in registry.flow_refs:
                raise ScriptError(f"Graph declaration '{name}' would shadow a registry binding or flow reference")
        return GraphSession(self)


class GraphSession:
    """A branch sees its parent until its first call to a particular engine."""

    def __init__(self, definitions=None, parent=None):
        self.definitions = definitions
        self.parent = parent
        self.local = {}

    def __contains__(self, name):
        return self.definitions is not None and name in self.definitions.parameters

    def fork(self):
        return GraphSession(self.definitions, self)

    def absorb(self, child):
        self.local.update(child.local)

    def _engine(self, name):
        from .gain_graph import GainGraphEngine, GraphControlEngine

        parent = self.parent
        while parent is not None:
            if name in parent.local:
                return deepcopy(parent.local[name])
            parent = parent.parent
        definitions = self.definitions
        if name in definitions.analyses:
            return GainGraphEngine(definitions.analyses[name])
        return GraphControlEngine(definitions.controls[name], definitions.analyses)

    def call(self, name, params, check):
        unknown = params.keys() - self.definitions.parameters[name]
        if unknown:
            raise ScriptError(f"Unknown parameter {min(unknown)!r} for graph '{name}'")
        if name not in self.local:
            self.local[name] = self._engine(name)
        return self.local[name].run(_check=check, **params)
