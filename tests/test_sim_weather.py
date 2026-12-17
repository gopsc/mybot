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


def test_active_instances_share_storm():
    spec = load_world_spec(DEMO / "autonomous_fuxi_world.toml")
    rig = build_rig_from_spec(replace(spec, weather=WeatherSpec(12, 2)), structure=SQL)
    rig.world.step(3)
    assert rig.world.instance_worlds
    for child in rig.world.instance_worlds.values():
        assert child.snapshot()["weather"] == rig.snapshot()["weather"]


def test_rain_and_flash_on_camera():
    spec = load_world_spec(DEMO / "weather_world.toml")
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
        # A localized blue halo in the sky, not just a brighter floor.
        sky = (0, 0, 320, 45)
        pixels = list(zip(flash_image.crop(sky).getdata(), wet_image.crop(sky).getdata()))
        assert any(a[2] - a[0] > b[2] - b[0] + 15 for a, b in pixels)
        assert sum(a == b for a, b in pixels) > len(pixels) * 0.75
    assert flash_red > wet_red
