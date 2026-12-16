"""Monster AI movement also plays the actor's walking animation script."""
import time
from pathlib import Path

from pymybot.robot import Robot
from pymybot.world_spec import load_world_spec

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos" / "sim_spider"
BASIC = ROOT / "tests" / "fixtures" / "basic"


def test_monster_ai_plays_walk_script_and_stops_with_stand_pose():
    robot = Robot.from_file(
        ROOT / "demos" / "sim_hero" / "hero_sim.sql",
        module_paths=[DEMO / "modules", BASIC],
        world_spec=load_world_spec(ROOT / "demos" / "monster_world.toml"),
    )
    assert [animation.ident for animation in robot._monster_animations] == ["spider"]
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
        # Once the monster reaches the target the final stand script restores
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
