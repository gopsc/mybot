"""Frozen simulation baseline: the behaviour P0 must not change.

``docs/sim-world-spec.md`` promises that the world-spec refactor keeps the
spider byte-for-byte identical. This module is that promise made executable:
it compares the current simulation against a captured fixture, so any change
to ``sim.py`` geometry, physics or device decoding has to be an explicit,
reviewed edit to the fixture rather than a silent drift.

Regenerate the fixture only when a behaviour change is intended::

    python -m pytest tests/test_sim_baseline.py -q
"""
import json
from pathlib import Path

from pymybot.sim import default_rig, default_spider_rig

BASELINE = Path(__file__).resolve().parent / "fixtures" / "sim_baseline.json"


def _baseline():
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def _canonical(value):
    """Canonical form for comparison: key order and tuple/list must not matter.

    ``snapshot()`` builds nested dicts in a meaningful order (a leg describes
    itself before its angles) and keeps the scene geometry as tuples, while the
    fixture is JSON. Compare the structure, not the serialised form.
    """
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def _matches(actual, expected):
    return _canonical(actual) == _canonical(expected)


def _write_servo(device, channel, angle):
    width = 0.5 + 2.0 * (angle / 180.0)
    offval = int(width * 4096 / 20.0)
    device.i2c_write(0x40, [0x06 + 4 * channel, 0, 0, offval & 0xFF, (offval >> 8) & 0x0F])


def test_spider_neutral_pose_matches_baseline():
    """The standing pose is the anchor every other snapshot is compared to."""
    rig = default_spider_rig()
    assert _matches(rig.world.snapshot(), _baseline()["spider_neutral"])


def test_spider_channel_decode_and_step_match_baseline():
    """PCA9685 frames decode to the same joint targets and the same physics."""
    expected = _baseline()
    rig = default_spider_rig()
    device = rig.device("i2c", 0x40, path="sim://spider")
    _write_servo(device, 11, 90)    # rb hip
    _write_servo(device, 12, 150)   # rb thigh
    _write_servo(device, 3, -45)    # gimbal yaw
    assert [round(value, 9) for value in rig.world.targets] == expected["spider_targets_after_writes"]
    assert [round(value, 9) for value in rig.world.joints] == expected["spider_joints_before_step"]
    rig.world.step(1.0)
    assert _matches(rig.world.snapshot(), expected["spider_after_step"])


def test_default_rig_snapshot_follows_the_world_pose():
    """The read-only pose sensor keeps reporting world state, not constants."""
    expected = _baseline()
    rig = default_rig()
    assert _matches(rig.world.snapshot(), expected["default_neutral"])
    rig.world.x = 1.234
    assert _matches(rig.world.snapshot(), expected["default_after_x"])
    sensor = rig.device("i2c", 0x40, path="sim://imu")
    assert list(sensor.i2c_read(0x40, 8)) == expected["default_pose_sensor_read"]


def test_default_rig_servo_bank_writes_joint_targets():
    """The generic servo bank still writes [index, hi, lo] into joint targets."""
    expected = _baseline()
    rig = default_rig()
    servo = rig.device("i2c", 0x20, path="sim://servo")
    servo.i2c_write(0x20, [2, 0x00, 0x64])
    assert [round(value, 9) for value in rig.world.targets] == expected["default_servo_bank_targets"]
