"""Rig assembly: one entry point, path-aware lookup, unchanged behaviour.

``docs/sim-world-spec.md`` P0 replaces the two hand-assembled rigs with a
single ``build_rig`` entry point. These tests pin the contract that keeps the
move behaviour-preserving: the same devices, the same addresses, and a lookup
that still resolves a rig assembled the old way.
"""
import pytest

from pymybot.hal import HALManager
from pymybot.sim import (PCA9685Sim, PoseSensor, SPIDER_NEUTRAL, ServoBank,
                         SimRig, SimWorld, build_rig, default_rig,
                         default_spider_rig)


def test_default_profile_keeps_the_historic_devices():
    rig = build_rig("default")
    assert isinstance(rig.device("i2c", 0x40), PoseSensor)
    assert isinstance(rig.device("i2c", 0x20), ServoBank)
    assert rig.world.joints == [0.0] * 4


def test_spider_profile_serves_the_spider_bus_and_the_generic_devices():
    rig = build_rig("spider")
    assert isinstance(rig.device("i2c", 0x40, path="sim://spider"), PCA9685Sim)
    assert isinstance(rig.device("i2c", 0x40), PoseSensor)
    assert isinstance(rig.device("i2c", 0x20), ServoBank)
    assert rig.world.joints == list(SPIDER_NEUTRAL)
    assert rig.world.targets == list(SPIDER_NEUTRAL)


def test_unknown_profile_is_rejected():
    with pytest.raises(ValueError, match="unknown simulation profile"):
        build_rig("quadruped")


def test_caller_supplied_world_is_used():
    world = SimWorld(joints=[1.0, 2.0], targets=[1.0, 2.0])
    rig = build_rig("spider", world=world)
    assert rig.world is world
    assert rig.world.joints == [1.0, 2.0]


def test_compatibility_aliases_match_the_profiles():
    assert isinstance(default_rig().device("i2c", 0x40), PoseSensor)
    assert isinstance(default_spider_rig().device("i2c", 0x40, path="sim://spider"), PCA9685Sim)


def test_bus_device_does_not_replace_the_shared_one():
    """A bus-bound device answers for its path only."""
    world = SimWorld()
    rig = SimRig(world)
    shared = PoseSensor(world, base=0x40)
    bus_only = PCA9685Sim(world)
    rig.attach("i2c", 0x40, shared)
    rig.attach_bus("i2c", "sim://spider", 0x40, bus_only)
    assert rig.device("i2c", 0x40, path="sim://spider") is bus_only
    assert rig.device("i2c", 0x40, path="sim://other") is shared
    assert rig.device("i2c", 0x40) is shared


def test_path_aware_lookup_prefers_the_bus_path():
    """Two buses may share an address once the device declares its path."""
    world = SimWorld()
    rig = SimRig(world)
    tagged = PoseSensor(world, base=0x40)
    plain = ServoBank(world)
    rig.attach("i2c", 0x40, tagged, path="sim://tagged")
    rig.attach("i2c", 0x40, plain)
    assert rig.device("i2c", 0x40, path="sim://tagged") is tagged
    assert rig.device("i2c", 0x40, path="sim://other") is plain
    assert rig.device("i2c", 0x40) is plain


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


def test_hal_still_resolves_an_unpathed_rig():
    """A rig assembled without paths keeps working on the address-only key."""
    hal = HALManager(sim=default_rig())
    handle = hal.call("i2c_open", "sim://imu")
    assert isinstance(handle, int) and handle >= 0
    before = hal.call("i2c_transfer", handle, 0x40, [], 4)
    hal.sim.world.x = 1.234
    after = hal.call("i2c_transfer", handle, 0x40, [], 4)
    assert before != after
