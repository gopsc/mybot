"""World-owned surface assets and background, including both camera paths."""
import io
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image, ImageStat

from pymybot.sim import build_rig_from_spec, render_camera
from pymybot.world_spec import WorldSpecError, load_world_spec, parse_world_spec

SCENE = '''spec_version = 1
name = "ground"
primary = "robot"
[view]
background_color = "#1641c2"
[view.floor]
texture = "ground.png"
tile_size = 0.5
[[instances]]
id = "robot"
model = "models/body.toml"
position = [0, 0.12, 0]
'''
MODEL = '''spec_version = 1
name = "body"
joints = []
[view.floor]
grid_lines = 31
grid_step = 0.25
'''


def test_world_surface_resolves_from_scene(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models/body.toml").write_text(MODEL, encoding="utf-8")
    entry = tmp_path / "scene.toml"
    entry.write_text(SCENE, encoding="utf-8")
    with pytest.raises(WorldSpecError):
        load_world_spec(entry)
    Image.new("RGB", (16, 16), "green").save(tmp_path / "ground.png")
    spec = load_world_spec(entry)
    floor = spec.view.parts["floor"]
    assert Path(floor["texture"]) == tmp_path / "ground.png"
    assert floor["tile_size"] == 0.5 and floor["grid_lines"] == 31
    assert "texture" not in load_world_spec(tmp_path / "models/body.toml").view.parts["floor"]
    assert build_rig_from_spec(spec).snapshot()["scene"]["backgroundColor"] == "#1641c2"
    sky = parse_world_spec(SCENE.replace("#1641c2", "sky"), model_resolver=lambda _: MODEL)
    assert sky.view.background_color == "sky"
    with pytest.raises(WorldSpecError, match="world"):
        parse_world_spec(SCENE, model_resolver=lambda _: MODEL + 'texture = "in-model.png"\n')


@pytest.mark.parametrize("old,new", [("ground.png", "../bad.png"), ("ground.png", "bad.svg"),
                                     ("0.5", "0"), ("0.5", "inf"), ("#1641c2", "#zzz")])
def test_invalid_surface(old, new):
    with pytest.raises(WorldSpecError):
        parse_world_spec(SCENE.replace(old, new), model_resolver=lambda _: MODEL)


@pytest.mark.parametrize("backend", ["kinematic", "mujoco"])
def test_surface_light_and_background_pixels(tmp_path, backend):
    if backend == "mujoco":
        pytest.importorskip("mujoco")
        if sys.platform.startswith("linux") and not os.getenv("DISPLAY") and os.getenv("MUJOCO_GL") not in ("egl", "osmesa"):
            pytest.skip("requires an offscreen GL provider")
    tile = Image.new("RGB", (32, 32), (224, 30, 10))
    tile.paste((110, 25, 15), (0, 0, 16, 32))
    tile.save(tmp_path / "ground.png")
    entry = tmp_path / "world.toml"
    entry.write_text('spec_version=1\nname="demo"\njoints=[]\n[physics]\nbackend="' + backend +
                     '"\n[view]\nbackground_color="#1641c2"\n[view.floor]\ntexture="ground.png"\ntile_size=0.5\n',
                     encoding="utf-8")
    from pymybot.world_spec import WeatherSpec
    spec = replace(load_world_spec(entry), weather=WeatherSpec(thunder_mean_s=8))
    world = build_rig_from_spec(spec).world

    def frame():
        return Image.open(io.BytesIO(render_camera(world, 320, 240)))
    day = frame()
    world.view = replace(world.view, light_intensity=0.15)
    dim = frame()
    assert day.getpixel((160, 10)) == pytest.approx((22, 65, 194), abs=2)
    assert dim.getpixel((160, 10)) == day.getpixel((160, 10))
    area = (15, 170, 305, 230)
    bright = ImageStat.Stat(day.crop(area))
    assert bright.mean[0] > 3 * bright.mean[1]
    assert bright.stddev[0] > 15
    assert ImageStat.Stat(dim.crop(area)).mean[0] < bright.mean[0] / 2
    world._last_strike = world.t
    lit = frame()
    assert lit.getpixel((160, 10)) == dim.getpixel((160, 10))
    assert ImageStat.Stat(lit.crop(area)).mean[0] > bright.mean[0] * 0.8
    world._last_strike = -float("inf")
    assert frame().tobytes() == dim.tobytes()
