"""Headless tests for the P3 simulation backend (no Qt, no hardware)."""
import threading

import pytest

from pymybot.errors import DriverError
from pymybot.hal import HALManager
from pymybot.runtime import DriverRuntime
from pymybot.sim import (PCA9685Sim, PoseSensor, ServoBank, SimRig,
                         SPIDER_CHANNELS, default_spider_rig, spider_joint_args)


def test_sim_i2c_sensor_reflects_world_pose():
    hal = HALManager()
    handle = hal.call("i2c_open", "sim://imu")
    assert isinstance(handle, int) and handle >= 0
    before = hal.call("i2c_transfer", handle, 0x40, [], 4)
    hal.sim.world.x = 1.234
    after = hal.call("i2c_transfer", handle, 0x40, [], 4)
    assert before != after
    assert len(before) == 4 and len(after) == 4


def test_per_joint_rate_overrides_the_world_default():
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import parse_world_spec

    spec = parse_world_spec('''
        spec_version = 1
        name = "rates"
        [physics]
        max_rate = 180.0
        [[joints]]
        id = "slow"
        index = 0
        neutral = 0.0
        role = "aux"
        max_rate = 30.0
        [[joints]]
        id = "default"
        index = 1
        neutral = 0.0
        role = "aux"
        [[joints]]
        id = "frozen"
        index = 2
        neutral = 0.0
        role = "aux"
        max_rate = 0.0
    ''')
    world = build_rig_from_spec(spec).world
    for index in range(3):
        world.set_joint(index, 90)
    world.step(0.1)
    assert world.joints[0] == pytest.approx(3.0)
    assert world.joints[1] == pytest.approx(18.0)
    assert world.joints[2] == pytest.approx(0.0)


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


def _write_servo(device, channel, angle):
    width = 0.5 + 2.0 * (angle / 180.0)
    offval = int(width * 4096 / 20.0)
    device.i2c_write(0x40, [0x06 + 4 * channel, 0, 0, offval & 0xFF, (offval >> 8) & 0x0F])


def test_pca9685_decodes_leg_and_gimbal_channels():
    rig = default_spider_rig()
    device = rig.device("i2c", 0x40, path="sim://spider")
    assert isinstance(device, PCA9685Sim)
    _write_servo(device, 11, 90)    # rb hip      -> joint 0
    _write_servo(device, 3, -45)    # gimbal yaw  -> joint 12
    assert abs(rig.world.targets[0] - 90) <= 1
    assert abs(rig.world.targets[12] - (-45)) <= 1
    rig.world.step(1.0)
    assert abs(rig.world.joints[0] - 90) <= 1


def test_pca9685_register_read_and_on_write_leave_targets_alone():
    from pymybot.sim import build_rig

    rig = build_rig("spider")
    hal = HALManager(sim=rig)
    bus = hal.call("i2c_open", "sim://spider")
    before = rig.world.targets[:]
    register = 0x06 + 4 * 11
    hal.call("i2c_transfer", bus, 0x40, [register], 4)
    assert rig.world.targets == before
    hal.call("i2c_transfer", bus, 0x40, [register, 0, 0], 0)
    assert rig.world.targets == before
    hal.close()


def test_spider_channel_map_is_complete():
    assert sorted(SPIDER_CHANNELS) == sorted([11, 12, 13, 8, 9, 10, 6, 5, 4, 14, 15, 7, 3, 2])
    assert sorted(SPIDER_CHANNELS.values()) == list(range(14))


def test_spider_joint_args_maps_four_legs_and_gimbal():
    args = spider_joint_args(list(range(14)))
    hip, thigh, claw, yaw, pitch = args
    assert hip == [0, 9, 3, 6]
    assert thigh == [1, 10, 4, 7]
    assert claw == [2, 11, 5, 8]
    assert (yaw, pitch) == (12, 13)
    assert spider_joint_args([0.0] * 13) is None


def test_sim_subscribe_streams_world_snapshots():
    import asyncio
    import json

    from pymybot import serve

    class Out:
        def __init__(self):
            self.lines = asyncio.Queue()

        def write(self, text):
            self.lines.put_nowait(text)

        def flush(self):
            pass

    async def scenario():
        out = Out()
        server = serve.Server(out, threading.Event())
        started = await server.m_sim_subscribe(1, serve.Params({"intervalMs": 16}), threading.Event())
        assert started["ok"] is True
        first = json.loads(await asyncio.wait_for(out.lines.get(), 2))
        world = server.sim_rig().world
        assert world.t == 0  # a subscriber cannot start the preview clock
        world.set_joint(0, 110)
        world.step(0.1)  # explicit manual step for this otherwise idle preview
        second = json.loads(await asyncio.wait_for(out.lines.get(), 2))
        task = server._sim_task
        await server.m_sim_unsubscribe(2, serve.Params({}), threading.Event())
        try:
            await asyncio.wait_for(task, 1)
        except asyncio.CancelledError:
            pass
        assert task.done()
        return first, second

    first, second = asyncio.run(scenario())
    assert first["method"] == "sim.state"
    assert second["params"]["t"] > first["params"]["t"]
    assert len(second["params"]["joints"]) == 14


def test_sim_subscribe_compact_omits_static_scene_until_revision_changes():
    import asyncio
    import json

    from pymybot import serve
    from pymybot.sim import build_rig

    class Out:
        def __init__(self):
            self.lines = asyncio.Queue()

        def write(self, text):
            self.lines.put_nowait(text)

        def flush(self):
            pass

    async def scenario():
        out = Out()
        server = serve.Server(out, threading.Event())
        cancel = threading.Event()
        started = await server.m_sim_subscribe(1, serve.Params({}), cancel)
        assert started["intervalMs"] == 33
        await server.m_sim_unsubscribe(1, serve.Params({}), cancel)
        started = await server.m_sim_subscribe(2, serve.Params({"intervalMs": 16, "compact": True}), cancel)
        assert started["intervalMs"] == 16
        first = json.loads(await asyncio.wait_for(out.lines.get(), 2))["params"]
        assert "scene" in first
        world = server.sim_rig().world
        world.set_joint(0, 110)
        world.step(0.1)
        second = json.loads(await asyncio.wait_for(out.lines.get(), 2))["params"]
        assert "scene" not in second
        assert second["scene_revision"] == first["scene_revision"]
        # A new rig bumps the revision and must resend the full scene once.
        server.preview_rig = build_rig("default")
        third = json.loads(await asyncio.wait_for(out.lines.get(), 2))["params"]
        assert "scene" in third
        assert third["scene_revision"] > second["scene_revision"]
        task = server._sim_task
        await server.m_sim_unsubscribe(3, serve.Params({}), cancel)
        try:
            await asyncio.wait_for(task, 1)
        except asyncio.CancelledError:
            pass
        assert task.done()
        return first, second, third

    first, second, third = asyncio.run(scenario())
    assert first["joints"][0] != second["joints"][0]
    assert "scene" not in second