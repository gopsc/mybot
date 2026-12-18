"""Horizontal circle collisions between scene actors and static objects."""
import math
from pathlib import Path

import pytest

from pymybot.sim import build_rig_from_spec
from pymybot.world_spec import WorldSpecError, parse_world_spec

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos"


def _build(text):
    spec = parse_world_spec(text, model_resolver=lambda path: (DEMO / path).read_bytes(),
                            structure_resolver=lambda path: DEMO / path)
    rig = build_rig_from_spec(spec)
    return rig, rig.world


def _colliders(world):
    return {collider.ident: collider for collider in world._colliders}


def _position(collider):
    if collider.world is not None:
        return collider.world.x, collider.world.z
    return collider.x, collider.z


def test_scene_colliders_follow_model_footprints_scale_and_props():
    rig, world = _build('''spec_version = 1
name = "footprints"
primary = "hero"
[[props]]
id = "pillar"
kind = "camera_pillar"
position = [1.2, 0.0, 1.2]
height = 1.4
color = "amber"
[[props]]
id = "marker"
kind = "floor_marker"
position = [0.5, 0.001, 0.5]
color = "red"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
yaw_deg = 0
scale = 0.25
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
structure = "sim_fuxi/fuxi.sql"
position = [0.6, 0.0, 0.5]
scale = 0.25
[[instances]]
id = "planter"
model = "sim_planter/planter.toml"
position = [0.4, 0.0, 0.18]
''')
    owned = _colliders(world)
    assert set(owned) == {"hero", "fuxi", "planter", "prop:pillar"}
    assert owned["prop:pillar"].radius == pytest.approx(0.15)
    assert owned["prop:pillar"].movable is False
    assert owned["hero"].radius == pytest.approx(0.0569435027, abs=1e-6)
    assert owned["fuxi"].radius == pytest.approx(0.735 * 0.25, abs=0.02)
    assert owned["planter"].radius == pytest.approx(0.071, abs=0.005)
    assert owned["hero"].movable and owned["fuxi"].movable is True
    assert owned["hero"].mass == pytest.approx(owned["hero"].radius ** 2)
    assert owned["fuxi"].mass == pytest.approx(0.08)
    assert owned["planter"].movable is False and owned["planter"].world is None


def test_tall_prop_blocks_movable_actor_but_floor_marker_does_not():
    rig, world = _build('''spec_version = 1
name = "prop-collision"
primary = "hero"
[[props]]
id = "pillar"
kind = "camera_pillar"
position = [0.5, 0.0, 0.0]
height = 1.4
color = "amber"
[[props]]
id = "marker"
kind = "floor_marker"
position = [0.2, 0.001, 0.0]
color = "red"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
yaw_deg = 0
scale = 0.25
''')
    owned = _colliders(world)
    hero_radius = owned["hero"].radius
    pillar_radius = 0.15
    world.command_velocity(forward=0.4, right=0.0, step_distance=None)
    for _ in range(120):
        world.step(1.0 / 60.0)
    assert world.x == pytest.approx(0.5 - hero_radius - pillar_radius, abs=0.01)
    assert world.z == pytest.approx(0.0, abs=1e-9)
    assert "prop:marker" not in owned


def test_movable_actor_slides_along_static_obstacle():
    _rig, world = _build('''spec_version = 1
name = "slide"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
yaw_deg = 0
scale = 0.25
[[instances]]
id = "crate"
model = "sim_planter/planter.toml"
position = [0.45, 0.0, 0.0]
collision_radius = 0.2
''')
    owned = _colliders(world)
    minimum = owned["hero"].radius + owned["crate"].radius
    world.command_velocity(forward=0.4, right=0.15, step_distance=None)
    distances = []
    for _ in range(180):
        world.step(1.0 / 60.0)
        distance = math.hypot(world.x - 0.45, world.z)
        assert distance >= minimum - 1e-6
        distances.append(distance)
    assert min(distances) < minimum + 0.02  # reached the obstacle boundary
    assert world.z > 0.25  # tangential motion keeps sliding around the crate
    assert (owned["crate"].x, owned["crate"].z) == pytest.approx((0.45, 0.0), abs=1e-9)


def test_two_movable_instances_collide_and_separate_symmetrically():
    _rig, world = _build('''spec_version = 1
name = "spider-pair"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [3.0, 0.0, 0.0]
yaw_deg = 0
scale = 0.25
[[instances]]
id = "spider-a"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [-0.3, 0.12, 0.0]
yaw_deg = 0
role = "prop"
[[instances]]
id = "spider-b"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [0.3, 0.12, 0.0]
yaw_deg = 0
role = "prop"
''')
    first = world.instance_worlds["spider-a"]
    second = world.instance_worlds["spider-b"]
    first_motion = _rig.instances["spider-a"][2].motion()
    second_motion = _rig.instances["spider-b"][2].motion()
    first_motion.hold(right=0.3)
    second_motion.hold(right=-0.3)
    for _ in range(120):
        world.step(1.0 / 60.0)
    radius = _colliders(world)["spider-a"].radius
    assert radius == pytest.approx(_colliders(world)["spider-b"].radius)
    assert math.hypot(second.x - first.x, second.z - first.z) >= 2 * radius - 1e-6
    assert first.x == pytest.approx(-second.x, abs=0.02)
    assert first.x < -0.03 and second.x > 0.03


def test_collision_radius_override_and_zero_disables_collision():
    base = '''spec_version = 1
name = "radius-override"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
yaw_deg = 0
scale = 0.25
collision_radius = {radius}
[[instances]]
id = "planter"
model = "sim_planter/planter.toml"
position = [0.5, 0.0, 0.0]
collision_radius = 0.1
'''
    rig, world = _build(base.format(radius="0.2"))
    radius = _colliders(world)["hero"].radius
    assert radius == pytest.approx(0.2)
    world.command_velocity(forward=0.4, right=0.0, step_distance=None)
    for _ in range(120):
        world.step(1.0 / 60.0)
    assert world.x == pytest.approx(0.5 - 0.2 - 0.1, abs=0.01)

    rig, world = _build(base.format(radius="0.0"))
    assert world._colliders[0].ident == "planter"
    world.command_velocity(forward=0.4, right=0.0, step_distance=None)
    for _ in range(120):
        world.step(1.0 / 60.0)
    assert world.x > 0.5


def test_model_collision_radius_default_and_instance_override():
    model = '''spec_version = 1
name = "blob"
collision_radius = 0.25
joints = []
[view.body]
primitive = "cube"
position = [0.0, 0.05, 0.0]
scale = [1.0, 1.0, 1.0]
color = "slate_500"
'''
    scene = '''spec_version = 1
name = "model-radius"
primary = "blob"
[[instances]]
id = "blob"
model = "blob.toml"
position = [0.0, 0.0, 0.0]
'''
    spec = parse_world_spec(scene, model_resolver=lambda path: model.encode("utf-8"))
    rig = build_rig_from_spec(spec)
    assert _colliders(rig.world)["blob"].radius == pytest.approx(0.25)

    overridden = scene.replace(
        'position = [0.0, 0.0, 0.0]',
        'position = [0.0, 0.0, 0.0]\ncollision_radius = 0.1')
    spec = parse_world_spec(overridden, model_resolver=lambda path: model.encode("utf-8"))
    rig = build_rig_from_spec(spec)
    assert _colliders(rig.world)["blob"].radius == pytest.approx(0.1)


def test_pushable_mass_inherits_and_instance_overrides():
    _rig, world = _build('''spec_version = 1
name = "fuxi-override"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
scale = 0.25
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
structure = "sim_fuxi/fuxi.sql"
position = [0.5, 0.0, 0.0]
scale = 0.25
collision_mass = 0.2
[[instances]]
id = "fuxi-static"
model = "sim_fuxi/fuxi.toml"
structure = "sim_fuxi/fuxi.sql"
position = [-0.5, 0.0, 0.0]
scale = 0.25
pushable = false
''')
    owned = _colliders(world)
    assert owned["fuxi"].movable is True
    assert owned["fuxi"].mass == pytest.approx(0.2)
    assert owned["fuxi-static"].movable is False
    assert owned["fuxi-static"].mass == pytest.approx(0.08)


def test_heavy_fuxi_can_be_pushed_and_pushes_others_in_a_chain():
    _rig, world = _build('''spec_version = 1
name = "heavy-chain"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
yaw_deg = 0
scale = 0.25
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
structure = "sim_fuxi/fuxi.sql"
position = [0.3, 0.0, 0.0]
yaw_deg = 0
scale = 0.25
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [0.61185, 0.12, 0.0]
yaw_deg = 0
role = "prop"
''')
    owned = _colliders(world)
    fuxi = world.instance_worlds["fuxi"]
    spider = world.instance_worlds["spider"]
    start_fuxi, start_spider = fuxi.x, spider.x
    world.command_velocity(forward=0.4, right=0.0, step_distance=None)
    for _ in range(300):
        world.step(1.0 / 60.0)
    # Fuxi yields under a sustained push, but far less than a light actor:
    # the hero stays outside him while he creeps forward and drives the
    # spider ahead of him.
    assert 0.02 < fuxi.x - start_fuxi < 0.12
    assert spider.x - start_spider == pytest.approx(fuxi.x - start_fuxi, abs=0.01)
    assert spider.x - start_spider > 0.02
    assert math.hypot(world.x - fuxi.x, world.z - fuxi.z) >= (
        owned["hero"].radius + owned["fuxi"].radius - 1e-4)
    assert math.hypot(spider.x - fuxi.x, spider.z - fuxi.z) >= (
        owned["spider"].radius + owned["fuxi"].radius - 1e-4)


@pytest.mark.parametrize("document", [
    '''spec_version = 1
name = "bad-primary-radius"
primary = "hero"
collision_radius = -0.1
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
''',
    '''spec_version = 1
name = "bad-instance-radius"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
collision_radius = "big"
''',
    '''spec_version = 1
name = "bad-prop-radius"
primary = "hero"
[[props]]
id = "pillar"
kind = "camera_pillar"
position = [1.0, 0.0, 1.0]
height = 1.0
collision_radius = -1
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
''',
])
def test_invalid_collision_radius_rejected(document):
    with pytest.raises(WorldSpecError, match="collision_radius"):
        parse_world_spec(document, model_resolver=lambda path: (DEMO / path).read_bytes())


def test_invalid_pushable_and_collision_mass_rejected():
    for override, pattern in (("pushable = 1", "pushable"),
                              ("collision_mass = 0.0", "collision_mass"),
                              ("collision_mass = -1.0", "collision_mass"),
                              ("collision_mass = true", "collision_mass")):
        text = f'''spec_version = 1
name = "bad-push"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
{override}
'''
        with pytest.raises(WorldSpecError, match=pattern):
            parse_world_spec(text, model_resolver=lambda path: (DEMO / path).read_bytes(),
                             structure_resolver=lambda path: DEMO / path)


def test_model_pushable_and_mass_defaults_and_validation():
    model = '''spec_version = 1
name = "heavy-box"
pushable = true
collision_mass = 2.5
collision_radius = 0.25
physics = { backend = "kinematic", model = "static_support" }
joints = []
[view.body]
primitive = "cube"
position = [0.0, 0.05, 0.0]
scale = [1.0, 1.0, 1.0]
color = "slate_500"
'''
    spec = parse_world_spec(model)
    assert spec.pushable is True
    assert spec.collision_mass == pytest.approx(2.5)
    for broken, pattern in (
            (model.replace("pushable = true", "pushable = 1"), "pushable"),
            (model.replace("collision_mass = 2.5", "collision_mass = 0"), "collision_mass")):
        with pytest.raises(WorldSpecError, match=pattern):
            parse_world_spec(broken)


@pytest.mark.parametrize("ident,model,structure,role", [
    ("spider", "sim_spider/spider_world.toml", "sim_spider/spider_sim.sql", "monster"),
    ("queen", "sim_queen/queen.toml", "sim_queen/queen_sim.sql", "npc"),
])
def test_dead_monster_and_npc_corpses_remain_pushable(ident, model, structure, role):
    rig, world = _build(f'''spec_version = 1
name = "dead-corpses"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
scale = 0.25
[[instances]]
id = "{ident}"
model = "{model}"
structure = "{structure}"
role = "{role}"
position = [0.05, 0.0, 0.0]
scale = 0.25
''')
    owned = _colliders(world)
    child = world.instance_worlds[ident]
    world.set_actor_hp(ident, 0.0)
    assert child._dead is True
    joints = list(child.joints)
    before = child.x
    world.step(1.0 / 60.0)
    # Separation shoves the corpse; the hero gets the counter-push.
    assert child.x > before
    assert world.x < 0.0
    assert child._dead is True
    assert child.joints == pytest.approx(joints)
    assert math.hypot(world.x - child.x, world.z - child.z) >= (
        owned["hero"].radius + owned[ident].radius - 1e-4)
    # Once no longer overlapped a corpse stays put; it cannot move itself.
    settled = (child.x, child.z, child.yaw)
    for _ in range(30):
        world.step(1.0 / 60.0)
    assert (child.x, child.z, child.yaw) == pytest.approx(settled, abs=1e-9)
    assert child._motion_hold is None


def test_floor_bounds_limit_motion_of_every_body():
    model = '''spec_version = 1
name = "floor-box"
collision_radius = 0.2
joints = []
[view.body]
primitive = "cube"
position = [0.0, 0.05, 0.0]
scale = [1.0, 1.0, 1.0]
color = "slate_500"
[view.floor]
extent = 2.0
grid_lines = 11
grid_step = 0.2
'''
    scene = '''spec_version = 1
name = "floor-bounds"
primary = "blob"
[[instances]]
id = "blob"
model = "model.toml"
position = [0.0, 0.0, 0.0]
'''
    spec = parse_world_spec(scene, model_resolver=lambda _: model.encode("utf-8"))
    world = build_rig_from_spec(spec).world
    assert world._floor_half == pytest.approx(1.0)
    world.command_velocity(forward=1.0, right=1.0, step_distance=None)
    for _ in range(180):
        world.step(1.0 / 60.0)
    limit = 1.0 - 0.2
    assert world.x == pytest.approx(limit, abs=0.01)
    assert world.z == pytest.approx(limit, abs=0.01)
    assert world.x <= limit + 1e-9 and world.z <= limit + 1e-9
    world.command_velocity(forward=-1.0, right=-1.0)
    for _ in range(360):
        world.step(1.0 / 60.0)
    assert world.x == pytest.approx(-limit, abs=0.01)
    assert world.z == pytest.approx(-limit, abs=0.01)
    assert world.x >= -limit - 1e-9 and world.z >= -limit - 1e-9


def test_walking_and_pushing_cannot_leave_the_floor():
    rig, world = _build('''spec_version = 1
name = "bounded-push"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.4, 0.0, 0.0]
yaw_deg = 0
scale = 0.25
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
role = "prop"
position = [0.7, 0.12, 0.0]
yaw_deg = 0
scale = 0.25
''')
    owned = _colliders(world)
    hero_radius = owned["hero"].radius
    spider_radius = owned["spider"].radius
    half = world._floor_half
    assert half == pytest.approx(2.0)
    world.command_velocity(forward=0.5, right=0.0, step_distance=None)
    for _ in range(300):
        world.step(1.0 / 60.0)
    spider = world.instance_worlds["spider"]
    # The hero walks the spider to the edge; both stop with their footprints
    # still on the floor and remain separated.
    assert spider.x > 0.7
    assert world.x + hero_radius <= half + 1e-6
    assert spider.x + spider_radius <= half + 1e-6
    assert world.x == pytest.approx(half - 2 * spider_radius - hero_radius, abs=0.01)
    assert math.hypot(spider.x - world.x, spider.z - world.z) >= (
        hero_radius + spider_radius - 1e-4)

    # A structured child pushing itself toward the same wall is bounded too.
    world.command_velocity(forward=0.0, right=0.0, yaw_rate=0.0)
    spider.command_velocity(forward=1.0, right=0.0, step_distance=None)
    for _ in range(240):
        world.step(1.0 / 60.0)
    assert spider.x + spider_radius <= half + 1e-6
    assert spider.x == pytest.approx(half - spider_radius, abs=0.01)


def test_monster_crowd_does_not_overlap_near_targets():
    text = '''spec_version = 1
name = "monster-crowd"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
yaw_deg = 180
scale = 0.25
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.52, 0.0, 0.82]
scale = 0.25
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [-0.45, 0.12, -0.65]
yaw_deg = 180
[[instances]]
id = "spider-2"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [0.45, 0.12, -0.65]
yaw_deg = 180
[[instances]]
id = "spider-3"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [-0.90, 0.12, -0.15]
yaw_deg = 180
[[instances]]
id = "spider-4"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [0.90, 0.12, -0.15]
yaw_deg = 180
'''
    _rig, world = _build(text)
    colliders = _colliders(world)
    for _ in range(420):
        world.step(1.0 / 60.0)
    moving = [colliders[name] for name in ("spider", "spider-2", "spider-3", "spider-4")]
    for index, first in enumerate(moving):
        for second in moving[index + 1:]:
            fx, fz = _position(first)
            sx, sz = _position(second)
            assert math.hypot(sx - fx, sz - fz) >= first.radius + second.radius - 1e-4
    for spider in moving:
        sx, sz = _position(spider)
        nearest = min(
            math.hypot(sx - tx, sz - tz)
            for tx, tz in (_position(colliders["hero"]), _position(colliders["fuxi"]))
        )
        assert nearest < 0.7
