"""Monster pursuit AI: turns toward the nearest human/NPC and approaches."""
import math
from pathlib import Path

import pytest

from pymybot.sim import build_rig_from_spec
from pymybot.world_spec import (MonsterSpec, WorldSpecError, load_world_spec,
                                parse_world_spec)

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos"


def _parse_scene(text):
    return parse_world_spec(text, model_resolver=lambda path: (DEMO / path).read_bytes(),
                            structure_resolver=lambda path: DEMO / path)


def _build(text):
    return build_rig_from_spec(_parse_scene(text))


def _facing_error(world, motion, tx, tz):
    forward = math.radians(motion.heading_offset) + world.yaw
    desired = math.atan2(tz - world.z, tx - world.x)
    return abs(math.remainder(desired - forward, math.tau))


def _distance(world, tx, tz):
    return math.hypot(tx - world.x, tz - world.z)


def test_actor_roles_and_monster_options_parse_with_instance_override():
    spec = load_world_spec(DEMO / "monster_world.toml")
    assert spec.primary == "hero" and spec.role == "human"
    by_id = {item.id: item for item in spec.instances}
    assert by_id["fuxi"].role == "npc"
    assert by_id["spider"].role == "monster"
    assert by_id["spider"].monster == MonsterSpec(speed=0.4, turn_rate=120.0,
                                                   stop_distance=0.45)

    world = load_world_spec(DEMO / "multi_model_world.toml")
    assert world.primary == "spider" and world.role == "prop"
    spider = next(item for item in world.instances if item.id == "fuxi")
    assert spider.role == "npc"

    scene = '''spec_version = 1
name = "role-override"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.88, 0.0]
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.5, 0.0, 0.0]
role = "human"
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [-0.85, 0.0, 0.18]
role = "prop"
monster = { speed = 0.8, stop_distance = 0.8 }
'''
    parsed = _parse_scene(scene)
    items = {item.id: item for item in parsed.instances}
    assert items["fuxi"].role == "human"
    assert items["spider"].role == "prop"
    # An instance override keeps unspecified monster fields from the model.
    assert items["spider"].monster == MonsterSpec(speed=0.8, turn_rate=120.0,
                                                  stop_distance=0.8)


@pytest.mark.parametrize("document", [
    '''spec_version = 1
name = "bad-role"
role = "dragon"
''',
    '''spec_version = 1
name = "bad-monster-speed"
role = "monster"
monster = { speed = 0 }
''',
    '''spec_version = 1
name = "bad-monster-key"
role = "monster"
monster = { jump = 1.0 }
''',
    '''spec_version = 1
name = "bad-monster-turn"
role = "monster"
monster = { turn_rate = -1.0 }
''',
])
def test_rejects_bad_actor_roles_and_monster_options(document):
    with pytest.raises(WorldSpecError):
        parse_world_spec(document)


def test_explicit_monster_role_requires_structure_and_motion_device():
    scene = '''spec_version = 1
name = "unstructured-monster"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.88, 0.0]
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
position = [-0.85, 0.0, 0.18]
role = "monster"
'''
    with pytest.raises(WorldSpecError, match="requires an instance structure"):
        _parse_scene(scene)

    bad_actor = '''spec_version = 1
name = "motionless-monster"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.88, 0.0]
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
structure = "sim_fuxi/fuxi.sql"
position = [0.5, 0.0, 0.0]
role = "monster"
'''
    with pytest.raises(WorldSpecError, match="requires a model with a motion device"):
        _parse_scene(bad_actor)


def test_monster_turns_toward_and_approaches_nearest_human_with_pure_visual_roles():
    rig = build_rig_from_spec(load_world_spec(DEMO / "monster_world.toml"))
    world = rig.world
    assert [(agent.ident, "human" if agent.world is world else "monster")
            for agent in world._monster_agents] == [("spider", "monster")]
    spider = world.instance_worlds["spider"]
    motion = rig.instances["spider"][2].motion()
    assert motion is not None and motion.heading_offset == -90.0
    start_to_hero = _distance(spider, world.x, world.z)
    start_to_fuxi = _distance(spider, 0.7, 0.5)
    assert start_to_hero < start_to_fuxi

    for _ in range(120):
        world.step(1.0 / 60.0)
    assert _distance(spider, world.x, world.z) == pytest.approx(0.445, abs=0.03)
    assert _distance(spider, world.x, world.z) < start_to_hero - 0.3
    assert _facing_error(spider, motion, world.x, world.z) < math.radians(6.0)
    assert spider._motion_hold is None

    stopped = (spider.x, spider.z, spider.yaw)
    for _ in range(60):
        world.step(1.0 / 60.0)
    assert (spider.x, spider.z, spider.yaw) == pytest.approx(stopped, abs=1e-6)


def test_monster_retargets_nearest_npc_or_human_when_targets_move():
    rig = build_rig_from_spec(load_world_spec(DEMO / "monster_world.toml"))
    world = rig.world
    spider = world.instance_worlds["spider"]
    motion = rig.instances["spider"][2].motion()
    # Move the human/primary far away; Fuxi (NPC) becomes the nearest target.
    with world._lock:
        world.x, world.z = 4.0, 4.0
    with spider._lock:
        spider._motion_hold = None
    for _ in range(300):
        world.step(1.0 / 60.0)
    npc_distance = _distance(spider, 0.7, 0.5)
    assert npc_distance == pytest.approx(0.445, abs=0.03)
    assert _facing_error(spider, motion, 0.7, 0.5) < math.radians(6.0)


def test_monster_without_targets_or_with_prop_role_stays_put():
    weather = build_rig_from_spec(load_world_spec(DEMO / "weather_world.toml"))
    world = weather.world
    assert [(agent.ident, agent.world is world) for agent in world._monster_agents] == [
        ("spider", True)]
    before = (world.x, world.z, world.yaw)
    for _ in range(60):
        world.step(1.0 / 60.0)
    assert (world.x, world.z, world.yaw) == pytest.approx(before, abs=1e-9)
    assert world._motion_hold is None

    # The multi-model demo overrides spider to a player-controlled prop.
    multi = build_rig_from_spec(load_world_spec(DEMO / "multi_model_world.toml"))
    assert multi.world._monster_agents == []
    before = (multi.world.x, multi.world.z, multi.world.yaw)
    for _ in range(60):
        multi.world.step(1.0 / 60.0)
    assert (multi.world.x, multi.world.z, multi.world.yaw) == pytest.approx(before, abs=1e-9)


def test_archer_draw_release_is_visible_smooth_and_keeps_hands_on_bow():
    import math

    from pymybot.sim import articulated_part_transforms
    from pymybot.world_spec import load_world_spec as _load

    rig = build_rig_from_spec(_load(DEMO / "archer_world.toml"))
    world = rig.world
    archers = [agent for agent in world._npc_agents if agent.ident.startswith("archer")]
    assert len(archers) == 4
    agent = archers[0]
    joints = {joint.id: joint.index for joint in agent.world.shape.joints}
    assert {"archer_gesture", "archer_bow_arm", "archer_draw_arm",
            "archer_draw_elbow", "archer_string", "archer_lean"} <= set(joints)

    names = ("archer_lean", "archer_gesture", "archer_bow_arm", "archer_draw_arm",
             "archer_draw_elbow", "archer_string")
    low = {name: math.inf for name in names}
    high = {name: -math.inf for name in names}
    step = {name: 0.0 for name in names}
    previous = {name: agent.world.joints[joints[name]] for name in names}
    best_draw = None
    best_string = -math.inf
    for _ in range(180):
        world.step(1.0 / 60.0)
        for name in names:
            value = agent.world.joints[joints[name]]
            low[name] = min(low[name], value)
            high[name] = max(high[name], value)
            step[name] = max(step[name], abs(value - previous[name]))
            previous[name] = value
        if agent.world.joints[joints["archer_string"]] > best_string:
            best_string = agent.world.joints[joints["archer_string"]]
            best_draw = list(agent.world.joints)

    # Full draw and release are clearly readable instead of a tiny twitch.
    assert high["archer_draw_arm"] - low["archer_draw_arm"] > 45.0
    assert high["archer_draw_elbow"] - low["archer_draw_elbow"] > 80.0
    assert high["archer_string"] > 60.0
    assert high["archer_lean"] - low["archer_lean"] > 8.0
    assert high["archer_gesture"] - low["archer_gesture"] > 10.0
    assert high["archer_bow_arm"] - low["archer_bow_arm"] > 6.0
    # Joint targets advance continuously per frame; the release snap is short
    # but never a single-frame teleport.
    assert step["archer_draw_arm"] < 16.0
    assert step["archer_draw_elbow"] < 20.0
    assert step["archer_string"] < 45.0
    assert step["archer_lean"] < 6.0

    # At full draw the left hand still holds the bow grip and the right hand
    # meets the pulled string.
    assert best_draw is not None
    parts = []
    for name, part in agent.world.view.articulated_parts.items():
        joint = part["joint"]
        parts.append({**part, "id": name,
                      "jointIndex": joints[joint] if joint else None, "zero": 0.0})
    positions = {part["id"]: pos for part, pos, _rot in
                 articulated_part_transforms(parts, best_draw, world.t)}
    left = positions["left_hand"]
    grip = positions["bow_grip"]
    right = positions["right_hand"]
    string = positions["bow_string"]
    assert math.dist(left, grip) < 0.02
    assert math.dist(right, string) < 0.06


def test_archer_idle_breathing_and_walk_gait_animate_at_rest_and_while_moving():
    from pymybot.world_spec import AttackSpec

    rig = build_rig_from_spec(load_world_spec(DEMO / "archer_world.toml"))
    world = rig.world
    agent = next(item for item in world._npc_agents if item.ident == "archer")
    joints = {joint.id: joint.index for joint in agent.world.shape.joints}

    # Idle: with no live monster, the archer still breathes and shifts weight.
    world.set_actor_hp("spider", 0.0)
    lean = []
    gesture = []
    for _ in range(120):
        world.step(1.0 / 60.0)
        lean.append(agent.world.joints[joints["archer_lean"]])
        gesture.append(agent.world.joints[joints["archer_gesture"]])
    assert max(lean) - min(lean) > 1.5
    assert max(gesture) - min(gesture) > 4.0
    assert agent.world.joints[joints["archer_string"]] == pytest.approx(0.0, abs=0.1)

    # Short range makes the archers walk toward the spider: legs alternate and
    # the body actually approaches instead of sliding rigidly.
    rig = build_rig_from_spec(load_world_spec(DEMO / "archer_world.toml"))
    world = rig.world
    for actor in world._actor_states:
        if actor.ident.startswith("archer"):
            actor.attack = AttackSpec(range=0.8, arc=150.0, targets=1, damage=18.0,
                                      accuracy=0.95, min_accuracy=0.20)
    agent = next(item for item in world._npc_agents if item.ident == "archer")
    joints = {joint.id: joint.index for joint in agent.world.shape.joints}
    start_z = agent.world.z
    hips = []
    knees = []
    for _ in range(90):
        world.step(1.0 / 60.0)
        hips.append(agent.world.joints[joints["left_hip"]])
        knees.append(agent.world.joints[joints["left_knee"]])
    assert agent.target == "spider"
    assert agent.world.z < start_z - 0.15
    assert agent.move_blend > 0.8
    assert max(hips) - min(hips) > 12.0
    assert max(knees) - min(knees) > 3.0


def test_queen_npc_drives_visible_attack_gesture_and_returns_to_rest():
    rig = build_rig_from_spec(load_world_spec(DEMO / "queen_world.toml"))
    world = rig.world
    queen = next(agent for agent in world._npc_agents if agent.ident == "queen")
    child = queen.world
    assert queen.target == ""

    observed = set()
    for _ in range(180):
        world.step(1.0 / 60.0)
        observed.add(tuple(round(child.joints[index], 2) for index in (8, 9, 10, 11, 12)))
    assert queen.target == "spider"
    assert len(observed) > 10
    assert any(any(abs(value) > 1.0 for value in pose) for pose in observed)

    # When the target dies the motion hold and visual joints are released.
    world.set_actor_hp("spider", 0.0)
    for _ in range(90):
        world.step(1.0 / 60.0)
    assert child.joints[8:13] == pytest.approx([0.0] * 5)
    assert child._motion_hold is None


def test_primary_monster_can_pursue_a_structured_npc_target():
    scene = '''spec_version = 1
name = "primary-monster"
primary = "spider"
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
position = [-0.85, 0.0, 0.18]
yaw_deg = 0
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
structure = "sim_fuxi/fuxi.sql"
position = [0.7, 0.0, 0.5]
scale = 0.25
'''
    rig = _build(scene)
    world = rig.world
    assert [(agent.ident, agent.world is world) for agent in world._monster_agents] == [
        ("spider", True)]
    target = world.instance_worlds["fuxi"]
    for _ in range(300):
        world.step(1.0 / 60.0)
    assert _distance(world, target.x, target.z) == pytest.approx(0.445, abs=0.03)
    assert world._motion_hold is None


def test_monster_attacks_human_target_and_stops_when_target_dies():
    scene = '''spec_version = 1
name = "monster-attacks"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
stats = { max_hp = 16.0 }
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [0.0, 0.0, -0.8]
yaw_deg = 180
'''
    rig = _build(scene)
    world = rig.world
    agent = world._monster_agents[0]
    world.step(1.0 / 60.0)
    assert agent.target == "hero"
    actors = _actors(world)
    assert actors["hero"]["hp"] == pytest.approx(8.0)
    assert actors["hero"]["alive"] is True
    assert world._last_attackers["hero"] == "spider"
    timeline = world.snapshot()["monster_attacks"]
    assert timeline == [{"id": "spider", "progress": 0.0}]

    for _ in range(9):
        world.step(1.0 / 60.0)
    progress = world.snapshot()["monster_attacks"][0]["progress"]
    assert 0.0 < progress < 1.0
    for _ in range(20):  # past the 0.45 s attack animation
        world.step(1.0 / 60.0)
    assert "monster_attacks" not in world.snapshot()

    for _ in range(45):
        world.step(1.0 / 60.0)
    actors = _actors(world)
    assert actors["hero"]["hp"] == 0.0
    assert actors["hero"]["alive"] is False
    for _ in range(30):
        world.step(1.0 / 60.0)
    assert _actors(world)["hero"]["hp"] == 0.0
    assert "monster_attacks" not in world.snapshot()
    assert agent.target == ""
    assert agent.owns_hold is False


def _actors(world):
    return {item["id"]: item for item in world.snapshot()["actors"]}


def test_dead_monster_stops_moving_and_attacking_mid_timeline():
    scene = '''spec_version = 1
name = "dead-monster"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [0.0, 0.0, -0.8]
yaw_deg = 180
'''
    rig = _build(scene)
    world = rig.world
    agent = world._monster_agents[0]
    child = world.instance_worlds["spider"]
    world.step(1.0 / 60.0)
    assert world.snapshot()["monster_attacks"]
    hero_hp = _actors(world)["hero"]["hp"]
    world.set_actor_hp("spider", 0.0)
    assert child._dead is True
    assert "monster_attacks" not in world.snapshot()
    pose = (child.x, child.z, child.yaw)
    joints = list(child.joints)
    for _ in range(90):
        world.step(1.0 / 60.0)
    assert _actors(world)["hero"]["hp"] == pytest.approx(hero_hp)
    assert (child.x, child.z, child.yaw) == pytest.approx(pose, abs=1e-9)
    assert child.joints == pytest.approx(joints)
    assert child._motion_hold is None
    assert agent.target == "" and agent.owns_hold is False
    child.command_velocity(forward=1.0)
    assert child._motion_hold is None


def test_dead_npc_stops_moving_and_returns_gesture_to_rest():
    rig = build_rig_from_spec(load_world_spec(DEMO / "queen_world.toml"))
    world = rig.world
    queen = next(agent for agent in world._npc_agents if agent.ident == "queen")
    child = queen.world
    for _ in range(180):
        world.step(1.0 / 60.0)
        if any(abs(value) > 1.0 for value in child.joints[8:13]):
            break
    else:
        raise AssertionError("queen never started an attack gesture")
    world.set_actor_hp("queen", 0.0)
    assert child._dead is True
    world.step(1.0 / 60.0)
    pose = (child.x, child.z, child.yaw)
    assert child.joints[8:13] == pytest.approx([0.0] * 5)
    assert child._motion_hold is None
    assert queen.target == "" and queen.owns_hold is False
    joints = list(child.joints)
    for _ in range(60):
        world.step(1.0 / 60.0)
    # A dead NPC no longer steers itself, but its corpse can now be displaced
    # by collision separation; yaw and joint pose stay frozen.
    assert child.yaw == pytest.approx(pose[2], abs=1e-9)
    assert child.joints == pytest.approx(joints)
    child.face_camera(45.0)
    assert child.yaw == pytest.approx(pose[2], abs=1e-9)


def test_dead_primary_cannot_move_face_camera_or_strike():
    scene = '''spec_version = 1
name = "dead-primary"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
'''
    rig = _build(scene)
    world = rig.world
    world.step(1.0 / 60.0)
    world.set_actor_hp("hero", 0.0)
    assert world._dead is True
    world.step(1.0 / 60.0)
    state = (world.x, world.z, world.yaw, list(world.targets), list(world.joints))
    world.command_velocity(forward=2.0, right=1.0, yaw_rate=3.0)
    world.face_camera(90.0)
    world.set_joint(0, 123.0)
    assert world._motion_hold is None
    assert world._resolve_strike_hits() == []
    for _ in range(30):
        world.step(1.0 / 60.0)
    assert (world.x, world.z, world.yaw) == pytest.approx(state[:3], abs=1e-9)
    assert world.targets == pytest.approx(state[3])
    assert world.joints == pytest.approx(state[4])
    world.set_actor_hp("hero", 120.0)
    world.command_velocity(forward=1.0)
    assert world._motion_hold is not None


def test_monster_grudges_last_attacker_over_nearer_target():
    scene = '''spec_version = 1
name = "monster-grudge"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.0, 0.0, 1.3]
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [0.0, 0.0, 0.8]
yaw_deg = 0
'''
    rig = _build(scene)
    world = rig.world
    agent = world._monster_agents[0]
    world.step(1.0 / 60.0)
    # Fuxi is nearer (0.5 m) than the hero (0.8 m) before anyone is attacked.
    assert agent.target == "fuxi"

    assert world._resolve_strike_hits() == ["spider"]
    assert world._last_attackers["spider"] == "hero"
    world.step(1.0 / 60.0)
    assert agent.target == "hero"
    assert _actors(world)["spider"]["hp"] == pytest.approx(62.0)

    # Grudge persists even when the attacker moves far away.
    with world._lock:
        world.x, world.z = 5.0, 5.0
    world.step(1.0 / 60.0)
    assert agent.target == "hero"

    # Once the attacker dies the monster falls back to the nearest target.
    world.set_actor_hp("hero", 0.0)
    world.step(1.0 / 60.0)
    assert agent.target == "fuxi"


def test_monster_speed_and_stop_distance_tuning_apply():
    scene = '''spec_version = 1
name = "slow-monster"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.88, 0.0]
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [-0.85, 0.0, 0.18]
role = "monster"
monster = { speed = 0.2, turn_rate = 45.0, stop_distance = 0.7 }
'''
    rig = _build(scene)
    world = rig.world
    spider = world.instance_worlds["spider"]
    motion = rig.instances["spider"][2].motion()
    assert motion is not None
    for _ in range(300):
        world.step(1.0 / 60.0)
    assert _distance(spider, world.x, world.z) == pytest.approx(0.7, abs=0.03)
    assert _facing_error(spider, motion, world.x, world.z) < math.radians(6.0)
