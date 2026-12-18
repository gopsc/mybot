"""Monster AI movement also plays the actor's walking animation script."""
import time
from pathlib import Path

import pytest

from pymybot.robot import Robot
from pymybot.world_spec import load_world_spec

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos" / "sim_spider"
BASIC = ROOT / "tests" / "fixtures" / "basic"


def test_monster_ai_animates_walk_natively_and_stops_with_stand_pose():
    robot = Robot.from_file(
        ROOT / "demos" / "sim_hero" / "hero_sim.sql",
        module_paths=[DEMO / "modules", BASIC],
        world_spec=load_world_spec(ROOT / "demos" / "monster_world.toml"),
    )
    # Legged monsters are animated directly by SimWorld, so no per-monster MT
    # script worker threads are spawned.
    assert robot._monster_animations == []
    with robot:
        child = robot._instance_robots["spider"]
        rest = list(child.sim.world.joints)
        deadline = time.monotonic() + 3.0
        walking = False
        while time.monotonic() < deadline:
            joints = robot.sim.snapshot()["instance_joints"]["spider"]
            if max(abs(a - b) for a, b in zip(joints, rest)) > 2.0:
                walking = True
                break
            time.sleep(0.02)
        assert walking, "monster AI did not start the walk animation"
        # Once the monster reaches its target the native gait blends back to
        # the neutral leg pose.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            joints = robot.sim.snapshot()["instance_joints"]["spider"]
            if max(abs(a - b) for a, b in zip(joints, rest)) < 1.0:
                break
            time.sleep(0.03)
        difference = max(abs(a - b) for a, b in zip(joints, rest))
        assert difference < 1.0
    assert child.state == "Inactive"


def test_scene_with_existing_walk_daemon_keeps_its_own_animation_worker():
    robot = Robot.from_file(
        ROOT / "demos" / "sim_hero" / "hero_sim.sql",
        module_paths=[DEMO / "modules", BASIC],
        world_spec=load_world_spec(ROOT / "demos" / "hero_world.toml"),
    )
    assert robot._monster_animations == []


def test_keyframe_retargeting_uses_smooth_follow_with_a_transient_speed_budget():
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import parse_world_spec

    spec = parse_world_spec('''
        spec_version = 1
        name = "keyframes"
        [physics]
        max_rate = 120.0
        [[joints]]
        id = "j"
        index = 0
        neutral = 0.0
        role = "aux"
    ''')
    world = build_rig_from_spec(spec).world
    world.set_joint(0, 60.0)  # first target: classic linear slew
    for _ in range(7):
        world.step(1.0 / 60.0)
    assert world.joints[0] == pytest.approx(14.0, abs=0.05)
    world.set_joint(0, -60.0)  # retarget inside the keyframe window
    peak = 0.0
    previous = world.joints[0]
    for _ in range(120):
        world.step(1.0 / 60.0)
        peak = max(peak, abs(world.joints[0] - previous) * 60.0)
        previous = world.joints[0]
    assert peak > 120.0  # animated joint is not clamped to the base rate
    assert world.joints[0] == pytest.approx(-60.0, abs=1e-6)


def test_frozen_joint_stays_frozen_even_when_retargeted():
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import parse_world_spec

    spec = parse_world_spec('''
        spec_version = 1
        name = "frozen-keyframes"
        [[joints]]
        id = "j"
        index = 0
        neutral = 0.0
        role = "aux"
        max_rate = 0.0
    ''')
    world = build_rig_from_spec(spec).world
    for target in (60.0, -60.0, 30.0):
        world.set_joint(0, target)
        for _ in range(6):
            world.step(1.0 / 60.0)
        assert world.joints[0] == 0.0


def test_waist_roll_follows_current_hip_joints_not_targets():
    import math

    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    hero = ROOT / "demos" / "sim_hero"
    rig = build_rig_from_spec(
        load_world_spec(hero / "hero.toml"),
        structure=(hero / "hero_sim.sql").read_text(encoding="utf-8"))
    world = rig.world
    index = {joint.id: joint.index for joint in world.shape.joints}
    waist = index["waist_roll"]
    world.set_joint(index["left_hip"], 103.0)
    world.set_joint(index["right_hip"], 77.0)
    world.step(0.001)
    # Targets differ by 26 deg (5.2 deg of sway), but the hips have barely
    # moved yet; the visual torso must follow the interpolated joints.
    assert abs(world.joints[waist]) < 0.5
    for _ in range(30):
        world.step(1.0 / 60.0)
    expected = math.degrees(0.20 * (math.radians(103.0 - 90.0)
                                    - math.radians(77.0 - 90.0)))
    assert world.joints[waist] == pytest.approx(expected, abs=0.2)
