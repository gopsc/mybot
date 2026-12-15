"""P3: the scene and the camera read the world instead of hard-coding it.

Both used to carry their own copy of the robot: the camera drew four pillared
corners and the 3D view placed four legs from a literal array. A world spec
declares the legs and the props, so these tests pin that both renderers follow
the data and that the frame changes when the data does.
"""
import hashlib
from pathlib import Path

import pytest

from pymybot.gui.jointmap import scene_legs
from pymybot.sim import PALETTE, build_rig, build_rig_from_spec, palette_rgb, render_camera
from pymybot.world_spec import PropSpec, load_world_spec


CALIBRATION = Path(__file__).resolve().parents[1] / "demos" / "camera_calibration_world.toml"


def _digest(world, **kwargs):
    return hashlib.sha256(render_camera(world, 200, 160, **kwargs)).hexdigest()


def test_the_camera_draws_the_calibration_scene_props():
    """The calibration targets reach both the scene snapshot and the camera."""
    rig = build_rig_from_spec(load_world_spec(CALIBRATION))
    props = rig.snapshot()["scene"]["props"]
    assert len(props) == 4
    assert all(prop["kind"] == "camera_pillar" and prop["position"][1] == 0 for prop in props)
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


def test_the_scene_carries_the_link_lengths():
    """The view must be told how long the limbs are, or it draws its own idea."""
    rig = build_rig("spider")
    physics = rig.world.shape.physics
    for leg in rig.snapshot()["scene"]["legs"]:
        assert leg["armLength"] == round(physics.hip_arm * 1000.0, 1)
        assert leg["limbLength"] == round(physics.limb * 1000.0, 1)
        assert leg["y"] == round(physics.stand_height * 1000.0, 1)


def test_the_rendered_leg_reaches_as_far_as_the_simulated_one():
    """The foot the view draws must land where the physics puts it.

    The view used to carry its own link lengths (an 80 mm arm and an 85 mm
    shin), so its feet sat 15 mm above the floor and 110 mm short of where the
    simulation had them. Compare the two chains directly.
    """
    import math

    rig = build_rig("spider")
    world = rig.world
    scene = rig.snapshot()["scene"]

    def rendered_foot(leg):
        """Foot offset from the leg root, in mm, following the QML chain.

        The shin runs from the thigh pivot to the foot node, and the claws end
        it, so shin + claw must equal the limb length -- not limb plus a claw.
        """
        yaw = math.radians(leg["yaw"])
        claw = 26.0
        shin = max(8.0, leg["limbLength"] - claw)
        tilt = math.radians(10.0)          # QML: 10 + thighDelta (0 at neutral)
        down = -(shin + claw)
        px = leg["armLength"] - down * math.sin(tilt)
        py = down * math.cos(tilt)
        return (px * math.cos(yaw), -px * math.sin(yaw), py)

    for index, spec in enumerate(world.shape.legs):
        leg = scene["legs"][index]
        rx, rz, ry = rendered_foot(leg)
        # What the simulation says, relative to the same leg root.
        fx, fz = world._foot(index)
        sx = (fx - spec.hip_x) * 1000.0
        sz = (fz - spec.hip_z) * 1000.0
        # The horizontal reach must match; the vertical is the limb drop.
        assert math.hypot(rx, rz) == pytest.approx(math.hypot(sx, sz), abs=4.0)
        # The foot must hang below the root by the limb length less the lean.
        assert -ry == pytest.approx(
            leg["limbLength"] * math.cos(math.radians(10.0)), abs=1.0)


def test_the_qml_draws_the_legs_the_world_sends():
    """The scene must not go back to a hard-coded four-leg layout."""
    from pathlib import Path
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").read_text(encoding="utf-8")
    assert "model: view.solved ? 0 : view.sceneLegs.length" in qml
    assert "model: view.solved ? view.robotGeometry.links.length : 0" in qml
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
    assert "view.hipDelta(conf.id)" in qml
    assert "view.clawOf(conf.id)" in qml


def test_the_qml_yaw_reads_the_leg_not_an_index():
    """``conf`` is already ``sceneLegs[index]``; ``conf[index]`` is undefined.

    A numeric lookup on an object yields undefined, which silently becomes a
    zero rotation, so every leg pointed the same way and the body looked
    twisted. The yaw must be read straight off the leg.
    """
    from pathlib import Path
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").read_text(encoding="utf-8")
    assert "eulerRotation.y: conf.yaw" in qml
    assert "conf[index]" not in qml


def test_each_leg_points_away_from_the_body():
    """The legs must fan out, not share one direction."""
    import math

    rig = build_rig("spider")
    scene = rig.snapshot()["scene"]
    directions = []
    for leg in scene["legs"]:
        # Qt rotates (1,0,0) about +Y by yaw to (cos, 0, -sin).
        yaw = math.radians(leg["yaw"])
        dx, dz = math.cos(yaw), -math.sin(yaw)
        # It must agree with the direction from the body centre to the mount.
        dot = dx * leg["x"] + dz * leg["z"]
        assert dot > 0, f"leg {leg['id']} points inward"
        directions.append((round(dx, 3), round(dz, 3)))
    assert len(set(directions)) == len(directions), "legs share a direction"
    """A hard-coded limb length puts the rendered feet in the wrong place."""
    from pathlib import Path
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").read_text(encoding="utf-8")
    assert "conf.armLength" in qml
    assert "conf.limbLength" in qml
    assert "armLength / 100" in qml
    assert "shinLength / 100" in qml
    # The old illustrative geometry: a 72-unit shin and a fixed pivot offset.
    assert "y: -36" not in qml
    assert "y: -72" not in qml
    assert "Qt.vector3d(80, -10, 0)" not in qml


def test_the_qml_measures_the_thigh_from_its_own_neutral():
    """A world whose thigh rests at 0 deg must stand like one that rests at 180."""
    from pathlib import Path
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").read_text(encoding="utf-8")
    assert "thighNeutralOf" in qml
    assert "view.thighDelta(conf.id)" in qml


def test_the_scene_carries_the_hip_mount_direction():
    """The hips are not all mounted the same way round; the view must know."""
    rig = build_rig("spider")
    legs = rig.snapshot()["scene"]["legs"]
    flags = {leg["id"]: leg["hipMirror"] for leg in legs}
    assert flags == {"rb": False, "lb": True, "lf": False, "rf": True}


def test_a_commanded_hip_swings_the_two_mounts_the_same_way():
    """One angle for all four hips must not lean the body.

    Two hips count their angle the other way round, so reading them all as
    ``hip - 90`` swings those two in the opposite direction and the robot leans.
    With the mount direction honoured, peers agree and the two directions are
    exact opposites.
    """
    rig = build_rig("spider")
    world = rig.world
    for joint in world.shape.joints:
        if joint.role == "hip":
            world.joints[joint.index] = 45.0
            world.targets[joint.index] = 45.0
    swings = []
    for leg in world.shape.legs:
        spec = world.shape.joint_by_id(leg.joints[0])
        delta = world.joints[spec.index] - spec.neutral
        swings.append(-delta if spec.mirror else delta)
    assert swings[0] == swings[2]      # rb and lf, both forward-mounted
    assert swings[1] == swings[3]      # lb and rf, both reversed
    assert swings[0] == -swings[1]


def test_the_qml_draws_the_angle_the_servo_reports():
    """The view must not redo the mount, because Servo.lua has already done it.

    The reading a joint reports is the physical angle: the driver added the
    calibration and flipped the backwards-wired servos. Undoing either of those
    in the view would cancel the driver out and send the leg the wrong way, so
    the travel is just the reading minus the neutral.
    """
    from pathlib import Path
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").read_text(encoding="utf-8")
    assert "view.hipDelta(conf.id)" in qml
    assert "function hipDelta(slot) {\n        return view.hipOf(slot) - view.hipNeutralOf(slot)" in qml
    assert "function thighDelta(slot) {\n        return view.thighOf(slot) - view.thighNeutralOf(slot)" in qml
    # No second helping of the driver: no mirror lookups, no offset arithmetic.
    assert "hipMirrorOf" not in qml
    assert "hipOffsetOf" not in qml
    assert "thighOffsetOf" not in qml


def test_the_qml_parses():
    """A QML syntax error would only surface at GUI start-up, so check it here."""
    import os
    from pathlib import Path

    pytest.importorskip("PySide6")
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtWidgets import QApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app is not None
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").resolve()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(qml)))
    errors = [error.toString() for error in component.errors()]
    assert not errors, errors
