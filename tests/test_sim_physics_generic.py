"""P4: tilt and support computed from the body's actual layout.

The physics used to read ``left``/``right``/``front``/``back`` groups that only
exist for a four-legged robot with its legs on the axes. A three-legged or
six-legged body had nowhere to say which legs balance which, and a layout that
was not axis-aligned could not be described at all.

The tilt is now a plane fitted through where each leg mounts and how high it
supports the body, so any layout works and the four-legged case still agrees
with the old grouping.
"""
import math

import pytest

from pymybot.sim import SPIDER_SHAPE, SimWorld
from pymybot.world_spec import BodyShape, JointSpec, LegSpec, PhysicsSpec


def _spider_without_groups():
    physics = PhysicsSpec(**{**SPIDER_SHAPE.physics.__dict__, "support_groups": {}})
    return BodyShape(joints=SPIDER_SHAPE.joints, legs=SPIDER_SHAPE.legs, physics=physics)


def _ring(legs, radius=0.09, model="quadruped_kinematic"):
    """A body with ``legs`` legs evenly around a circle."""
    joints, specs = [], []
    for index in range(legs):
        angle = 2 * math.pi * index / legs
        ids = [f"l{index}.{role}" for role in ("hip", "thigh", "claw")]
        for slot, role in enumerate(("hip", "thigh", "claw")):
            joints.append(JointSpec(id=ids[slot], index=index * 3 + slot,
                                    neutral=(90.0, 180.0, 25.0)[slot], role=role,
                                    mirror=(role == "thigh"), leg=f"l{index}"))
        specs.append(LegSpec(id=f"l{index}", yaw=math.degrees(angle),
                             hip_x=radius * math.cos(angle),
                             hip_z=radius * math.sin(angle), joints=tuple(ids)))
    return SimWorld(shape=BodyShape(joints=tuple(joints), legs=tuple(specs),
                                    physics=PhysicsSpec(model=model)))


def _settle(world, seconds=2.0):
    for _ in range(int(seconds * 120)):
        world.step(1.0 / 120.0)


def test_the_plane_fit_agrees_with_the_grouped_formula():
    """When opposite legs stand level, both readings must give the same tilt.

    The grouped formula averages each pair; the plane fit solves for a slope.
    They coincide on a level stance, which is the case the hand-written version
    was written for. An uneven stance is covered by the lean test below.
    """
    targets = list(SPIDER_SHAPE.neutrals)
    grouped = SimWorld(shape=SPIDER_SHAPE, joints=list(targets), targets=list(targets))
    fitted = SimWorld(shape=_spider_without_groups(), joints=list(targets),
                      targets=list(targets))
    # Level the stance by hand, so both formulas face the same input.
    for world in (grouped, fitted):
        world._leg_support = lambda leg, h=0.12: h
    assert fitted._tilt() == pytest.approx(grouped._tilt(), abs=1e-9)
    assert grouped._tilt() == pytest.approx((0.0, 0.0), abs=1e-9)


@pytest.mark.parametrize("leg_name,index", [("rb", 1), ("lb", 4), ("lf", 7), ("rf", 10)])
def test_a_folded_leg_tips_the_body_the_same_way_either_way(leg_name, index):
    """Both readings must agree on which way the body leans."""
    targets = list(SPIDER_SHAPE.neutrals)
    targets[index] = 60.0
    grouped = SimWorld(shape=SPIDER_SHAPE, joints=list(targets), targets=list(targets))
    fitted = SimWorld(shape=_spider_without_groups(), joints=list(targets),
                      targets=list(targets))
    for world in (grouped, fitted):
        _settle(world, 2.0)
    assert grouped.roll * fitted.roll > 0 or abs(grouped.roll) < 1e-9
    assert grouped.pitch * fitted.pitch > 0 or abs(grouped.pitch) < 1e-9


def test_a_neutral_body_does_not_lean():
    fitted = SimWorld(shape=_spider_without_groups())
    _settle(fitted)
    assert abs(fitted.roll) < 1e-6 and abs(fitted.pitch) < 1e-6


@pytest.mark.parametrize("legs", [3, 5, 6, 8])
def test_a_body_with_any_number_of_legs_stands(legs):
    """No layout should blow up or invent a tilt it was not given."""
    world = _ring(legs)
    _settle(world)
    assert math.isfinite(world.y) and math.isfinite(world.roll) and math.isfinite(world.pitch)
    assert world.contact is True
    assert abs(world.roll) < 1e-6 and abs(world.pitch) < 1e-6


@pytest.mark.parametrize("legs", [3, 4, 6])
def test_lifting_one_leg_only_tilts_about_the_axis_it_sits_on(legs):
    """Leg 0 sits on +x with z=0, so lifting it must roll and not pitch."""
    world = _ring(legs)
    world.joints[1] = 60.0
    world.targets = list(world.joints)
    _settle(world)
    assert abs(world.roll) > 0.005
    assert abs(world.pitch) < 0.005


def test_more_legs_make_the_body_stiffer():
    """The same lift tilts a three-legged body more than a six-legged one."""
    tilts = []
    for legs in (3, 6):
        world = _ring(legs)
        world.joints[1] = 60.0
        world.targets = list(world.joints)
        _settle(world)
        tilts.append(abs(world.roll))
    assert tilts[0] > tilts[1]


def test_a_two_leg_body_does_not_divide_by_zero():
    """All legs on one axis makes the plane fit degenerate; it must stay finite."""
    world = _ring(2)
    _settle(world)
    assert math.isfinite(world.roll) and math.isfinite(world.pitch)


def test_a_body_without_legs_rests_on_the_ground():
    shape = BodyShape(joints=(JointSpec(id="a", index=0, neutral=0.0, role="aux"),),
                      legs=(), physics=PhysicsSpec())
    world = SimWorld(shape=shape)
    _settle(world)
    assert world.y == pytest.approx(shape.physics.ground_height, abs=0.01)
    assert abs(world.roll) < 1e-6 and abs(world.pitch) < 1e-6


def test_a_legless_world_settles_on_the_ground_and_stays_there():
    """A legless body has no support above the floor, so nothing holds it up.

    ``stand_height`` describes how high a *legged* body carries its chassis.
    A body with nothing to stand on has no such support, so the only height it
    can rest at is ``ground_height``. Reported once as a defect, then disproved
    by running it: the body does not bob between ``ground_height`` and
    ``stand_height``. It falls if started above the floor and then stays put.
    This test keeps the guard in ``_support_height`` from being lost to a
    refactor, and pins the fact that it holds the body down rather than lifting
    it to a leg height that does not exist.
    """
    shape = BodyShape(joints=(), legs=(), physics=PhysicsSpec())
    assert shape.physics.stand_height > shape.physics.ground_height
    world = SimWorld(shape=shape, y=shape.physics.stand_height)
    velocities, contacts, heights = [], [], []
    for _ in range(120):
        world.step(1.0 / 60.0)
        heights.append(world.y)
        velocities.append(world.vy)
        contacts.append(world.contact)
    # Dropped from the leg height, it lands and stays landed.
    assert world.y == pytest.approx(shape.physics.ground_height, abs=1e-3)
    assert min(heights) >= shape.physics.ground_height - 1e-9
    assert all(contact for contact, height in zip(contacts, heights)
               if height <= shape.physics.ground_height + 1e-6), "contact lost on the floor"
    # The tail of the run is at rest: no bounce, no climb back to a leg height.
    tail = heights[-30:]
    assert max(tail) - min(tail) < 1e-6, "the body kept bouncing"
    assert all(vy == 0.0 for vy in velocities[-30:])


def test_a_legless_world_starting_on_the_floor_never_leaves_it():
    """The shipped planter spec starts at 0.0 and must not be lifted at all."""
    shape = BodyShape(joints=(), legs=(), physics=PhysicsSpec())
    world = SimWorld(shape=shape, y=0.0)
    for _ in range(120):
        world.step(1.0 / 60.0)
        assert world.y < (shape.physics.stand_height + shape.physics.ground_height) / 2
    assert world.y == pytest.approx(shape.physics.ground_height, abs=1e-3)


def test_a_planter_world_stands_on_the_floor():
    """The shipped legless demo settles, rather than drifting up its leg height."""
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    spec = load_world_spec("demos/sim_planter/planter.toml")
    assert not spec.shape.legs
    world = build_rig_from_spec(spec).world
    for _ in range(120):
        world.step(1.0 / 60.0)
    assert world.y == pytest.approx(spec.shape.physics.ground_height, abs=0.005)
    assert world.contact


def test_an_explicit_grouping_still_wins():
    """A world that states which legs balance which outranks the plane fit."""
    targets = list(SPIDER_SHAPE.neutrals)
    targets[1] = 60.0
    world = SimWorld(shape=SPIDER_SHAPE, joints=list(targets), targets=list(targets))
    assert world.shape.physics.support_groups
    grouped = world._tilt()
    fitted = SimWorld(shape=_spider_without_groups(), joints=list(targets),
                      targets=list(targets))._tilt()
    assert grouped != fitted


def test_the_walking_model_sinks_when_a_leg_lifts():
    """A walking body steps on one leg fewer, so the frame drops."""
    targets = list(SPIDER_SHAPE.neutrals)
    targets[1] = 60.0
    physics = PhysicsSpec(**{**SPIDER_SHAPE.physics.__dict__, "model": "quadruped_kinematic"})
    shape = BodyShape(joints=SPIDER_SHAPE.joints, legs=SPIDER_SHAPE.legs, physics=physics)
    standing = SimWorld(shape=shape)
    stepping = SimWorld(shape=shape, joints=list(targets), targets=list(targets))
    _settle(standing)
    _settle(stepping)
    assert stepping.y < standing.y - 0.005


def test_the_static_model_keeps_its_height_when_a_leg_lifts():
    """A statically supported body still has three legs holding it up."""
    targets = list(SPIDER_SHAPE.neutrals)
    targets[1] = 60.0
    physics = PhysicsSpec(**{**SPIDER_SHAPE.physics.__dict__, "model": "static_support"})
    shape = BodyShape(joints=SPIDER_SHAPE.joints, legs=SPIDER_SHAPE.legs, physics=physics)
    standing = SimWorld(shape=shape)
    stepping = SimWorld(shape=shape, joints=list(targets), targets=list(targets))
    _settle(standing)
    _settle(stepping)
    assert stepping.y == pytest.approx(standing.y, abs=0.002)


def test_an_unknown_physics_model_is_rejected():
    from pymybot.world_spec import WorldSpecError, parse_world_spec
    text = ("spec_version = 1\nname = \"unit\"\n[physics]\nmodel = \"magic\"\n"
            "[[joints]]\nid = \"a\"\nindex = 0\nneutral = 0.0\nrole = \"hip\"\n")
    with pytest.raises(WorldSpecError, match="must be one of"):
        parse_world_spec(text)
