"""No body layout gets physical effects from joint actions.

The simulator keeps arbitrary leg layouts as pure presentation geometry: a
three-, four-, five- or eight-legged model all animate its joints without
moving, tilting or falling. Only simulator-only drivers move the body.
"""
import math

import pytest

from pymybot.sim import SPIDER_SHAPE, SimWorld
from pymybot.world_spec import BodyShape, JointSpec, LegSpec, PhysicsSpec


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


@pytest.mark.parametrize("legs", [2, 3, 5, 6, 8])
def test_a_body_with_any_number_of_legs_stays_finite_and_still(legs):
    world = _ring(legs)
    targets = list(world.joints)
    targets[0] = 120.0
    world.targets = targets
    _settle(world)
    assert math.isfinite(world.y) and math.isfinite(world.roll) and math.isfinite(world.pitch)
    assert world.roll == 0.0 and world.pitch == 0.0
    assert (world.x, world.z, world.yaw) == (0.0, 0.0, 0.0)
    assert world.y == pytest.approx(0.12)


@pytest.mark.parametrize("legs", [3, 4, 6])
def test_lifting_one_leg_does_not_tilt_any_layout(legs):
    world = _ring(legs)
    world.joints[1] = 60.0
    world.targets = list(world.joints)
    _settle(world)
    assert world.roll == 0.0 and world.pitch == 0.0
    assert world.y == pytest.approx(0.12)
    assert world.x == world.z == 0.0


def test_a_body_without_legs_keeps_its_declared_height():
    shape = BodyShape(joints=(JointSpec(id="a", index=0, neutral=0.0, role="aux"),),
                      legs=(), physics=PhysicsSpec())
    world = SimWorld(shape=shape)
    _settle(world)
    assert world.y == pytest.approx(0.12)
    assert world.roll == 0.0 and world.pitch == 0.0


def test_a_legless_world_starting_on_the_floor_never_moves_on_its_own():
    shape = BodyShape(joints=(), legs=(), physics=PhysicsSpec())
    world = SimWorld(shape=shape, y=0.0)
    for _ in range(120):
        world.step(1.0 / 60.0)
        assert world.y == 0.0
    assert world.y == pytest.approx(0.0)


def test_a_planter_world_keeps_its_declared_position():
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    spec = load_world_spec("demos/sim_planter/planter.toml")
    assert not spec.shape.legs
    world = build_rig_from_spec(spec).world
    for _ in range(120):
        world.step(1.0 / 60.0)
    assert world.y == pytest.approx(spec.state.get("y", 0.12), abs=1e-9)
    assert world.roll == 0.0 and world.pitch == 0.0


def test_explicit_support_groups_are_accepted_but_have_no_physical_effect():
    world = SimWorld(shape=SPIDER_SHAPE)
    assert world.shape.physics.support_groups
    targets = list(SPIDER_SHAPE.neutrals)
    targets[1] = 60.0
    world.targets = targets
    _settle(world)
    assert world.roll == 0.0 and world.pitch == 0.0
    assert world.y == pytest.approx(0.12)


def test_legacy_static_support_model_has_no_physical_effect_either():
    targets = list(SPIDER_SHAPE.neutrals)
    targets[1] = 60.0
    physics = PhysicsSpec(**{**SPIDER_SHAPE.physics.__dict__, "model": "static_support"})
    shape = BodyShape(joints=SPIDER_SHAPE.joints, legs=SPIDER_SHAPE.legs, physics=physics)
    world = SimWorld(shape=shape)
    world.targets = targets
    _settle(world)
    assert world.y == pytest.approx(0.12)
    assert world.roll == world.pitch == 0.0


def test_an_unknown_physics_model_is_rejected():
    from pymybot.world_spec import WorldSpecError, parse_world_spec
    text = ("spec_version = 1\nname = \"unit\"\n[physics]\nmodel = \"magic\"\n"
            "[[joints]]\nid = \"a\"\nindex = 0\nneutral = 0.0\nrole = \"hip\"\n")
    with pytest.raises(WorldSpecError, match="must be one of"):
        parse_world_spec(text)
