"""Scene weather, not robot-local timers."""
import io
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image, ImageStat

from pymybot.robot import Robot
from pymybot.sim import SimWorld, build_rig_from_spec, render_camera
from pymybot.world_spec import WeatherSpec, WorldSpecError, load_world_spec, parse_world_spec

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos"
SPIDER = DEMO / "sim_spider"
SQL = (SPIDER / "spider_sim.sql").read_text(encoding="utf-8")
SENSOR = """
CREATE TABLE RainSensor(name String, I2C String, address String);
INSERT INTO RainSensor(name, I2C, address) VALUES ('rain', '$i2c-sim', '0x31');
"""


@pytest.mark.parametrize("bad", ["rain_mm_h=-1", "rain_mm_h=501", "rain_mm_h=nan", "rain_mm_h=true",
                                 "thunder_mean_s=1", "thunder_mean_s=inf", "seed=-1", "snow=1"])
def test_bad_weather(bad):
    with pytest.raises(WorldSpecError, match="weather"):
        parse_world_spec('spec_version=1\nname="bad"\n[weather]\n' + bad)


def test_weather_world_and_sensor_through_robot():
    spec = load_world_spec(DEMO / "weather_world.toml")
    assert spec.weather == WeatherSpec(35, 8, 7)
    robot = Robot(SQL + SENSOR, module_paths=[SPIDER / "modules", ROOT / "tests/fixtures/basic"],
                  world_spec=spec)
    robot.active()
    try:
        sensor = next(v for v in robot.registry.values() if v.name == "rain")
        assert sensor.read()["rain_mm_h"] == 35
    finally:
        robot.deactivate()


def test_thunder_is_repeatable_independent_of_capture_and_step_size():
    assert "weather" not in SimWorld().snapshot()
    a, b = (SimWorld(weather=WeatherSpec(0, 2, 17)) for _ in range(2))
    assert 1 <= a._next_strike <= 3
    a.step(10)
    for _ in range(100):
        b.step(0.1)
        b.snapshot()
    assert a.snapshot()["weather"] == b.snapshot()["weather"]
    assert 3 <= a.snapshot()["weather"]["strike"] <= 10
    assert a._next_strike == b._next_strike
    a.step(a._next_strike - a.t + 0.001)
    assert a.snapshot()["weather"]["flash"] > 0.99
    a.step(0.4)
    assert a.snapshot()["weather"]["flash"] == pytest.approx(0.5, abs=0.002)
    a.step(0.4)
    assert a.snapshot()["weather"]["flash"] == 0


def test_lightning_casts_a_ground_shadow(monkeypatch):
    import os
    import sys
    pytest.importorskip("mujoco")
    if sys.platform.startswith("linux") and not os.getenv("DISPLAY") and os.getenv("MUJOCO_GL") not in ("egl", "osmesa"):
        pytest.skip("requires an offscreen GL provider")
    import numpy as np
    from pymybot import mujoco_camera
    model = '''model_version=1
[parts.post]
primitive="cube"
position=[0,0.16,0]
scale=[1,3.2,1]
color="red"
'''
    spec = parse_world_spec('''spec_version=1
name="shadow"
joints=[]
[physics]
backend="mujoco"
[weather]
thunder_mean_s=8
[view]
light_intensity=0.2
[view.floor]
grid_lines=0
[[instances]]
id="post"
model="post.toml"
position=[0,0,-0.7]
''', model_resolver=lambda _: model)
    world = build_rig_from_spec(spec).world
    world._last_strike = world.t
    def photo():
        return np.asarray(Image.open(io.BytesIO(render_camera(world, 320, 240))), dtype=float)
    shadow = photo()
    original = mujoco_camera._visuals

    def no_shadows(mj, model, scene, *args):
        original(mj, model, scene, *args)
        scene.flags[mj.mjtRndFlag.mjRND_SHADOW] = 0

    monkeypatch.setattr(mujoco_camera, "_visuals", no_shadows)
    direct = photo()
    # The camera looks along -Z. The post ends at x=177; the lit ground
    # behind and to its right is occluded only from the light's viewpoint.
    delta = (direct - shadow).mean(axis=2)
    assert np.count_nonzero(delta[140:180, 179:225] > 40) > 40
    assert not np.any(delta[:25])
    assert not world._engine.model.light_castshadow.any()


def test_items_cast_shadow_without_thunder(monkeypatch):
    import os
    import sys
    pytest.importorskip("mujoco")
    if sys.platform.startswith("linux") and not os.getenv("DISPLAY") and os.getenv("MUJOCO_GL") not in ("egl", "osmesa"):
        pytest.skip("requires an offscreen GL provider")
    import numpy as np
    from pymybot import mujoco_camera
    model = '''model_version=1
[parts.post]
primitive="cube"
position=[0,0.16,0]
scale=[1,3.2,1]
color="red"
'''
    spec = parse_world_spec('''spec_version=1
name="shadow"
joints=[]
[physics]
backend="mujoco"
[view.floor]
grid_lines=0
[[instances]]
id="post"
model="post.toml"
position=[0,0,-0.7]
''', model_resolver=lambda _: model)
    world = build_rig_from_spec(spec).world
    assert "weather" not in world.snapshot()

    def photo():
        return np.asarray(Image.open(io.BytesIO(render_camera(world, 320, 240))), dtype=float)

    shadow = photo()
    original = mujoco_camera._visuals

    def no_shadows(mj, model, scene, *args):
        original(mj, model, scene, *args)
        scene.flags[mj.mjtRndFlag.mjRND_SHADOW] = 0

    monkeypatch.setattr(mujoco_camera, "_visuals", no_shadows)
    direct = photo()
    delta = (direct - shadow).mean(axis=2)
    assert np.count_nonzero(delta[140:180, 179:225] > 40) > 40
    assert not np.any(delta[:25])
    # The live solver model stays untouched; lighting lives on the camera copy.
    assert not world._engine.model.light_castshadow.any()
    assert not world._engine.model.light("sun").diffuse.any()


def test_active_instances_share_storm():
    spec = load_world_spec(DEMO / "autonomous_fuxi_world.toml")
    rig = build_rig_from_spec(replace(spec, weather=WeatherSpec(12, 2)), structure=SQL)
    rig.world.step(3)
    assert rig.world.instance_worlds
    for child in rig.world.instance_worlds.values():
        assert child.snapshot()["weather"] == rig.snapshot()["weather"]


@pytest.mark.parametrize("backend", ["kinematic", "mujoco"])
def test_rain_and_flash_on_camera(backend):
    if backend == "mujoco":
        pytest.importorskip("mujoco")
    spec = load_world_spec(DEMO / "weather_world.toml")
    spec = replace(spec, shape=replace(spec.shape, physics=replace(spec.shape.physics, backend=backend)))
    world = build_rig_from_spec(spec, structure=SQL).world

    def photo():
        return render_camera(world, 320, 240)

    start = photo()
    assert start == photo() and world.t == 0
    world.step(0.1)
    assert photo() != start
    world.step(world._next_strike - world.t + 0.001)
    flash = photo()
    world._last_strike = -float("inf")  # compare identical geometry and rain
    wet = photo()
    world.weather = WeatherSpec()
    dry = photo()
    assert wet != dry
    with Image.open(io.BytesIO(flash)) as flash_image, Image.open(io.BytesIO(wet)) as wet_image:
        flash_red = ImageStat.Stat(flash_image).mean[0]
        wet_red = ImageStat.Stat(wet_image).mean[0]
    assert flash_red > wet_red
