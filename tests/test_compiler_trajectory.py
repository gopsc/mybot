"""The batched host preserves driver replacement, abort prefixes and scheduler yields."""
import pytest

from pymybot.actions import ActionRunner
from pymybot.compiler.backend import prepare
from pymybot.compiler.runtime_abi import _Host
from pymybot.errors import BudgetExceeded, ScriptError
from pymybot.hardware import Budget, Registry
from pymybot.matrix import parse_matrices


pytest.importorskip("llvmlite.binding")


@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("second_column", [False, True])
def test_fused_table_observes_driver_replacement(parallel, second_column):
    original = {"x": 1.0}
    head = "sensor.x motor.y" if second_column else "sensor.x"
    rows = "".join(("1 2;" if second_column else "1;") for _ in range(19))
    src = f"@Action\n{head};\n{rows}\n@\n"
    if parallel:
        src = "@Parallel\n" + src + "@Action\nmotor.y; 8;9;\n@\n@"
    artifact = prepare(src, {}, cache_dir=False)
    def run(native):
        registry, trace = Registry(), []
        class Device:
            kind = "test"
            def __init__(self, name, generation=0):
                self.name, self.generation = name, generation
            def play(self, params):
                trace.append((self.name, self.generation, params))
                if self.name == "sensor" and not self.generation:
                    for name in ("sensor", "motor"):
                        registry.remove(name)
                        registry.add(Device(name, 1))
                return {"generation": self.generation, "params": params}
        for name in ("sensor", "motor"):
            registry.add(Device(name))
        runner = ActionRunner(registry, Budget())
        output = artifact.run(runner) if native else runner.run(parse_matrices(src))
        return output, trace
    interpreted = run(False)
    assert interpreted[1][0][2] == original
    assert run(True) == interpreted


@pytest.mark.parametrize("failure", ["output", "stop", "driver"])
def test_table_records_failing_index(monkeypatch, failure):
    src = "@Action\nprobe.x;\n" + "".join(f"{i};" for i in range(1, 21)) + "\n@"
    a = prepare(src, {}, cache_dir=False)
    trace, progress = [], []
    registry = Registry()
    budget = Budget()
    class Sensor:
        name = "probe"
        kind = "test"
        def play(self, params):
            trace.append(params["x"])
            if len(trace) == 3:
                if failure == "driver":
                    return {"result": "ERR"}
                if failure == "stop":
                    budget.stop_event.set()
            return {"x": 1}
    registry.add(Sensor())
    enter_table = _Host.numeric_table
    def observed(self, f, *args):
        try:
            return enter_table(self, f, *args)
        finally:
            progress.append(f.frame.row)
    monkeypatch.setattr(_Host, "numeric_table", observed)
    if failure == "output":
        monkeypatch.setattr("pymybot.actions.MAX_OUTPUTS", 2)
    with pytest.raises(BudgetExceeded if failure == "stop" else ScriptError):
        a.run(ActionRunner(registry, budget))
    assert trace == [1.0, 2.0, 3.0]
    assert progress == [2]
