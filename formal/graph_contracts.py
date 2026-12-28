"""Finite certificates for graph and control descriptors in one MT-CIR image."""
from __future__ import annotations

from fractions import Fraction
import json
import math

import z3 as z

from pymybot.errors import ScriptError
from pymybot.gain_graph import MAX_ROUNDS, PRESETS, UNIT_TOL, conjugate, multiply
from pymybot.graph_runtime import GraphDefinitions, declarations
from .model import prove


def _rational(value):
    return z.RealVal(str(value))


def _distances(rows, root):
    """Minimum walk lengths from root, using the given adjacency direction."""
    result = {root: 0}
    frontier = {root}
    while frontier:
        following = {j for i in frontier for j in rows[i]} - result.keys()
        for j in following:
            result[j] = 1 + min(result[i] for i in frontier if j in rows[i])
        frontier = following
    return result


def _signature(spec):
    if "phase_deg" in spec or "phase_rad" in spec:
        angle = math.radians(spec["phase_deg"]) if "phase_deg" in spec else spec["phase_rad"]
        return [math.cos(angle), math.sin(angle)]
    value = next(spec[k] for k in ("signature", "frame", "gain") if k in spec)
    squared = 0.0
    for v in value:
        squared += float(v) * float(v)
    length = math.sqrt(squared)
    return [v/length for v in value]


def _graph(spec, analyzed):
    # Reconstruct exact decimal mixing weights independently of the floating
    # implementation. A positive matrix entry decides the walk support.
    nodes, links = spec["nodes"], spec["edges"]
    n = len(nodes)
    ids = {node["id"]: i for i, node in enumerate(nodes)}
    root = ids[spec["root"]]
    communication = ids[spec.get("communication_root", spec["root"])]
    s = [_signature(node) for node in nodes]
    degree = [Fraction(0)] * n
    edges = []
    for e, link in enumerate(links):
        j, i = ids[link["from"]], ids[link["to"]]
        weight = Fraction(str(float(link["weight"])))
        degree[i] += weight
        edges.append((i, j, weight))
        yield f"edge {e} weight", _rational(weight) > 0
        expected = multiply(s[i], conjugate(s[j]))
        if {"gain", "phase_rad", "phase_deg"} & link.keys():
            gain = _signature(link)
            yield f"edge {e} gain balance", _rational(math.dist(gain, expected)) <= _rational(UNIT_TOL)

    rows = [{} for _ in nodes]
    local = []
    for i, node in enumerate(nodes):
        if "preset" in spec:
            w = Fraction(str(PRESETS[spec["preset"]][i]))
        elif "step" in node:
            w = 1 - Fraction(str(float(node["step"]))) * degree[i]
            yield f"step {i}", _rational(w) < 1
        else:
            w = Fraction(str(float(node["self_weight"])))
        local.append(w)
        rows[i][i] = w
        yield f"retention {i}", z.And(0 <= _rational(w), _rational(w) <= 1)
    for i, j, c in edges:
        rows[i][j] = rows[i].get(j, 0) + (1-local[i])*c/degree[i]
    update = [{j for j, w in row.items() if w > 0} for row in rows]
    for i, row in enumerate(rows):
        yield f"stochastic row {i}", z.Sum([_rational(w) for w in row.values()]) == 1
        if analyzed:
            actual = analyzed.P[i]
            yield f"binary64 row {i}", z.And(
                len(actual) == n, all(w >= 0 for w in actual),
                {j for j, w in enumerate(actual) if w > 0} == update[i],
                z.Abs(z.Sum([_rational(w) for w in actual])-1) <= _rational("1e-12"),
                *(z.Abs(_rational(actual[j])-_rational(w)) <= _rational("1e-15") for j, w in row.items()))

    physical = [{i for i in range(n) if j in update[i]} for j in range(n)]
    reachable = _distances(physical, communication)
    yield "communication root", z.IntVal(len(reachable)) == n
    # In a rooted graph the forward set from the communication root is its
    # SCC. A period > 1 divides every level difference and is at most |SCC|.
    levels = _distances(update, communication)
    period = z.Int("return_period")
    differences = {abs(levels[i]+1-levels[j]) for i in levels for j in update[i]}
    yield "return period", z.Implies(z.And(period >= 2, period <= len(levels)),
                                      z.Or(*(z.IntVal(k) % period != 0 for k in differences)))
    if "deadline" in spec:
        deadline = spec["deadline"]
        slots = int(deadline["slots"])
        if not 1 <= slots <= MAX_ROUNDS:
            yield "slot count", False
            return
        delay = deadline["max_latency"] + deadline["max_burst_drop"]
        if deadline.get("strict", True):
            if all(local):
                hops = _distances(update, root)
                yield "positive path to readout", z.IntVal(len(hops)) == n
                yield "deadline hop budget", z.IntVal(max(hops.values())) * delay <= slots
            else:
                yield "synchronous delivery", z.IntVal(delay) == 1
                ancestors = {root}
                for _ in range(slots):
                    ancestors = {j for i in ancestors for j in update[i]}
                yield "deadline participation", z.IntVal(len(ancestors)) == n
        if analyzed and deadline.get("min_guaranteed_share", 0) > 0:
            yield "rational share", _rational(analyzed.guaranteed_share) >= _rational(deadline["min_guaranteed_share"])


def _control(spec, graphs):
    yield "sample interval", _rational(spec["dt"]) > 0
    if "graph" in spec:
        expected = "quaternion" if spec["mode"] == "attitude_force" else "complex"
        yield "algebra", z.StringVal(graphs[spec["graph"]]["algebra"]) == expected
    for key in ("attitude_kp", "rate_kd", "kp_pos", "kp_yaw"):
        if key in spec:
            yield key, _rational(spec[key]) >= 0
    for key in ("torque_limit", "max_speed", "max_yaw_rate"):
        if key in spec:
            yield key, _rational(spec[key]) > 0
    if "force_loop" in spec:
        force = spec["force_loop"]
        yield "force limits", z.And(_rational(force["ki"]) >= 0, _rational(force["offset_limit_m"]) > 0)


def graph_contracts(program):
    source = declarations(program.matrices)
    candidate = program.gain_graphs, program.graph_controls
    if not any(source) and not any(candidate):
        return []
    checks = [("expanded declarations", candidate == source)]
    try:
        graphs = {name: json.loads(raw) for name, raw in program.gain_graphs}
        for name, raw in program.graph_controls:
            checks.extend((f"{name}/{label}", test) for label, test in _control(json.loads(raw), graphs))
        try:
            analyses = program.graph_definitions.analyses
        except ScriptError:
            # Still expose a concrete failed graph constraint for an invalid
            # candidate instead of depending solely on schema rejection.
            analyses = {}
        for name, spec in graphs.items():
            checks.extend((f"{name}/{label}", test) for label, test in _graph(spec, analyses.get(name)))
        reference = GraphDefinitions(*source).descriptors()
        for label, data in (("program", program.serialized), ("edge", program.edge_schema)):
            decoded = json.loads(data)
            checks.extend((f"{label}/{key}", decoded.get(key) == value) for key, value in reference.items())
    except (ScriptError, KeyError, IndexError, TypeError, ValueError, ArithmeticError, StopIteration) as exc:
        checks.append((f"descriptor admission/{exc}", False))
    location = z.String("graph_location")
    return [prove("cir.graph_contracts", [],
                  z.And(*(z.Implies(location == label, condition) for label, condition in checks)),
                  "Source, CIR and edge definitions, mixing rows, gains, root, period, deadlines and controller schema")]
