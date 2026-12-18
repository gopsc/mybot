"""Configurable front-cone strike damage for the primary character."""
from pathlib import Path

import pytest

from pymybot.sim import build_rig_from_spec
from pymybot.world_spec import (AttackSpec, WorldSpecError, load_world_spec,
                                parse_world_spec)

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos"
SQL = (DEMO / "sim_hero" / "hero_sim.sql").read_text(encoding="utf-8")


def _scene(hero_extra="", extra_instances=""):
    text = ('spec_version = 1\nname = "combat"\nprimary = "hero"\n'
            '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
            'position = [0.0, 0.0, 0.0]\nscale = 1.0\n' + hero_extra + '\n'
            '[[instances]]\nid = "target-front"\nmodel = "sim_spider/spider_world.toml"\n'
            'position = [0.1, 0.0, 0.9]\n'
            '[[instances]]\nid = "target-back"\nmodel = "sim_spider/spider_world.toml"\n'
            'position = [0.0, 0.0, -0.9]\n'
            '[[instances]]\nid = "target-side"\nmodel = "sim_spider/spider_world.toml"\n'
            'position = [0.9, 0.0, 0.0]\n'
            '[[instances]]\nid = "target-far"\nmodel = "sim_spider/spider_world.toml"\n'
            'position = [0.0, 0.0, 1.9]\n' + extra_instances)
    spec = parse_world_spec(
        text, model_resolver=lambda path: (DEMO / path).read_bytes(),
        structure_resolver=lambda path: DEMO / path)
    return build_rig_from_spec(spec, structure=SQL)


def _crouch(world):
    for index, value in ((0, 529.0), (1, 313.0), (3, 529.0), (4, 313.0)):
        world.targets[index] = value


def _uncrouch(world):
    world.targets[1] = 90.0
    world.targets[4] = 90.0


def _actors(world):
    return {item["id"]: item for item in world.snapshot()["actors"]}


def test_hero_model_attack_settings_parse_with_defaults():
    spec = load_world_spec(DEMO / "sim_hero" / "hero.toml")
    assert spec.attack == AttackSpec(range=1.4, arc=90.0, targets=1, damage=None,
                                     accuracy=1.0, min_accuracy=1.0)
    assert spec.stats.attack == 18.0
    assert load_world_spec(DEMO / "sim_spider" / "spider_world.toml").attack == AttackSpec()


def test_instance_attack_override_merges_fields():
    rig = _scene('attack = { range = 0.8, damage = 25.0 }\n')
    spec = rig.world
    # The primary actor copied the active instance's merged attack config.
    actor = next(a for a in spec._actor_states if a.primary)
    assert actor.attack == AttackSpec(range=0.8, arc=90.0, targets=1, damage=25.0,
                                      accuracy=1.0, min_accuracy=1.0)
    assert rig.event_model is not None


@pytest.mark.parametrize("body", [
    "[attack]\nrange = 0\n",
    "[attack]\nrange = 101\n",
    "[attack]\narc = 0\n",
    "[attack]\narc = 361\n",
    "[attack]\ntargets = 0\n",
    "[attack]\ntargets = 17\n",
    "[attack]\ntargets = true\n",
    "[attack]\ndamage = -1\n",
    "[attack]\naccuracy = 1.1\n",
    "[attack]\nmin_accuracy = -0.1\n",
    "[attack]\naccuracy = 0.2\nmin_accuracy = 0.3\n",
    "[attack]\nunknown = 1\n",
])
def test_attack_settings_are_strictly_validated(body):
    model = ('spec_version = 1\nname = "bad-model"\nrole = "human"\n'
             '[[joints]]\nid = "a"\nindex = 0\nneutral = 0.0\nrole = "aux"\n'
             + body)
    with pytest.raises(WorldSpecError, match="attack"):
        parse_world_spec(model)


def test_invalid_instance_attack_override_is_rejected():
    for override in ("range = 0", "arc = 400", "targets = 0", "damage = -1", "power = 1"):
        scene = ('spec_version = 1\nname = "bad-override"\nprimary = "hero"\n'
                 '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
                 'position = [0.0, 0.0, 0.0]\nattack = { ' + override + ' }\n')
        with pytest.raises(WorldSpecError, match="attack"):
            parse_world_spec(scene, model_resolver=lambda path: (DEMO / path).read_bytes())


def test_legacy_shipped_model_without_stats_uses_builtin_combat_defaults():
    minimal = ('spec_version = 1\nname = "wayfarer-hero"\n'
               '[[joints]]\nid = "a"\nindex = 0\nneutral = 0.0\nrole = "aux"\n')
    spec = parse_world_spec(minimal)
    assert (spec.stats.max_hp, spec.stats.attack) == (120.0, 18.0)
    assert spec.attack == AttackSpec()


def test_strike_hits_only_nearest_enemy_in_front_cone_once():
    rig = _scene('attack = { range = 1.4, arc = 60.0, targets = 1, damage = 25.0 }\n')
    world = rig.world
    _crouch(world)
    for _ in range(45):
        world.step(1.0 / 60.0)
    actors = _actors(world)
    assert actors["target-front"]["hp"] == pytest.approx(55.0)   # 80 - 25
    assert actors["target-back"]["hp"] == pytest.approx(80.0)    # behind
    assert actors["target-side"]["hp"] == pytest.approx(80.0)    # outside arc
    assert actors["target-far"]["hp"] == pytest.approx(80.0)     # out of range

    # Holding the crouch past the timeline must not trigger another hit.
    for _ in range(60):
        world.step(1.0 / 60.0)
    assert _actors(world)["target-front"]["hp"] == pytest.approx(55.0)

    # A new crouch starts a new strike and hits once more.
    _uncrouch(world)
    world.step(1.0 / 60.0)
    world.step(1.0 / 60.0)
    _crouch(world)
    for _ in range(45):
        world.step(1.0 / 60.0)
    assert _actors(world)["target-front"]["hp"] == pytest.approx(30.0)


def test_attack_damage_defaults_to_stats_attack_and_targets_limit():
    extra = (
        '[[instances]]\nid = "target-front-2"\nmodel = "sim_spider/spider_world.toml"\n'
        'position = [-0.1, 0.0, 1.0]\n'
    )
    # No [attack] override on the instance: model uses range 1.4 / arc 90 /
    # targets 1, and damage falls back to [stats].attack = 18.
    rig = _scene("", extra)
    world = rig.world
    _crouch(world)
    for _ in range(45):
        world.step(1.0 / 60.0)
    actors = _actors(world)
    assert actors["target-front"]["hp"] == pytest.approx(62.0)
    assert actors["target-front-2"]["hp"] == pytest.approx(80.0)

    # targets = 2 hits both enemies in the cone, each for the configured damage.
    rig = _scene('attack = { targets = 2, damage = 12.5 }\n', extra)
    world = rig.world
    _crouch(world)
    for _ in range(45):
        world.step(1.0 / 60.0)
    actors = _actors(world)
    assert actors["target-front"]["hp"] == pytest.approx(67.5)
    assert actors["target-front-2"]["hp"] == pytest.approx(67.5)
    assert actors["target-back"]["hp"] == pytest.approx(80.0)


def test_accuracy_roll_is_deterministic_and_range_scaled():
    from types import SimpleNamespace
    from pymybot.sim import SimWorld

    attacker = SimpleNamespace(
        ident="archer", world=SimpleNamespace(t=4.0),
        attack=AttackSpec(range=8.0, accuracy=0.95, min_accuracy=0.20))
    target = SimpleNamespace(ident="spider")
    assert SimWorld._attack_hits(attacker, target, 0.0) == SimWorld._attack_hits(attacker, target, 0.0)
    far = SimWorld._attack_hits(attacker, target, 8.0)
    assert far == SimWorld._attack_hits(attacker, target, 8.0)
    assert attacker.attack.accuracy > attacker.attack.min_accuracy


def test_killing_an_enemy_marks_it_dead_and_skips_it_next_strike():
    extra = (
        '[[instances]]\nid = "target-front-2"\nmodel = "sim_spider/spider_world.toml"\n'
        'position = [-0.1, 0.0, 1.0]\n'
    )
    rig = _scene('attack = { targets = 1, damage = 25.0 }\n', extra)
    world = rig.world
    world.set_actor_hp("target-front", 10.0)
    _crouch(world)
    for _ in range(45):
        world.step(1.0 / 60.0)
    actors = _actors(world)
    assert actors["target-front"]["hp"] == pytest.approx(0.0)
    assert actors["target-front"]["alive"] is False
    assert actors["target-front-2"]["hp"] == pytest.approx(80.0)

    _uncrouch(world)
    world.step(1.0 / 60.0)
    world.step(1.0 / 60.0)
    _crouch(world)
    for _ in range(45):
        world.step(1.0 / 60.0)
    # Dead target-front is skipped; the next nearest live enemy is hit.
    actors = _actors(world)
    assert actors["target-front"]["hp"] == pytest.approx(0.0)
    assert actors["target-front-2"]["hp"] == pytest.approx(55.0)
