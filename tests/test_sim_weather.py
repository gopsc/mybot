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
    # The flash decays linearly over 0.8 s after the last strike.
    decay = SimWorld(weather=WeatherSpec(0, 2, 17))
    decay._last_strike = decay.t
    assert decay.snapshot()["weather"]["flash"] == 1.0
    decay.step(0.4)
    assert decay.snapshot()["weather"]["flash"] == pytest.approx(0.5, abs=0.002)
    decay.step(0.4)
    assert decay.snapshot()["weather"]["flash"] == 0


def test_each_thunder_event_flashes_zero_to_three_times_at_average_interval():
    class Storm:
        def __init__(self, counts):
            self.counts = iter(counts)

        def uniform(self, low, high):
            assert (low, high) == (0.5, 1.5)
            return 1.0  # every gap is 1.0 x 2 s = 2 s

        def randint(self, low, high):
            assert (low, high) == (0, 3)
            return next(self.counts)

    world = SimWorld(weather=WeatherSpec(0, 2, 0))
    world._storm = Storm([0, 1, 2, 3])
    world._next_strike = 2.0

    world.step(2.0)  # 0 consecutive flashes: nothing happens
    assert world.snapshot()["weather"] == {"rain_mm_h": 0, "strike": 0, "flash": 0}
    assert world._next_strike == pytest.approx(4.0)

    world.step(2.0)  # 1 flash, then the flash decays over 0.8 s
    assert world.snapshot()["weather"]["strike"] == 1
    assert world.snapshot()["weather"]["flash"] == pytest.approx(1.0)
    world.step(0.4)
    assert world.snapshot()["weather"]["flash"] == pytest.approx(0.5, abs=0.002)
    world.step(0.4)
    assert world.snapshot()["weather"]["flash"] == 0

    world.step(6.0 - world.t + 0.001)  # 2 flashes, 2 s apart
    assert world.snapshot()["weather"]["strike"] == 2
    assert world.snapshot()["weather"]["flash"] > 0.99
    world.step(0.2)  # the second flash is not immediate
    assert world.snapshot()["weather"]["strike"] == 2
    assert world.snapshot()["weather"]["flash"] == pytest.approx(0.75, abs=0.003)
    world.step(8.0 - world.t + 0.001)
    assert world.snapshot()["weather"]["strike"] == 3
    assert world.snapshot()["weather"]["flash"] > 0.99

    world.step(10.0 - world.t + 0.001)  # 3 flashes, 2 s apart
    assert world.snapshot()["weather"]["strike"] == 4
    assert world.snapshot()["weather"]["flash"] > 0.99
    world.step(2.0)
    assert world.snapshot()["weather"]["strike"] == 5
    assert world.snapshot()["weather"]["flash"] > 0.99
    world.step(2.0)
    assert world.snapshot()["weather"]["strike"] == 6
    assert world.snapshot()["weather"]["flash"] > 0.99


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
