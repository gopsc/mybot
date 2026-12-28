"""Shared SQL-driver adapters. Driver entry points live under demos/graph_drivers."""
from __future__ import annotations

import json

from .errors import DriverNotReady
from .gain_graph import (
    CONTROL_PARAMS, GRAPH_PARAMS, GainGraphEngine, GraphControlEngine, analyze_gain_graph,
)
from .matrix import parse_struct_json


def _decode(raw):
    return json.loads(parse_struct_json(raw)) if isinstance(raw, str) else raw


def _select(data, path):
    # A list of selectors assembles observations in node order from trigger receipts.
    if isinstance(path, list):
        return [_select(data, field) for field in path]
    if not isinstance(path, str):
        raise ValueError("inputs values must be field paths or arrays of paths")
    for key in path.split("."):
        data = data[key]
    return data


class _GraphDriver:
    def __init__(self, context):
        self.context = context
        self.last = None

    def build(self, data):
        self.engine, self.params = self._build(_decode(data["spec"]), data)
        self.inputs = _decode(data.get("inputs", {}))
        if not isinstance(self.inputs, dict) or self.inputs.keys() - self.params:
            raise ValueError("Unexpected graph inputs")
        return {"result": "OK"}

    def call(self, data):
        self.last = None
        args = {key: data[key] for key in self.params if key in data}
        for key, path in self.inputs.items():
            args[key] = _select(data, path)
        for key, value in args.items():
            # MT renders containers to JSON at the hardware boundary.
            if isinstance(value, str) and key != "phase":
                args[key] = _decode(value)
        receipt = self.engine.run(_check=self.context.check, **args)
        if receipt["result"] == "OK":
            self.last = receipt
        return receipt

    def read(self, data):
        if self.last is None:
            raise DriverNotReady("Graph driver has no successful sample")
        return self.last

    def destroy(self, data):
        self.last = self.engine = None
        return {"result": "OK"}


class GainGraphDriver(_GraphDriver):
    def _build(self, spec, data):
        return GainGraphEngine(analyze_gain_graph(spec)), GRAPH_PARAMS


class GraphControlDriver(_GraphDriver):
    def _build(self, spec, data):
        graphs = {}
        if "graph" in spec:
            graphs[spec["graph"]] = analyze_gain_graph(_decode(data["graph_spec"]))
        return GraphControlEngine(spec, graphs), CONTROL_PARAMS[spec["mode"]]
