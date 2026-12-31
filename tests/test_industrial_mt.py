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
    ("cnc", "mill", "spin", "feed")])
def test_no_partial_writes(cell, device, first, bad):
    folder = BASE / cell
    with Robot.from_file(folder / "robot.sql", module_paths=[folder / "modules"]) as bot:
        variable = bot.registry.require(device)
        d = variable.runtime.driver.data
        for illegal in (1001, "nan", "inf", "-inf"):
            with pytest.raises(DriverError):
                variable.play({first: .1, bad: illegal, "ms": 20})
            assert not d.ctrl.any() and d.time == 0


def test_comparison_rejects_type_order_and_magnitude_changes():
    for other in ([True, 2], [2, 1], [1, 2.00000001], [1], [1, float("nan")]):
        with pytest.raises(AssertionError):
            compare([1, 2], other)
