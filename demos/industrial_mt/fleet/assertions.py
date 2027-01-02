"""Validate synchronized docking against all three free bodies in the same solver."""

import math

FAULTS = {"recover"}
CARTS = ("east", "northwest", "southwest")


def _check_commands(name, receipts, moves, radius):
    """Follow each graph target through its node controller into the shared drive write."""
    cursor = frame = 0
    for tick, move in enumerate(moves[:-1]):
        if name == "recover" and 100 <= tick < 112:
            # The stuck drive writes directly, without a poll or controller.
            assert receipts[cursor] is move
            cursor += 1
            continue
        poll, graph, *controls = receipts[cursor:cursor+5]
        assert receipts[cursor+5] is move, "expected one controller per cart"
        cursor += 6
        if name == "recover" and 112 <= tick < 152:
            targets = [state[0] for state in graph["x_next"]]
        else:
            assert graph["frame"] == frame
            frame += 1
            targets = graph["states"]
        poses = poll["sample"]["poses"]
        for pose, goal, control, command in zip(poses, targets, controls, move["commands"], strict=True):
            scale = radius / math.hypot(*goal)
            distance = math.dist(pose[:2], [scale * v for v in goal])
            phase = math.atan2(goal[1], goal[0]) - pose[2]
            assert abs(control["formation_err"] - distance) < 1e-10, "fleet graph target distance"
            assert abs(math.remainder(control["phase_err_rad"] - phase, math.tau)) < 1e-10, "fleet graph target angle"
            assert math.dist(command, (control["vx"], control["vy"], control["yaw_rate"])) < 1e-10
    assert len(receipts) == cursor + 2 and receipts[cursor] is moves[-1] and "sample" in receipts[-1]


def verify(name, receipts, bot):
    target = 0.45 if name == "stage" else 0.60
    snapshot = bot.sim.snapshot()
    engine = bot.sim.world._engine
    solved = snapshot["instance_poses"]
    assert bot.sim.manual_clock and set(solved) == set(CARTS)
    assert engine.model.nv == 18 and max(abs(engine.data.qvel)) < 1e-4
    moves = [r for r in receipts if "commands" in r]
    states = [r["sample"]["poses"] for r in receipts if "sample" in r]
    frames = [r for r in receipts if "partitions" in r]
    controllers = [r for r in receipts if "formation_err" in r]
    assert len(moves) == {"stage": 121, "dock": 101, "recover": 213}[name]
    assert abs(snapshot["t"] - len(moves)*0.05) < 1e-8
    assert [r["next_tick"] for r in moves] == list(range(1, 1+len(moves)))
    assert moves[-1]["commands"] == [[0, 0, 0]]*3
    _check_commands(name, receipts, moves, target)
    assert all(math.hypot(*cmd[:2]) <= 0.4+1e-12 and abs(cmd[2]) <= 1.5
               for move in moves for cmd in move["commands"])
    assert len(frames) == {"stage": 120, "dock": 100, "recover": 160}[name]
    assert all(r["all_participated"] and len(set(r["partitions"])) == 3 for r in frames)
    if name == "stage":
        assert 0.45 < frames[0]["mag"] < 0.55  # linear magnitude retained
    else:
        assert all(abs(r["mag"] - 1) < 1e-12 for r in frames)
    assert max(r["formation_err"] for r in controllers[:3]) > 0.35
    assert max(r["formation_err"] for r in controllers[-3:]) < 0.005
    points = []
    heading_errors = []
    for ident, pose in zip(CARTS, states[-1], strict=True):
        x, height, z = solved[ident]["position"]
        assert abs(height - 0.03) < 0.0001 and math.dist(pose[:2], (x, z)) < 0.001
        geom = engine.model.body_geomadr[engine.instances[ident]]
        contacts = [set(c.geom) for c in engine.data.contact if geom in c.geom and c.efc_address >= 0]
        assert contacts and all(pair == {0, geom} for pair in contacts)
        points.append((x, z))
        heading_errors.append(abs(math.remainder(math.atan2(z, x) - pose[2], math.tau)))
    radius_error = max(abs(math.hypot(*p)-target) for p in points)
    spacing_error = max(abs(math.dist(p, points[i-1])-target*math.sqrt(3)) for i, p in enumerate(points))
    assert radius_error < 0.004 and spacing_error < 0.007 and max(heading_errors) < 0.015
    metrics = {"ticks": len(moves), "target_radius_m": target, "max_radius_error_m": radius_error,
               "max_spacing_error_m": spacing_error, "max_heading_error_rad": max(heading_errors)}
    if name == "recover":
        # During the stuck drive there are 12 consecutive writes between pose polls.
        displacement = math.dist(states[99][0][:2], states[100][0][:2])
        assert abs(math.hypot(*states[99][0][:2]) - target) < 0.004
        assert displacement > 0.20 and math.hypot(*states[100][0][:2]) - target > 0.13
        predicted = [r for r in receipts if "x_next" in r]
        assert len(predicted) == 40
        assert max(math.hypot(*v[0]) for v in predicted[0]["u"]) > 2
        assert max(math.hypot(*v[0]) for v in predicted[-1]["u"]) < 0.05
        assert max(abs(math.hypot(*p[:2])-target) for p in states[139]) < 0.004
        metrics.update(displacement_m=displacement, lti_ticks=len(predicted))
    return metrics
