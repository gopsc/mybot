"""Backend selection works without MuJoCo; integration tests require the extra."""
import sys
from pathlib import Path

import pytest

from pymybot.sim import build_rig_from_spec
from pymybot.world_spec import WorldSpecError, parse_world_spec


DEMO = Path(__file__).resolve().parents[1] / "demos" / "sim_spider"


def spider(backend="mujoco", **state):
    text = (DEMO / "spider_world.toml").read_text(encoding="utf-8")
    spec = parse_world_spec(text.replace("[physics]", f'[physics]\nbackend = "{backend}"'))
    spec.state.update(state)
    return build_rig_from_spec(spec, structure=(DEMO / "spider_sim.sql").read_text(encoding="utf-8"))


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
    text = text.replace("[0.0, 0.12, 0.0]", f"[0.0, {height}, 0.0]")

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
        assert len(current) == 8 and (not nodes or nodes == current)
        nodes = current
    assert widget.set_scene(spider("kinematic").world.snapshot())
    app.processEvents()
    assert not root.property("solved")
    widget.close()
    root.deleteLater()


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
    w = build_rig_from_spec(scene(a="0.42, 0.17, 0.18", b="0.42, 0, 0.18")).world
    w.step(0.45)
    assert w.snapshot()["instance_poses"]["planter-a"]["position"][1] == pytest.approx(0.12, abs=0.01)
    fixed = build_rig_from_spec(scene(a="0.42, 0.25, 0.18", static=True)).world
    fixed.step(0.3)
    assert fixed.snapshot()["instance_poses"]["planter-a"]["position"][1] == 0.25


def test_chassis_lands_on_planter():
    pytest.importorskip("mujoco")
    w = build_rig_from_spec(scene(a="0, 0, 0", height=0.2)).world
    w.step(0.3)
    assert w.contact
    assert w.y == pytest.approx(0.12 + 0.03, abs=0.01)
