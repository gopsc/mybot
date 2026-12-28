"""Switched gain-graph consensus and sampled controllers for Matrix Actions.

P[i][j] updates receiver i from sender j.  The physical communication edge
is j -> i, the update walk traverses i -> j.  Quaternion products act on the
left; the common (world) coordinate of a local reading x_i is conj(s_i) x_i.
All action inputs and receipts are ordinary JSON values.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import math


UNIT_TOL = 1e-9
MIN_NORM = 1e-12
MAX_NODES = 64
MAX_EDGES = 256
MAX_ROUNDS = 256
_MAX_TICK = 2**31 - 1
PRESETS = {
    "saturated": (0, 0, 0),
    "retained_half": (0.5, 0.5, 0.5),
    "maximin_4link": (0.7820381119, 0.7386186461, 0.9999999999),
    "maximin_endpoint": (0.7820381118555065, 0.7386186460966713, 1),
}
GRAPH_PARAMS = frozenset(("obs", "in_world", "packets", "frame", "reset"))
CONTROL_PARAMS = {
    "attitude_force": frozenset(("q", "source_tick", "tick", "packets", "rate", "q_d",
                                 "rate_d", "force_n", "phase", "reset")),
    "planar_formation": frozenset(("states", "root", "pose", "node")),
    "lti_consensus": frozenset(("states",)),
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _object(value, label, required, optional=()):
    _require(isinstance(value, dict), f"{label} must be an object")
    missing = set(required).difference(value)
    unknown = set(value).difference(required, optional)
    _require(not missing, f"{label} lacks required fields {missing}")
    _require(not unknown, f"{label} has unknown fields {unknown}")


def _name(value, label):
    _require(isinstance(value, str) and value and "\x00" not in value, f"Invalid {label}")
    return value


def _number(x, label="number"):
    if type(x) in (float, int):
        try:
            if math.isfinite(x):
                return float(x)
        except OverflowError:
            pass
    raise ValueError(f"{label} must be finite")


def _positive(x, label):
    value = _number(x, label)
    _require(value > 0, f"{label} must be positive")
    return value


def _integer(x, lo=0, hi=_MAX_TICK, label="integer"):
    value = _number(x, label)
    _require(value.is_integer() and lo <= value <= hi, f"{label} must be an integer in {lo}..{hi}")
    return int(value)


def _flag(x):
    if isinstance(x, bool):
        return x
    return bool(_integer(x, 0, 1))


def _array(value, n, label):
    _require(isinstance(value, (list, tuple)) and len(value) == n, f"{label} must have length {n}")
    return value


def _vector(value, n, label="vector"):
    return [_number(x, label) for x in _array(value, n, label)]


def _dot(a, b):
    # Order is observable when matching standalone C11 near antipodal ties.
    total = 0.0
    for x, y in zip(a, b):
        total += x*y
    return _number(total)


def _norm(value):
    return math.sqrt(_dot(value, value))


def _decision_norm(x, y):
    """Keep binary64 branch decisions identical to C11 across libm variants.

    Scale by a power of two before squaring to avoid overflow and underflow.
    """
    _, exponent = math.frexp(max(abs(x), abs(y)))
    a, b = math.ldexp(x, -exponent), math.ldexp(y, -exponent)
    return math.ldexp(math.sqrt(a*a + b*b), exponent)


def _normalize(value):
    length = _norm(value)
    _require(length >= MIN_NORM, "Readout norm below 1e-12")
    return [x/length for x in value]


def _unit(value, n, label):
    value = _vector(value, n, label)
    length = _norm(value)
    _require(abs(length - 1) <= UNIT_TOL, f"{label} must have unit norm")
    return [x/length for x in value]


def conjugate(q):
    return [q[0], *(-v for v in q[1:])]


def multiply(a, b):
    """Complex or scalar-first Hamilton product, in operand order."""
    if len(a) == len(b) == 2:
        return [a[0]*b[0] - a[1]*b[1], a[0]*b[1] + a[1]*b[0]]
    w, x, y, z = a
    h, i, j, k = b
    return [w*h - x*i - y*j - z*k, w*i + x*h + y*k - z*j,
            w*j - x*k + y*h + z*i, w*k + x*j - y*i + z*h]


def _axis(axis):
    axis = _unit(axis, 4, "axis")
    _require(axis[0] == 0, "Embedding axis must be pure imaginary")
    return axis[1:]


def embed(z, axis=(0, 1, 0, 0)):
    """Embed a + ib as a + axis*b for a pure unit quaternion axis."""
    a, b = _vector(z, 2)
    return [a, *(b*v for v in _axis(axis))]


def project(q, axis=(0, 1, 0, 0)):
    """Orthogonal projection to the chosen complex plane."""
    q = _vector(q, 4)
    return [q[0], _dot(q[1:], _axis(axis))]


def _orient(q, anchor):
    dot = _dot(q, anchor)
    if dot < 0 or (dot == 0 and next((v for v in q if v), 0) < 0):
        return [-v for v in q]
    return q


def rotation_error(q_d, q):
    """World-frame shortest rotation vector. Resolve the pi tie by vector sign."""
    relative = _orient(multiply(q_d, conjugate(q)), [1, 0, 0, 0])
    norm = _norm(relative[1:])
    scale = 2*math.atan2(norm, relative[0])/norm if norm else 0.0
    return [x*scale for x in relative[1:]]


def _zyx(q):
    w, x, y, z = q
    column = [1 - 2*(y*y + z*z), 2*(x*y + w*z), 2*(x*z - w*y)]
    cosine = _decision_norm(column[0], column[1])
    if cosine > MIN_NORM:
        yaw = math.atan2(column[1], column[0])
        roll = math.atan2(2*(y*z + w*x), 1 - 2*(x*x + y*y))
    else:
        yaw = math.atan2(-2*(x*y - w*z), 1 - 2*(x*x + z*z))
        roll = 0.0
    return [yaw, math.atan2(-column[2], cosine), roll], column


def zyx_quaternion(yaw, pitch, roll):
    """Tool-to-world rotation Rz(yaw) Ry(pitch) Rx(roll), angles in radians."""
    cy, cp, cr = (math.cos(x/2) for x in (yaw, pitch, roll))
    sy, sp, sr = (math.sin(x/2) for x in (yaw, pitch, roll))
    return [cy*cp*cr + sy*sp*sr, cy*cp*sr - sy*sp*cr,
            cy*sp*cr + sy*cp*sr, sy*cp*cr - cy*sp*sr]


def propagate_rates(q, rates, dt, kinematics, _check=None):
    """Advance by left-endpoint hinge rates or successive body exponentials."""
    if not rates:
        return q
    if kinematics == "zyx_hinge":
        angles, _ = _zyx(q)
        delta = [0.0]*3
        for rate in rates:
            if _check:
                _check()
            for k in range(3):
                delta[k] += rate[k]
        return zyx_quaternion(*(angle + dt*d for angle, d in zip(angles, delta)))
    _require(kinematics == "so3_body", "Unknown kinematics")
    for rate in rates:
        if _check:
            _check()
        v = [dt*r for r in rate]
        theta = _norm(v)
        if theta:
            scale = math.sin(theta/2)/theta
            q = _normalize(multiply(q, [math.cos(theta/2), *(x*scale for x in v)]))
    return q


def _identity(n):
    return [[float(i == j) for j in range(n)] for i in range(n)]


def _jacobi(moment):
    """Largest eigenpair of a symmetric 4x4 moment, via cyclic Jacobi sweeps."""
    a, basis = moment, _identity(4)
    for _ in range(32):
        changed = False
        for p in range(3):
            for q in range(p + 1, 4):
                off = a[p][q]
                if abs(off) <= 1e-16:
                    continue
                changed = True
                tau = (a[q][q] - a[p][p])/(2*off)
                t = math.copysign(1.0, tau)/(abs(tau) + math.sqrt(1 + tau*tau))
                c = 1/math.sqrt(1 + t*t)
                s = t*c
                a[p][p] -= t*off
                a[q][q] += t*off
                a[p][q] = a[q][p] = 0.0
                for k in range(4):
                    if k not in (p, q):
                        u, v = a[k][p], a[k][q]
                        a[k][p] = a[p][k] = c*u - s*v
                        a[k][q] = a[q][k] = s*u + c*v
                    u, v = basis[k][p], basis[k][q]
                    basis[k][p], basis[k][q] = c*u - s*v, s*u + c*v
        if not changed:
            break
    top, second, *_ = sorted(range(4), key=lambda k: -a[k][k])
    gap = a[top][top] - a[second][second]
    _require(gap >= 1e-9, "Markley eigengap below 1e-9")
    return _normalize([row[top] for row in basis]), gap


def _phase(obj, algebra, edge=False):
    key = "gain" if edge else "signature"
    choices = [key]
    if algebra == "complex":
        choices.extend(("phase_rad", "phase_deg"))
    elif not edge:
        choices.append("frame")
    specified = [k for k in choices if k in obj]
    if not specified and edge:
        return None
    _require(len(specified) == 1, f"Specify exactly one {key} in {choices}")
    field = specified[0]
    if field.startswith("phase_"):
        angle = _number(obj[field], field)
        if field == "phase_deg":
            angle = math.radians(angle)
        return [math.cos(angle), math.sin(angle)]
    return _unit(obj[field], 2 if algebra == "complex" else 4, field)


def _check_balance(adjacency, identity):
    """Assign tree gauges on weak components, then test each closing edge."""
    gauges = [None]*len(adjacency)
    for start in range(len(gauges)):
        if gauges[start] is not None:
            continue
        gauges[start] = identity
        pending = [start]
        while pending:
            i = pending.pop()
            for j, gain in adjacency[i]:
                candidate = multiply(gain, gauges[i])
                if gauges[j] is None:
                    gauges[j] = candidate
                    pending.append(j)
                _require(math.dist(gauges[j], candidate) <= UNIT_TOL, "Unbalanced weak cycle holonomy")


def _partitions(signatures):
    representatives = []
    result = []
    for signature in signatures:
        for i, known in enumerate(representatives):
            if math.dist(signature, known) <= UNIT_TOL:
                result.append(i)
                break
        else:
            result.append(len(representatives))
            representatives.append(signature)
    return result


def _bfs(edges, start):
    distance = [None]*len(edges)
    distance[start] = 0
    queue = [start]
    for i in queue:
        for j in edges[i]:
            if distance[j] is None:
                distance[j] = distance[i] + 1
                queue.append(j)
    return distance


def _check_root(update, root):
    # Reverse reachability establishes that all vertices can reach root in
    # update direction. Its forward set is then exactly the root SCC.
    physical = [[] for _ in update]
    for i, sources in enumerate(update):
        for j in sources:
            physical[j].append(i)
    _require(None not in _bfs(physical, root), "Graph lacks a communication spanning tree at root")
    if root in update[root]:
        return 1
    depth = _bfs(update, root)
    period = 0
    for i, d in enumerate(depth):
        if d is not None:
            for j in update[i]:
                period = math.gcd(period, d + 1 - depth[j])
    _require(period == 1, f"Periodic update at root (return-walk gcd {period})")
    return period


def _stationary(P, root):
    """GTH elimination. Retain the communication root to avoid zero pivots.

    Each eliminated state's exit probability is a sum of nonnegative rates,
    avoiding cancellation on nearly absorbing rows.
    """
    order = [root, *(i for i in range(len(P)) if i != root)]
    a = [[P[i][j] for j in order] for i in order]
    n = len(P)
    for k in range(n - 1, 0, -1):
        exit_rate = math.fsum(a[k][:k])
        _require(exit_rate > 0, "Stationary elimination underflow")
        for i in range(k):
            a[i][k] = _number(a[i][k]/exit_rate)
            for j in range(k):
                a[i][j] += a[i][k]*a[k][j]
    weights = [1.0]
    for k in range(1, n):
        weights.append(_number(math.fsum(weights[i]*a[i][k] for i in range(k))))
    total = math.fsum(weights)
    pi = [0.0]*n
    for i, w in zip(order, weights):
        pi[i] = w/total
    return pi


def _matrix_product(a, b):
    columns = list(zip(*b))
    return [[_dot(row, col) for col in columns] for row in a]


def _power(P, rounds):
    result = _identity(len(P))
    while rounds:
        if rounds & 1:
            result = _matrix_product(result, P)
        rounds >>= 1
        if rounds:
            P = _matrix_product(P, P)
    return result


def _support(update, rounds):
    # Bit sets remain exact when tiny positive coefficients underflow.
    sources = [1 << i for i in range(len(update))]
    for _ in range(rounds):
        next_sources = [0]*len(update)
        for i, row in enumerate(update):
            for j in row:
                next_sources[i] |= sources[j]
        sources = next_sources
    return [[(mask >> j) & 1 for j in range(len(update))] for mask in sources]


def guaranteed_share_floor(x, y, z):
    """Exact rational suffix floor on the four-link rig (D=12, L=4, B=2).

    Theorem 5 uses the decimal designs, not their nearest binary64 encodings.
    This is a lower bound for general weights, sharp for the verified presets.
    """
    x, y, z = (Fraction(str(w)) for w in (x, y, z))
    _require(all(0 <= w <= 1 for w in (x, y, z)), "Invalid self weights")

    def transfer(v, j):
        return (1-y)/2 * sum(y**(j-1-u) * v**u for u in range(5, j))

    bound = (1-x)*sum(x**(11-u) * y**u for u in range(5, 12))
    for j in range(6, 12):
        factor = 1 - x**max(1, 9-j)
        bound = min(bound, x**12 + factor*transfer(x, j), factor*transfer(z, j))
    return bound


def _synchronous_floor(rounds, root, retained, wires, fallback):
    """Propagate just the readout row of P^D with a shared integer scale.

    Avoid unbounded rational elimination for graphs with many coprime row
    denominators. Beyond 8192 bits use the certified path bound instead.
    """
    scale = 1
    for w in [*retained, *wires.values()]:
        scale = math.lcm(scale, w.denominator)
        if scale.bit_length()*rounds > 8192:
            return fallback
    local = [int(w*scale) for w in retained]
    incoming = [(i, j, int(w*scale)) for (j, i), w in wires.items()]
    row = [int(i == root) for i in range(len(local))]
    for _ in range(rounds):
        following = [a*b for a, b in zip(row, local)]
        for i, j, w in incoming:
            following[j] += row[i]*w
        row = following
    return Fraction(min(row), scale**rounds)


def _deadline(deadline, rounds, root, distances, retained, wires, support):
    _object(deadline, "deadline", ("slots", "slot_ms", "max_latency", "max_burst_drop"),
            ("strict", "min_guaranteed_share"))
    _positive(deadline["slot_ms"], "slot_ms")
    latency = _integer(deadline["max_latency"], 1, label="max_latency")
    burst = _integer(deadline["max_burst_drop"], label="max_burst_drop")
    strict = deadline.get("strict", True)
    _require(isinstance(strict, bool), "strict must be boolean")
    budget = None not in distances and max(distances)*(latency + burst) <= rounds
    if all(retained):
        if strict:
            _require(budget, "Strict deadline exceeds hop budget d_max*(B+L) <= D")
    elif latency > 1 or burst:
        _require(not strict, "Zero retention cannot certify strict delivery (two-slot witness, Sec. XIII.B)")
        budget = False
    else:
        budget = all(support[root])
        _require(not strict or budget, "Strict synchronous deadline lacks full participation")

    floor = Fraction(0)
    if budget:
        # Every source has at least one time-respecting path. Its length is at
        # most D, and every nonzero operand has weight at least min_positive.
        minimum = min(w for w in [*retained, *wires.values()] if w > 0)
        floor = minimum**rounds
        if len(retained) == 1:
            floor = Fraction(1)
        elif latency == 1 and burst == 0:
            floor = _synchronous_floor(rounds, root, retained, wires, floor)
        elif len(retained) == 3 and (rounds, latency, burst) == (12, 4, 2):
            for a in range(3):
                if a == root:
                    continue
                b = 3 - root - a
                x, y, z = retained[root], retained[a], retained[b]
                required = {(a, root): 1-x, (root, a): (1-y)/2, (b, a): (1-y)/2, (root, b): 1-z}
                if all(wires.get(edge, 0) == w for edge, w in required.items()):
                    floor = max(floor, guaranteed_share_floor(x, y, z))
                    break
    threshold = _number(deadline.get("min_guaranteed_share", 0), "min_guaranteed_share")
    _require(0 <= threshold <= 1 and Fraction(str(threshold)) <= floor,
             "min_guaranteed_share exceeds the certified rational floor")
    return floor


@dataclass(frozen=True)
class GainGraphAnalysis:
    algebra: str
    method: str
    ids: list[str]
    root: int
    communication_root: int
    signatures: list[list[float]]
    self_weights: list[float]
    edges: list[list]  # sender, receiver, scaled mixing coefficient, raw LTI weight
    partitions: list[int]
    P: list[list[float]]
    pi: list[float]
    power: list[list[float]]
    support: list[list[int]]
    rounds: int
    distances: list[int | None]
    period: int
    guaranteed_share: Fraction
    trace: bool

    def edge_descriptor(self):
        """Checked constants for the C11 edge runtime, in declaration order."""
        return {k: getattr(self, k) for k in (
            "algebra", "method", "ids", "root", "signatures", "self_weights", "edges",
            "partitions", "P", "power", "support", "rounds", "trace",
        )}


def _retention(node, degree, preset):
    if preset is not None:
        _require("step" not in node and _number(node.get("self_weight", preset)) == preset,
                 "Conflicting preset and node weights")
        weight = Fraction(str(preset))
    elif "step" in node:
        _require("self_weight" not in node, "Specify either step or self_weight")
        step = Fraction(str(_positive(node["step"], "step")))
        _require(0 < step*degree <= 1, "step must satisfy 0 < step * degree <= 1")
        weight = 1 - step*degree
    else:
        weight = Fraction(str(_number(node.get("self_weight"), "self_weight")))
        _require(0 <= weight <= 1, "self_weight must be in [0,1]")
    _require(degree or weight == 1, "A node with no incoming edges requires self_weight=1")
    _require(not weight or float(weight) > 0, "Self weight underflows binary64")
    return weight


def analyze_gain_graph(spec) -> GainGraphAnalysis:
    """Validate a raw declaration before it reaches either execution backend."""
    _object(spec, "GainGraph", ("algebra", "root", "nodes", "edges"),
            ("communication_root", "method", "preset", "rounds", "deadline", "trace"))
    algebra = spec["algebra"]
    _require(algebra in ("complex", "quaternion"), "Unknown algebra")
    methods = ("linear", "unit_phase") if algebra == "complex" else ("aligned", "markley")
    method = spec.get("method", methods[0])
    _require(method in methods, f"Unknown method for {algebra}")
    nodes, links = spec["nodes"], spec["edges"]
    _require(isinstance(nodes, list) and 1 <= len(nodes) <= MAX_NODES, f"Expected 1..{MAX_NODES} nodes")
    _require(isinstance(links, list) and len(links) <= MAX_EDGES, f"Expected at most {MAX_EDGES} edges")
    trace = spec.get("trace", False)
    _require(isinstance(trace, bool), "trace must be boolean")
    n = len(nodes)
    preset = [None]*n
    if "preset" in spec:
        key = _name(spec["preset"], "preset")
        _require(n == 3 and key in PRESETS, "Expected a three-sensor preset")
        preset = PRESETS[key]
    indices, signatures = {}, []
    phases = ("phase_deg", "phase_rad") if algebra == "complex" else ()
    for i, node in enumerate(nodes):
        options = ("signature", "self_weight", "step", *phases)
        if algebra == "quaternion":
            options += ("frame",)
        _object(node, "node", ("id",), options)
        name = _name(node["id"], "node id")
        _require(name not in indices, f"Duplicate node id {name}")
        indices[name] = i
        signatures.append(_phase(node, algebra))

    def index(name):
        _require(_name(name, "node id") in indices, f"Unknown graph node {name}")
        return indices[name]

    root = index(spec["root"])
    communication_root = index(spec.get("communication_root", spec["root"]))
    adjacency = [[] for _ in nodes]
    raw = {}
    degree = [Fraction(0)]*n
    for link in links:
        _object(link, "edge", ("from", "to", "weight"), ("gain", *phases))
        j, i = index(link["from"]), index(link["to"])
        _require((j, i) not in raw, "Duplicate directed edge")
        weight = Fraction(str(_positive(link["weight"], "edge weight")))
        raw[j, i] = weight
        degree[i] += weight
        expected = multiply(signatures[i], conjugate(signatures[j]))
        gain = _phase(link, algebra, edge=True) or expected
        _require(math.dist(gain, expected) <= UNIT_TOL, "Unbalanced gain disagrees with vertex signatures")
        adjacency[j].append((i, gain))
        adjacency[i].append((j, conjugate(gain)))
    _check_balance(adjacency, [1.0] + [0.0]*(len(signatures[0])-1))
    retained = [_retention(node, d, w) for node, d, w in zip(nodes, degree, preset)]
    P = [[0.0]*n for _ in nodes]
    for i, w in enumerate(retained):
        P[i][i] = float(w)
    edges, wires = [], {}
    for (j, i), c in raw.items():
        w = (1-retained[i])*c/degree[i]
        _require(w == 0 or float(w) > 0, "Edge weight underflows binary64")
        wires[j, i] = w
        P[i][j] += float(w)
        edges.append([j, i, float(w), float(c)])
    _require(all(abs(math.fsum(row)-1) <= 1e-12 for row in P), "P must be row stochastic")
    update = [[j for j, w in enumerate(row) if w > 0] for row in P]
    period = _check_root(update, communication_root)
    distances = _bfs(update, root)
    rounds = _integer(spec.get("rounds", 12), 1, MAX_ROUNDS, "rounds")
    if "deadline" in spec:
        deadline = spec["deadline"]
        _require(isinstance(deadline, dict), "deadline must be an object")
        rounds = _integer(deadline.get("slots"), 1, MAX_ROUNDS, "deadline slots")
    support = _support(update, rounds)
    floor = Fraction(0)
    if "deadline" in spec:
        floor = _deadline(deadline, rounds, root, distances, retained, wires, support)
    return GainGraphAnalysis(
        algebra, method, list(indices), root, communication_root, signatures, list(map(float, retained)),
        edges, _partitions(signatures), P, _stationary(P, communication_root), _power(P, rounds),
        support, rounds, distances, period, floor, trace,
    )


def _rows(matrix, rows, cols, label):
    for row in _array(matrix, rows, label):
        _array(row, cols, label)
    return matrix


def selected_packets(latency_slots, dropped=None, _check=None):
    """Newest delivered send per receive boundary and wire, for one frame."""
    slots = len(latency_slots)
    _require(1 <= slots <= MAX_ROUNDS, "Invalid slot count")
    count = len(latency_slots[0])
    _require(count <= MAX_EDGES, "Too many edges")
    _rows(latency_slots, slots, count, "latency_slots")
    if dropped is not None:
        _rows(dropped, slots, count, "dropped")
    arrivals = [[-1]*count for _ in range(slots)]
    for t, row in enumerate(latency_slots):
        if _check:
            _check()
        for edge, latency in enumerate(row):
            at = t + _integer(latency, 1) - 1
            lost = dropped is not None and _flag(dropped[t][edge])
            if not lost and at < slots:
                # Sends are visited in ascending order, so the newest wins.
                arrivals[at][edge] = t
            if t:
                arrivals[t][edge] = max(arrivals[t][edge], arrivals[t-1][edge])
    return arrivals


def _calendar(graph, packets, check):
    rounds, width = graph.rounds, len(graph.edges)
    if isinstance(packets, dict):
        if "selected_round" in packets:
            _object(packets, "packets", ("selected_round",))
            packets = packets["selected_round"]
        else:
            _object(packets, "packets", ("latency_slots",), ("dropped",))
            latency = _rows(packets["latency_slots"], rounds, width, "latency_slots")
            if "dropped" in packets:
                _rows(packets["dropped"], rounds, width, "dropped")
            return selected_packets(latency, packets.get("dropped"), check)
    result = []
    for t, row in enumerate(_rows(packets, rounds, width, "selected_round")):
        if check:
            check()
        result.append([_integer(x, result[t-1][e] if t else -1, t) for e, x in enumerate(row)])
    return result


def deadline_ancestors(graph, selected, _check=None):
    """Boolean support at the readout, independent of floating-point underflow.

    For a prefix of a validated selection calendar, follow the actual operands
    backwards. Before first delivery a receiver keeps its own preceding value.
    """
    active = [0]*(len(selected)+1)
    active[-1] = 1 << graph.root
    for t in range(len(selected)-1, -1, -1):
        if _check:
            _check()
        current = active[t+1]
        for i, w in enumerate(graph.self_weights):
            if w and current & (1 << i):
                active[t] |= 1 << i
        for (j, i, weight, _), stamp in zip(graph.edges, selected[t]):
            if weight and current & (1 << i):
                if stamp < 0:
                    active[t] |= 1 << i
                else:
                    active[stamp] |= 1 << j
    return [bool(active[0] & (1 << i)) for i in range(len(graph.ids))]


def _history(graph, selected, initial, align, check):
    """Propagate basis coordinates or the actual non-acute vector messages."""
    history = [initial]
    for t, row in enumerate(selected):
        if check:
            check()
        old = history[t]
        new = [[w*v for v in vec] for w, vec in zip(graph.self_weights, old)]
        for (j, i, weight, _), stamp in zip(graph.edges, row):
            if not weight:
                continue
            msg = old[i] if stamp < 0 else history[stamp][j]
            if align:
                msg = _orient(msg, old[i])
            for k, v in enumerate(msg):
                new[i][k] += weight*v
        history.append(new)
    return history[-1]


def _read_complex(graph, weights, obs):
    switched = _matrix_product(weights, obs)
    if graph.method == "unit_phase":
        switched = [_normalize(v) for v in switched]
    spread = max(math.hypot(x-u, y-v) for x, y in switched for u, v in switched)
    states = [_vector(multiply(sig, value), 2) for sig, value in zip(graph.signatures, switched)]
    root = states[graph.root]
    re, im = root
    return dict(states=states, root=root.copy(), re=re, im=im, mag=_number(math.hypot(re, im)),
                phase_rad=math.atan2(im, re), spread=_number(spread), partitions=graph.partitions.copy())


def _read_quaternion(graph, weights, obs, selected, anchor, check):
    n, r = len(obs), graph.root
    if graph.method == "aligned":
        # If every lifted pair is acute, so is every pair of convex mixtures.
        # The distributed hemisphere update then agrees with a single lift.
        lifted = [_orient(q, obs[r]) for q in obs]
        margin = min(_dot(lifted[i], lifted[j]) for i in range(n) for j in range(i+1))
        if margin > 1e-10:
            final = _matrix_product(weights, lifted)
        else:
            if selected is None:
                selected = [[t]*len(graph.edges) for t in range(graph.rounds)]
            final = _history(graph, selected, obs, True, check)
        readouts = [_normalize(v) for v in final]
        result = {"min_dot": margin}
    else:
        # Mix only the ten independent coordinates of each symmetric moment.
        pairs = [(i, j) for i in range(4) for j in range(i, 4)]
        moments = [[q[i]*q[j] for i, j in pairs] for q in obs]
        readouts, result = [], {}
        for i, mixed in enumerate(_matrix_product(weights, moments)):
            if check:
                check()
            matrix = [[0.0]*4 for _ in range(4)]
            for (p, k), value in zip(pairs, mixed):
                matrix[p][k] = matrix[k][p] = value
            vector, gap = _jacobi(matrix)
            readouts.append(vector)
            if i == r:
                result["eig_gap"] = gap
    spread = 0.0
    for i in range(n):
        if check:
            check()
        for j in range(i):
            rel = multiply(readouts[i], conjugate(readouts[j]))
            spread = max(spread, math.degrees(2*math.atan2(_norm(rel[1:]), abs(rel[0]))))
    q = _orient(readouts[r], anchor or obs[r])
    result.update(q=q, w=q[0], x=q[1], y=q[2], z=q[3], spread_deg=spread)
    return result


class GainGraphEngine:
    """Run-local estimator. Only sign anchor and next frame carry across calls."""

    def __init__(self, analysis):
        self.graph = analyze_gain_graph(analysis) if isinstance(analysis, dict) else analysis
        self._anchor = None
        self._next = 0

    def run(self, _check=None, **params):
        try:
            _object(params, "GainGraph inputs", ("obs",), GRAPH_PARAMS)
            if _check:
                _check()
            graph = self.graph
            reset = _flag(params.get("reset", 0))
            frame = _integer(params.get("frame", 0 if reset else self._next))
            world = _flag(params.get("in_world", 0))
            n = len(graph.ids)
            values = params["obs"]
            if isinstance(values, dict):
                _require(values.keys() == set(graph.ids), "Expected one observation per node")
                values = [values[key] for key in graph.ids]
            _array(values, n, "obs")
            if graph.algebra == "complex":
                obs = [_vector(v, 2) for v in values]
            else:
                obs = [_unit(v, 4, "observation") for v in values]
            if not world:
                obs = [multiply(conjugate(sig), v) for sig, v in zip(graph.signatures, obs)]
            if "packets" in params:
                selected = _calendar(graph, params["packets"], _check)
                weights = _history(graph, selected, _identity(n), False, _check)
                count = sum(deadline_ancestors(graph, selected, _check))
            else:
                selected = None
                weights = graph.power
                count = sum(graph.support[graph.root])
            root_weights = weights[graph.root]
            result = dict(result="OK", weights=root_weights.copy(), participants=count,
                          all_participated=count == n, min_weight=min(root_weights), frame=frame)
            if graph.algebra == "complex":
                result.update(_read_complex(graph, weights, obs))
            else:
                anchor = None if reset else self._anchor
                result.update(_read_quaternion(graph, weights, obs, selected, anchor, _check))
                self._anchor = result["q"].copy()
            self._next = frame + 1
            return result
        except (ValueError, ArithmeticError):
            return {"result": "ERR"}


def validate_graph_control(spec, graphs=None):
    """Validate gains, matrix dimensions and references before activation."""
    required = ("mode", "dt", "max_age_ticks")
    optional = ("graph", "trace", "up_axis")
    _require(isinstance(spec, dict), "GraphControl must be an object")
    mode = _name(spec.get("mode"), "mode")
    _require(mode in CONTROL_PARAMS, "Unknown GraphControl mode")
    if mode == "attitude_force":
        required += ("kinematics", "attitude_kp", "rate_kd", "torque_limit", "predict")
        optional += ("force_loop",)
    elif mode == "planar_formation":
        required += ("kp_pos", "kp_yaw", "max_speed", "max_yaw_rate")
        optional += ("radius", "target")
    else:
        required += ("graph", "A", "B", "K")
    _object(spec, "GraphControl", required, optional)
    _require(isinstance(spec.get("trace", False), bool), "trace must be boolean")
    _require(spec.get("up_axis", "y") in ("y", "z"), "up_axis must be y or z")
    _positive(spec["dt"], "dt")
    _integer(spec["max_age_ticks"], 1, 1024, "max_age_ticks")
    if "graph" in spec:
        name = _name(spec["graph"], "graph reference")
        _require(graphs and name in graphs, f"Unknown GainGraph {name}")
        required_algebra = "quaternion" if mode == "attitude_force" else "complex"
        _require(graphs[name].algebra == required_algebra, f"{mode} requires {required_algebra} algebra")
    if mode == "attitude_force":
        _require(spec["kinematics"] in ("zyx_hinge", "so3_body"), "Invalid kinematics")
        _require(isinstance(spec["predict"], bool), "predict must be boolean")
        _positive(spec["torque_limit"], "torque_limit")
        for key in ("attitude_kp", "rate_kd"):
            _require(_number(spec[key], key) >= 0, f"{key} must be nonnegative")
        if "force_loop" in spec:
            loop = spec["force_loop"]
            _object(loop, "force_loop", ("target_n", "ki", "offset_limit_m", "active_phase"))
            _positive(loop["offset_limit_m"], "offset_limit_m")
            _name(loop["active_phase"], "active_phase")
            for key in ("target_n", "ki"):
                _require(_number(loop[key], key) >= 0, f"{key} must be nonnegative")
    elif mode == "planar_formation":
        for key in ("kp_pos", "kp_yaw"):
            _require(_number(spec[key], key) >= 0, f"{key} must be nonnegative")
        _positive(spec["max_speed"], "max_speed")
        _positive(spec["max_yaw_rate"], "max_yaw_rate")
        if "radius" in spec:
            _positive(spec["radius"], "radius")
        if "target" in spec:
            _vector(spec["target"], 2, "target")
    else:
        for name in ("A", "B", "K"):
            _require(isinstance(spec[name], list) and 1 <= len(spec[name]) <= 8, f"Invalid matrix {name}")
        n, m = len(spec["A"]), len(spec["K"])
        for key, rows, cols in (("A", n, n), ("B", n, m), ("K", m, n)):
            for row in _array(spec[key], rows, key):
                _vector(row, cols, key)


def _clip(value, limit):
    value = _number(value)
    return float(min(limit, max(-limit, value)))


def _planar(spec, graph, params):
    root = graph.root if graph else 0
    states = params.get("states")
    if "states" in params:
        _require(isinstance(states, (list, tuple)) and 1 <= len(states) <= MAX_NODES, "Invalid states")
    n = len(graph.ids) if graph else len(states) if states else 1
    i = _integer(params.get("node", root), 0, n-1)
    x, y, yaw = _vector(params.get("pose"), 3)
    if states is not None:
        v = _vector(_array(states, n, "states")[i], 2)
    else:
        v = _vector(params.get("root"), 2)
        if graph:
            ratio = multiply(graph.signatures[i], conjugate(graph.signatures[root]))
            v = multiply(ratio, v)
    if "radius" in spec:
        v = [spec["radius"]*value for value in _normalize(v)]
    tx, ty = spec.get("target", (0, 0))
    dx, dy = tx + v[0] - x, ty + v[1] - y
    angle = math.atan2(v[1], v[0]) - yaw
    phase = math.atan2(math.sin(angle), math.cos(angle))
    vx, vy = spec["kp_pos"]*dx, spec["kp_pos"]*dy
    speed = _number(_decision_norm(vx, vy))
    limit = spec["max_speed"]
    if speed > limit:
        vx *= limit/speed
        vy *= limit/speed
    request = spec["kp_yaw"]*phase
    rate = _clip(request, spec["max_yaw_rate"])
    return dict(result="OK", vx=vx, vy=vy, yaw_rate=rate, formation_err=_number(math.hypot(dx, dy)),
                phase_err_rad=phase, saturated=speed > limit or request != rate)


def _lti(spec, graph, states, check):
    n = len(spec["A"])
    vectors = []
    for row in _array(states, len(graph.ids), "states"):
        vectors.append([[_number(v), 0.0] if type(v) in (int, float) else _vector(v, 2)
                        for v in _array(row, n, "state")])
    laplacian = [[[0.0, 0.0] for _ in range(n)] for _ in vectors]
    for j, i, _, raw in graph.edges:
        if check:
            check()
        gain = multiply(graph.signatures[i], conjugate(graph.signatures[j]))
        for k, v in enumerate(vectors[j]):
            transformed = multiply(gain, v)
            for part in range(2):
                laplacian[i][k][part] += raw*(vectors[i][k][part] - transformed[part])
    controls, future = [], []
    maximum = 0.0
    for x, error in zip(vectors, laplacian):
        if check:
            check()
        u = [[-a, -b] for a, b in _matrix_product(spec["K"], error)]
        ax = _matrix_product(spec["A"], x)
        bu = _matrix_product(spec["B"], u)
        x_next = [[a+c, b+d] for (a, b), (c, d) in zip(ax, bu)]
        maximum = max(maximum, _norm([v for pair in x_next for v in pair]))
        controls.append(u)
        future.append(x_next)
    return dict(result="OK", u=controls, x_next=future, max_norm=maximum)


def _attitude(spec, q, target, rate, rate_d, force, phase, offset):
    error = rotation_error(target, q)
    if spec["kinematics"] == "zyx_hinge":
        (yaw, _, _), column = _zyx(q)
        projected = [error[2], -math.sin(yaw)*error[0] + math.cos(yaw)*error[1], _dot(column, error)]
    else:
        projected = multiply(multiply(conjugate(q), [0, *error]), q)[1:]
    request = [spec["attitude_kp"]*e + spec["rate_kd"]*(d-v) for e, d, v in zip(projected, rate_d, rate)]
    torque = [_clip(t, spec["torque_limit"]) for t in request]
    saturated = torque != request
    loop = spec.get("force_loop")
    if loop and phase == loop["active_phase"]:
        desired = offset + loop["ki"]*spec["dt"]*(force - loop["target_n"])
        offset = _clip(desired, loop["offset_limit_m"])
        saturated |= offset != desired
    else:
        offset = 0.0
    return dict(result="OK", torque=torque, t0=torque[0], t1=torque[1], t2=torque[2],
                q_pred=q.copy(), error_deg=math.degrees(_norm(error)), z_offset_m=offset, saturated=saturated)


class GraphControlEngine:
    """Sampled controller with a bounded ring of past measured local rates."""

    def __init__(self, spec, graphs=None):
        validate_graph_control(spec, graphs)
        self.spec = spec
        self.graph = graphs[spec["graph"]] if "graph" in spec else None
        self._tick = self._source = -1
        self._q = None
        self._offset = 0.0
        self._rates = [None]*int(spec["max_age_ticks"])

    def run(self, _check=None, **params):
        try:
            mode = self.spec["mode"]
            _object(params, "GraphControl inputs", (), CONTROL_PARAMS[mode])
            if _check:
                _check()
            if mode == "planar_formation":
                return _planar(self.spec, self.graph, params)
            if mode == "lti_consensus":
                return _lti(self.spec, self.graph, params.get("states"), _check)
            return self._wrist(params, _check)
        except (ValueError, ArithmeticError):
            return {"result": "ERR"}

    def _wrist(self, params, check):
        reset = _flag(params.get("reset", 0))
        previous = -1 if reset else self._tick
        tick = _integer(params.get("tick", previous + 1), previous + 1)
        source, q = (-1, None) if reset else (self._source, self._q)
        target = _unit(params.get("q_d"), 4, "q_d")
        rate = _vector(params.get("rate", (0, 0, 0)), 3)
        rate_d = _vector(params.get("rate_d", (0, 0, 0)), 3)
        force = _number(params.get("force_n", 0))
        phase = params.get("phase", "")
        _require(isinstance(phase, str), "phase must be text")

        packets = params.get("packets", [])
        _require(isinstance(packets, list) and len(packets) <= 1024, "Invalid attitude packets")
        if "q" in params:
            packets = [{"source_tick": params.get("source_tick", tick), "q": params["q"]}, *packets]
        for packet in packets:
            if check:
                check()
            _object(packet, "attitude packet", ("q", "source_tick"))
            stamp = _integer(packet["source_tick"])
            candidate = _unit(packet["q"], 4, "q")
            if source <= stamp <= tick:
                source, q = stamp, candidate
        age = tick - source
        capacity = len(self._rates)
        _require(q is not None and age <= capacity, "Missing or stale attitude estimate")
        predicted = q
        if self.spec["predict"] and age:
            past = []
            for k in range(source, tick):
                sample = self._rates[k % capacity]
                _require(not reset and sample and sample[0] == k, "Missing rate history")
                past.append(sample[1])
            predicted = propagate_rates(q, past, self.spec["dt"], self.spec["kinematics"], check)
        result = _attitude(self.spec, predicted, target, rate, rate_d, force, phase, 0 if reset else self._offset)
        result.update(age_ticks=age, source_tick=source)
        # Commit only after all validation, prediction and clipping succeeded.
        if reset:
            self._rates = [None]*capacity
        self._rates[tick % capacity] = tick, rate
        self._tick, self._source, self._q = tick, source, q
        self._offset = result["z_offset_m"]
        return result
