"""End-to-end planar graph demo, admission failures and reusable native driver wiring."""
import math
from pathlib import Path

import pytest

from graph_edge_host import build_edge, compare_receipts, edge_run
from pymybot.compiler.sema import check_matrices
from pymybot.errors import DriverNotReady, ScriptError
from pymybot.matrix import parse_matrices
from pymybot.robot import Robot
from pymybot.sql import load_structure
from pymybot.world_spec import WorldSpecError, load_world_spec, parse_world_spec


DEMOS = Path(__file__).resolve().parents[1] / "demos"
DEMO = DEMOS / "sim_formation"
WORLD = DEMO / "formation_world.toml"
SQL = DEMO / "formation.sql"
PROGRAM = (DEMO / "formation_run.mt").read_text(encoding="utf-8")
DRIVERS = DEMOS / "graph_drivers"


def _formation(backend):
    bot = Robot.from_file(SQL, module_paths=[DEMO / "modules"], world_spec=load_world_spec(WORLD))
    with bot:
        assert bot.sim.manual_clock
        result = bot.run(PROGRAM, base_dir=DEMO, backend=backend)
        snapshot = bot.sim.snapshot()
        assert snapshot["t"] == 5 and set(snapshot["instance_world_poses"]) == {"east", "northwest", "southwest"}
        return result


def test_three_independent_robots_surround_target():
    receipts = _formation("interpreter")
    controls = [r for r in receipts if "formation_err" in r]
    assert len(controls) == 300
    assert all(math.hypot(c["vx"], c["vy"]) <= 0.4 + 1e-12 and abs(c["yaw_rate"]) <= 1.5 for c in controls)
    assert max(r["formation_err"] for r in controls[:3]) > 0.4
    assert max(r["formation_err"] for r in controls[-3:]) < 0.004
    frames = [r for r in receipts if "partitions" in r]
    assert len(frames) == 100
    assert all(len(set(r["partitions"])) == 3 and r["all_participated"] for r in frames)
    final = receipts[-1]["sample"]["poses"]
    for i, (x, y, heading) in enumerate(final):
        assert math.hypot(x, y) == pytest.approx(0.6, abs=0.004)
        assert abs(math.remainder(math.atan2(y, x) - heading, math.tau)) < 0.01
        assert math.dist([x, y], final[i-1][:2]) == pytest.approx(0.6*math.sqrt(3), abs=0.007)


def test_formation_jit_matches_interpreter():
    pytest.importorskip("llvmlite.binding")
    assert _formation("llvm") == _formation("interpreter")


def test_formation_standalone_c11_live_replay(tmp_path):
    exe = build_edge(tmp_path, DEMO, PROGRAM, SQL)
    robot = Robot.from_file(SQL, module_paths=[DEMO / "modules"], world_spec=load_world_spec(WORLD))
    compare_receipts(_formation("interpreter"), edge_run(exe, robot, "fleet"))


def test_reject_unbalanced_and_periodic_formation_before_activation():
    tables = load_structure(SQL.read_text(encoding="utf-8"))
    check_matrices(parse_matrices(PROGRAM), tables)
    bad_gain = PROGRAM.replace('"weight":1', '"weight":1,"gain":[1,0]', 1)
    with pytest.raises(ScriptError, match="Unbalanced"):
        check_matrices(parse_matrices(bad_gain), tables)
    periodic = PROGRAM.replace('"self_weight":0.5', '"step":1')
    with pytest.raises(ScriptError, match="[Pp]eriodic"):
        check_matrices(parse_matrices(periodic), tables)


def test_require_known_actor_on_shared_bus():
    text = WORLD.read_text(encoding="utf-8").replace('instance = "east"', 'instance = "ghost"', 1)
    with pytest.raises(WorldSpecError, match="ghost"):
        parse_world_spec(text, model_resolver=lambda path: (DEMO / path).read_text(encoding="utf-8"))


def test_native_graph_driver_controller_and_daemon():
    sql = (DRIVERS / "formation.sql").read_text(encoding="utf-8") + """
    CREATE TABLE Daemon (name String, target String, interval Number);
    INSERT INTO Daemon (name, target, interval) VALUES ('worker', 'fuse', 10);
    """
    with Robot(sql, module_paths=[DRIVERS]) as bot:
        sample = bot.registry.require("worker").wait_for_sample(timeout=3)
        assert sample["last"]["vx"] == 0.4
        assert bot.registry.require("fuse").read()["participants"] == 2
        assert bot.registry.require("target").read()["saturated"]


def test_native_graph_driver_trigger_and_reference():
    sql = """
    CREATE TABLE GainGraph (name String, spec String, obs String);
    INSERT INTO GainGraph (name, spec, obs) VALUES
    ('fuse', '{"algebra":"complex","root":"r","nodes":[{"id":"r","phase_rad":0,"self_weight":1}],"edges":[]}', '[[0.25,0]]');

    CREATE TABLE GraphControl (name String, spec String, pose String, inputs String, trigger String, source String);
    INSERT INTO GraphControl (name, spec, pose, inputs, trigger, source) VALUES
    ('readback', '{"mode":"planar_formation","dt":0.02,"max_age_ticks":1,"kp_pos":2,"kp_yaw":1,"max_speed":1,"max_yaw_rate":1}',
      '[0,0,0]', '-', '-', '$fuse');
    INSERT INTO GraphControl (name, spec, pose, inputs, trigger, source) VALUES
    ('refresh', '-', '-', '{"states":"fuse.states"}', 'fuse', 'unused');
    """
    with Robot(sql, module_paths=[DRIVERS]) as bot:
        with pytest.raises(DriverNotReady):
            bot.registry.require("fuse").read()
        assert bot.registry.require("refresh").play({})["vx"] == 0.5
        assert bot.registry.require("readback").play({})["vx"] == 0.5
