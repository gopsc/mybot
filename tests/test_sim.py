"""Headless tests for the P3 simulation backend (no Qt, no hardware)."""
import threading

import pytest

from pymybot.errors import DriverError
from pymybot.hal import HALManager
from pymybot.runtime import DriverRuntime
from pymybot.sim import PoseSensor, ServoBank, SimRig


def test_sim_i2c_sensor_reflects_world_pose():
    hal = HALManager()
    handle = hal.call("i2c_open", "sim://imu")
    assert isinstance(handle, int) and handle >= 0
    before = hal.call("i2c_transfer", handle, 0x40, [], 4)
    hal.sim.world.x = 1.234
    after = hal.call("i2c_transfer", handle, 0x40, [], 4)
    assert before != after
    assert len(before) == 4 and len(after) == 4


def test_sim_servo_write_sets_target_and_step_moves_joint():
    hal = HALManager()
    handle = hal.call("i2c_open", "sim://servo")
    # address 0x20 + [joint index, hi, lo] -> 10.0 degrees (value*10)
    result = hal.call("i2c_transfer", handle, 0x20, [0, 0x00, 0x64], 0)
    assert result == []
    assert hal.sim.world.targets[0] == 10.0
    hal.sim.world.step(1.0)  # 180 deg/s cap -> reaches the 10 deg target in one step
    assert hal.sim.world.joints[0] == 10.0


def test_sim_requires_explicit_path_not_physical():
    hal = HALManager()
    # HAL.call reports open failures as -1; an implicit physical path must not open.
    assert hal.call("i2c_open", "/dev/i2c-9999") == -1


def test_runtime_gate_treats_sim_as_non_physical(tmp_path):
    hal = HALManager()
    runtime = DriverRuntime([tmp_path], hal, threading.Event(), allow_hardware=False)
    # sim:// must be allowed without --allow-hardware
    handle = runtime._hal_values("i2c_open", "sim://imu")
    assert isinstance(handle, int) and handle >= 0
    # a real device path is still rejected without the hardware grant
    with pytest.raises(DriverError, match="allow-hardware"):
        runtime._hal_values("i2c_open", "/dev/i2c-1")


def test_default_rig_devices_and_snapshot():
    rig = SimRig()
    assert isinstance(PoseSensor(rig.world), PoseSensor)
    assert isinstance(ServoBank(rig.world), ServoBank)
    rig.world.x = 0.5
    snapshot = rig.world.snapshot()
    assert snapshot["pose"]["x"] == 0.5
    assert len(snapshot["joints"]) >= 4