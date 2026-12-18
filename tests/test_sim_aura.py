"""Timed actor auras: configuration, timing, snapshot and scene integration."""
from pathlib import Path

import pytest

from pymybot.sim import build_rig_from_spec
from pymybot.world_spec import (AuraSpec, WorldSpecError, load_world_spec,
                                parse_world_spec)

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos"

MINIMAL = """\
spec_version = 1
name = "aura-unit"
[[joints]]
id = "a"
index = 0
neutral = 0.0
role = "aux"
"""


def _models(path):
    return (DEMO / path).read_bytes()


def _scene(text):
    spec = parse_world_spec(text, model_resolver=_models,
                            structure_resolver=lambda path: DEMO / path)
    return build_rig_from_spec(spec), spec


def _scene_text(instances, primary="hero"):
    return ("spec_version = 1\nname = \"aura-scene\"\nprimary = \"" + primary + "\"\n"
            + instances)


def test_aura_spec_defaults_and_fuxi_model_config():
    defaults = AuraSpec()
    assert (defaults.delay, defaults.duration, defaults.radius,
            defaults.color, defaults.intensity) == (10.0, 4.0, 0.8, "amber", 2.0)
    assert (defaults.interval, defaults.heal, defaults.damage) == (0.0, 0.0, 0.0)
    spec = load_world_spec(DEMO / "sim_fuxi" / "fuxi.toml")
    assert spec.aura == AuraSpec(delay=5.0, duration=4.0, radius=1.6,
                                 color="amber", intensity=4.4,
                                 interval=10.0, heal=40.0, damage=10.0)


@pytest.mark.parametrize(("body", "field"), [
    ("[aura]\nunknown = 1\n", r"aura has unknown key.*unknown"),
    ('[aura]\ndelay = "soon"\n', r"aura\.delay"),
    ("[aura]\ndelay = -1\n", r"aura\.delay"),
    ("[aura]\nduration = 0\n", r"aura\.duration"),
    ("[aura]\nradius = 0.01\n", r"aura\.radius"),
    ("[aura]\nintensity = -0.1\n", r"aura\.intensity"),
    ("[aura]\nintensity = 21\n", r"aura\.intensity"),
    ('[aura]\ncolor = "purple"\n', r"aura\.color"),
    ("[aura]\ninterval = -1\n", r"aura\.interval"),
    ("[aura]\ninterval = 0.01\n", r"aura\.interval"),
    ("[aura]\nheal = -0.1\n", r"aura\.heal"),
    ("[aura]\ndamage = -1\n", r"aura\.damage"),
])
def test_aura_fields_are_strictly_validated(body, field):
    with pytest.raises(WorldSpecError, match=field):
        parse_world_spec(MINIMAL + "\n" + body)


def test_aura_hex_color_is_normalised_and_partial_table_uses_defaults():
    spec = parse_world_spec(MINIMAL + '\n[aura]\ncolor = "#00FF80"\n')
    assert spec.aura.delay == 10.0
    assert spec.aura.color == "#00ff80"
    assert spec.aura.radius == 0.8


def test_scene_primary_fuxi_releases_aura_after_its_delay():
    rig, _spec = _scene(_scene_text('''\
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [1.2, 0.0, -0.5]
yaw_deg = 90
''', primary="fuxi"))
    world = rig.world
    assert "auras" not in world.snapshot()

    world.step(4.99)
    assert "auras" not in world.snapshot()
    world.step(0.02)
    active = world.snapshot()["auras"]
    assert len(active) == 1
    aura = active[0]
    assert aura["id"] == "fuxi" and aura["primary"] is True
    assert aura["x"] == pytest.approx(1.2)
    assert aura["z"] == pytest.approx(-0.5)
    assert aura["y"] == pytest.approx(0.845, abs=0.05)
    assert aura["radius"] == pytest.approx(1.6)
    assert aura["intensity"] == pytest.approx(4.4)
    assert aura["progress"] == pytest.approx(0.0025, abs=0.003)
    assert aura["color"] == "#ffbe5a"
    assert (aura["r"], aura["g"], aura["b"]) == pytest.approx(
        (1.0, 0.7451, 0.3529), abs=1e-3)

    world.step(0.99)
    assert world.snapshot()["auras"][0]["progress"] == pytest.approx(0.25, abs=0.01)
    world.step(3.1)
    assert world.t > 9.0
    assert "auras" not in world.snapshot()


def test_instance_aura_overrides_are_partial_and_multiple_actors_coexist():
    rig, _spec = _scene(_scene_text('''\
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
scale = 0.25
[[instances]]
id = "fuxi-default"
model = "sim_fuxi/fuxi.toml"
position = [-1.0, 0.0, 0.2]
aura = { delay = 10.0 }
[[instances]]
id = "fuxi-early"
model = "sim_fuxi/fuxi.toml"
position = [1.0, 0.2, -0.3]
aura = { delay = 2.0, duration = 50.0, radius = 1.5, color = "#00ff80", intensity = 3.5 }
[[instances]]
id = "fuxi-quiet"
model = "sim_fuxi/fuxi.toml"
position = [0.0, 0.0, 2.0]
aura = { delay = 0.0, duration = 100.0, intensity = 0.0 }
'''))
    world = rig.world
    world.step(2.01)
    active = {item["id"]: item for item in world.snapshot()["auras"]}
    assert set(active) == {"fuxi-early"}
    early = active["fuxi-early"]
    assert early["primary"] is False
    assert early["x"] == pytest.approx(1.0)
    assert early["y"] == pytest.approx(0.2 + 0.845, abs=0.05)
    assert early["z"] == pytest.approx(-0.3)
    assert early["radius"] == pytest.approx(1.5)
    assert early["intensity"] == pytest.approx(3.5)
    assert early["color"] == "#00ff80"
    assert (early["r"], early["g"], early["b"]) == pytest.approx(
        (0.0, 1.0, 0.50196), abs=1e-3)

    world.t = 10.5
    active = {item["id"]: item for item in world.snapshot()["auras"]}
    assert set(active) == {"fuxi-default", "fuxi-early"}
    default = active["fuxi-default"]
    assert default["radius"] == pytest.approx(1.6)
    assert default["intensity"] == pytest.approx(4.4)
    assert default["color"] == "#ffbe5a"
    assert default["progress"] == pytest.approx(0.125)
    assert active["fuxi-early"]["progress"] == pytest.approx(0.17)


def test_fresh_rig_resets_aura_clock_after_reload():
    cases = [
        _scene_text('''\
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.0, 0.0, 0.0]
''', primary="fuxi"),
        _scene_text('''\
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
scale = 0.25
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [1.0, 0.0, 0.0]
'''),
    ]
    for text in cases:
        first, spec = _scene(text)
        first.world.step(5.1)
        assert first.world.snapshot().get("auras")
        second = build_rig_from_spec(spec)
        assert "auras" not in second.world.snapshot()
        second.world.step(4.99)
        assert "auras" not in second.world.snapshot()


def test_standalone_model_aura_and_root_motion():
    rig = build_rig_from_spec(load_world_spec(DEMO / "sim_fuxi" / "fuxi.toml"))
    world = rig.world
    world.command_velocity(forward=0.1, right=0.0, step_distance=None)
    world.step(10.2)
    # The standalone model stays inside its 4 m floor (half extent 2.0).
    assert world.x == pytest.approx(1.02, abs=0.02)
    world.t = 15.2
    active = world.snapshot().get("auras")
    assert active and len(active) == 1
    aura = active[0]
    assert aura["id"] == "primary" and aura["primary"] is True
    assert aura["progress"] == pytest.approx(0.05, abs=0.001)
    assert aura["x"] == pytest.approx(world.x, abs=1e-4)
    assert aura["z"] == pytest.approx(world.z, abs=1e-4)
    # Periodic aura: each visible window lasts its duration.
    world.t = 16.0
    assert world.snapshot()["auras"][0]["progress"] == pytest.approx(0.25)
    world.t = 19.0
    assert "auras" not in world.snapshot()


def test_structured_instance_aura_follows_child_world_and_scale():
    rig, _spec = _scene(_scene_text('''\
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [3.0, 0.0, 0.0]
scale = 0.25
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_sim.sql"
position = [-0.5, 0.12, 0.2]
scale = 0.5
role = "prop"
aura = { delay = 0.0, duration = 10.0, radius = 1.2, color = "cyan", intensity = 2.0 }
'''))
    world = rig.world
    child = world.instance_worlds["spider"]
    motion = rig.instances["spider"][2].motion()
    motion.hold(forward=0.4)
    for _ in range(30):
        world.step(1.0 / 60.0)
    active = world.snapshot().get("auras")
    assert active and len(active) == 1
    aura = active[0]
    assert aura["id"] == "spider" and aura["primary"] is False
    assert aura["x"] == pytest.approx(child.x, abs=1e-4)
    assert aura["z"] == pytest.approx(child.z, abs=1e-4)
    assert (child.x, child.z) != pytest.approx((-0.5, 0.2))
    assert aura["y"] > 0.02
    assert aura["radius"] == pytest.approx(1.2)
    assert aura["color"] == "#6edce6"


def test_repeating_aura_heals_allies_and_damages_enemies_in_radius():
    rig, _spec = _scene(_scene_text('''\
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.6]
scale = 0.25
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.0, 0.0, 0.0]
scale = 0.25
aura = { delay = 1.0, duration = 2.0, interval = 4.0, radius = 0.8, heal = 15.0, damage = 10.0, intensity = 2.0 }
[[instances]]
id = "spider-in"
model = "sim_spider/spider_world.toml"
position = [0.0, 0.0, -0.4]
[[instances]]
id = "spider-out"
model = "sim_spider/spider_world.toml"
position = [0.0, 0.0, -1.2]
'''))
    world = rig.world
    world.set_actor_hp("hero", 50.0)
    world.set_actor_hp("fuxi", 140.0)

    def hp():
        return {actor["id"]: actor["hp"] for actor in world.snapshot()["actors"]}

    world.step(0.99)
    assert hp() == {"hero": 50.0, "fuxi": 140.0,
                    "spider-in": 80.0, "spider-out": 80.0}
    world.step(0.02)  # first pulse at t=1.0
    assert hp() == {"hero": 65.0, "fuxi": 155.0,
                    "spider-in": 70.0, "spider-out": 80.0}
    assert world._last_attackers["spider-in"] == "fuxi"
    active = world.snapshot()["auras"]
    assert active and active[0]["id"] == "fuxi"
    assert active[0]["progress"] == pytest.approx(0.005, abs=0.01)

    world.step(3.49)  # t=4.5, between pulses and outside the 2 s halo
    assert hp() == {"hero": 65.0, "fuxi": 155.0,
                    "spider-in": 70.0, "spider-out": 80.0}
    assert "auras" not in world.snapshot()
    world.step(0.51)  # t=5.01, second pulse
    assert hp() == {"hero": 80.0, "fuxi": 170.0,
                    "spider-in": 60.0, "spider-out": 80.0}

    # A dead caster stops both the aura and its pulses.
    world.set_actor_hp("fuxi", 0.0)
    world.step(4.0)  # t=9.01 would be the third pulse
    assert hp() == {"hero": 80.0, "fuxi": 0.0,
                    "spider-in": 60.0, "spider-out": 80.0}
    assert "auras" not in world.snapshot()


def test_scene_rejects_malformed_instance_aura_table():
    text = _scene_text('''\
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.0, 0.0, 0.0]
aura = { delay = 1.0, bogus = 2 }
''', primary="fuxi")
    with pytest.raises(WorldSpecError, match=r"instances\[0\]\.aura has unknown key.*bogus"):
        parse_world_spec(text, model_resolver=_models)
