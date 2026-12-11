"""P3: the scene and the camera read the world instead of hard-coding it.

Both used to carry their own copy of the robot: the camera drew four pillared
corners and the 3D view placed four legs from a literal array. A world spec
declares the legs and the props, so these tests pin that both renderers follow
the data and that the frame changes when the data does.
"""
import hashlib

import pytest

from pymybot.sim import (PALETTE, build_rig, palette_rgb, render_camera,
                         scene_legs)
from pymybot.world_spec import PropSpec


def _digest(world, **kwargs):
    return hashlib.sha256(render_camera(world, 200, 160, **kwargs)).hexdigest()


def test_the_camera_draws_the_props_the_world_declares():
    """Removing the props removes them from the frame."""
    rig = build_rig("spider")
    with_props = _digest(rig.world)
    rig.world.props = ()
    without_props = _digest(rig.world)
    assert with_props != without_props


def test_a_prop_the_spec_adds_reaches_the_frame():
    rig = build_rig("spider")
    before = _digest(rig.world)
    rig.world.props = tuple(rig.world.props) + (
        PropSpec(id="extra", kind="camera_pillar", position=(0.0, 0.0, 2.0),
                 height=2.0, color="white"),)
    assert _digest(rig.world) != before


def test_a_prop_without_a_height_is_not_drawn():
    """A floor marker has no pillar; the camera only draws what has a height."""
    rig = build_rig("spider")
    pillars_only = tuple(p for p in rig.world.props if p.height is not None)
    rig.world.props = pillars_only
    first = _digest(rig.world)
    rig.world.props = pillars_only + (
        PropSpec(id="flat", kind="floor_marker", position=(1.0, 0.0, 1.0),
                 height=None, color="red"),)
    assert _digest(rig.world) == first


def test_the_camera_settings_come_from_the_spec():
    from pymybot.world_spec import CameraSpec
    rig = build_rig("spider")
    wide = render_camera(rig.world, 200, 160, camera=CameraSpec(grid_extent=1))
    narrow = render_camera(rig.world, 200, 160, camera=CameraSpec(grid_extent=12))
    assert wide != narrow


def test_the_palette_resolves_named_colours():
    assert palette_rgb("red") == PALETTE["red"]
    assert palette_rgb("green") != palette_rgb("red")
    assert palette_rgb("not_a_colour", (1, 2, 3)) == (1, 2, 3)


def test_the_scene_describes_the_legs_the_world_carries():
    rig = build_rig("spider")
    scene = rig.snapshot()["scene"]
    assert [leg["id"] for leg in scene["legs"]] == [leg.id for leg in rig.world.shape.legs]
    for leg, spec in zip(scene["legs"], rig.world.shape.legs):
        assert leg["x"] == round(spec.hip_x * 1000.0, 1)
        assert leg["z"] == round(spec.hip_z * 1000.0, 1)
        assert leg["yaw"] == round(spec.yaw, 1)


def test_a_body_with_no_legs_yields_an_empty_scene():
    """The generic world has no legs; the scene says so instead of inventing four."""
    rig = build_rig("default")
    scene = rig.snapshot()["scene"]
    assert scene["legs"] == []
    assert scene["props"] == []


def test_scene_legs_carries_the_current_angles():
    rig = build_rig("spider")
    rig.world.set_joint(0, 120.0)
    rig.world.step(1.0)
    state = rig.snapshot()
    values = scene_legs(state)
    assert len(values) == 4
    assert abs(values[0]["hip"] - 120.0) <= 1.0


def test_scene_legs_needs_no_reordering():
    """Each entry is keyed by leg id, so the scene never sees a positional order."""
    rig = build_rig("spider")
    state = rig.snapshot()
    values = scene_legs(state)
    ids = [leg["id"] for leg in state["scene"]["legs"]]
    assert [value["id"] for value in values] == ids
    assert set(ids) == {"rb", "lb", "lf", "rf"}


def test_the_qml_draws_the_legs_the_world_sends():
    """The scene must not go back to a hard-coded four-leg layout."""
    from pathlib import Path
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").read_text(encoding="utf-8")
    assert "model: view.sceneLegs.length" in qml
    assert "view.sceneLegs[index]" in qml
    # The old literals: a fixed leg count and an inline mount table.
    assert "model: 4" not in qml
    assert "yaw: -50.7" not in qml
    assert "legHip[index]" not in qml


def test_the_qml_resolves_legs_by_id_not_by_position():
    from pathlib import Path
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").read_text(encoding="utf-8")
    assert "function orderIndex(id)" in qml
    assert "view.hipOf(conf.id)" in qml
    assert "view.clawOf(conf.id)" in qml


def test_the_qml_parses():
    """A QML syntax error would only surface at GUI start-up, so check it here."""
    import os
    from pathlib import Path

    pytest.importorskip("PySide6")
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").resolve()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(qml)))
    errors = [error.toString() for error in component.errors()]
    assert not errors, errors
