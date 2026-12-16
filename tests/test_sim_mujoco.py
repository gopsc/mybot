"""Backend selection works without MuJoCo; integration tests require the extra."""
import math
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from pymybot.sim import build_rig_from_spec
from pymybot.world_spec import WorldSpecError, load_world_spec, parse_world_spec


DEMO = Path(__file__).resolve().parents[1] / "demos" / "sim_spider"


def spider(backend="mujoco", **state):
    text = (DEMO / "spider_world.toml").read_text(encoding="utf-8")
    spec = parse_world_spec(text.replace("[physics]", f'[physics]\nbackend = "{backend}"'))
    spec.state.update(state)
    return build_rig_from_spec(spec, structure=(DEMO / "spider_sim.sql").read_text(encoding="utf-8"))


def test_first_preview_without_followup_rpc():
    """The pipe reader must not stall native imports until another command arrives."""
    import sys
    from pymybot.gui.protocol import ServeClient

    pytest.importorskip("mujoco")
    client = ServeClient(sys.executable, str(DEMO.parents[1]),
                         python_args=("-m", "pymybot", "serve", "--no-session-log"))
    try:
        client.request("initialize", timeout=15)
        result = client.request("sim.preview", {"world": str(DEMO.parent / "claw_world.toml"),
                                                "robot": str(DEMO / "spider_sim.sql")}, timeout=10)
        assert result["ok"] and result["legs"] == 4
    finally:
        client.stop(grace=2)


def test_optional_backend(monkeypatch):
    monkeypatch.setitem(sys.modules, "mujoco", None)
    spider("kinematic").world.step()
    with pytest.raises(WorldSpecError, match="install pymybot"):
        spider()
    with pytest.raises(WorldSpecError, match="backend"):
        spider("unknown")


def test_drop_and_settle():
    pytest.importorskip("mujoco")
    world = spider(y=0.45).world
    world.step(0.1)
    assert world.y == pytest.approx(0.45 - 0.5 * 9.81 * 0.1**2, abs=0.002)
    assert not world.contact
    world.step(1.5)
    assert world.contact
    assert world.y == pytest.approx(0.12, abs=0.006)
    assert abs(world.vy) < 0.01
    assert abs(world.roll) + abs(world.pitch) < 0.01
    assert world.t == pytest.approx(1.6)


def test_mujoco_honours_per_joint_rate_overrides():
    pytest.importorskip("mujoco")
    text = (DEMO / "spider_world.toml").read_text(encoding="utf-8")
    spec = parse_world_spec(text.replace("[physics]", '[physics]\nbackend = "mujoco"'))
    joints = list(spec.shape.joints)
    joints[0] = replace(joints[0], max_rate=45.0)
    joints[12] = replace(joints[12], max_rate=30.0)
    spec = replace(spec, shape=replace(spec.shape, joints=tuple(joints)))
    world = build_rig_from_spec(
        spec, structure=(DEMO / "spider_sim.sql").read_text(encoding="utf-8")).world
    engine = world._engine
    axes = {joint.index: k for k, joint in enumerate(engine.axes)}
    before = math.degrees(engine.data.ctrl[axes[0]])
    before_default = math.degrees(engine.data.ctrl[axes[1]])
    world.set_joint(0, 180)   # override 45 deg/s
    world.set_joint(1, 90)    # inherits physics.max_rate = 180 deg/s
    world.set_joint(12, 120)  # non-actuated gimbal joint, override 30 deg/s
    world.step(0.1)
    assert math.degrees(engine.data.ctrl[axes[0]]) - before == pytest.approx(4.5, abs=1e-4)
    assert (math.degrees(engine.data.ctrl[axes[1]]) - before_default
            == pytest.approx(18.0, abs=1e-4))
    assert world.joints[12] == pytest.approx(93.0, abs=1e-4)


def test_axis_conventions_and_isolation():
    pytest.importorskip("mujoco")
    pose = dict(x=1.0, y=1.2, z=-0.3, yaw=0.57, pitch=-0.26, roll=0.17)
    world = spider(**pose).world
    other = spider().world
    before = other.snapshot()
    assert world.snapshot()["pose"] == pytest.approx(pose)
    world.step(0.05)
    assert world.yaw == pytest.approx(pose["yaw"], abs=1e-5)
    assert other.snapshot() == before


def test_pwm_to_leg_and_auxiliary_joints():
    pytest.importorskip("mujoco")
    rig = spider()
    world = rig.world
    world.step(0.5)
    device = rig.device("i2c", 0x40, "sim://spider")
    # s2 (right rear thigh) is on PWM channel 12, not joint index 12.
    device.i2c_write(0x40, [6 + 4 * 12, 0, 0, 250, 0])
    world.set_joint(12, 125)
    assert 64 < world.targets[1] < 66
    world.step(0.05)
    assert 0 < world.joints[1] < 15
    # The foot lifts during the sweep. It can touch down again as the
    # unsupported chassis tips; the final joint angle is not a contact test.
    world.step(0.25)
    assert world._engine.data.site_xpos[0, 1] > 0.012
    world.step(0.3)
    assert world.joints[1] == pytest.approx(world.targets[1], abs=3)
    assert world.joints[12] == 125
    assert world.snapshot()["schema_version"] == 2
    assert abs(world.pitch) + abs(world.roll) > 0.05


def test_physical_claw_contact_and_release():
    pytest.importorskip("mujoco")
    spec = load_world_spec(DEMO.parent / "claw_world.toml")
    rig = build_rig_from_spec(spec, structure=(DEMO / "spider_sim.sql").read_text(encoding="utf8"))
    w = rig.world
    w.step(0.3)
    initial = w.snapshot()["claws"]["rb"]
    assert initial["opening_deg"] == pytest.approx(25, abs=0.1)
    assert not initial["left_contact"] and not initial["right_contact"]
    # The original s11 PWM channel drives both fingers, without new HAL devices.
    device = rig.device("i2c", 0x40, "sim://spider")
    device.i2c_write(0x40, [6 + 4 * 13, 0, 0, 103, 0])
    w.step(0.3)
    blocked = w.snapshot()["claws"]["rb"]
    assert blocked["left_contact"] and blocked["right_contact"]
    assert 0.002 < blocked["gap_m"] < initial["gap_m"]
    assert 0.001 < abs(blocked["torque_nm"]) <= spec.shape.physics.claw["max_torque"]
    assert w.joints[2] == pytest.approx(blocked["opening_deg"])
    assert w.joints[2] > w.targets[2] + 2
    assert w.joints[5] == pytest.approx(25, abs=0.1)
    w.set_joint(2, 60)
    w.step(0.5)
    released = w.snapshot()["claws"]["rb"]
    assert not released["left_contact"] and not released["right_contact"]
    assert released["opening_deg"] == pytest.approx(60, abs=0.5)
    assert released["gap_m"] == pytest.approx(0.026, abs=0.001)


def test_claw_lifts_transports_and_releases_free_block():
    """Drive only servo targets; measure the rotated box, not its spawn origin."""
    pytest.importorskip("mujoco")
    spec = load_world_spec(DEMO.parent / "claw_world.toml")
    w = build_rig_from_spec(spec, structure=(DEMO / "spider_sim.sql").read_text(encoding="utf8")).world
    engine = w._engine
    model, data = engine.model, engine.data
    block = model.body_geomadr[engine.instances["block"]]
    finger_pair = {model.geom(name).id for name in ("left0", "right0")}

    def measure():
        center = data.geom_xpos[block].copy()
        lowest = center[1] - abs(data.geom_xmat[block, 3:6]) @ model.geom_size[block]
        others = set()
        for contact in data.contact:
            if contact.efc_address >= 0 and block in contact.geom:
                a, b = contact.geom
                others.add(int(b if a == block else a))
        return center, lowest, others

    def command(name, degrees, ticks):
        w.set_joint(w.shape.joint_index(name), degrees)
        for _ in range(ticks):
            w.step(0.01)

    command("s11", 25, 30)
    start, _, support = measure()
    assert support == {0}  # only ground
    assert w.snapshot()["claws"]["rb"]["shared_instances"] == []
    command("s11", 0, 20)
    assert w.snapshot()["claws"]["rb"]["shared_instances"] == ["block"]
    command("s2", 35, 30)
    raised, _, _ = measure()
    for tick in range(90):
        if tick == 50:
            w.set_joint(w.shape.joint_index("s1"), 75)
        w.step(0.01)
        center, clearance, support = measure()
        assert clearance > 0.005 and support == finger_pair
        assert w.snapshot()["claws"]["rb"]["shared_instances"] == ["block"]
    assert center[2] - raised[2] > 0.01
    command("s11", 60, 60)
    landed, clearance, support = measure()
    assert support == {0} and abs(clearance) < 0.002
    assert landed[0] - start[0] > 0.02
    assert w.snapshot()["claws"]["rb"]["shared_instances"] == []


def test_claw_is_model_only_and_optional():
    from dataclasses import replace

    text = (DEMO / "spider_world.toml").read_text(encoding="utf8")
    with pytest.raises(WorldSpecError, match="claw"):
        parse_world_spec(text.replace("length = 0.026", "length = 0.001"))
    with pytest.raises(WorldSpecError, match="claw"):
        scene(extra="claw = {}")
    pytest.importorskip("mujoco")
    spec = scene()
    p = replace(spec.shape.physics, claw=None)
    w = build_rig_from_spec(replace(spec, shape=replace(spec.shape, physics=p))).world
    w.set_joint(2, 60)
    w.step(0.5)
    assert w.joints[2] == 60 and "claws" not in w.snapshot()
    assert len(w.snapshot()["robot_geometry"]["links"]) == 8


def test_std_hips_sweep_outward_on_both_ends():
    pytest.importorskip("mujoco")
    world = spider().world
    world.step(0.4)
    # std.mt commands 45 degrees on all hips. These are the post-driver
    # readings, not logical commands: s3 and s7 are reversed by the SQL.
    for name, angle in (("s1", 45), ("s3", 135), ("s5", 45), ("s7", 135)):
        world.set_joint(world.shape.joint_index(name), angle)
    world.step(1.0)
    for i, leg in enumerate(world.shape.legs):
        x, z = world._foot(i)
        # Each foot must extend beyond its own corner, not just mirror left/right.
        assert x * leg.hip_x > 0 and abs(x) > abs(leg.hip_x) + 0.04
        assert z * leg.hip_z > 0 and abs(z) > abs(leg.hip_z) + 0.05
    assert world.y == pytest.approx(0.12, abs=0.006)
    assert abs(world.pitch) + abs(world.roll) < 0.01


def test_mirrored_hips():
    pytest.importorskip("mujoco")
    world = spider(y=2).world
    world.set_joint(0, 60)
    world.set_joint(3, 120)
    world.step(0.3)
    assert world.joints[0] == pytest.approx(60, abs=1)
    assert world.joints[3] == pytest.approx(120, abs=1)
    assert world._foot(0)[1] == pytest.approx(world._foot(1)[1], abs=0.001)


def scene(*, a="0.42, 0.0, 0.18", b="-0.42, 0.0, 0.18", height=0.12, extra="", static=False):
    text = (DEMO.parent / "multi_model_world.toml").read_text(encoding="utf8")
    text = text.replace('backend = "kinematic"', 'backend = "mujoco"\n' + extra)
    text = text.replace("[0.42, 0.0, 0.18]", f"[{a}]").replace("[-0.42, 0.0, 0.18]", f"[{b}]")
    text = text.replace('position = [-0.45, 0.12, -0.65]\nyaw_deg = 180',
                        f'position = [0.0, {height}, 0.0]\nyaw_deg = 0')

    def resolve(path):
        source = (DEMO.parent / path).read_text(encoding="utf8")
        return source.replace('motion = "dynamic"', 'motion = "static"') if static else source

    return parse_world_spec(text, model_resolver=resolve)


def test_qt_link_transforms_match_solver(monkeypatch):
    import json

    pytest.importorskip("mujoco")
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtGui import QVector3D
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtWidgets import QApplication
    from pymybot.gui.scene3d import RobotScene3D, _QML

    app = QApplication.instance() or QApplication([])
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    widget = RobotScene3D()
    monkeypatch.setattr(widget, "_set", root.setProperty)
    w = spider(x=0.24, y=0.32, z=-0.15, roll=0.23, pitch=-0.16, yaw=0.72).world
    w.set_joint(1, 55)
    w.set_joint(3, 125)
    d = w._engine.data
    nodes = []

    def check(vec, target):
        assert (vec.x(), vec.y(), vec.z()) == pytest.approx(tuple(target * 1000), abs=0.001)

    for dt in (0, 0.1, 0.25, 0.2):
        w.step(dt)
        state = json.loads(json.dumps(w.snapshot()))
        assert widget.set_scene(state)
        app.processEvents()
        box = root.findChild(QObject, "chassisBox")
        check(box.property("scenePosition"), d.xpos[1])
        check(box.property("sceneRotation").rotatedVector(QVector3D(0, 0, 1000)), d.xmat[1][2::3])
        current = []
        for leg, role, geom in w._engine.links:
            link = root.findChild(QObject, f"link:{leg}:{role}")
            current.append(link)
            check(link.property("scenePosition"), d.geom_xpos[geom])
            cap = link.findChild(QObject, "distalCap")
            end = d.geom_xpos[geom] - d.geom_xmat[geom][2::3] * w._engine.model.geom_size[geom, 1]
            check(cap.property("scenePosition"), end)
            if role == "thigh":
                check(cap.property("scenePosition"), d.site_xpos[w.shape.leg_index(leg)])
        assert len(current) == 20 and (not nodes or nodes == current)
        assert state["robot_geometry"]["physicalClaws"]
        nodes = current
    assert widget.set_scene(spider("kinematic").world.snapshot())
    app.processEvents()
    assert not root.property("solved")
    widget.close()
    root.deleteLater()


def test_world_view_overrides_light_without_mutating_the_model():
    text = (DEMO.parent / "multi_model_world.toml").read_text(encoding="utf8")
    spec = parse_world_spec(text.replace("[view]", "[view]\nlight_intensity = 0.25"),
                            model_resolver=lambda path: (DEMO.parent / path).read_bytes())
    assert spec.view.light_intensity == 0.25
    assert spec.instances[0].source_spec.view.light_intensity == 1.0
    assert build_rig_from_spec(spec, structure=(DEMO / "spider_sim.sql").read_text(encoding="utf8")).snapshot()[
        "scene"]["lightIntensity"] == 0.25


def test_scene_owns_environment_only():
    spec = scene()
    assert spec.shape.physics.backend == "mujoco"
    assert spec.instances[0].source_spec is spec.instances[1].source_spec
    assert spec.instances[0].source_spec.shape.physics.backend == "kinematic"
    with pytest.raises(WorldSpecError, match="chassis_mass"):
        scene(extra="chassis_mass = 1")
    with pytest.raises(WorldSpecError, match="mass"):
        parse_world_spec('spec_version=1\nname="bad"\njoints=[]\n[physics.rigid_body]\n'
                         'shape="sphere"\nsize=[0.1]\nmotion="dynamic"\nmass=-1')


def test_shared_world_and_contact_isolation():
    pytest.importorskip("mujoco")
    w = build_rig_from_spec(scene(a="0.42, 0.25, 0.18", height=2)).world
    initial = w.snapshot()
    w.step(0.1)
    state = w.snapshot()
    assert not state["contact"]  # the second pot touches the floor, not the robot
    assert state["scene"] == initial["scene"]
    assert state["instance_poses"]["planter-a"]["position"][1] == pytest.approx(0.20, abs=0.003)
    assert state["instance_poses"]["planter-b"]["position"][1] == pytest.approx(0, abs=0.003)
    assert state["instance_poses"]["planter-b"]["quat"][2] == pytest.approx(2**-0.5, abs=0.001)


def test_planters_stack_and_static_motion():
    pytest.importorskip("mujoco")
    w = build_rig_from_spec(scene(a="0.42, 0.29, 0.18", b="0.42, 0, 0.18")).world
    w.step(0.45)
    assert w.snapshot()["instance_poses"]["planter-a"]["position"][1] == pytest.approx(0.24, abs=0.01)
    fixed = build_rig_from_spec(scene(a="0.42, 0.25, 0.18", static=True)).world
    fixed.step(0.3)
    assert fixed.snapshot()["instance_poses"]["planter-a"]["position"][1] == 0.25


def test_planter_rolling_friction_slows_a_tipped_pot():
    from dataclasses import replace
    import math

    pytest.importorskip("mujoco")
    spec = scene()
    pot = spec.instances[0]
    original = pot.rigid_body
    assert original["rolling_friction"] > 0

    def roll(rolling):
        item = replace(pot, position=(0, original["size"][0], 0.6),
                       rigid_body_override=dict(original, rolling_friction=rolling))
        world = build_rig_from_spec(replace(spec, instances=(item,))).world
        engine = world._engine
        joint = engine.model.joint(engine.model.body_jntadr[engine.instances[item.id]])
        pose = engine.data.qpos[int(joint.qposadr[0]):][:7]
        velocity = engine.data.qvel[int(joint.dofadr[0]):][:6]
        pose[3:] = math.sqrt(0.5), 0, 0, math.sqrt(0.5)  # cylinder axis lies along X
        velocity[2] = 0.5
        velocity[4] = -0.5 / original["size"][0]  # free joint angular velocity is body-local
        engine.mj.mj_forward(engine.model, engine.data)
        for _ in range(200):
            world.step(0.01)
        return abs(velocity[2]), abs(velocity[4]), abs(pose[2] - 0.6)

    free = roll(0)
    damped = roll(original["rolling_friction"])
    assert free[0] > 0.3
    assert damped[0] < 0.03 and damped[1] < 0.6
    assert damped[2] < free[2] / 2


def test_camera_renders_independent_part_textures(tmp_path):
    import io
    import os
    import sys

    pytest.importorskip("mujoco")
    if sys.platform.startswith("linux") and not os.getenv("DISPLAY") and os.getenv("MUJOCO_GL") not in ("egl", "osmesa"):
        pytest.skip("requires an offscreen GL provider")
    import numpy as np
    from PIL import Image

    from pymybot.sim import render_camera

    Image.new("RGB", (32, 32), (245, 10, 10)).save(tmp_path / "red.png")
    Image.new("RGB", (32, 32), (10, 245, 10)).save(tmp_path / "green.jpg")
    model = '''model_version = 1
[parts.red]
primitive = "cube"
position = [-0.1, 0.19, 0]
texture = "red.png"
[parts.green]
primitive = "cylinder"
position = [0.1, 0.19, 0]
texture = "green.jpg"
'''
    spec = parse_world_spec('''spec_version = 1
name = "textures"
joints = []
[state]
y = 0.12
[physics]
backend = "mujoco"
[[instances]]
id = "display"
model = "parts.toml"
position = [0, 0, -0.58]
''', model_resolver=lambda path: model, texture_resolver=lambda path: str(tmp_path / path))
    from dataclasses import replace
    from pymybot.world_spec import WeatherSpec
    world = build_rig_from_spec(replace(spec, weather=WeatherSpec(thunder_mean_s=8))).world
    assert world._engine.model.ngeom == 2  # only floor and base; no visual colliders
    rgb = np.asarray(Image.open(io.BytesIO(render_camera(world, 320, 240))), dtype=float)
    r, g, b = rgb.transpose(2, 0, 1)
    assert np.count_nonzero((r > g + 60) & (r > b + 60)) > 100
    green = (g > r + 60) & (g > b + 60)
    assert np.count_nonzero(green) > 100

    world.view = replace(world.view, light_intensity=0.2)
    dim = np.asarray(Image.open(io.BytesIO(render_camera(world, 320, 240))), dtype=float)
    assert dim[:, :, 1][green].mean() < g[green].mean() / 2
    world._last_strike = world.t
    lit = np.asarray(Image.open(io.BytesIO(render_camera(world, 320, 240))), dtype=float)
    assert lit[:, :, 1][green].mean() > dim[:, :, 1][green].mean() + 30
    assert np.array_equal(lit[:20], dim[:20])
    assert not world._engine.model.light("lightning").diffuse.any()


def test_camera_uses_solved_instances_and_depth():
    import io
    import os
    import sys

    pytest.importorskip("mujoco")
    if sys.platform.startswith("linux") and not os.getenv("DISPLAY") and os.getenv("MUJOCO_GL") not in ("egl", "osmesa"):
        pytest.skip("requires an offscreen GL provider")
    import numpy as np
    from PIL import Image
    from pymybot.sim import render_camera

    w = build_rig_from_spec(scene(a="0,0,-0.45", b="0,0,-0.68")).world
    engine = w._engine
    # Hide a bright red pot behind the opaque near pot, then move it sideways.
    from dataclasses import replace
    first, second, _fuxi = w.instances
    w.instances = (first, replace(second, parts={name: dict(part, color="red")
                                               for name, part in second.parts.items()}))

    def pixels():
        return np.asarray(Image.open(io.BytesIO(render_camera(w, 320, 240))), dtype=float)

    def red(frame):
        r, g, b = frame.transpose(2, 0, 1)
        return (r > 120) & (r > g * 1.5) & (b > g * 0.85)

    initial = w.snapshot()
    hidden = pixels()
    # The elevated lens sees the rear leaves above the front rim. Compare
    # the same overlapping pixels before and after moving only the near pot.
    overlap = np.s_[163:171, 150:170]
    assert hidden.shape == (240, 320, 3) and not red(hidden)[overlap].any()
    assert w.snapshot() == initial
    joint = engine.model.body_jntadr[engine.instances[first.id]]
    engine.data.qpos[engine.model.jnt_qposadr[joint]] = 0.3
    engine.mj.mj_forward(engine.model, engine.data)
    visible = red(pixels())
    assert visible[overlap].sum() > 100
    w.joints[12] = 150
    assert red(pixels()).sum() < visible.sum() / 2


def test_active_fuxi_changes_visual_transforms_without_a_solver_collider():
    from dataclasses import replace

    pytest.importorskip("mujoco")
    from pymybot.mujoco_camera import _part_transforms
    from pymybot.world_spec import load_world_spec

    spec = load_world_spec(DEMO.parent / "autonomous_fuxi_world.toml")
    spec = replace(spec, shape=replace(spec.shape, physics=replace(spec.shape.physics, backend="mujoco")))
    world = build_rig_from_spec(spec).world
    passive = build_rig_from_spec(replace(spec, instances=tuple(replace(i, structure=None)
                                                               for i in spec.instances))).world
    actor = world.instance_worlds["fuxi-left"]

    def hand_position():
        transforms = _part_transforms(actor.articulated_parts(), world.instance_joints()["fuxi-left"])
        return next(position for part, position, _ in transforms if part["id"] == "left_hand")

    starting_hand = hand_position()
    actor.set_joint(0, 135)
    world.step(0.5)
    passive.step(0.5)
    assert hand_position()[2] > starting_hand[2] + 0.25
    assert world._engine.model.ngeom == passive._engine.model.ngeom
    assert set(world.snapshot()["instance_poses"]) == {"planter"}
    assert world._engine.data.qpos == pytest.approx(passive._engine.data.qpos, abs=1e-12)


def test_fuxi_wave_reaches_tip_and_repeats_with_idle_servos():
    np = pytest.importorskip("numpy")
    from pymybot.mujoco_camera import _part_transforms
    from pymybot.world_spec import load_world_spec

    world = build_rig_from_spec(load_world_spec(DEMO.parent / "multi_model_world.toml")).world
    scene = world.snapshot()["scene"]
    assert scene["timeAnimated"]
    nodes = next(item["restParts"] for item in scene["instances"] if item["id"] == "fuxi")
    names = ("coil_08", "coil_09", "coil_10", "coil_11", "coil_tip")
    frames = []
    for t in np.linspace(0, 3.2, 65):
        poses = {part["id"]: pos for part, pos, _ in _part_transforms(nodes, (), t)}
        frames.append([poses[name] for name in names])
    spans = np.ptp(frames, axis=0)[:, 0]
    assert spans[0] == 0 and np.all(np.diff(spans) > 0)
    assert spans[-1] > 0.10
    np.testing.assert_allclose(frames[0], frames[-1], atol=1e-8)


def _collision_demo(**state):
    spec = load_world_spec(DEMO.parent / "mujoco_collision_world.toml")
    return replace(spec, state={**spec.state, **state})


def _contact_with_robot(engine, instance):
    geom = engine.model.body_geomadr[engine.instances[instance]]
    return any(contact.efc_address >= 0 and geom in contact.geom
               and any(g in engine.primary_geoms for g in contact.geom) for contact in engine.data.contact)


def test_collision_demo_spider_pushes_planter():
    import math

    pytest.importorskip("mujoco")
    structure = (DEMO / "spider_sim.sql").read_text(encoding="utf-8")
    world = build_rig_from_spec(_collision_demo(), structure=structure).world
    engine = world._engine
    world.step(0.35)
    start = world.snapshot()["instance_poses"]["push-pot"]["position"]
    assert not _contact_with_robot(engine, "push-pot")
    # s7's reversed Servo input of 45 maps to a target near 135 in the rig.
    for joint, angle in (("s8", 25), ("s7", 135)):
        world.set_joint(world.shape.joint_index(joint), angle)
    touches = []
    for _ in range(55):
        world.step(0.01)
        touches.append(_contact_with_robot(engine, "push-pot"))
    end = world.snapshot()["instance_poses"]["push-pot"]["position"]
    assert any(touches)
    assert math.hypot(end[0] - start[0], end[2] - start[2]) > 0.025


def test_collision_demo_fuxi_shell_blocks_spider_without_freezing_motion():
    pytest.importorskip("mujoco")
    structure = (DEMO / "spider_sim.sql").read_text(encoding="utf-8")
    spec = _collision_demo(y=0.22)
    # Isolate the shell: the planter would otherwise slow the inbound spider.
    _, fuxi = spec.instances
    with_shell = build_rig_from_spec(replace(spec, instances=(fuxi,)), structure=structure).world
    ghost = build_rig_from_spec(replace(spec, instances=(replace(fuxi, rigid_body_override=None),)),
                               structure=structure).world
    for world in (with_shell, ghost):
        world._engine.data.qvel[2] = -1.8
        world.instance_worlds["fuxi"].set_joint(0, 135)
    engine = with_shell._engine
    geom = engine.model.body_geomadr[engine.instances["fuxi"]]
    assert engine.model.geom_size[geom].tolist() == pytest.approx([axis * fuxi.scale / 2
                                                                  for axis in fuxi.rigid_body["size"]])
    touched = False
    shell_min_z, ghost_min_z = with_shell.z, ghost.z
    for _ in range(65):
        with_shell.step(0.01)
        ghost.step(0.01)
        touched |= _contact_with_robot(engine, "fuxi")
        shell_min_z = min(shell_min_z, with_shell.z)
        ghost_min_z = min(ghost_min_z, ghost.z)
    assert touched
    # Compare maximum penetration into the scene, not the position after rebounding.
    assert shell_min_z > -0.28
    assert ghost_min_z < shell_min_z - 0.05
    state = with_shell.snapshot()
    assert state["instance_poses"]["fuxi"]["position"] == list(fuxi.position)
    assert state["instance_joints"]["fuxi"][0] == pytest.approx(135)


def test_structured_legged_instance_gets_a_collision_proxy():
    pytest.importorskip("mujoco")
    demo = Path(__file__).resolve().parents[1] / "demos"
    scene = '''spec_version = 1
name = "hero-spider-collision"
primary = "hero"
[physics]
backend = "mujoco"
friction = 4.0
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.88, 0.0]
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
structure = "sim_spider/spider_scene.sql"
position = [0.0, 0.0, -0.75]
'''
    spec = parse_world_spec(
        scene, model_resolver=lambda path: (demo / path).read_bytes(),
        structure_resolver=lambda path: (demo / path).resolve())
    structure = (demo / "sim_hero/hero_sim.sql").read_text(encoding="utf-8")
    world = build_rig_from_spec(spec, structure=structure).world
    engine = world._engine
    model, data = engine.model, engine.data
    assert set(engine.proxy_links) == {"spider"}
    assert len(engine.proxy_links["spider"]) == 9  # chassis + 4 legs x (hip, thigh)
    assert engine.proxy_bodies
    proxy_geoms = {i for i, body in enumerate(model.geom_bodyid)
                   if int(body) in engine.proxy_bodies}
    assert proxy_geoms
    for geom in proxy_geoms:
        assert int(model.geom_contype[geom]) == 8
        assert int(model.geom_conaffinity[geom]) == 6
    assert not (set(engine.primary_geoms) & proxy_geoms)

    world.step(1 / 60)
    chassis = model.body("proxy_0_chassis").id
    chassis_pos = data.xpos[chassis].copy()
    # A hero foot is 0.8 m long (+0.02 m forward offset); 0.40 m from the
    # chassis centre overlaps the 0.20 m chassis box and must produce contacts.
    data.qpos[0:3] = [chassis_pos[0], 0.88, chassis_pos[2] + 0.40]
    data.qpos[3:7] = [1, 0, 0, 0]
    data.qvel[:] = 0
    engine.mj.mj_forward(model, data)
    touching = False
    for contact in data.contact:
        a, b = int(contact.geom[0]), int(contact.geom[1])
        if (a in proxy_geoms) != (b in proxy_geoms):
            touching = True
            break
    assert touching
    for _ in range(30):
        world.step(1 / 60)
    pose = world.snapshot()["pose"]
    assert pose["z"] > chassis_pos[2] + 0.25
    assert pose["y"] > 0.80
    assert world.contact

    thigh = model.body("proxy_0_thigh0").id
    before = data.xpos[thigh].copy()
    child = world.instance_worlds["spider"]
    child.set_joint(0, 60.0)
    for _ in range(30):
        child.step(1 / 60)
    world.step(1 / 60)
    after = data.xpos[thigh]
    assert sum(abs(float(after[i] - before[i])) for i in range(3)) > 0.01


def test_spider_camera_sees_scaled_passive_fuxi():
    import io
    import os
    import sys
    from dataclasses import replace

    pytest.importorskip("mujoco")
    if sys.platform.startswith("linux") and not os.getenv("DISPLAY") and os.getenv("MUJOCO_GL") not in ("egl", "osmesa"):
        pytest.skip("requires an offscreen GL provider")
    from PIL import Image, ImageChops
    from pymybot.sim import render_camera

    entry = DEMO.parent / "multi_model_world.toml"
    text = entry.read_text(encoding="utf-8").replace('backend = "kinematic"', 'backend = "mujoco"')
    spec = parse_world_spec(text, model_resolver=lambda path: (entry.parent / path).read_bytes())
    world = build_rig_from_spec(spec).world
    # Pan toward the offset figure so the test does not rely on edge pixels.
    world.joints[world.shape.joint_index("s9")] = 124
    visible = Image.open(io.BytesIO(render_camera(world, 640, 480)))
    hidden = build_rig_from_spec(replace(spec, instances=spec.instances[:-1])).world
    hidden.joints[hidden.shape.joint_index("s9")] = 124
    baseline = Image.open(io.BytesIO(render_camera(hidden, 640, 480)))
    box = ImageChops.difference(visible, baseline).getbbox()
    assert box is not None
    left, top, right, bottom = box
    assert 220 < left < right < 420
    assert 60 < bottom - top < 160  # quarter-scale figure, not the full-sized model


def test_scaled_primary_legs_mujoco_geometry_and_pose_scale():
    pytest.importorskip("mujoco")
    demo = Path(__file__).resolve().parents[1] / "demos"
    scene = '''spec_version = 1
name = "scaled-spider"
primary = "spider"
[physics]
backend = "mujoco"
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
position = [0.0, 0.06, 0.0]
scale = 0.5
'''
    spec = parse_world_spec(scene, model_resolver=lambda path: (demo / path).read_bytes())
    structure = (DEMO / "spider_sim.sql").read_text(encoding="utf-8")
    rig = build_rig_from_spec(spec, structure=structure)
    world = rig.world
    for _ in range(120):
        world.step(1 / 120)
    snapshot = world.snapshot()
    assert world.contact
    assert world.y == pytest.approx(0.06, abs=0.006)
    geometry = snapshot["robot_geometry"]
    assert geometry["size"] == pytest.approx([0.08, 0.03, 0.10], abs=1e-6)
    assert geometry["links"][0]["position"] != [0.0, 0.0, 0.0]
    assert snapshot["scene"]["scale"] == 0.5
    assert snapshot["claws"]["rb"]["gap_m"] > 0
    # The physical finger span scales down as well, not only the 3D view.
    rig_full = build_rig_from_spec(
        parse_world_spec(scene.replace("scale = 0.5", "scale = 1.0").
                         replace("position = [0.0, 0.06, 0.0]", "position = [0.0, 0.12, 0.0]"),
                         model_resolver=lambda path: (demo / path).read_bytes()),
        structure=structure)
    world_full = rig_full.world
    for _ in range(60):
        world_full.step(1 / 120)
    assert world_full.y == pytest.approx(0.12, abs=0.008)


def test_primary_scaled_rigid_body_collider_uses_scaled_dimensions():
    pytest.importorskip("mujoco")
    scene = '''spec_version = 1
name = "scaled-hero"
primary = "hero"
[physics]
backend = "mujoco"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
scale = 0.5
'''
    model = '''spec_version = 1
name = "rigid-figure"
joints = []
[physics.rigid_body]
motion = "static"
shape = "cylinder"
size = [0.22, 1.80]
center = [0.0, 0.90, 0.0]
'''
    spec = parse_world_spec(scene, model_resolver=lambda path: model.encode("utf-8"))
    world = build_rig_from_spec(spec).world
    engine = world._engine
    geom = engine.model.body_geomadr[1]
    assert engine.model.geom_size[geom][:2].tolist() == pytest.approx([0.11, 0.45], abs=1e-6)


def test_chassis_lands_on_planter():
    pytest.importorskip("mujoco")
    w = build_rig_from_spec(scene(a="0, 0, 0", height=0.32)).world
    w.step(0.3)
    assert w.contact
    assert w.y == pytest.approx(0.24 + 0.03, abs=0.01)


# Masses, servo gains, torque limits and friction in the shipped models are
# demonstration assumptions, not measurements. These tests do not calibrate
# them; they bound how much a wrong guess can change the answer, so an
# uncalibrated model still cannot pretend to a precision it does not have.
def _settled(**factors):
    """Build a spider rig with scaled physics and let it settle."""
    text = (DEMO / "spider_world.toml").read_text(encoding="utf-8")
    spec = parse_world_spec(text.replace("[physics]", '[physics]\nbackend = "mujoco"'))
    physics = spec.shape.physics
    scaled = {name: getattr(physics, name) * factor for name, factor in factors.items()}
    spec = replace(spec, shape=replace(spec.shape, physics=replace(physics, **scaled)))
    world = build_rig_from_spec(
        spec, structure=(DEMO / "spider_sim.sql").read_text(encoding="utf-8")).world
    world.step(2.0)
    return world


@pytest.mark.parametrize("factor", [0.9, 1.1])
def test_uncalibrated_masses_keep_the_body_standing(factor):
    """A 10% wrong mass must not flip a standing robot into a falling one."""
    pytest.importorskip("mujoco")
    world = _settled(chassis_mass=factor, hip_mass=factor, thigh_mass=factor)
    assert world.contact
    # Standing height follows stand_height, so the tolerance is a fraction of it.
    assert world.y == pytest.approx(0.12, abs=0.02)
    assert abs(world.vy) < 0.05
    assert abs(world.roll) + abs(world.pitch) < 0.06


@pytest.mark.parametrize("factor", [0.9, 1.1])
def test_uncalibrated_servo_gains_keep_the_body_standing(factor):
    """A 10% wrong gain must not change whether the body holds its height.

    The gain sets how firmly a joint chases its target, not where the target
    is, so a settled pose should survive it. A body that needs a precise gain
    to stand is a body whose model is tuned, not measured.
    """
    pytest.importorskip("mujoco")
    world = _settled(servo_kp=factor, max_torque=factor)
    assert world.contact
    assert world.y == pytest.approx(0.12, abs=0.02)
    assert abs(world.roll) + abs(world.pitch) < 0.06


def test_uncalibrated_values_are_declared_as_assumptions():
    """The model must not claim a calibration it does not have."""
    text = (DEMO / "spider_world.toml").read_text(encoding="utf-8")
    assert "未实测" in text or "演示" in text, "the shipped spider model must flag unmeasured values"
    planter = (DEMO.parent / "sim_planter" / "planter.toml").read_text(encoding="utf-8")
    assert "未实测" in planter or "演示" in planter
