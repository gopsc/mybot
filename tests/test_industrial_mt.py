"""Industrial replay, native backend parity, atomicity and fault confinement."""
import pytest

from pymybot.errors import DriverError, ScriptError
from pymybot.robot import Robot

pytest.importorskip("mujoco")
pytest.importorskip("llvmlite.binding")

from demos.industrial_mt.verify_industrial_suite import BASE, cases, compare, replay


@pytest.mark.parametrize("cell,name", list(cases()))
def test_industrial_program(cell, name):
    reference = replay(cell, name, "interpreter")
    compare(reference, replay(cell, name, "llvm"))
    if cell == "inspection":
        assert len(reference["echo"]) >= 6


@pytest.mark.parametrize("cell,name,fragment,live,bypass,reason", [
    ("fleet", "dock", "_formation.mt", "$(goals)", "$(frozen)", "fleet graph target"),
    ("finishing", "deburr", "_cycle.mt", "$(link.q)", "$(sample.obs[0])", "delivered fusion"),
    ("lift", "recovery", "_cycle.mt", "syncGain 0.35;", "syncGain 0;", "lift graph feedback mismatch"),
    ("gimbal", "nominal", "_inspect.mt", "$(drive.q)", "$(sample.obs[0])", "gimbal controller bypassed"),
])
def test_graph_result_must_reach_the_actuator(cell, name, fragment, live, bypass, reason):
    # Keep the graph call and trace intact. A plausible trajectory alone can
    # hide an open-loop target or a controller using just one uncalibrated IMU.
    folder = BASE / cell
    program = (folder / f"{name}.mt").read_text(encoding="utf-8")
    cycle = (folder / fragment).read_text(encoding="utf-8")
    if cell == "fleet":
        cycle = "@Struct(frozen)\n[[1,0],[-0.5,0.8660254037844386],[-0.5,-0.8660254037844386]]\n@\n" + cycle
    include = f"@Include\npath;\n{fragment};\n@"
    assert program.count(include) == cycle.count(live) == 1
    source = program.replace(include, cycle.replace(live, bypass))
    with pytest.raises(AssertionError, match=reason):
        replay(cell, name, "interpreter", source=source)

    # With the same disturbances, disabling feedback changes the outcome of
    # these two jobs. Inspect the JIT run outside the normal acceptance checks.
    if cell in ("lift", "gimbal"):
        with Robot.from_file(folder / "robot.sql", module_paths=[folder / "modules"]) as bot:
            receipts = bot.run(source, base_dir=folder, backend="llvm")
            if cell == "lift":
                assert receipts[-1]["tag"] == 99
                assert .0023 < receipts[-2]["sample"]["skew"] < .003
                assert .03 < receipts[-1]["deck"][0] - receipts[1]["deck"][0] < .04
            else:
                readings = [r["sample"] for r in receipts if "sample" in r]
                assert readings[-1]["miss_mm"] > 20
                assert not bot.registry.require("head").runtime.driver.frames


@pytest.mark.parametrize("backend", ["interpreter", "llvm"])
def test_parallel_fault_discards_overlay_and_preserves_prior_physics(backend):
    folder = BASE / "conveyor"
    with Robot.from_file(folder / "robot.sql", module_paths=[folder / "modules"]) as bot:
        with pytest.raises(ScriptError, match="division by zero"):
            bot.run("""@Parallel
@Action
line.tag line.ms line.f;
1 50 $scratch=tag;
2 50 -;
3 50 -;
@
@Action
logbook.sample logbook.c;
0 $divisor=sample;
@Action
line.ms logbook.sample;
75 $(1/divisor);
@
@
@""", backend=backend)
        # The failing row never dispatched its first device. The two earlier
        # steps happened, and the suspended third row never ran.
        assert bot.registry.require("line").runtime.driver.data.time == pytest.approx(.1)
        assert bot.registry.require("logbook").runtime.driver.count == 1
        assert bot.registry.get("scratch") is None and bot.registry.get("divisor") is None
        assert bot.run("@Action line.ms; 50; @", backend=backend)[0]["t"] == .15


@pytest.mark.parametrize("cell,device,first,bad", [
    ("conveyor", "line", "speed", "ram"), ("weld", "press", "index", "down"),
    ("cnc", "mill", "spin", "feed"), ("lift", "jacks", "a", "d")])
def test_no_partial_writes(cell, device, first, bad):
    folder = BASE / cell
    with Robot.from_file(folder / "robot.sql", module_paths=[folder / "modules"]) as bot:
        variable = bot.registry.require(device)
        d = variable.runtime.driver.data
        for illegal in (1001, "nan", "inf", "-inf"):
            with pytest.raises(DriverError):
                variable.play({first: .1, bad: illegal, "ms": 20})
            assert not d.ctrl.any() and d.time == 0


def test_camera_rejects_mixed_writes_and_invalid_torque_before_exposure():
    folder = BASE / "gimbal"
    with Robot.from_file(folder / "robot.sql", module_paths=[folder / "modules"]) as bot:
        head = bot.registry.require("head")
        driver = head.runtime.driver
        for command in ({"shutter": 1, "torque": "[0,0,0]", "disturbance": 0},
                        {"torque": "[0.1,0,1]", "disturbance": 0},
                        {"torque": "[0.1,0,0]", "disturbance": 1}):
            with pytest.raises(DriverError):
                head.play(command)
            assert not driver.open and not driver.data.ctrl.any() and driver.data.time == 0


def test_comparison_rejects_type_order_and_magnitude_changes():
    for other in ([True, 2], [2, 1], [1, 2.00000001], [1], [1, float("nan")]):
        with pytest.raises(AssertionError):
            compare([1, 2], other)
