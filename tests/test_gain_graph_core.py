"""Analytic and recorded QSBG checks without NumPy, MuJoCo, LLVM or Z3."""
from copy import deepcopy
from fractions import Fraction
import math

import pytest

from pymybot.gain_graph import (
    GainGraphEngine, GraphControlEngine, analyze_gain_graph, conjugate, deadline_ancestors,
    embed, multiply, project, propagate_rates, rotation_error, selected_packets,
    validate_graph_control, zyx_quaternion,
)

ONE = [1, 0, 0, 0]
I = [0, 1, 0, 0]
J = [0, 0, 1, 0]


def link(source, dest, weight=1, **attrs):
    return {"from": source, "to": dest, "weight": weight, **attrs}


def sensors(preset="saturated", **overrides):
    return {
        "algebra": "quaternion", "preset": preset, "root": "r",
        "nodes": [dict(id=k, frame=q) for k, q in zip("rab", (ONE, I, J))],
        "edges": [link("a", "r"), link("r", "a"), link("b", "a"), link("r", "b")],
        **overrides,
    }


def deadline(**overrides):
    return {"slots": 12, "slot_ms": 20/12, "max_latency": 4, "max_burst_drop": 2, **overrides}


def planar(n=3, **overrides):
    return {
        "algebra": "complex", "root": "0",
        "nodes": [dict(id=str(i), phase_deg=360*i/n, step=0.5) for i in range(n)],
        "edges": [link(str(i), str((i + 1) % n)) for i in range(n)],
        **overrides,
    }


def wrist(**overrides):
    return {
        "mode": "attitude_force", "dt": 0.02, "max_age_ticks": 3, "predict": True,
        "kinematics": "zyx_hinge", "attitude_kp": 5, "rate_kd": 0.32, "torque_limit": 3,
        "force_loop": dict(target_n=12, ki=0.002, offset_limit_m=0.002, active_phase="polish"),
        **overrides,
    }


def yaw(degrees):
    return zyx_quaternion(math.radians(degrees), 0, 0)


def test_embedding_and_handedness():
    axis = [0, 0.6, 0.8, 0]
    a, b = [3, -4], [5, 7]
    assert project(embed(a, axis), axis) == pytest.approx(a)
    assert multiply(embed(a, axis), embed(b, axis)) == pytest.approx(embed(multiply(a, b), axis))
    with pytest.raises(ValueError, match="pure"):
        embed(a, ONE)
    assert multiply(I, J) == [0, 0, 0, 1]
    assert multiply(J, I) == [0, 0, 0, -1]
    spec = sensors()
    spec["edges"][2]["gain"] = multiply(I, conjugate(J))
    analyze_gain_graph(spec)
    spec["edges"][2]["gain"] = multiply(conjugate(J), I)
    with pytest.raises(ValueError, match="Unbalanced"):
        analyze_gain_graph(spec)


@pytest.mark.parametrize("n", [3, 4])
def test_complex_limit_with_multivariate_phase_classes(n):
    graph = analyze_gain_graph(planar(n, rounds=180))
    assert graph.pi == pytest.approx([1/n]*n)
    assert graph.partitions == list(range(n))
    obs = {str(i): [i+1, i**2-1] for i in range(n)}
    mean = sum(complex(*obs[name])*complex(*s).conjugate()*p
               for name, s, p in zip(graph.ids, graph.signatures, graph.pi))
    result = GainGraphEngine(graph).run(obs=obs)
    assert result["weights"] == pytest.approx(graph.pi, abs=1e-12)
    assert result["spread"] < 1e-12
    for sig, point in zip(graph.signatures, result["states"]):
        assert abs(complex(*sig)*mean - complex(*point)) < 1e-12
    spec = planar(n)
    spec["nodes"][-1]["phase_deg"] = 360
    assert analyze_gain_graph(spec).partitions[-1] == 0


def test_periodic_boundary_and_root_support():
    swap = planar(2)
    for node, edge in zip(swap["nodes"], swap["edges"]):
        node["step"] = 1
        edge["gain"] = [-1, 0]
    with pytest.raises(ValueError, match="Periodic.*2"):
        analyze_gain_graph(swap)
    swap["nodes"][0]["step"] = 0.5
    assert analyze_gain_graph(swap).period == 1
    # Zero retention at r is valid when its SCC has another positive diagonal.
    swap["root"] = "1"
    assert analyze_gain_graph(swap).pi == pytest.approx([2/3, 1/3])
    swap["nodes"][0] = dict(id="0", signature=[1, 0], self_weight=1)
    with pytest.raises(ValueError, match="spanning tree"):
        analyze_gain_graph(swap)
    swap["root"] = "0"
    assert analyze_gain_graph(swap).pi == [1, 0]
    swap["deadline"] = deadline()
    with pytest.raises(ValueError, match="two-slot"):
        analyze_gain_graph(swap)


def test_weak_holonomy_accumulation_checked_independently_of_signatures():
    # Each edge passes its individual 1e-9 check but the four-cycle does not.
    graph = planar(4)
    for edge in graph["edges"]:
        edge["phase_rad"] = math.pi/2 + 5e-10
    with pytest.raises(ValueError, match="holonomy"):
        analyze_gain_graph(graph)


@pytest.mark.parametrize(("where", "key", "value"), [
    ("edge", "gain", [1, 0, 0, 1]), ("edge", "weight", float("inf")),
    ("edge", "weight", 0), ("edge", "from", "missing"), ("edge", "phase_deg", 45),
    ("node", "frame", [0, 0, 0, 0]), ("node", "id", "a"), ("node", "self_weight", 1),
    ("graph", "method", "linear"), ("graph", "trace", 1), ("graph", "rounds", 0),
    ("graph", "root", []), ("graph", "deadline", deadline(slot_ms=0)),
])
def test_reject_invalid_graph(where, key, value):
    spec = sensors()
    {"edge": spec["edges"][0], "node": spec["nodes"][0], "graph": spec}[where][key] = value
    with pytest.raises(ValueError):
        analyze_gain_graph(spec)


@pytest.mark.parametrize("step", [0, -1, 1.0000000000000002, True, float("nan")])
def test_bad_step(step):
    graph = planar()
    graph["nodes"][1]["step"] = step
    with pytest.raises(ValueError):
        analyze_gain_graph(graph)


def test_two_slot_zero_loss_cycle_and_freshest_receive_cache():
    graph = analyze_gain_graph(sensors())
    assert graph.P == [[0, 1, 0], [0.5, 0, 0.5], [1, 0, 0]]
    assert graph.pi == [2/5, 2/5, 1/5]
    assert graph.distances == [0, 1, 2]
    latency = [[1, 2, 1, 1]]*12
    selected = selected_packets(latency)
    cycle = [[1, 0, 0], [0, 1, 0], [0, 1, 1]]
    for end in range(13):
        assert deadline_ancestors(graph, selected[:end]) == cycle[end % 3]
    assert selected_packets([[3], [1], [1], [2]]) == [[-1], [1], [2], [2]]
    engine = GainGraphEngine(graph)
    for packets in [dict(latency_slots=latency), dict(selected_round=selected), selected]:
        out = engine.run(obs=[ONE, I, J], packets=packets)
        assert out["weights"] == [1, 0, 0]
        assert out["participants"] == 1
        assert not out["all_participated"]
    selected[-1][0] = -1
    assert engine.run(obs=[ONE, I, J], packets=selected) == {"result": "ERR"}


def test_participation_uses_exact_support_even_after_weight_underflow():
    graph = planar(2, rounds=2)
    graph["nodes"][0] = dict(id="0", phase_deg=0, self_weight=1e-200)
    graph["nodes"][1] = dict(id="1", phase_deg=0, self_weight=1)
    graph["communication_root"] = "1"
    engine = GainGraphEngine(graph)
    for kwargs in ({}, dict(packets=[[0, 0], [1, 1]])):
        result = engine.run(obs=[[1, 0], [2, 0]], **kwargs)
        assert result["weights"] == [0, 1]
        assert result["participants"] == 2


def test_deadline_sharp_boundary_and_endpoint():
    graph = analyze_gain_graph(sensors("retained_half", deadline=deadline()))
    assert graph.guaranteed_share == Fraction(3, 4096)
    with pytest.raises(ValueError, match="hop budget"):
        analyze_gain_graph(sensors("retained_half", deadline=deadline(max_burst_drop=3)))
    with pytest.raises(ValueError, match="two-slot"):
        analyze_gain_graph(sensors(deadline=deadline(max_latency=2, max_burst_drop=0)))
    assert analyze_gain_graph(sensors(deadline=deadline(strict=False))).guaranteed_share == 0
    with pytest.raises(ValueError, match="spanning tree"):
        analyze_gain_graph(sensors("maximin_endpoint", deadline=deadline()))
    endpoint = analyze_gain_graph(sensors("maximin_endpoint", deadline=deadline(), communication_root="b"))
    assert endpoint.pi == [0, 0, 1]
    assert Fraction(".06506609779768") < endpoint.guaranteed_share < Fraction(".06506609779770")
    positive = analyze_gain_graph(sensors("maximin_4link", deadline=deadline(min_guaranteed_share=.0650660977434788)))
    assert 0 < Fraction(".06506609779770") - positive.guaranteed_share < Fraction("5.5e-11")
    with pytest.raises(ValueError, match="rational floor"):
        analyze_gain_graph(sensors("maximin_4link", deadline=deadline(min_guaranteed_share=.0650660977434789)))


def test_synchronous_threshold_uses_exact_readout_coefficients():
    policy = deadline(max_latency=1, max_burst_drop=0, min_guaranteed_share=0.203125)
    graph = analyze_gain_graph(sensors(deadline=policy))
    assert graph.guaranteed_share == Fraction(13, 64)
    policy["min_guaranteed_share"] += 1e-15
    with pytest.raises(ValueError, match="rational floor"):
        analyze_gain_graph(sensors(deadline=policy))


@pytest.mark.parametrize(("preset", "final_send"), [("retained_half", 11), ("maximin_4link", 8)])
def test_theorem_five_leaf_witness_attains_floor(preset, final_send):
    # Delay first use on b -> a until slot 6. Hold send 5 on a -> r until
    # the deadline, when either send 8 or send 11 is selected.
    latency = [[1]*4 for _ in range(12)]
    dropped = [[False]*4 for _ in range(12)]
    dropped[0][2] = dropped[1][2] = dropped[6][0] = dropped[7][0] = True
    for t in range(2, 6):
        latency[t][2] = 6 - t
    for t in range(8, 12):
        latency[t][0] = 4
    latency[final_send][0] = 12 - final_send
    graph = analyze_gain_graph(sensors(preset, deadline=deadline()))
    result = GainGraphEngine(graph).run(obs=[ONE, I, J], packets=dict(latency_slots=latency, dropped=dropped))
    assert result["weights"][2] == pytest.approx(float(graph.guaranteed_share), abs=1e-15)
    assert result["all_participated"]


@pytest.mark.parametrize("method", ["aligned", "markley"])
def test_quaternion_waypoint(method):
    angles = [10, 30, 50]
    for rounds in (3, 6, 12, 24, 180):
        graph = analyze_gain_graph(sensors(method=method, rounds=rounds))
        world = [yaw(angle) for angle in angles]
        local = [multiply(s, q) for s, q in zip(graph.signatures, world)]
        result = GainGraphEngine(graph).run(obs=local)
        divisor = 2 if method == "aligned" else 1
        phases = [complex(math.cos(math.radians(x/divisor)), math.sin(math.radians(x/divisor))) for x in angles]
        z = sum(a*b for a, b in zip(graph.power[0], phases))
        expected = yaw(math.degrees(divisor*math.atan2(z.imag, z.real)))
        assert result["q"] == pytest.approx(expected, rel=0, abs=1e-12)
        if method == "aligned" and rounds <= 24:
            published = {3: 10.000, 6: 2.518, 12: 0.627, 24: 0.010}
            assert abs(result["spread_deg"] - published[rounds]) < 0.0005
    assert round(math.degrees(2*math.atan2(result["z"], result["w"])), 3) == (
        25.985 if method == "aligned" else 25.940
    )


def test_polishing_trial_zero_reference_sensor_readouts_and_torque():
    # QSBG_AI, seed 20261120, t=0. Inputs from observations(..., trial=0),
    # expected values from gesture-trace.csv and closed-loop-trace.csv.
    obs = [
        [0.10783180156280862, -0.01354473657360366, 0.01943829882758249, 0.9938868120774923],
        [0.09654716884284857, -0.013134602500384701, 0.04592602466009939, 0.9941815360710072],
        [0.13027481253229467, -0.028984131802743666, 0.026415681005242064, 0.9907020768729347],
    ]
    truth = [0.10481320185757645, -0.006484946192004701, 0.03577150454877868, 0.9938272172020479]
    for method, expected in [
        ("aligned", [0.10782460347516085, -0.016517072613122817, 0.03162162824075189, 0.9935296240299636]),
        ("markley", [0.10782380226754859, -0.016516519785200856, 0.031621370181917435, 0.9935297283859059]),
    ]:
        engine = GainGraphEngine(sensors(method=method))
        for mask in range(8):
            signed = [[-x if mask & (1 << i) else x for x in q] for i, q in enumerate(obs)]
            result = engine.run(obs=signed, in_world=1)
            assert result["weights"] == [0.390625, 0.40625, 0.203125]
            assert result["q"] == pytest.approx(expected, rel=0, abs=1e-12)
            if method == "aligned":
                torque = GraphControlEngine(wrist()).run(q=result["q"], q_d=truth)["torque"]
                assert torque == pytest.approx([0.02638284455887688, -0.09615309146733493, 0.051456941182518944],
                                               rel=0, abs=1e-12)


def test_aligned_nonacute_uses_local_signs_and_markley_rejects_ties():
    obs = [ONE, yaw(150), yaw(-150)]
    result = GainGraphEngine(sensors(rounds=2)).run(obs=obs, in_world=1)
    assert result["min_dot"] < 0
    # At a the canted observation is locally flipped; r takes a's readout.
    assert result["q"] == pytest.approx(yaw(105))
    spec = sensors(method="markley", rounds=1)
    assert GainGraphEngine(spec).run(obs=[ONE, ONE, J], in_world=1) == {"result": "ERR"}


def test_zero_and_nonfinite_inputs_fail_closed_without_state_change():
    engine = GainGraphEngine(planar(2, method="unit_phase"))
    assert engine.run(obs=[[1, 0], [1, 0]]) == {"result": "ERR"}
    assert engine.run(obs=[[math.nan, 0], [1, 0]]) == {"result": "ERR"}
    assert engine.run(obs=[[2, 0], [-2, 0]])["frame"] == 0
    assert engine.run(obs=[[2, 0], [-2, 0]])["frame"] == 1
    assert engine.run(obs=[[2, 0], [-2, 0]], reset=1)["frame"] == 0
    assert GainGraphEngine(sensors()).run(obs=[ONE, I, [0]*4]) == {"result": "ERR"}


def test_attitude_ring_and_atomic_error():
    ctl = GraphControlEngine(wrist())
    rate = [1, 0, 0]
    assert ctl.run(q=ONE, q_d=ONE, rate=rate, force_n=200, phase="polish")["z_offset_m"] == 0.002
    assert ctl.run(q_d=I, packets=[{"q": I, "source_tick": 4}], rate=rate)["saturated"]
    assert ctl.run(q_d=ONE, tick=3) == {"result": "ERR"}  # Tick 2 is missing.
    branch = deepcopy(ctl)
    assert branch.run(q=I, q_d=I, source_tick=2)["age_ticks"] == 0
    result = ctl.run(q_d=ONE, rate=rate)
    assert result["age_ticks"] == 2 and result["source_tick"] == 0 and result["z_offset_m"] == 0
    assert result["q_pred"] == pytest.approx(zyx_quaternion(0.04, 0, 0))
    assert ctl.run(q_d=ONE)["age_ticks"] == 3
    assert ctl.run(q_d=ONE) == {"result": "ERR"}
    result = ctl.run(q_d=ONE, packets=[dict(q=I, source_tick=4), dict(q=J, source_tick=2)])
    assert result["source_tick"] == 4 and result["q_pred"] == I
    assert ctl.run(q_d=ONE, reset=1) == {"result": "ERR"}
    assert ctl.run(q_d=ONE, q=ONE, reset=1)["source_tick"] == 0
    assert ctl.run(q_d=ONE, q=I, source_tick=0)["error_deg"] == pytest.approx(180)


@pytest.mark.parametrize("sign", [1, -1])
def test_pole_and_shortest_arc_pi_tie(sign):
    pole = zyx_quaternion(0.8, sign*math.pi/2, 0.2)
    result = propagate_rates(pole, [[0, 0, 0]], 0.02, "zyx_hinge")
    assert math.dist(pole, result) < 1e-14
    assert rotation_error([0, sign, 0, 0], ONE) == pytest.approx([math.pi, 0, 0])


def test_body_exponential_is_ordered_and_control_is_body_frame():
    ctl = GraphControlEngine(wrist(kinematics="so3_body", dt=math.pi/2, rate_kd=0))
    ctl.run(q=ONE, q_d=ONE, rate=[1, 0, 0])
    ctl.run(q_d=ONE, rate=[0, 1, 0])
    result = ctl.run(q_d=ONE)
    assert result["q_pred"] == pytest.approx([0.5]*4)
    # A body X correction at world yaw 90 degrees commands body X, not Y.
    target = multiply(yaw(90), zyx_quaternion(0, 0, 0.2))
    assert ctl.run(q_d=target, q=yaw(90))["torque"] == pytest.approx([1, 0, 0])


def test_planar_speed_yaw_and_root_switch():
    spec = dict(mode="planar_formation", graph="g", dt=0.05, max_age_ticks=1,
                kp_pos=4, kp_yaw=2, max_speed=1, max_yaw_rate=0.2, radius=2)
    ctl = GraphControlEngine(spec, {"g": analyze_gain_graph(planar(4))})
    result = ctl.run(root=[4, 0], node=1, pose=[0, 0, 0])
    assert result["saturated"]
    assert [result[k] for k in ("vx", "vy", "yaw_rate", "formation_err")] == pytest.approx([0, 1, 0.2, 2])
    assert ctl.run(root=[0, 0], pose=[0, 0, 0]) == {"result": "ERR"}


def test_complex_lti_uses_raw_edge_weights_and_strict_matrix_shapes():
    spec = dict(mode="lti_consensus", graph="g", dt=1, max_age_ticks=1,
                A=[[1, 1], [0, 1]], B=[[0], [1]], K=[[0.5, 0]])
    graph = planar(2)
    graph["nodes"][1]["phase_deg"] = 90
    graph["edges"][0]["weight"] = 2
    graphs = {"g": analyze_gain_graph(graph)}
    ctl = GraphControlEngine(spec, graphs)
    result = ctl.run(states=[[3, 1], [[0, 1], [0, 0]]])
    assert result["u"][0][0] == pytest.approx([-1, 0])
    assert result["u"][1][0] == pytest.approx([0, 2])
    assert result["x_next"][0][0] == pytest.approx([4, 0])
    assert result["max_norm"] == pytest.approx(4)
    assert ctl.run(states=[[1e308, 0], [1e308, 0]]) == {"result": "ERR"}
    for change in [dict(A=[[0]]*9), dict(K=[[0]]), dict(B=[]), dict(dt=-1), dict(max_age_ticks=1025)]:
        with pytest.raises(ValueError):
            validate_graph_control({**spec, **change}, graphs)
    with pytest.raises(ValueError, match="requires quaternion"):
        validate_graph_control(wrist(graph="g"), graphs)


def test_budget_signal_is_propagated_and_engine_not_committed():
    engine = GainGraphEngine(sensors())
    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls == 9:
            raise RuntimeError("cancelled during receive cache")

    with pytest.raises(RuntimeError, match="cancelled"):
        engine.run(_check=check, obs=[ONE, I, J], packets=[[t]*4 for t in range(12)])
    assert engine.run(obs=[ONE, I, J])["frame"] == 0
