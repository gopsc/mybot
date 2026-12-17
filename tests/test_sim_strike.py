"""Main-actor strike presentation timeline exposed in snapshots."""
from pathlib import Path

import pytest

from pymybot.sim import build_rig_from_spec
from pymybot.world_spec import parse_world_spec

ROOT = Path(__file__).resolve().parents[1]
SQL = (ROOT / "demos" / "sim_hero" / "hero_sim.sql").read_text(encoding="utf-8")


def _hero_rig():
    scene = ('spec_version = 1\nname = "hero-strike"\nprimary = "hero"\n'
             '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
             'position = [0.0, 0.0, 0.0]\nscale = 1.0\n')
    spec = parse_world_spec(
        scene, model_resolver=lambda path: (ROOT / "demos" / path).read_bytes())
    return build_rig_from_spec(spec, structure=SQL)


def test_attack_publishes_strike_timeline_and_clears():
    rig = _hero_rig()
    world = rig.world
    assert "strike" not in world.snapshot()

    # Same knee-crouch cue the attack.mt script produces.
    for index, value in ((0, 529.0), (1, 313.0), (3, 529.0), (4, 313.0)):
        world.targets[index] = value

    strikes = []
    for _ in range(60):
        world.step(1.0 / 60.0)
        strike = world.snapshot().get("strike")
        if strike is not None:
            strikes.append(strike)
    assert strikes
    assert strikes[0]["phase"] == "windup"
    assert [item["progress"] for item in strikes] == sorted(
        item["progress"] for item in strikes)
    assert {item["phase"] for item in strikes} == {
        "windup", "thrust", "recover", "return"}
    assert strikes[-1]["progress"] > 0.9
    # The 0.88 s presentation timeline ends while the knees still crouch.
    assert "strike" not in world.snapshot()


def test_strike_state_requires_the_hero_visual_attack_joints():
    rig = _hero_rig()
    world = rig.world
    world._visual_joints = {}
    world.targets[1] = 313.0
    world.targets[4] = 313.0
    for _ in range(30):
        world.step(1.0 / 60.0)
    assert "strike" not in world.snapshot()
