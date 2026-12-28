"""Live, independent Z-up plants for each backend. No archived observations in the loop."""
import math
from pathlib import Path

import pytest

from graph_edge_host import build_edge, compare_receipts, edge_run
from pymybot.gain_graph import rotation_error
from pymybot.robot import Robot
from pymybot.world_spec import WorldSpecError, load_world_spec, parse_world_spec

pytest.importorskip("mujoco")

DEMO = Path(__file__).resolve().parents[1] / "demos" / "sim_polishing"
SQL = DEMO / "polishing.sql"
WORLD = DEMO / "polishing_world.toml"
PROGRAM = (DEMO / "polishing_run.mt").read_text(encoding="utf-8")


def _robot(flips=True):
    spec = load_world_spec(WORLD)
    if not flips:
        for device in spec.devices:
            if device.type == "quat_imu":
                device.params["flip_probability"] = 0.0
    return Robot.from_file(SQL, module_paths=[DEMO / "modules"], world_spec=spec)


def _run(backend, method, preset, flips=True, predict=True):
    with _robot(flips) as bot:
        result = bot.run(PROGRAM, base_dir=DEMO, backend=backend,
                         vars={"METHOD": method, "PRESET": preset, "PREDICT": str(int(predict))})
        snapshot = bot.sim.snapshot()
        assert snapshot["up_axis"] == "z" and snapshot["t"] == 10
        assert not snapshot["contact"]
        return result


def _angle(a, b):
    return math.degrees(math.hypot(*rotation_error(a, b)))


def _rms(values):
    return math.sqrt(sum(x*x for x in values) / len(values))


def test_wrist_requires_matching_axes_valid_calibration_and_atomic_commands():
    source = WORLD.read_text(encoding="utf-8")
    with pytest.raises(WorldSpecError, match="up_axis"):
        parse_world_spec(source.replace('up_axis = "z"', 'up_axis = "y"'))
    with pytest.raises(WorldSpecError, match="unit quaternion"):
        parse_world_spec(source.replace("[0, 1, 0, 0]", "[0, 2, 0, 0]"))
    import struct
    with _robot() as bot:
        rig = bot.sim
        assert rig.manual_clock
        assert tuple(rig.world._engine.model.opt.gravity) == (0, 0, -9.81)
        assert rig.world._engine.model.body("tool").mass[0] == pytest.approx(0.45)
        motor = rig.device("i2c", 0x15, path="sim://wrist")
        before = rig.world._engine.data.ctrl.tolist()
        for bad in (math.nan, math.inf, 3.01):
            assert not motor.i2c_write(0x15, struct.pack(">6d", 0, 0, 0, 0, bad, 0))
            assert rig.world._engine.data.ctrl.tolist() == before


# QSBG_AI trial 0, burst_cap2 / cascade / predict / flips in retained-trials.csv
# and weighted-trials.csv. All 501 poses and all 350 scheduled polishing loads.
@pytest.mark.parametrize("method,preset,angle,force", [
    ("aligned", "retained_half", 1.8008618152992593, 0.3136187809825608),
    ("markley", "retained_half", 1.8005191684743393, 0.3136054242989107),
    ("aligned", "maximin_4link", 2.1104598308522524, 0.3441504683038737),
    ("markley", "maximin_4link", 2.1099783327638644, 0.3440840449194841),
])
def test_polishing_against_trial_zero(method, preset, angle, force):
    run = _run("interpreter", method, preset)
    samples = [r for r in run if "truth" in r]
    frames = [r for r in run if "participants" in r]
    commands = [r for r in run if "q_pred" in r]
    assert len(samples) == len(commands) == 501
    assert len(frames) == 500
    assert all(r["all_participated"] and r["participants"] == 3 for r in frames)
    floor = 3/4096 if preset == "retained_half" else 0.06506609774
    assert min(r["min_weight"] for r in frames) >= floor - 1e-15
    assert max(r["age_ticks"] for r in commands) > 6  # burst loss, beyond maximum link latency
    loads = [r["load"] for r in samples if r["sample"]["phase"] == "polish"]
    assert len(loads) == 350 and min(loads) > 0.1
    errors = [_angle(r["truth"], r["sample"]["q_d"]) for r in samples]
    assert _rms(errors) == pytest.approx(angle, abs=1e-8, rel=0)
    assert _rms([f-12 for f in loads]) == pytest.approx(force, abs=1e-8, rel=0)

    clean = _run("interpreter", method, preset, flips=False)
    assert any(a["sample"]["obs"] != b["sample"]["obs"] for a, b in zip(run, clean) if "sample" in a)
    for key in ("truth", "q", "q_pred"):
        assert max(_angle(a[key], b[key]) for a, b in zip(run, clean, strict=True) if key in a) < 1e-8
    assert all(a["torque"] == b["torque"] for a, b in zip(run, clean) if "torque" in a)


def test_holding_delayed_measurements_loses_contact():
    held = _run("interpreter", "aligned", "retained_half", predict=False)
    assert any(r["load"] <= 0.1 for r in held if "sample" in r and r["sample"]["phase"] == "polish")
    assert any(r["saturated"] for r in held if "torque" in r and "q_pred" in r)


@pytest.fixture(scope="module")
def edge_binary(tmp_path_factory):
    return build_edge(tmp_path_factory.mktemp("polishing"), DEMO, PROGRAM, SQL)


@pytest.mark.parametrize("method,preset", [("aligned", "retained_half"), ("markley", "maximin_4link")])
def test_same_live_plant_interpreter_jit_and_edge(method, preset, edge_binary):
    reference = _run("interpreter", method, preset)
    compare_receipts(reference, _run("llvm", method, preset))
    compare_receipts(reference, edge_run(edge_binary, _robot(), "rig", method, preset))
