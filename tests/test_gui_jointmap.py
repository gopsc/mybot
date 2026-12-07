"""Qt-free tests for the sampled-variable → 3D joint mapping."""
from pymybot.gui.jointmap import LEG_COUNT, joint_angles, leg_angles, servo_degrees


def test_servo_degrees_centres_clips_and_handles_bad_values():
    assert servo_degrees(0) == -90.0
    assert servo_degrees(1023) == 90.0
    assert servo_degrees(511.5) == 0.0
    assert servo_degrees(99999) == 90.0     # clamped to the register ceiling
    assert servo_degrees(-5) == -90.0       # clamped to the register floor
    assert servo_degrees(None) == 0.0
    assert servo_degrees("nan") == 0.0
    assert servo_degrees(1000, maximum=1000, span=180) == 90.0


def test_joint_angles_keeps_order_and_clamps():
    out = joint_angles({"a": 100, "b": None, "c": "x"}, ["a", "b", "c", "d"], limit=60)
    assert out == [60.0, 0.0, 0.0, 0.0]


def test_leg_angles_maps_registers_to_bounded_degrees():
    out = leg_angles({"s1": 0, "s2": 1023}, ["s1", "s2"], limit=60)
    assert out == [-60.0, 60.0]
    assert LEG_COUNT == 4