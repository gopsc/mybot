"""P3.4b: lightweight body physics on top of the kinematic joints."""
from pymybot.sim import SPIDER_NEUTRAL, SimWorld


def _world(targets=None):
    """A spider world at rest, with optional targets.

    Left to its own devices the world starts from its neutrals, which is where a
    robot waits before an action. Setting ``targets`` moves individual joints.
    """
    world = SimWorld()
    if targets is not None:
        world.targets = list(targets)
    return world


def _settle(world, seconds=2.0):
    for _ in range(int(seconds * 120)):
        world.step(1.0 / 120.0)


def test_neutral_legs_hold_standing_height():
    world = _world()
    _settle(world)
    assert world.contact is True
    assert abs(world.y - 0.12) < 0.004
    assert abs(world.roll) < 0.01 and abs(world.pitch) < 0.01


def test_planted_feet_push_the_body():
    """Ground friction: a planted foot locks, so the leg sweep moves the body."""
    world = _world()
    _settle(world, 0.5)
    start = (world.x, world.z)
    for _ in range(120):
        world.set_joint(0, 120.0)          # sweep one hip by 30 degrees
        world.step(1.0 / 120.0)
    assert abs(world.x - start[0]) + abs(world.z - start[1]) > 0.003


def test_airborne_leg_motion_cannot_push_or_turn_the_body():
    world = SimWorld(y=2.0)
    world.set_joint(0, 45)
    world.step(0.05)
    assert world.contact is False
    assert world.joints[0] < 90
    assert (world.x, world.z, world.yaw) == (0, 0, 0)


def test_lifted_leg_does_not_push_the_body():
    """A folded thigh puts that foot off the ground; its sweep must not push."""
    targets = list(SPIDER_NEUTRAL)
    targets[1] = 30.0                      # right-back thigh folded
    world = _world(targets)
    _settle(world, 0.5)
    start = (world.x, world.z)
    for _ in range(120):
        world.set_joint(0, 140.0)
        world.step(1.0 / 120.0)
    assert world.x == start[0] and world.z == start[1]


def test_folded_legs_lower_the_body():
    world = _world([0.0] * 14)
    _settle(world, 3.0)
    assert world.y < 0.09
    assert world.contact is True


def test_asymmetric_legs_create_roll():
    targets = list(SPIDER_NEUTRAL)
    targets[1] = 60.0   # right-back thigh folded -> that side rides lower
    world = _world(targets)
    _settle(world, 2.0)
    assert abs(world.roll) > 0.01


def test_horizontal_velocity_decays_with_friction():
    world = _world()
    world.vx = 1.0
    _settle(world, 2.0)
    assert world.x > 0.1
    assert abs(world.vx) < 0.05


def test_physics_is_deterministic():
    first, second = _world(), _world()
    for world in (first, second):
        world.targets[0] = 110.0
        _settle(world, 1.0)
    assert first.snapshot() == second.snapshot()
    snapshot = first.snapshot()
    assert {"roll", "pitch"} <= set(snapshot["pose"])
    assert "velocity" in snapshot and "contact" in snapshot


def test_thigh_angle_lifts_the_limb():
    """A thigh at its neutral stands upright; moving it away lowers the body.

    The stand's thigh value is the neutral one, so the limb hangs straight. Any
    other value leans it away from vertical and shortens the reach.
    """
    world = _world()
    standing = world._leg_support(0)
    world.joints[1] = 30.0
    lifted = world._leg_support(0)
    assert lifted < standing - 0.005
