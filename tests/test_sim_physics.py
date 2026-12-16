"""Presentation-only simulation: joint actions never produce physical effects."""
import pytest

from pymybot.sim import SPIDER_NEUTRAL, MotionSim, SimWorld

DT = 1.0 / 120.0


def _world(targets=None, **kwargs):
    world = SimWorld(**kwargs)
    if targets is not None:
        world.targets = list(targets)
    return world


def _settle(world, seconds=2.0):
    for _ in range(int(seconds * 120)):
        world.step(DT)


def test_joint_actions_move_joints_but_not_the_body():
    world = _world()
    before = world.snapshot()["pose"]
    for _ in range(120):
        world.set_joint(0, 140.0)
        world.set_joint(1, 60.0)
        world.step(DT)
    assert world.joints[0] == pytest.approx(140.0, abs=0.5)
    assert world.joints[1] == pytest.approx(60.0, abs=1.0)
    snapshot = world.snapshot()
    assert snapshot["pose"] == before
    assert snapshot["velocity"] == {"x": 0.0, "y": 0.0, "z": 0.0}


def test_leg_sweep_never_pushes_or_turns_the_body():
    world = _world()
    start = (world.x, world.y, world.z, world.yaw)
    for _ in range(240):
        world.set_joint(0, 120.0)
        world.step(DT)
    assert (world.x, world.y, world.z, world.yaw) == start


def test_asymmetric_and_folded_legs_do_not_tilt_or_lower_the_body():
    targets = list(SPIDER_NEUTRAL)
    targets[1] = 60.0
    world = _world(targets)
    _settle(world)
    assert world.joints[1] == pytest.approx(60.0, abs=3.0)
    assert world.y == pytest.approx(0.12, abs=1e-9)
    assert world.roll == 0.0 and world.pitch == 0.0


def test_an_arbitrary_initial_velocity_is_cleared_without_a_driver_hold():
    world = _world(y=2.0)
    world.vx = 1.0
    world.vy = -1.0
    world.step(0.05)
    assert (world.x, world.y, world.z, world.yaw) == (0.0, 2.0, 0.0, 0.0)
    assert (world.vx, world.vy, world.vz) == (0.0, 0.0, 0.0)


def test_motion_driver_moves_and_turns_the_body_until_cleared():
    world = _world()
    motion = MotionSim(world, base=0x30, max_speed=2.0, max_yaw_rate=90.0,
                       step_distance=0.0)

    def word(value):
        raw = int(round(value * 100.0)) & 0xFFFF
        return [raw >> 8, raw & 0xFF]

    motion.i2c_write(0x30, [0x31, *word(0.5)])
    for _ in range(60):
        world.step(1 / 60)
    assert world.x == pytest.approx(0.5, abs=0.02)
    assert world.z == pytest.approx(0.0, abs=1e-9)
    # Writing a joint target while moving must not add any gait contribution.
    world.set_joint(0, 140.0)
    for _ in range(60):
        world.step(1 / 60)
    assert world.x == pytest.approx(1.0, abs=0.03)
    assert world.z == pytest.approx(0.0, abs=1e-9)
    motion.i2c_write(0x30, [0x31, *word(0)])
    for _ in range(30):
        world.step(1 / 60)
    assert world.vx == 0.0 and world.x == pytest.approx(1.0, abs=0.03)

    motion.i2c_write(0x30, [0x35, *word(90.0)])
    for _ in range(30):
        world.step(1 / 60)
    assert world.yaw == pytest.approx(0.785398, abs=0.02)


def test_height_register_sets_body_clearance_without_physics():
    world = _world()
    motion = MotionSim(world, base=0x30)
    raw = int(round(0.25 * 100.0))
    motion.i2c_write(0x30, [0x37, raw >> 8, raw & 0xFF])
    assert world.y == pytest.approx(world.shape.physics.ground_height + 0.25, abs=1e-6)
    for _ in range(60):
        world.step(1 / 60)
    assert world.y == pytest.approx(world.shape.physics.ground_height + 0.25, abs=1e-6)


def test_physics_is_deterministic():
    first, second = _world(), _world()
    for world in (first, second):
        world.targets[0] = 110.0
        _settle(world, 1.0)
    assert first.snapshot() == second.snapshot()
    snapshot = first.snapshot()
    assert {"roll", "pitch"} <= set(snapshot["pose"])
    assert "velocity" in snapshot and "contact" in snapshot
