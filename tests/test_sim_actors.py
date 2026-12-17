"""Actor identity/stats: display names, max HP and attack in model/instance TOML."""
import math
from pathlib import Path

import pytest

from pymybot.sim import build_rig_from_spec
from pymybot.world_spec import (StatsSpec, WorldSpecError, load_world_spec,
                                parse_world_spec)

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos"

MINIMAL = """\
spec_version = 1
name = "unit"
[[joints]]
id = "a"
index = 0
neutral = 0.0
role = "hip"
"""


def _parse_scene(text):
    return parse_world_spec(text, model_resolver=lambda path: (DEMO / path).read_bytes(),
                            structure_resolver=lambda path: DEMO / path)


def test_demo_models_declare_display_names_and_stats():
    scene = load_world_spec(DEMO / "monster_world.toml")
    assert (scene.display_name, scene.stats) == ("游侠", StatsSpec(max_hp=120.0, attack=18.0))
    by_id = {item.id: item for item in scene.instances}
    assert (by_id["fuxi"].display_name, by_id["fuxi"].stats) == (
        "伏羲", StatsSpec(max_hp=150.0, attack=14.0))
    assert (by_id["spider"].display_name, by_id["spider"].stats) == (
        "机关蛛", StatsSpec(max_hp=80.0, attack=8.0))


def test_instance_overrides_merge_stats_and_display_name():
    parsed = _parse_scene('''spec_version = 1
name = "actor-overrides"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.88, 0.0]
display_name = "阿侠"
stats = { max_hp = 200.0 }
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.7, 0.0, 0.5]
scale = 0.25
display_name = "小伏羲"
stats = { max_hp = 40.0 }
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [-0.85, 0.0, 0.18]
stats = { attack = 3.5 }
''')
    assert (parsed.display_name, parsed.stats) == ("阿侠", StatsSpec(max_hp=200.0, attack=18.0))
    by_id = {item.id: item for item in parsed.instances}
    assert (by_id["fuxi"].display_name, by_id["fuxi"].stats) == (
        "小伏羲", StatsSpec(max_hp=40.0, attack=14.0))
    # Partial instance override keeps unspecified fields from the model.
    assert (by_id["spider"].display_name, by_id["spider"].stats) == (
        "机关蛛", StatsSpec(max_hp=80.0, attack=3.5))


def test_display_name_defaults_to_model_name_and_stats_default_to_legacy_values():
    spec = parse_world_spec(MINIMAL)
    assert spec.display_name == "unit"
    assert spec.stats == StatsSpec(max_hp=100.0, attack=0.0)


@pytest.mark.parametrize("model_name, expected", [
    ("wayfarer-hero", "游侠"),
    ("fuxi", "伏羲"),
    ("sim-spider", "机关蛛"),
])
def test_legacy_shipped_model_names_fall_back_to_chinese_display_names(model_name, expected):
    spec = parse_world_spec(MINIMAL.replace('name = "unit"', f'name = "{model_name}"'))
    assert spec.display_name == expected


@pytest.mark.parametrize("document", [
    'display_name = 12\n',
    'display_name = "   "\n',
    'display_name = "' + "x" * 33 + '"\n',
    'display_name = "a\\u0001b"\n',
    '[stats]\nmax_hp = 0\n',
    '[stats]\nmax_hp = -1\n',
    '[stats]\nattack = -0.5\n',
    '[stats]\nunknown = 1\n',
    'stats = "strong"\n',
])
def test_rejects_invalid_display_names_and_stats(document):
    text = MINIMAL.replace('name = "unit"\n', 'name = "unit"\n' + document)
    with pytest.raises(WorldSpecError, match="display_name|stats"):
        parse_world_spec(text)


def test_scene_instance_rejects_invalid_stats_and_display_name():
    for override in ('display_name = ""\n', 'stats = { max_hp = 0 }\n',
                     'stats = { power = 2 }\n'):
        text = f'''spec_version = 1
name = "bad-override"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.88, 0.0]
{override}'''
        with pytest.raises(WorldSpecError, match="hero|stats|display_name"):
            _parse_scene(text)


def test_snapshot_exposes_visible_actor_stats_and_tracks_structured_monster():
    rig = build_rig_from_spec(load_world_spec(DEMO / "monster_world.toml"))
    world = rig.world
    snapshot = world.snapshot()
    actors = {actor["id"]: actor for actor in snapshot["actors"]}
    assert list(actors) == ["hero", "fuxi", "spider"]
    assert actors["hero"]["name"] == "游侠"
    assert actors["hero"]["role"] == "human" and actors["hero"]["primary"] is True
    assert actors["fuxi"]["name"] == "伏羲" and actors["fuxi"]["role"] == "npc"
    assert actors["spider"]["name"] == "机关蛛" and actors["spider"]["role"] == "monster"
    assert actors["hero"]["position"] == [0.0, 0.0, 0.0]
    assert actors["hero"]["height"] == pytest.approx(1.34)
    assert actors["fuxi"]["position"] == [0.7, 0.0, 0.5]
    assert actors["fuxi"]["height"] == pytest.approx(1.69 * 0.25)
    assert actors["spider"]["height"] == pytest.approx(0.264)
    for ident, max_hp, attack in (("hero", 120.0, 18.0), ("fuxi", 150.0, 14.0),
                                  ("spider", 80.0, 8.0)):
        actor = actors[ident]
        assert (actor["max_hp"], actor["hp"], actor["attack"]) == (max_hp, max_hp, attack)
        assert actor["alive"] is True

    start = tuple(actors["spider"]["position"])
    for _ in range(120):
        world.step(1.0 / 60.0)
    moved = {actor["id"]: actor for actor in world.snapshot()["actors"]}["spider"]["position"]
    spider = world.instance_worlds["spider"]
    assert moved[0] == pytest.approx(spider.x, abs=1e-4)
    assert moved[2] == pytest.approx(spider.z, abs=1e-4)
    assert math.hypot(moved[0] - start[0], moved[2] - start[2]) > 0.3


def test_actor_hp_changes_are_bounded_and_reflected_in_snapshot():
    rig = build_rig_from_spec(load_world_spec(DEMO / "monster_world.toml"))
    world = rig.world
    assert world.set_actor_hp("spider", 20.0) == pytest.approx(20.0)
    actor = {item["id"]: item for item in world.snapshot()["actors"]}["spider"]
    assert (actor["hp"], actor["max_hp"], actor["alive"]) == (20.0, 80.0, True)
    assert world.set_actor_hp("spider", 999.0) == pytest.approx(80.0)
    assert world.set_actor_hp("spider", -5.0) == pytest.approx(0.0)
    actor = {item["id"]: item for item in world.snapshot()["actors"]}["spider"]
    assert (actor["hp"], actor["alive"]) == (0.0, False)
    with pytest.raises(KeyError):
        world.set_actor_hp("missing", 1.0)
    with pytest.raises(ValueError):
        world.set_actor_hp("spider", float("nan"))


def test_prop_roles_are_hidden_from_nameplates():
    rig = build_rig_from_spec(load_world_spec(DEMO / "autonomous_fuxi_world.toml"))
    actors = rig.world.snapshot()["actors"]
    assert sorted(actor["id"] for actor in actors) == ["fuxi-left", "fuxi-right"]
    assert all(actor["role"] == "npc" for actor in actors)
    assert all(actor["primary"] is False for actor in actors)
    assert all(actor["name"] == "伏羲" for actor in actors)

    scene = '''spec_version = 1
name = "hidden-npc"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.88, 0.0]
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.5, 0.0, 0.0]
role = "prop"
'''
    hidden = build_rig_from_spec(_parse_scene(scene)).world.snapshot()
    assert [actor["id"] for actor in hidden["actors"]] == ["hero"]
