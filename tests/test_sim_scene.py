"""P3: the scene and the camera read the world instead of hard-coding it.

Both used to carry their own copy of the robot: the camera drew four pillared
corners and the 3D view placed four legs from a literal array. A world spec
declares the legs and the props, so these tests pin that both renderers follow
the data and that the frame changes when the data does.
"""
import hashlib
import math
from pathlib import Path

import pytest

from pymybot.gui.jointmap import scene_legs
from pymybot.sim import PALETTE, build_rig, build_rig_from_spec, palette_rgb, render_camera
from pymybot.world_spec import PropSpec, load_world_spec


CALIBRATION = Path(__file__).resolve().parents[1] / "demos" / "camera_calibration_world.toml"


def _digest(world, **kwargs):
    return hashlib.sha256(render_camera(world, 200, 160, **kwargs)).hexdigest()


def test_passive_spider_has_legs_claws_and_gimbal_in_both_views():
    from pymybot.world_spec import parse_world_spec

    scene = '''spec_version = 1
name = "pair"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0,0,0]
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
position = [1,0,-1]
scale = 1.5
yaw_deg = 30
'''
    spec = parse_world_spec(scene, model_resolver=lambda path: (CALIBRATION.parent / path).read_text(encoding="utf8"))
    world = build_rig_from_spec(spec).world
    snapshot = world.snapshot()["scene"]
    # The hero primary now walks on two legs; the spider stays a passive prop.
    assert [leg["id"] for leg in snapshot["legs"]] == ["left", "right"]
    item = snapshot["instances"][0]
    assert set(item["parts"]) == {"body", "sensor_pod"}
    nodes = item["restParts"]
    visible = {n["id"] for n in nodes if n["primitive"]}
    assert {"rest:gimbal", "rest:gimbal.lens"} <= visible
    for leg in ("rb", "lb", "lf", "rf"):
        for part in ("hip", "thigh", "palm", "left", "right"):
            assert f"rest:{leg}.{part}" in visible
    assert item["scale"] == 1.5 and item["yawDeg"] == 30
    assert not world.instance_worlds

    pytest.importorskip("PySide6")
    np = pytest.importorskip("numpy")
    from pymybot.gui.scene3d import _scene_instances
    from pymybot.sim import articulated_part_transforms as _part_transforms
    qt = {p["id"]: p for p in _scene_instances([item])[0]["parts"]}
    for part, pos, rot in _part_transforms(nodes, ()):
        q = qt[part["id"]]
        np.testing.assert_allclose([q["px"], q["py"], q["pz"]], pos, atol=1e-6)
        if part["id"] in {f"rest:{leg}.right" for leg in ("rb", "lb", "lf", "rf")}:
            assert pos[1] - abs(rot[1]) @ (np.array(part["scale"]) * 0.05) == pytest.approx(0, abs=1e-6)


def test_structured_spider_instance_drives_pose_and_joints_in_both_views():
    pytest.importorskip("PySide6")
    np = pytest.importorskip("numpy")
    from pymybot.gui.scene3d import _articulated_transforms
    from pymybot.sim import articulated_part_transforms as _part_transforms

    from dataclasses import replace

    spec = load_world_spec(CALIBRATION.parent / "hero_world.toml")
    # Use the structured spider as a non-AI prop so the manual joint targets
    # below are not overwritten by monster gait animation.
    spec = replace(spec, instances=tuple(
        replace(item, role="prop") if item.id == "spider" else item
        for item in spec.instances))
    rig = build_rig_from_spec(spec)
    world = rig.world
    child = world.instance_worlds["spider"]
    assert len(child.shape.legs) == 4
    item = next(i for i in world.snapshot()["scene"]["instances"] if i["id"] == "spider")
    assert set(item["parts"]) == {"body", "sensor_pod"}
    assert world.snapshot()["instance_world_poses"]["spider"]["position"] == [
        -0.85, 0.0, 0.18]
    assert "restParts" not in item
    nodes = item["articulatedParts"]
    visible = {node["id"] for node in nodes if node.get("primitive")}
    assert {"rest:rb.thigh", "rest:lf.left", "rest:gimbal", "rest:gimbal.lens"} <= visible

    targets = [70, 15, 10, 60, 20, 5, 110, 10, 30, 120, 15, 20, 45, 60]
    with child._lock:
        for index, value in enumerate(targets):
            child.set_joint(index, value)
        child.command_velocity(forward=0.3, right=0.05, yaw_rate=0.2)
    for _ in range(90):
        world.step(1.0 / 60.0)
    snap = world.snapshot()
    assert snap["instance_joints"]["spider"] == pytest.approx(targets, abs=0.5)
    pose = snap["instance_world_poses"]["spider"]
    assert math.hypot(pose["position"][0] + 0.85, pose["position"][2] - 0.18) > 0.1
    assert abs(pose["quat"][2]) > 0.05
    assert child.t == pytest.approx(world.t)

    live = _articulated_transforms(
        nodes, {"joints": snap["instance_joints"]["spider"], "t": snap["t"]})
    expected = {part["id"]: (pos, rot) for part, pos, rot in
                _part_transforms(nodes, snap["instance_joints"]["spider"], snap["t"])}
    assert set(live) == set(expected) == visible
    for ident, transform in live.items():
        position, rotation = expected[ident]
        np.testing.assert_allclose([value / 1000.0 for value in transform["position"]],
                                   position, atol=1e-6)
        w, x, y, z = transform["quat"]
        matrix = np.array([
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ])
        np.testing.assert_allclose(matrix, rotation, atol=1e-6)

    def angle(a, b):
        return math.degrees(2 * math.acos(min(1.0, abs(sum(x * y for x, y in zip(a, b))))))

    neutral = [joint.neutral for joint in child.shape.joints]
    rest = _articulated_transforms(nodes, {"joints": neutral, "t": 0.0})
    claw = list(neutral)
    claw[[joint.id for joint in child.shape.joints].index("s11")] += 20.0
    opened = _articulated_transforms(nodes, {"joints": claw, "t": 0.0})
    assert angle(rest["rest:rb.left"]["quat"], opened["rest:rb.left"]["quat"]) == pytest.approx(10.0, abs=0.01)
    thigh = list(neutral)
    thigh[[joint.id for joint in child.shape.joints].index("s2")] += 20.0
    lifted = _articulated_transforms(nodes, {"joints": thigh, "t": 0.0})
    assert angle(rest["rest:rb.thigh"]["quat"], lifted["rest:rb.thigh"]["quat"]) == pytest.approx(20.0, abs=0.01)


def test_structured_spider_mirrored_hips_splay_outward():
    """Backwards-mounted hips (lb/rf) already carry the reversal in the joint
    reading; the rendered hip axis must not undo it again, or those two legs
    swing inward while rb/lf swing outward for the same stand command."""
    pytest.importorskip("numpy")
    from pymybot.sim import articulated_part_transforms as _part_transforms

    demo = Path(__file__).resolve().parents[1] / "demos"
    rig = build_rig_from_spec(load_world_spec(demo / "hero_world.toml"))
    child = rig.world.instance_worlds["spider"]
    nodes = child.articulated_parts()
    joints = [joint.neutral for joint in child.shape.joints]
    # std.mt commands 45 on all hips; s3/s7 read back reversed (135).
    for joint_id, value in (("s1", 45), ("s3", 135), ("s5", 45), ("s7", 135)):
        joints[child.shape.joint_index(joint_id)] = value
    poses = {part["id"]: pos for part, pos, _rot in _part_transforms(nodes, joints)}
    for leg in child.shape.legs:
        thigh = poses[f"rest:{leg.id}.thigh"]
        dx, dz = thigh[0] - leg.hip_x, thigh[2] - leg.hip_z
        assert dx * leg.hip_x > 0 and abs(dx) > 0.03, f"{leg.id} hip swung the wrong way"
        assert dz * leg.hip_z > 0 and abs(dz) > 0.03, f"{leg.id} hip swung the wrong way"
        assert poses[f"rest:{leg.id}.palm"][1] < thigh[1]


def test_passive_structured_spider_accepts_a_cube_gimbal_placeholder():
    """The remote spider model declares [view.gimbal] primitive = "cube" (an
    old placeholder). A structured passive instance still expands the two-axis
    gimbal assembly and drops the placeholder part, matching the active view."""
    np = pytest.importorskip("numpy")
    from pymybot.sim import articulated_part_transforms as _part_transforms
    from pymybot.world_spec import parse_world_spec

    demo = Path(__file__).resolve().parents[1] / "demos"
    original = (demo / "sim_spider" / "spider_world.toml").read_text(encoding="utf-8")
    assert 'primitive = "gimbal_2dof"' in original
    cube_model = original.replace('primitive = "gimbal_2dof"', 'primitive = "cube"')
    scene = (demo / "hero_world.toml").read_text(encoding="utf-8")

    def resolve(path):
        if path == "sim_spider/spider_world.toml":
            return cube_model
        return (demo / path).read_text(encoding="utf-8")

    spec = parse_world_spec(scene, model_resolver=resolve,
                            structure_resolver=lambda path: demo / path)
    rig = build_rig_from_spec(spec)
    item = next(i for i in rig.world.snapshot()["scene"]["instances"] if i["id"] == "spider")
    assert set(item["parts"]) == {"body", "sensor_pod"}
    nodes = item["articulatedParts"]
    visible = {node["id"] for node in nodes if node.get("primitive")}
    assert {"rest:gimbal.base", "rest:gimbal", "rest:gimbal.lens"} <= visible
    child = rig.world.instance_worlds["spider"]
    by_role = {joint.role: joint for joint in child.shape.joints}
    joints = [joint.neutral for joint in child.shape.joints]
    lens_neutral = next(pos for part, pos, _rot in _part_transforms(nodes, joints)
                        if part["id"] == "rest:gimbal.lens")
    yawed = list(joints)
    yawed[by_role["gimbal_yaw"].index] += 35
    lens_yawed = next(pos for part, pos, _rot in _part_transforms(nodes, yawed)
                      if part["id"] == "rest:gimbal.lens")
    pitched = list(joints)
    pitched[by_role["gimbal_pitch"].index] += 30
    lens_pitched = next(pos for part, pos, _rot in _part_transforms(nodes, pitched)
                        if part["id"] == "rest:gimbal.lens")
    assert np.linalg.norm(lens_yawed - lens_neutral) > 0.005
    assert np.linalg.norm(lens_pitched - lens_neutral) > 0.005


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
        assert leg["splay"] == physics.splay
        assert leg["clawLength"] == 26.0
        assert leg["dropLength"] > leg["limbLength"]


def test_the_rendered_leg_stands_on_the_floor():
    """The procedural 3D leg must land its neutral toes on Y=0.

    The QML leg hangs from ``conf.y`` (stand height), drops its hip pivot
    12 mm (scaled) below that, then draws ``shin = dropLength - clawLength``
    tilted by ``conf.splay`` with two claw jaws split by the claw servo.
    Replay that chain and check the lowest toe box corner touches the floor;
    using the shorter physics ``limb`` directly left the spider hovering
    ~40 mm above the grid.
    """
    import math

    rig = build_rig("spider")
    scene = rig.snapshot()["scene"]
    scale = scene.get("scale", 1.0)
    for leg in scene["legs"]:
        tilt = math.radians(leg["splay"])
        opening = math.radians(leg["clawNeutral"] / 2.0)
        claw = leg["clawLength"]
        half_width = 3.5 * scale  # QML claw box is 7*scale mm wide
        shin = max(8.0 * scale, leg["dropLength"] - claw)
        hip_y = leg["y"] - 12.0 * scale

        def jaw_drop(angle):
            theta = tilt + angle
            return claw * math.cos(theta) + half_width * abs(math.sin(theta))

        lowest = (hip_y - shin * math.cos(tilt)
                  - max(jaw_drop(-opening), jaw_drop(opening)))
        assert lowest == pytest.approx(0.0, abs=0.2)


def test_scaled_primary_legs_and_scene_values_follow_the_scale():
    from pymybot.world_spec import parse_world_spec

    demo = Path(__file__).resolve().parents[1] / "demos"
    scene = '''spec_version = 1
name = "scaled-primary"
primary = "spider"
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
position = [0.0, 0.06, 0.0]
scale = 0.5
'''
    spec = parse_world_spec(
        scene, model_resolver=lambda path: (demo / path).read_bytes())
    rig = build_rig_from_spec(spec)
    world = rig.world
    for _ in range(120):
        world.step(1 / 60)
    assert world.y == pytest.approx(0.06, abs=0.005)
    snapshot = world.snapshot()
    assert snapshot["scene"]["scale"] == 0.5
    leg = snapshot["scene"]["legs"][0]
    assert leg["x"] == pytest.approx(36.0)
    assert leg["z"] == pytest.approx(44.0)
    assert leg["y"] == pytest.approx(60.0)
    assert leg["armLength"] == pytest.approx(40.0)
    assert leg["limbLength"] == pytest.approx(34.0)
    assert leg["clawLength"] == pytest.approx(13.0)
    assert leg["dropLength"] == pytest.approx(54.6)
    assert leg["splay"] == pytest.approx(10.0)
    assert leg["hipDiameter"] == pytest.approx(13.0)
    assert snapshot["scene"]["parts"]["body"]["position"] == pytest.approx((0.0, 0.075, 0.0))
    assert snapshot["scene"]["parts"]["body"]["scale"] == pytest.approx((0.8, 0.3, 1.0))


def test_structured_legged_instance_rests_on_the_floor_for_both_y_conventions():
    """A structured spider instance placed at y=0 or at its standing height
    (0.12, as legacy scenes did) both rest on the floor after the physics
    engine was removed; above the standing height raises it by the excess."""
    from pymybot.world_spec import parse_world_spec

    demo = Path(__file__).resolve().parents[1] / "demos"
    original = (demo / "hero_world.toml").read_text(encoding="utf-8")

    def pose_y(y):
        text = original.replace("position = [-0.85, 0.0, 0.18]",
                                f"position = [-0.85, {y}, 0.18]")
        spec = parse_world_spec(
            text, model_resolver=lambda path: (demo / path).read_bytes(),
            structure_resolver=lambda path: demo / path)
        rig = build_rig_from_spec(spec)
        return rig.world.snapshot()["instance_world_poses"]["spider"]["position"][1]

    assert pose_y("0.0") == pytest.approx(0.0)
    assert pose_y("0.12") == pytest.approx(0.0)
    assert pose_y("0.20") == pytest.approx(0.08)


def test_scaled_primary_fuxi_scales_articulated_parts():
    from pymybot.world_spec import parse_world_spec

    demo = Path(__file__).resolve().parents[1] / "demos"
    original = (demo / "instance_events_world.toml").read_text(encoding="utf-8")

    def rig_for(scale_line):
        text = original.replace(
            'id = "fuxi-left"\nmodel = "sim_fuxi/fuxi.toml"\nposition = [0.0, 0.0, 0.0]',
            'id = "fuxi-left"\nmodel = "sim_fuxi/fuxi.toml"\nposition = [0.0, 0.0, 0.0]'
            + scale_line)
        spec = parse_world_spec(
            text, model_resolver=lambda path: (demo / path).read_bytes(),
            structure_resolver=lambda path: (demo / path))
        return build_rig_from_spec(spec)

    plain = rig_for("").world.snapshot()["scene"]
    scaled = rig_for("\nscale = 0.5").world.snapshot()["scene"]
    assert "scale" not in plain and scaled["scale"] == 0.5
    assert not plain["legs"] and not scaled["legs"]
    plain_parts = {part["id"]: part for part in plain["articulatedParts"]}
    scaled_parts = {part["id"]: part for part in scaled["articulatedParts"]}
    assert set(plain_parts) == set(scaled_parts)
    for ident, part in plain_parts.items():
        assert scaled_parts[ident]["position"] == pytest.approx(
            tuple(value * 0.5 for value in part["position"]), abs=1e-6)
        assert scaled_parts[ident]["scale"] == pytest.approx(
            tuple(value * 0.5 for value in part["scale"]), abs=1e-6)


def test_the_qml_draws_the_legs_the_world_sends():
    """The scene must not go back to a hard-coded four-leg layout."""
    from pathlib import Path
    qml = (Path(__file__).resolve().parents[1] / "pymybot" / "gui" / "assets"
           / "robot_scene.qml").read_text(encoding="utf-8")
    assert "model: view.sceneLegs.length" in qml
    assert "robotGeometry" not in qml
    assert "view.solved" not in qml
    assert "!view.articulatedPrimary" in qml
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
    assert "conf.dropLength" in qml
    assert "conf.splay" in qml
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
