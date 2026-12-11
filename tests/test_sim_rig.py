"""Rig assembly: one entry point, strict bus binding, unchanged behaviour.

``docs/sim-world-spec.md`` P0 replaces the two hand-assembled rigs with a
single ``build_rig`` entry point. These tests pin the contract that keeps the
move behaviour-preserving: the same devices, the same addresses, and a lookup
that still resolves a rig assembled the old way.
"""
import pytest

from pymybot.hal import HALManager
from pymybot.sim import (PCA9685Sim, PoseSensor, ServoBank, _driven,
                         SimRig, SimWorld, build_rig, default_rig,
                         default_spider_rig)


def test_default_profile_binds_each_device_to_its_bus():
    rig = build_rig("default")
    assert isinstance(rig.device("i2c", 0x40, path="sim://imu"), PoseSensor)
    assert isinstance(rig.device("i2c", 0x20, path="sim://servo"), ServoBank)
    assert rig.world.joints == [0.0] * 4


def test_spider_profile_binds_each_device_to_its_bus():
    rig = build_rig("spider")
    assert isinstance(rig.device("i2c", 0x40, path="sim://spider"), PCA9685Sim)
    assert isinstance(rig.device("i2c", 0x40, path="sim://imu"), PoseSensor)
    assert isinstance(rig.device("i2c", 0x20, path="sim://servo"), ServoBank)
    # The robot starts at its neutrals, which the driver reports after applying
    # the mechanical offset, the limit and any mount reversal.
    assert rig.world.joints == [_driven(j.neutral, j) for j in rig.world.shape.joints]
    assert rig.world.targets == rig.world.joints


def test_the_same_address_may_serve_two_buses():
    """0x40 is a PCA9685 on the spider bus and a pose sensor on the imu bus."""
    rig = build_rig("spider")
    assert rig.device("i2c", 0x40, path="sim://spider") is not rig.device("i2c", 0x40, path="sim://imu")


def test_unknown_profile_is_rejected():
    with pytest.raises(ValueError, match="unknown simulation profile"):
        build_rig("quadruped")


def test_caller_supplied_world_is_used():
    world = SimWorld(joints=[1.0, 2.0], targets=[1.0, 2.0])
    rig = build_rig("spider", world=world)
    assert rig.world is world
    assert rig.world.joints == [1.0, 2.0]


def test_compatibility_aliases_match_the_profiles():
    assert isinstance(default_rig().device("i2c", 0x40, path="sim://imu"), PoseSensor)
    assert isinstance(default_spider_rig().device("i2c", 0x40, path="sim://spider"), PCA9685Sim)


def test_a_bus_bound_device_is_invisible_on_other_buses():
    """Strict binding: a device only answers on the bus it was attached to."""
    world = SimWorld()
    rig = SimRig(world)
    sensor = PoseSensor(world, base=0x40)
    rig.attach_bus("i2c", "sim://imu", 0x40, sensor)
    assert rig.device("i2c", 0x40, path="sim://imu") is sensor
    assert rig.device("i2c", 0x40, path="sim://other") is None
    assert rig.device("i2c", 0x40) is None


def test_a_shared_device_still_answers_on_every_bus():
    """A rig assembled with the generic attach keeps its historic behaviour."""
    world = SimWorld()
    rig = SimRig(world)
    shared = ServoBank(world)
    rig.attach("i2c", 0x20, shared)
    assert rig.device("i2c", 0x20, path="sim://imu") is shared
    assert rig.device("i2c", 0x20) is shared


def test_bus_device_does_not_replace_the_shared_one():
    world = SimWorld()
    rig = SimRig(world)
    shared = PoseSensor(world, base=0x40)
    bus_only = PCA9685Sim(world)
    rig.attach("i2c", 0x40, shared)
    rig.attach_bus("i2c", "sim://spider", 0x40, bus_only)
    assert rig.device("i2c", 0x40, path="sim://spider") is bus_only
    assert rig.device("i2c", 0x40, path="sim://other") is shared
    assert rig.device("i2c", 0x40) is shared


def test_devices_lists_what_the_rig_carries():
    rig = build_rig("spider")
    rows = rig.devices()
    assert ("i2c", "sim://spider", 0x40, "PCA9685Sim") in rows
    assert ("i2c", "sim://imu", 0x40, "PoseSensor") in rows
    assert ("i2c", "sim://servo", 0x20, "ServoBank") in rows
    assert len(rows) == 3


def test_hal_resolves_the_spider_profile_by_bus_path():
    """Opening sim://spider reaches the PCA9685 and drives a joint."""
    hal = HALManager(sim=build_rig("spider"))
    handle = hal.call("i2c_open", "sim://spider")
    assert isinstance(handle, int) and handle >= 0
    width = 0.5 + 2.0 * (90.0 / 180.0)
    offval = int(width * 4096 / 20.0)
    hal.call("i2c_transfer", handle, 0x40,
             [0x06 + 4 * 11, 0, 0, offval & 0xFF, (offval >> 8) & 0x0F], 0)
    assert abs(hal.sim.world.targets[0] - 90.0) <= 1


def test_default_hal_rig_drives_the_spider_bus():
    """Q2: the CLI path reaches the PCA9685 without injecting a rig.

    The HAL used to build a rig whose 0x40 was a read-only pose sensor, so a
    command-line run reported OK while nothing moved. The default rig now
    serves the spider bus as well.
    """
    hal = HALManager()
    handle = hal.call("i2c_open", "sim://spider")
    assert isinstance(handle, int) and handle >= 0
    width = 0.5 + 2.0 * (90.0 / 180.0)
    offval = int(width * 4096 / 20.0)
    hal.call("i2c_transfer", handle, 0x40,
             [0x06 + 4 * 11, 0, 0, offval & 0xFF, (offval >> 8) & 0x0F], 0)
    assert abs(hal.sim.world.targets[0] - 90.0) <= 1


def test_default_hal_rig_keeps_the_generic_devices_for_other_buses():
    """A bus that is not the spider bus still reaches the generic devices."""
    hal = HALManager()
    handle = hal.call("i2c_open", "sim://imu")
    assert isinstance(handle, int) and handle >= 0
    before = hal.call("i2c_transfer", handle, 0x40, [], 4)
    hal.sim.world.x = 1.234
    after = hal.call("i2c_transfer", handle, 0x40, [], 4)
    assert before != after
    servo = hal.call("i2c_open", "sim://servo")
    assert isinstance(servo, int) and servo >= 0
    hal.call("i2c_transfer", servo, 0x20, [1, 0x00, 0x64], 0)
    assert abs(hal.sim.world.targets[1] - 10.0) <= 0.001


def test_an_unbound_bus_gets_no_device():
    """A bus the rig does not carry fails the transfer instead of guessing."""
    hal = HALManager()
    handle = hal.call("i2c_open", "sim://other")
    assert isinstance(handle, int) and handle >= 0
    assert hal.call("i2c_transfer", handle, 0x40, [], 4) is None
    message = str(hal.call("last_error"))
    assert "not attached" in message
    assert "sim://other" in message


def test_hal_still_resolves_an_injected_rig():
    """An operator-built rig keeps resolving on the address-only key."""
    world = SimWorld()
    rig = SimRig(world)
    rig.attach("i2c", 0x40, ServoBank(world))
    hal = HALManager(sim=rig)
    handle = hal.call("i2c_open", "sim://anything")
    assert isinstance(handle, int) and handle >= 0
    hal.call("i2c_transfer", handle, 0x40, [0, 0x00, 0x64], 0)
    assert abs(hal.sim.world.targets[0] - 10.0) <= 0.001
