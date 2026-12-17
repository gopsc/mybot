"""Qt-only checks for the middle-pane 3D scene (no robot assets needed)."""
import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication


def _app():
    return QApplication.instance() or QApplication([])


def test_scene3d_falls_back_offscreen(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("MYBOT_GUI_3D", raising=False)
    from pymybot.gui.scene3d import RobotScene3D, _use_3d
    _app()
    assert _use_3d() is False
    widget = RobotScene3D()
    assert widget.canvas is None  # placeholder, never a QQuickWidget, in headless
    assert widget.set_joints([10, 20, 30, 40]) is False
    assert widget.set_gimbal(15, -5) is False
    assert widget.set_spider([0] * 4, [0] * 4, [0] * 4, 0, 0) is False
    widget.close()


def test_qml_accepts_primary_scale_for_hardcoded_geometry(monkeypatch):
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from pymybot.gui.scene3d import _QML

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    assert root.property("primaryScale") == 1
    assert root.setProperty("primaryScale", 0.5)
    assert root.property("primaryScale") == pytest.approx(0.5)
    assert root.setProperty("sceneLegs", [{
        "id": "lf", "x": 36.0, "z": 44.0, "y": 60.0, "yaw": 0.0,
        "armLength": 40.0, "limbLength": 34.0, "clawLength": 13.0,
        "hipNeutral": 90.0, "thighNeutral": 0.0, "clawNeutral": 25.0,
        "hipMirror": False, "thighMirror": False,
    }])
    _app().processEvents()
    root.deleteLater()


def test_qml_instantiates_and_rotates_model_parts(monkeypatch):
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from pymybot.gui.scene3d import _QML, _scene_instances

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    parts = {"pot": {"primitive": "cube", "position": [0.1, 0, 0]}}
    instances = _scene_instances([
        {"id": "a", "position": [0.5, 0, 0], "yawDeg": 0, "parts": parts},
        {"id": "b", "position": [-0.5, 0, 0], "yawDeg": 90, "parts": parts, "scale": 0.25},
    ])
    assert root.setProperty("sceneInstances", instances)
    app.processEvents()
    from PySide6.QtCore import QObject

    a = root.findChild(QObject, "a")
    b = root.findChild(QObject, "b")
    assert a is not None and b is not None
    a_part = a.findChild(QObject, "pot").property("scenePosition")
    b_part = b.findChild(QObject, "pot").property("scenePosition")
    assert (a_part.x(), a_part.z()) == pytest.approx((600, 0), abs=0.01)
    assert (b_part.x(), b_part.z()) == pytest.approx((-500, -25), abs=0.01)
    assert b.findChild(QObject, "pot").property("sceneScale").x() == pytest.approx(0.25)
    assert root.setProperty("instancePoses", {"b": {"position": [0.3, 0.2, 0.1], "quat": [0, 0, 1, 0]}})
    app.processEvents()
    moved = b.findChild(QObject, "pot").property("scenePosition")
    assert (moved.x(), moved.y(), moved.z()) == pytest.approx((275, 200, 100), abs=0.01)
    assert root.setProperty("sceneInstances", [])
    app.processEvents()
    root.deleteLater()


def test_qml_spider_attack_pose_lunges_instance_rig(monkeypatch):
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from pymybot.gui.scene3d import _QML, _monster_attack_pose, _scene_instances

    assert _monster_attack_pose(0.0) == {"lunge": 0.0, "lift": 0.0, "pitch": 0.0}
    assert _monster_attack_pose(0.5)["lunge"] == pytest.approx(94.0)
    assert _monster_attack_pose(1.0) == {"lunge": 0.0, "lift": 0.0, "pitch": 0.0}

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    parts = {"body": {"primitive": "cube", "position": [0, 0, 0]},
             "leg": {"primitive": "cylinder", "position": [0, 0, 0]}}
    instances = _scene_instances([
        {"id": "spider", "position": [0, 0, 0], "yawDeg": 0, "parts": parts},
    ])
    instances[0]["parts"][1]["folded"] = {"position": [0, 0, 0], "quat": [1, 0, 0, 0]}
    assert root.setProperty("sceneInstances", instances)
    app.processEvents()
    spider = root.findChild(QObject, "spider")
    assert spider is not None
    part = spider.findChild(QObject, "leg")
    before = part.property("scenePosition")
    assert root.setProperty("monsterAttacks", {
        "spider": {"lunge": 94.0, "lift": 18.0, "pitch": -18.0},
    })
    app.processEvents()
    after = part.property("scenePosition")
    assert (after.x(), after.y(), after.z()) == pytest.approx(
        (before.x(), before.y() + 18.0, before.z() - 94.0), abs=0.05)
    assert root.setProperty("monsterAttacks", {})
    app.processEvents()
    reset = part.property("scenePosition")
    assert (reset.x(), reset.y(), reset.z()) == pytest.approx(
        (before.x(), before.y(), before.z()), abs=0.05)
    root.deleteLater()


def test_qml_parts_bind_distinct_textures(monkeypatch, tmp_path):
    from PIL import Image
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from pymybot.gui.scene3d import _QML, _scene_parts

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    parts = {}
    for name in ("pot", "soil"):
        image = tmp_path / f"{name}.png"
        Image.new("RGB", (16, 16)).save(image)
        parts[name] = {"primitive": "cylinder", "texture": str(image)}
    assert root.setProperty("sceneParts", _scene_parts(parts))
    assert root.setProperty("lightIntensity", 0.25)
    assert root.setProperty("floorTexture", QUrl.fromLocalFile(parts["pot"]["texture"]).toString())
    assert root.setProperty("tileSize", 0.5)
    assert root.setProperty("backgroundColor", "#5498af")
    app.processEvents()
    ground = root.findChild(QObject, "groundMap")
    assert ground.property("scaleU") == pytest.approx(8)
    assert ground.property("source").toLocalFile() == QUrl.fromLocalFile(parts["pot"]["texture"]).toLocalFile()
    assert not root.findChild(QObject, "floorSeams").property("visible")
    storm = root.findChild(QObject, "lightningLight")
    assert storm.property("brightness") == 0
    assert not storm.property("castsShadow")
    assert root.findChild(QObject, "worldFloor").property("receivesShadows")
    key = root.findChild(QObject, "worldKeyLight")
    assert key.property("castsShadow")
    assert key.property("shadowFactor") > 0
    assert root.findChild(QObject, "pot").property("castsShadows")
    assert root.setProperty("lightning", 0.5)
    assert storm.property("castsShadow")
    assert storm.property("brightness") == pytest.approx(1.6)
    bolt = root.findChild(QObject, "skyLightning")
    assert root.setProperty("lightningPaths", [[[0.3, 0], [0.4, 0.5]]])
    assert bolt.property("visible") and bolt.property("opacity") == pytest.approx(0.5)
    assert not bolt.property("castsShadows")
    assert root.property("backgroundColor").name() == "#5498af"
    assert root.setProperty("lightning", 0.0)
    assert not bolt.property("visible")
    assert not storm.property("castsShadow")
    assert key.property("castsShadow")
    assert storm.property("brightness") == 0
    assert root.setProperty("floorTexture", "")
    assert root.findChild(QObject, "floorSeams").property("visible")
    assert key.property("brightness") == pytest.approx(0.35)
    assert root.findChild(QObject, "worldFillLight").property("brightness") == pytest.approx(0.125)
    for name in parts:
        node = root.findChild(QObject, name)
        image = node.findChild(QObject, "partTexture")
        assert image.property("source").toLocalFile() == QUrl.fromLocalFile(parts[name]["texture"]).toLocalFile()
    root.deleteLater()


def test_fuxi_arm_pivots_follow_simulated_servos(monkeypatch):
    from pathlib import Path

    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from pymybot.gui.scene3d import _QML, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    demo = Path(__file__).resolve().parents[1] / "demos" / "sim_fuxi"
    rig = build_rig_from_spec(load_world_spec(demo / "fuxi.toml"),
                              structure=(demo / "fuxi.sql").read_text(encoding="utf-8"))
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)

    def xyz(name):
        child = root.findChild(QObject, "articulated-" + name)
        point = child.property("scenePosition")
        return point.x(), point.y(), point.z()

    try:
        assert view.set_scene(rig.snapshot())
        app.processEvents()
        left, right, tail = map(xyz, ("left_hand", "right_hand", "coil_tip"))
        left_node = root.findChild(QObject, "articulated-left_hand")
        rig.world.set_joint(0, 135)
        rig.world.set_joint(1, 125)
        rig.world.set_joint(2, 103)
        for _ in range(60):
            rig.world.step(rig.world.dt)
        assert view.set_scene(rig.snapshot())
        app.processEvents()
        moved = xyz("left_hand")
        assert moved[1] > left[1] + 100
        assert moved[2] > left[2] + 200
        assert xyz("right_hand") == pytest.approx(right)
        assert xyz("coil_tip") != pytest.approx(tail)
        assert xyz("coil_08") == pytest.approx((360, 90, -250), abs=0.01)
        # At the same time the arms can move without affecting the tail.
        snapshot = rig.snapshot()
        snapshot["t"] = 0.0
        assert view.set_scene(snapshot)
        assert xyz("coil_tip") == pytest.approx(tail)
        assert xyz("left_hand") == pytest.approx(moved)
        assert root.findChild(QObject, "articulated-left_hand") is left_node
    finally:
        view.close()
        root.deleteLater()


def test_active_instance_moves_without_rebuilding_its_qml_nodes(monkeypatch):
    from pathlib import Path

    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from pymybot.gui.scene3d import _QML, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    demo = Path(__file__).resolve().parents[1] / "demos"
    rig = build_rig_from_spec(load_world_spec(demo / "autonomous_fuxi_world.toml"))
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)
    try:
        before = rig.snapshot()
        assert view.set_scene(before)
        app.processEvents()
        left = root.findChild(QObject, "fuxi-left")
        right = root.findChild(QObject, "fuxi-right")
        hand = left.findChild(QObject, "left_hand")
        stationary = right.findChild(QObject, "left_hand")
        start = hand.property("scenePosition")
        fixed = stationary.property("scenePosition")
        store = view._instance_transform_store
        left_rev = store._items["fuxi-left"]._revision
        rig.world.instance_worlds["fuxi-left"].set_joint(0, 135)
        rig.world.step(0.5)
        after = rig.snapshot()
        assert before["scene"] == after["scene"]
        assert view.set_scene(after)
        app.processEvents()
        assert left.findChild(QObject, "left_hand") is hand
        assert hand.property("scenePosition").z() > start.z() + 90
        assert stationary.property("scenePosition") == fixed
        # The moving instance notifies its own part channel.
        assert store._items["fuxi-left"]._revision > left_rev
    finally:
        view.close()
        root.deleteLater()


def test_gui_world_argument_is_scoped_to_the_launch_robot(tmp_path):
    from types import SimpleNamespace

    from pymybot import cli
    from pymybot.gui.app import App
    from pymybot.gui.config import GuiConfig, merge_args

    robot = tmp_path / "robot.sql"
    world = tmp_path / "separate.toml"
    other = tmp_path / "other.sql"
    adjacent = other.with_suffix(".toml")
    adjacent.touch()
    args = cli.parse_args(["--config", str(tmp_path / "config.toml"), "gui", "--source", "filesystem",
                           "--robot", str(robot), "--world", str(world)])
    cfg = merge_args(GuiConfig(source="dnfs"), args)
    assert cfg.source == "filesystem"
    window = SimpleNamespace(_is_dnfs=lambda: False, _launch_world=(str(robot), args.world))
    assert App._local_world(window, str(robot)) == str(world)
    assert App._local_world(window, str(other)) == str(adjacent)
    window._is_dnfs = lambda: True
    assert App._local_world(window, str(robot)) is None


def test_simulator_side_columns_collapse_independently(monkeypatch, tmp_path):
    from pymybot.gui.app import App, QToolButton
    from pymybot.gui.config import GuiConfig

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    qapp = _app()
    monkeypatch.setattr(App, "_refresh_hardware", lambda self, *args, **kwargs: None)
    app = App(GuiConfig(workspace=str(tmp_path)), tmp_path / "config.toml")
    app._start_timer.stop()
    try:
        app.show()
        qapp.processEvents()
        splitter = app.sim_pages.parentWidget()
        settings = splitter.widget(0).findChild(QToolButton)
        dialogue = splitter.widget(2).findChild(QToolButton)
        assert settings.text() == "展开设置" and dialogue.text() == "展开对话"
        assert not app.hardware_tree.isVisible() and not app.task_box.isVisible()
        settings.click()
        dialogue.click()
        qapp.processEvents()
        initial_width = app.scene3d.width()
        app.task_box.setPlainText("保留草稿")
        settings.click()
        qapp.processEvents()
        assert settings.text() == "展开设置"
        assert not app.hardware_tree.isVisible() and app.task_box.isVisible()
        assert settings.isVisible() and app.scene3d.width() > initial_width
        wider = app.scene3d.width()

        dialogue.click()
        qapp.processEvents()
        assert dialogue.text() == "展开对话"
        assert not app.hardware_tree.isVisible() and not app.task_box.isVisible()
        assert dialogue.isVisible() and app.scene3d.width() > wider

        settings.click()
        qapp.processEvents()
        assert settings.text() == "折叠设置"
        assert app.hardware_tree.isVisible() and not app.task_box.isVisible()
        dialogue.click()
        qapp.processEvents()
        assert dialogue.text() == "折叠对话"
        assert app.task_box.isVisible() and app.task_box.toPlainText() == "保留草稿"
        assert app.scene3d.isVisible()
    finally:
        app.shutdown()
        app.close()
        app.wait_for_shutdown()


def test_scene3d_can_be_disabled_by_env(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")
    monkeypatch.setenv("MYBOT_GUI_3D", "0")
    from pymybot.gui.scene3d import _use_3d
    assert _use_3d() is False


def test_camera_direction_uses_the_gimbal_frame(monkeypatch):
    from pymybot.gui.scene3d import RobotScene3D

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _app()
    widget = RobotScene3D()
    values = {"cameraYawDeg": 35.0, "cameraPitchDeg": -24.0}

    class Root:
        def property(self, name):
            return values[name]

    class Canvas:
        def rootObject(self):
            return Root()

    widget.canvas = Canvas()
    # Orbit angles reach a head PTU unchanged: same frame as set_gimbal().
    assert widget.camera_direction() == (35.0, -24.0)
    values["cameraYawDeg"] = -90.0
    assert widget.camera_direction() == (-90.0, -24.0)
    widget.canvas = None
    assert widget.camera_direction() is None


def test_orbit_camera_stays_above_ground(monkeypatch):
    from PySide6.QtCore import QMetaObject, QObject, QUrl
    from PySide6.QtGui import QVector3D
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from pymybot.gui.scene3d import _QML

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    root = component.create()
    assert root is not None, component.errorString()
    orbit = root.findChild(QObject, "cameraOrbit")
    camera = root.findChild(QObject, "orbitCamera")

    # Low angles are allowed until the camera actually reaches the floor.
    orbit.setProperty("eulerRotation", QVector3D(4, 35, 0))
    assert root.property("cameraPitchDeg") == pytest.approx(4)
    orbit.setProperty("eulerRotation", QVector3D(45, 35, 0))
    assert camera.property("scenePosition").y() == pytest.approx(2, abs=0.002)
    assert root.property("cameraYawDeg") == pytest.approx(35)
    assert root.property("cameraPitchDeg") < 10

    # Zooming out at the limit and panning down must also respect the floor.
    camera.setProperty("z", 4000)
    assert camera.property("z") == pytest.approx(root.property("maxCameraDistance"))
    assert camera.property("scenePosition").y() == pytest.approx(2, abs=0.002)
    orbit.setProperty("position", QVector3D(10, -500, 20))
    assert orbit.property("position").toTuple() == pytest.approx((10, 2, 20))
    assert camera.property("scenePosition").y() >= 1.998
    camera.setProperty("z", -50)
    assert camera.property("z") == pytest.approx(root.property("minCameraDistance"))

    # A world can request an underground starting camera; reset must clamp it.
    root.setProperty("cameraPitch", 50)
    root.setProperty("cameraHeight", -100)
    assert QMetaObject.invokeMethod(root, "resetView")
    assert camera.property("scenePosition").y() >= 1.998
    assert root.property("cameraPitchDeg") == pytest.approx(0)
    assert camera.property("z") == pytest.approx(root.property("minCameraDistance"))
    root.deleteLater()
    app.processEvents()


def test_orbit_camera_panning_is_disabled(monkeypatch):
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from pymybot.gui.scene3d import _QML

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    root = component.create()
    assert root is not None, component.errorString()
    controller = root.findChild(QObject, "orbitController")
    assert controller is not None
    assert controller.property("panEnabled") is False
    assert controller.property("mouseEnabled") is True
    root.deleteLater()
    app.processEvents()


class _Recorder:
    """Records the properties the scene pushes, without a real Qt canvas."""

    def __init__(self):
        self.values = {}


def _patched_scene(monkeypatch):
    """A RobotScene3D whose _set() records instead of touching Qt.

    set_scene() also re-frames the view and touches other Qt properties, which
    a headless test has no canvas for; only the pushed values matter here.
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("MYBOT_GUI_3D", raising=False)
    from pymybot.gui.scene3d import RobotScene3D

    _app()
    widget = RobotScene3D()
    recorder = _Recorder()

    def fake_set(name, value):
        recorder.values[name] = value
        return True

    monkeypatch.setattr(widget, "_set", fake_set)
    monkeypatch.setattr(widget, "_reset_view", lambda *a, **k: None)
    monkeypatch.setattr(widget, "_push_floor", lambda *a, **k: True)
    return widget, recorder


def _scene_snapshot(parts=None, **gimbal):
    return {
        "pose": {"x": 0.0, "y": 0.0, "z": 0.0, "yaw": 0.0, "roll": 0.0, "pitch": 0.0},
        "joints": [90.0] * 14,
        "gimbal": gimbal,
        "objects": [],
        "scene": {"legs": [{"id": "lf", "x": 0.1, "z": 0.1, "yaw": 0.0}],
                  "parts": parts if parts is not None else {"floor": {}}, "order": []},
    }


@pytest.mark.parametrize("frame_first", [True, False])
def test_static_first_frame_needs_no_model_switch(monkeypatch, frame_first):
    from PySide6.QtWidgets import QWidget

    widget, _ = _patched_scene(monkeypatch)
    widget.canvas = QWidget(widget)
    widget.canvas.hide()
    widget.show()
    try:
        if frame_first:
            assert widget.set_scene(_scene_snapshot())
        else:
            widget.allow_show(True)
        assert not widget.canvas.isVisible()
        if frame_first:
            widget.allow_show(True)
        else:
            assert widget.set_scene(_scene_snapshot())
        _app().processEvents()
        assert widget.canvas.isVisible()
    finally:
        widget.close()


def test_pose_updates_preserve_orbit_until_scene_switch(monkeypatch):
    widget, recorder = _patched_scene(monkeypatch)
    resets = []
    monkeypatch.setattr(widget, "_reset_view", lambda: resets.append(True))
    for revision, yaw in [(1, 90), (1, 120), (2, 150)]:
        frame = _scene_snapshot(yaw=yaw)
        frame["scene_revision"] = revision
        assert widget.set_scene(frame)
        assert len(resets) == revision
        assert recorder.values["gimbalYaw"] == yaw - 90


def test_set_scene_drives_the_gimbal(monkeypatch):
    """A world snapshot must move the camera head, not just the legs.

    The window calls set_scene() and returns early when it succeeds, so the
    legacy set_spider() path that used to feed the gimbal never runs.
    """
    widget, recorder = _patched_scene(monkeypatch)
    try:
        assert widget.set_scene(_scene_snapshot(yaw=120.0, pitch=60.0)) is True
        assert recorder.values["gimbalYaw"] == pytest.approx(30.0)
        assert recorder.values["gimbalPitch"] == pytest.approx(-30.0)
    finally:
        widget.close()


def test_set_scene_keeps_gimbal_when_snapshot_omits_it(monkeypatch):
    widget, recorder = _patched_scene(monkeypatch)
    try:
        assert widget.set_scene(_scene_snapshot()) is True
        assert "gimbalYaw" not in recorder.values
        assert "gimbalPitch" not in recorder.values
    finally:
        widget.close()


def test_set_scene_places_body_pod_and_gimbal_from_the_spec(monkeypatch):
    """The world's view tables, not QML constants, decide where parts sit.

    A legged world skips these parts in the part table because its own nodes
    draw them, so their geometry has to arrive through dedicated properties.
    Spec units are metres; the view works in millimetres.
    """
    widget, recorder = _patched_scene(monkeypatch)
    parts = {
        "floor": {},
        "body": {"primitive": "cube", "position": [0.0, 0.150, 0.0],
                 "scale": [1.6, 0.6, 2.0]},
        "sensor_pod": {"primitive": "cube", "position": [0.0, 0.188, -0.055],
                       "scale": [0.55, 0.32, 0.55]},
        "gimbal": {"primitive": "gimbal_2dof", "position": [0.0, 0.214, -0.055]},
    }
    try:
        assert widget.set_scene(_scene_snapshot(parts)) is True
        assert recorder.values["bodyPartY"] == pytest.approx(150.0)
        assert recorder.values["bodyPartScaleX"] == pytest.approx(1.6)
        assert recorder.values["podY"] == pytest.approx(188.0)
        assert recorder.values["podZ"] == pytest.approx(-55.0)
        assert recorder.values["gimbalY"] == pytest.approx(214.0)
        assert recorder.values["gimbalZ"] == pytest.approx(-55.0)
        # The pedestal keeps the built-in 5 mm gap below the yaw drum.
        assert recorder.values["gimbalBaseY"] == pytest.approx(209.0)
    finally:
        widget.close()


def test_moved_gimbal_in_spec_moves_the_view(monkeypatch):
    """Changing [view.gimbal] position must reach the scene."""
    widget, recorder = _patched_scene(monkeypatch)
    parts = {"gimbal": {"primitive": "gimbal_2dof", "position": [0.0, 0.300, -0.120]}}
    try:
        assert widget.set_scene(_scene_snapshot(parts)) is True
        assert recorder.values["gimbalY"] == pytest.approx(300.0)
        assert recorder.values["gimbalZ"] == pytest.approx(-120.0)
        assert recorder.values["gimbalBaseY"] == pytest.approx(295.0)
    finally:
        widget.close()


def test_set_scene_keeps_defaults_without_view_parts(monkeypatch):
    """A world with no view tables leaves the built-in geometry alone."""
    widget, recorder = _patched_scene(monkeypatch)
    try:
        assert widget.set_scene(_scene_snapshot()) is True
        assert "gimbalY" not in recorder.values
        assert "bodyPartY" not in recorder.values
        assert "podY" not in recorder.values
    finally:
        widget.close()


def test_primary_scale_reaches_scene_view_and_stand_height(monkeypatch):
    widget, recorder = _patched_scene(monkeypatch)
    frame = _scene_snapshot(parts={
        "body": {"primitive": "cube", "position": [0.0, 0.075, 0.0],
                 "scale": [0.8, 0.3, 1.0]},
        "gimbal": {"primitive": "gimbal_2dof", "position": [0.0, 0.107, -0.0275]},
    })
    frame["scene"]["scale"] = 0.5
    frame["scene"]["legs"] = [{"id": "lf", "x": 0.1, "z": 0.1, "yaw": 0.0, "y": 60.0}]
    try:
        assert widget.set_scene(frame) is True
        assert recorder.values["primaryScale"] == pytest.approx(0.5)
        assert recorder.values["bodyPartY"] == pytest.approx(75.0)
        assert recorder.values["gimbalY"] == pytest.approx(107.0)
        # The built-in 5 mm pedestal gap scales with the model.
        assert recorder.values["gimbalBaseY"] == pytest.approx(104.5)
        widget.set_pose(height=0.06)
        assert recorder.values["bodyLift"] == pytest.approx(0.0)
        widget.set_pose(height=0.07)
        assert recorder.values["bodyLift"] == pytest.approx(10.0)
    finally:
        widget.close()


def test_primary_articulated_parts_are_drawn_from_their_ground_reference(monkeypatch):
    """Hero parts are authored with feet at local Y=0; pose.y carries the
    standing height, so the visual root must subtract it exactly once."""
    widget, recorder = _patched_scene(monkeypatch)
    parts = [
        {"id": "left_hip_pivot", "parent": None, "joint": "left_hip", "axis": "x",
         "position": [0.105, 0.90, 0.0], "rotation": [0.0, 0.0, 0.0],
         "scale": [1.0, 1.0, 1.0], "color": "#000000", "primitive": None,
         "jointIndex": 0, "zero": 90.0, "sway": None},
        {"id": "left_boot", "parent": "left_hip_pivot", "joint": None, "axis": "x",
         "position": [0.0, -0.851, 0.052], "rotation": [0.0, 0.0, 0.0],
         "scale": [1.1, 0.98, 2.4], "color": "#514b45", "primitive": "sphere",
         "jointIndex": None, "zero": 0.0, "sway": None},
    ]
    frame = {
        "scene_revision": 1,
        "t": 0.0,
        "pose": {"x": 0.0, "y": 0.88, "z": 0.0, "yaw": 0.0, "roll": 0.0, "pitch": 0.0},
        "joints": [90.0] * 6,
        "gimbal": {"yaw": 90.0, "pitch": 90.0},
        "objects": [],
        "scene": {
            "legs": [{"id": "left", "x": 105.0, "z": 0.0, "yaw": -90.0, "y": 880.0}],
            "parts": {}, "order": [], "props": [],
            "articulatedParts": parts,
        },
    }
    try:
        assert widget.set_scene(frame) is True
        assert recorder.values["articulatedPrimary"] is True
        transforms = recorder.values["articulatedTransforms"]
        # root 0.88 - 0.88 plus the boot's local 0.049 m = 49 mm above floor.
        assert transforms["left_boot"]["position"][1] == pytest.approx(49.0, abs=0.01)
        frame["pose"]["y"] = 0.90
        frame["scene_revision"] = 1
        assert widget.set_scene(frame) is True
        assert recorder.values["articulatedTransforms"]["left_boot"]["position"][1] == pytest.approx(
            69.0, abs=0.01)
    finally:
        widget.close()


def test_camera_pivot_snaps_on_first_pose(monkeypatch):
    """The first sample anchors the camera; it must not ease from the origin."""
    widget, recorder = _patched_scene(monkeypatch)
    try:
        widget.set_pose(x=1.5, z=-0.5)
        assert recorder.values["cameraFollowX"] == pytest.approx(1500.0)
        assert recorder.values["cameraFollowZ"] == pytest.approx(-500.0)
    finally:
        widget.close()


def test_camera_pivot_eases_while_body_stays_exact(monkeypatch):
    """The camera glides toward a moving body; the body never lags the pose."""
    widget, recorder = _patched_scene(monkeypatch)
    try:
        widget.set_pose(x=0.0, z=0.0)  # anchor
        widget.set_pose(x=0.0, z=0.0, yaw=0.3)
        widget.set_pose(x=1.0, z=1.0)
        # Body jumps straight to 1 m; camera closes a quarter of the 1000 mm gap.
        assert recorder.values["bodyX"] == pytest.approx(1000.0)
        assert recorder.values["bodyZ"] == pytest.approx(1000.0)
        assert recorder.values["cameraFollowX"] == pytest.approx(250.0)
        assert recorder.values["cameraFollowZ"] == pytest.approx(250.0)
        widget.set_pose(x=1.0, z=1.0)
        assert recorder.values["cameraFollowX"] == pytest.approx(437.5)
        for _ in range(40):
            widget.set_pose(x=1.0, z=1.0)
        assert recorder.values["cameraFollowX"] == pytest.approx(1000.0)
        assert recorder.values["cameraFollowZ"] == pytest.approx(1000.0)
        assert widget._follow_x == pytest.approx(1000.0)
    finally:
        widget.close()


def test_camera_pivot_snap_on_world_switch(monkeypatch):
    """A new scene_revision re-anchors the pivot at once, even for a short move."""
    widget, recorder = _patched_scene(monkeypatch)
    try:
        widget.set_pose(x=0.0, z=0.0)
        widget.set_pose(x=0.4, z=0.0)  # eased to 100 mm, still short of target
        assert recorder.values["cameraFollowX"] == pytest.approx(100.0)
        frame = _scene_snapshot()
        frame["pose"]["x"] = 0.6  # only 600 mm away: below the teleport threshold
        frame["scene_revision"] = 2
        assert widget.set_scene(frame) is True
        assert recorder.values["cameraFollowX"] == pytest.approx(600.0)
        assert widget._follow_x == pytest.approx(600.0)
    finally:
        widget.close()


def test_rain_audio_density_and_energy():
    import io
    import wave
    from array import array
    from pymybot.gui.scene3d import _rain_wav

    def stats(rate):
        with wave.open(io.BytesIO(_rain_wav(rate)), "rb") as wav:
            assert wav.getnframes() == 5 * wav.getframerate()
            pcm = array("h", wav.readframes(wav.getnframes()))
        return sum(abs(x) > 1500 for x in pcm), sum(x * x for x in pcm)

    light, medium, heavy = map(stats, (1, 35, 250))
    assert all(0 < a < b < c for a, b, c in zip(light, medium, heavy))


def test_rain_changes_and_silence(monkeypatch):
    from unittest.mock import Mock, call
    widget, _ = _patched_scene(monkeypatch)
    first, second = Mock(), Mock()
    start = Mock(side_effect=[first, second, ImportError()])
    monkeypatch.setattr(widget, "_start_rain", start)
    try:
        for rate in (0, 5, 5, 90, 0, 0, 10, 10):
            widget._set_rain(rate)
        assert start.call_args_list == [call(5), call(90), call(10)]
        first.stop.assert_called_once()
        second.stop.assert_called_once()
        assert widget._rain_sound is None
    finally:
        widget.close()


def test_weather_updates_without_scene_reset_and_thunder_once(monkeypatch):
    from pymybot.gui.scene3d import _thunder_pcm
    widget, recorder = _patched_scene(monkeypatch)
    from unittest.mock import Mock
    played = []
    rain = Mock()
    monkeypatch.setattr(widget, "_start_rain", rain)
    monkeypatch.setattr(widget, "_play_thunder", lambda: played.append(True))
    frame = _scene_snapshot()
    frame.update(t=1, scene_revision=1, weather=dict(rain_mm_h=25, strike=0, flash=0))
    try:
        widget.set_scene(frame)
        frame["weather"].update(strike=1, flash=0.8)
        frame["t"] = 2
        widget.set_scene(frame)
        widget.set_scene(frame)
        assert recorder.values["lightning"] == 0.8
        from pymybot.sim import lightning_paths
        assert recorder.values["lightningPaths"] == lightning_paths(1)
        assert recorder.values["lightningPaths"] != lightning_paths(2)
        assert recorder.values["rainRate"] == 25 and recorder.values["weatherTime"] == 2
        widget.set_scene(dict(_scene_snapshot(), scene_revision=2))
        assert recorder.values["lightning"] == recorder.values["rainRate"] == 0
        assert played == [True]
        rain.assert_called_once_with(25)
        rain.return_value.stop.assert_called_once()
        assert any(_thunder_pcm())
    finally:
        widget.close()


def test_weather_suppressed_and_resumed_without_replaying_thunder(monkeypatch):
    from unittest.mock import Mock
    widget, recorder = _patched_scene(monkeypatch)
    played = []
    rain = Mock()
    monkeypatch.setattr(widget, "_start_rain", rain)
    monkeypatch.setattr(widget, "_play_thunder", lambda: played.append(True))
    frame = _scene_snapshot()
    frame.update(t=1, scene_revision=1, weather=dict(rain_mm_h=25, strike=0, flash=0))
    try:
        widget.set_scene(frame)
        assert recorder.values["rainRate"] == 25
        rain.assert_called_once_with(25)

        widget.set_weather_enabled(False)
        assert recorder.values["rainRate"] == 0
        assert recorder.values["weatherTime"] == 0
        assert recorder.values["lightning"] == 0
        rain.return_value.stop.assert_called_once()
        assert widget._rain_sound is None

        # A thunder strike while suppressed must stay silent, and enabling
        # later must not replay it from the missed frame.
        frame["t"] = 2
        frame["weather"].update(strike=1, flash=0.8)
        widget.set_scene(frame)
        assert recorder.values["rainRate"] == 0
        assert recorder.values["lightning"] == 0
        assert played == [] and rain.call_count == 1

        widget.set_weather_enabled(True)
        frame["t"] = 3
        frame["weather"].update(flash=0)
        widget.set_scene(frame)
        assert recorder.values["rainRate"] == 25 and recorder.values["weatherTime"] == 3
        assert played == [] and rain.call_count == 2

        frame["t"] = 4
        frame["weather"].update(strike=2, flash=0.4)
        widget.set_scene(frame)
        assert recorder.values["lightning"] == pytest.approx(0.4)
        assert played == [True]
    finally:
        widget.close()


def test_camera_pivot_teleport_aligns_at_once(monkeypatch):
    """A jump beyond the threshold is a teleport, not a walk to animate."""
    widget, recorder = _patched_scene(monkeypatch)
    try:
        widget.set_pose(x=0.0, z=0.0)
        widget.set_pose(x=5.0, z=0.0)
        assert recorder.values["cameraFollowX"] == pytest.approx(5000.0)
    finally:
        widget.close()


def test_set_scene_publishes_auras_and_primary_id(monkeypatch):
    widget, recorder = _patched_scene(monkeypatch)
    aura = {"id": "fuxi", "primary": True, "x": 0.0, "y": 0.8, "z": 0.0,
            "radius": 0.8, "color": "#ffbe5a", "r": 1.0, "g": 0.7451,
            "b": 0.3529, "intensity": 2.2, "progress": 0.25}
    frame = _scene_snapshot()
    frame["auras"] = [aura]
    try:
        widget.set_scene(frame)
        assert recorder.values["auras"] == [aura]
        assert recorder.values["primaryAuraId"] == "fuxi"
        frame.pop("auras")
        widget.set_scene(frame)
        assert recorder.values["auras"] == []
        assert recorder.values["primaryAuraId"] == ""
    finally:
        widget.close()


def test_qml_aura_visuals_and_body_glow_follow_snapshot(monkeypatch):
    from pathlib import Path

    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from pymybot.gui.scene3d import _QML, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    demo = Path(__file__).resolve().parents[1] / "demos" / "sim_fuxi"
    rig = build_rig_from_spec(load_world_spec(demo / "fuxi.toml"),
                              structure=(demo / "fuxi.sql").read_text(encoding="utf-8"))
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)

    def material_of(node):
        for child in node.children():
            if "Material" in child.metaObject().className():
                return child
        raise AssertionError("no material on articulated part")

    def clamp01(value):
        return max(0.0, min(1.0, value))

    def smoothstep(value):
        x = clamp01(value)
        return x * x * (3.0 - 2.0 * x)

    def fade(p):
        return clamp01(p / 0.05) * clamp01((1.0 - p) / 0.30)

    def source_level(p):
        return fade(p) * smoothstep((p - 0.18) / 0.12)

    def body_amount(p):
        return fade(p) * (0.40 + 0.60 * smoothstep((p - 0.18) / 0.12))

    def ring_level(p):
        return clamp01(p / 0.015) * clamp01((0.46 - p) / 0.28)

    def ring_grow(p):
        q = clamp01(p / 0.18)
        return 1.0 - (1.0 - q) ** 2

    try:
        rig.world.t = 9.9
        assert view.set_scene(rig.snapshot())
        app.processEvents()
        assert root.findChild(QObject, "aura-primary") is None
        hand = root.findChild(QObject, "articulated-left_hand")
        assert material_of(hand).property("emissiveFactor").x() == pytest.approx(0.0)

        def show(seconds):
            rig.world.t = seconds
            snapshot = rig.snapshot()
            assert view.set_scene(snapshot)
            app.processEvents()
            return snapshot

        # 1) The body lights up softly while the ground ring grows rapidly;
        #    the actor is not yet a local light source.
        snapshot = show(15.2)
        aura = snapshot["auras"][0]
        p = aura["progress"]
        assert p == pytest.approx(0.05)
        light = root.findChild(QObject, "auraLight-primary")
        glow = root.findChild(QObject, "auraGlow-primary")
        pool = root.findChild(QObject, "auraPool-primary")
        ring = root.findChild(QObject, "auraRing-primary")
        assert light is not None and light.property("brightness") == pytest.approx(0.0)
        assert not glow.property("visible")
        assert ring.property("visible")
        body = material_of(hand).property("emissiveFactor").x()
        assert body == pytest.approx(min(4.0, aura["intensity"]) * aura["r"] * body_amount(p), rel=1e-2)
        assert body > 0.5
        early_scale = pool.property("scale").x()
        assert early_scale == pytest.approx(
            20 * aura["radius"] * (0.08 + 0.92 * ring_grow(p)), rel=1e-3)

        # 2) The ring keeps growing quickly; the actor is not a light source yet.
        snapshot = show(15.5)
        aura = snapshot["auras"][0]
        p = aura["progress"]
        assert p == pytest.approx(0.125)
        light = root.findChild(QObject, "auraLight-primary")
        glow = root.findChild(QObject, "auraGlow-primary")
        pool = root.findChild(QObject, "auraPool-primary")
        ring = root.findChild(QObject, "auraRing-primary")
        assert light.property("brightness") == pytest.approx(0.0)
        assert not glow.property("visible")
        assert ring.property("visible")
        grow_scale = pool.property("scale").x()
        assert grow_scale > early_scale
        assert grow_scale == pytest.approx(
            20 * aura["radius"] * (0.08 + 0.92 * ring_grow(p)), rel=1e-3)

        # 3) Fully expanded ring and full-strength light source: body glow,
        #    point light and glow sphere are all at their peak.
        snapshot = show(16.2)
        aura = snapshot["auras"][0]
        p = aura["progress"]
        assert p == pytest.approx(0.3)
        light = root.findChild(QObject, "auraLight-primary")
        glow = root.findChild(QObject, "auraGlow-primary")
        pool = root.findChild(QObject, "auraPool-primary")
        ring = root.findChild(QObject, "auraRing-primary")
        assert light.property("brightness") == pytest.approx(aura["intensity"] * 3.0)
        assert light.property("color").name() == aura["color"]
        assert light.property("constantFade") == pytest.approx(1.0)
        assert light.property("linearFade") == pytest.approx(0.0)
        assert light.property("quadraticFade") == pytest.approx(
            0.04 / aura["radius"] ** 2)
        assert not light.property("castsShadow")
        assert glow.property("visible")
        assert glow.property("scale").x() == pytest.approx(
            20 * max(0.06, aura["radius"] * 0.30), rel=1e-3)
        assert pool.property("scale").x() == pytest.approx(20 * aura["radius"], rel=1e-3)
        assert ring.property("visible")
        assert material_of(hand).property("emissiveFactor").x() == pytest.approx(
            min(4.0, aura["intensity"]) * aura["r"], rel=1e-3)

        # 4) The ring disappears once expanded while Fuxi remains a light source.
        snapshot = show(17.0)
        aura = snapshot["auras"][0]
        assert ring_level(aura["progress"]) == pytest.approx(0.0)
        assert not root.findChild(QObject, "auraRing-primary").property("visible")
        assert root.findChild(QObject, "auraLight-primary").property("brightness") == pytest.approx(
            aura["intensity"] * 3.0)
        assert material_of(hand).property("emissiveFactor").x() == pytest.approx(
            min(4.0, aura["intensity"]) * aura["r"], rel=1e-3)

        # 5) Late fade lowers the light and body glow together.
        snapshot = show(18.0)
        aura = snapshot["auras"][0]
        p = aura["progress"]
        assert p == pytest.approx(0.75)
        assert root.findChild(QObject, "auraLight-primary").property("brightness") == pytest.approx(
            aura["intensity"] * source_level(p) * 3.0, rel=1e-2)
        assert material_of(hand).property("emissiveFactor").x() == pytest.approx(
            min(4.0, aura["intensity"]) * aura["r"] * body_amount(p), rel=1e-2)

        # 6) Expiry removes the effect and clears the body glow.
        show(19.1)
        expired = rig.snapshot()
        assert "auras" not in expired
        assert view.set_scene(expired)
        app.processEvents()
        assert root.findChild(QObject, "aura-primary") is None
        assert material_of(hand).property("emissiveFactor").x() == pytest.approx(0.0, abs=1e-6)
    finally:
        view.close()
        root.deleteLater()


def test_qml_nameplates_project_actor_heads_and_hp_bars(monkeypatch):
    from pathlib import Path

    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest

    from pymybot.gui.scene3d import _QML, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    root.setProperty("width", 640)
    root.setProperty("height", 480)
    demo = Path(__file__).resolve().parents[1] / "demos"
    rig = build_rig_from_spec(load_world_spec(demo / "monster_world.toml"))
    rig.world.set_actor_hp("spider", 20.0)
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)

    def named(item):
        found = {}
        if isinstance(item, QQuickItem):
            for child in item.childItems():
                if child.objectName():
                    found[child.objectName()] = child
                found.update(named(child))
        return found

    try:
        assert view.set_scene(rig.snapshot())
        QTest.qWait(30)
        items = named(root)
        for ident, label in (("hero", "游侠"), ("fuxi", "伏羲"), ("spider", "机关蛛")):
            plate = items["nameplate-" + ident]
            assert plate.isVisible()
            expected = 0.25 if ident == "spider" else 1.0
            assert plate.property("ratio") == pytest.approx(expected)
            assert 0 <= plate.x() <= 640 and 0 <= plate.y() <= 480
            name = items["nameplateName-" + ident]
            if ident == "spider":
                # Monsters show only a compact health bar, no name text.
                assert not name.isVisible()
                assert name.property("text") == ""
                assert plate.height() == pytest.approx(18)
            else:
                assert name.isVisible()
                assert name.property("text") == label
                assert plate.height() == pytest.approx(32)
        spider_hp = items["nameplateHp-spider"]
        assert spider_hp.width() == pytest.approx(
            (items["nameplate-spider"].width() - 14) * 0.25, abs=0.01)
        # The main actor's plate is drawn above every other actor's plate.
        assert items["nameplate-hero"].z() > items["nameplate-fuxi"].z()
        assert items["nameplate-hero"].z() > items["nameplate-spider"].z()
        assert items["nameplate-fuxi"].z() == items["nameplate-spider"].z()

        # Zooming changes the projected screen anchor on the next snapshot.
        hero_plate = items["nameplate-hero"]
        fuxi_plate = items["nameplate-fuxi"]
        before = hero_plate.property("anchor")
        camera = root.findChild(object, "orbitCamera")
        assert camera is not None
        camera.setProperty("z", 1800.0)
        assert view.set_scene(rig.snapshot())
        QTest.qWait(30)
        after = named(root)["nameplate-hero"].property("anchor")
        assert (after.x(), after.y()) != pytest.approx((before.x(), before.y()))
        # A fixed slot keeps the same 2-D item; frames never rebuild it.
        assert named(root)["nameplate-hero"] is hero_plate

        # A dead actor's nameplate disappears; props never had one.
        rig.world.set_actor_hp("fuxi", 0.0)
        assert view.set_scene(rig.snapshot())
        QTest.qWait(30)
        items = named(root)
        assert not items["nameplate-fuxi"].isVisible()
        assert items["nameplate-hero"].isVisible()
        assert items["nameplate-hero"] is hero_plate
        assert items["nameplate-fuxi"] is fuxi_plate
    finally:
        view.close()
        root.deleteLater()


def test_qml_hero_strike_effects_follow_the_attack_timeline(monkeypatch):
    from pathlib import Path

    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtTest import QTest

    from pymybot.gui.scene3d import _QML, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import parse_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    root_dir = Path(__file__).resolve().parents[1]
    sql = (root_dir / "demos" / "sim_hero" / "hero_sim.sql").read_text(encoding="utf-8")
    scene = ('spec_version = 1\nname = "hero-strike"\nprimary = "hero"\n'
             '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
             'position = [0.0, 0.0, 0.0]\nscale = 1.0\n')
    spec = parse_world_spec(
        scene, model_resolver=lambda path: (root_dir / "demos" / path).read_bytes())
    rig = build_rig_from_spec(spec, structure=sql)
    world = rig.world
    for index, value in ((0, 529.0), (1, 313.0), (3, 529.0), (4, 313.0)):
        world.targets[index] = value

    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    root.setProperty("width", 640)
    root.setProperty("height", 480)
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)

    def material_of(node):
        for child in node.children():
            if "Material" in child.metaObject().className():
                return child
        raise AssertionError("no material on articulated part")

    def show(snapshot):
        assert view.set_scene(snapshot)
        app.processEvents()
        QTest.qWait(20)

    from pymybot.gui.scene3d import _strike_lunge_distance, _strike_lunge_offset
    assert _strike_lunge_distance(0.22) == pytest.approx(-0.10)
    assert _strike_lunge_distance(0.50) == pytest.approx(0.52)
    assert _strike_lunge_offset({"yaw": 3.141592653589793}, {"progress": 0.5}, 1.0) == (
        pytest.approx(0.0, abs=1e-6), 0.0, pytest.approx(-520.0))

    try:
        # Windup: weapon glow and charging ground ring, no thrust streak yet.
        for _ in range(10):
            world.step(1.0 / 60.0)
        windup = world.snapshot()
        assert windup["strike"]["phase"] == "windup"
        show(windup)
        assert root.property("strikeActive") is True
        assert root.property("strikeChargeLevel") > 0.4
        assert root.property("strikeThrustLevel") == pytest.approx(0.0, abs=1e-6)
        assert root.property("strikeGlowLevel") > 0.3
        windup_z = root.property("nameplates")[0]["z"]
        assert windup_z < -0.03  # steps back before lunging
        assert root.findChild(QObject, "strikeAnchor").property("visible")
        assert root.findChild(QObject, "strikeCore").property("visible")
        assert not root.findChild(QObject, "strikeStreakOuter").property("visible")
        assert root.findChild(QObject, "strikeGround").property("visible")
        spear = root.findChild(QObject, "articulated-spear_head")
        hand = root.findChild(QObject, "articulated-left_hand")
        spear_glow = material_of(spear).property("emissiveFactor").x()
        hand_glow = material_of(hand).property("emissiveFactor").x()
        assert spear_glow > 0.3
        assert 0.0 < hand_glow < spear_glow

        # Thrust apex: bright bolt, burst light/ring and ground shockwave.
        while world.snapshot().get("strike", {}).get("progress", 0.0) < 0.47:
            world.step(1.0 / 60.0)
        apex = world.snapshot()
        assert apex["strike"]["phase"] == "thrust"
        show(apex)
        assert root.property("strikeThrustLevel") > 0.8
        assert root.property("strikeBurstLevel") > 0.5
        assert root.property("strikeRingLife") > 0.4
        assert root.property("strikeGlowLevel") > 2.0
        assert root.findChild(QObject, "strikeStreakOuter").property("visible")
        assert root.findChild(QObject, "strikeStreakCore").property("visible")
        assert root.findChild(QObject, "strikeBurstRing").property("visible")
        assert root.findChild(QObject, "strikeLight").property("brightness") > 3.0
        assert root.findChild(QObject, "strikeGroundPool").property("visible")
        assert material_of(spear).property("emissiveFactor").x() > 1.0
        apex_z = root.property("nameplates")[0]["z"]
        assert apex_z > windup_z + 0.4  # whole-body forward lunge
        # The visual lunge also moves the articulated model forward.
        transforms = root.property("articulatedTransforms")
        assert "spear_head" in transforms

        # Timeline expiry hides every effect and clears the weapon glow.
        while "strike" in world.snapshot():
            world.step(1.0 / 60.0)
        show(world.snapshot())
        assert root.property("strikeActive") is False
        assert root.property("strikeGlowLevel") == pytest.approx(0.0)
        assert not root.findChild(QObject, "strikeAnchor").property("visible")
        assert root.findChild(QObject, "strikeLight").property("brightness") == pytest.approx(0.0)
        assert material_of(spear).property("emissiveFactor").x() == pytest.approx(0.0)
    finally:
        view.close()
        root.deleteLater()


def test_qml_dead_npc_and_primary_character_fall_down(monkeypatch):
    from pathlib import Path

    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtTest import QTest

    from pymybot.gui.scene3d import _QML, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import parse_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    root_dir = Path(__file__).resolve().parents[1]
    scene = ('spec_version = 1\nname = "dead-humans"\nprimary = "hero"\n'
             '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
             'position = [0.0, 0.0, 0.0]\n'
             '[[instances]]\nid = "fuxi"\nmodel = "sim_fuxi/fuxi.toml"\n'
             'position = [0.5, 0.0, 0.0]\n')
    spec = parse_world_spec(
        scene, model_resolver=lambda path: (root_dir / "demos" / path).read_bytes(),
        structure_resolver=lambda path: root_dir / "demos" / path)
    rig = build_rig_from_spec(spec)
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    root.setProperty("width", 640)
    root.setProperty("height", 480)
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)
    try:
        assert view.set_scene(rig.snapshot())
        QTest.qWait(30)
        fuxi = root.findChild(QObject, "fuxi")
        primary = root.findChild(QObject, "primaryFall")
        assert fuxi is not None and primary is not None
        assert fuxi.property("deadMonster") is False
        assert fuxi.property("deathTilt") == pytest.approx(0.0)
        assert primary.property("deathTilt") == pytest.approx(0.0)
        before_pos = fuxi.property("position")

        rig.world.set_actor_hp("fuxi", 0.0)
        rig.world.set_actor_hp("hero", 0.0)
        assert view.set_scene(rig.snapshot())
        QTest.qWait(500)
        assert fuxi.property("deadMonster") is True
        assert fuxi.property("deathTilt") == pytest.approx(88.0)
        assert fuxi.property("position").y() > before_pos.y() + 50.0
        assert primary.property("deathTilt") == pytest.approx(88.0)
        assert root.property("primaryDead") is True
    finally:
        view.close()
        root.deleteLater()


@pytest.mark.parametrize("structured", [False, True])
def test_qml_dead_spider_monster_lies_down(monkeypatch, structured):
    from pathlib import Path

    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtTest import QTest

    from pymybot.gui.scene3d import _QML, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import parse_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    root_dir = Path(__file__).resolve().parents[1]
    scene = ('spec_version = 1\nname = "dead-spider"\nprimary = "hero"\n'
             '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
             'position = [0.0, 0.0, 0.0]\nscale = 1.0\n'
             '[[instances]]\nid = "target-front"\n'
             'model = "sim_spider/spider_world.toml"\n'
             'position = [0.0, 0.0, 0.9]\n')
    if structured:
        scene += 'structure = "sim_spider/spider_sim.sql"\n'
    spec = parse_world_spec(
        scene, model_resolver=lambda path: (root_dir / "demos" / path).read_bytes(),
        structure_resolver=lambda path: root_dir / "demos" / path)
    rig = build_rig_from_spec(spec)
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    root.setProperty("width", 640)
    root.setProperty("height", 480)
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)
    try:
        assert view.set_scene(rig.snapshot())
        QTest.qWait(30)
        spider = root.findChild(QObject, "target-front")
        assert spider is not None
        assert spider.property("deadMonster") is False
        assert spider.property("deathTilt") == pytest.approx(0.0)
        # The live rig is GPU-instanced: no per-part QML model exists until it dies.
        assert spider.property("useQmlParts") is False
        assert "target-front" in view._instanced_ids
        assert spider.findChild(QObject, "rest:rb.palm") is None
        before_pos = spider.property("position")
        before_rot = spider.property("rotation")

        rig.world.set_actor_hp("target-front", 0.0)
        assert view.set_scene(rig.snapshot())
        QTest.qWait(30)
        assert spider.property("deadMonster") is True
        assert spider.property("useQmlParts") is True
        assert "target-front" not in view._instanced_ids
        # The dead rig falls back to the view's part nodes so the fold/fall
        # timeline can animate; capture its unfolded pose before it curls.
        palm = spider.findChild(QObject, "rest:rb.palm")
        assert palm is not None
        before_palm = palm.property("position")
        before_orientation = palm.property("rotation")
        QTest.qWait(200)
        assert 0 < palm.property("curl") < 1
        assert view.set_scene(rig.snapshot())
        QTest.qWait(420)
        assert spider.property("deathTilt") == pytest.approx(88.0)
        assert palm.property("position").x() < before_palm.x() - 50
        assert palm.property("position").y() > before_palm.y() + 20
        assert abs(palm.property("rotation").z() - before_orientation.z()) > 0.4
        after_pos = spider.property("position")
        assert after_pos.y() > before_pos.y() + 100.0
        after_rot = spider.property("rotation")
        assert abs(after_rot.z()) > 0.5
        assert abs(after_rot.scalar() - before_rot.scalar()) > 0.1
        rig.world.set_actor_hp("target-front", 1.0)
        assert view.set_scene(rig.snapshot())
        QTest.qWait(30)
        spider = root.findChild(QObject, "target-front")
        assert spider.property("deadMonster") is False
        assert spider.property("deathTilt") == pytest.approx(0.0)
        assert spider.property("useQmlParts") is False
        assert "target-front" in view._instanced_ids
        assert spider.findChild(QObject, "rest:rb.palm") is None
    finally:
        view.close()
        root.deleteLater()


def test_set_scene_skips_unchanged_property_writes(monkeypatch):
    """An identical frame must not touch QML properties again."""
    from types import SimpleNamespace

    from pymybot.gui.scene3d import RobotScene3D

    class Root:
        def __init__(self):
            self.calls = []

        def setProperty(self, name, value):
            self.calls.append(name)
            return True

    _app()
    root = Root()
    widget = RobotScene3D()
    widget.canvas = SimpleNamespace(rootObject=lambda: root)
    monkeypatch.setattr(widget, "_reset_view", lambda *a, **k: None)
    try:
        first = _scene_snapshot()
        assert widget.set_scene(first)
        assert "sceneLegs" in root.calls
        count = len(root.calls)
        assert widget.set_scene(_scene_snapshot())
        assert len(root.calls) == count

        moved = _scene_snapshot()
        moved["pose"]["x"] = 0.25
        moved["joints"][0] = 91.0
        assert widget.set_scene(moved)
        assert len(root.calls) > count
        assert "primaryPivotX" in root.calls[count:]
    finally:
        widget.close()


def test_instance_transform_channel_ignores_unchanged_parts():
    """One instance channel emits only when its part transforms change."""
    from pymybot.gui.scene3d import _InstanceTransformStore

    _app()
    store = _InstanceTransformStore()
    item = store.ensure("fuxi")
    seen = []
    item.changed.connect(lambda: seen.append(True))
    parts = {"left_hand": {"position": [1.0, 2.0, 3.0], "quat": [1.0, 0.0, 0.0, 0.0]}}
    assert store.update("fuxi", parts) is True
    assert item.property("revision") == 1
    assert item.part("left_hand") == parts["left_hand"]
    assert store.update("fuxi", dict(parts)) is False
    assert item.property("revision") == 1
    assert seen == [True]
    item.deleteLater()


def test_qml_instance_materials_share_and_small_parts_skip_shadows(monkeypatch):
    """Static instances share cached materials; only glowing actors keep their own."""
    from pathlib import Path

    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from pymybot.gui.scene3d import _QML, _scene_instances, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    demo = Path(__file__).resolve().parents[1] / "demos"
    rig = build_rig_from_spec(load_world_spec(demo / "multi_model_world.toml"))
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)
    try:
        snapshot = rig.snapshot()
        assert view.set_scene(snapshot)
        app.processEvents()
        items = {item["id"]: item for item in _scene_instances(snapshot["scene"]["instances"])}
        assert all(part["emissive"] for part in items["fuxi"]["parts"])
        assert not any(part["emissive"] for part in items["planter-a"]["parts"])
        flags = {part["id"]: part["castsShadow"] for part in items["planter-a"]["parts"]}
        assert flags["pot"] and flags["leaf_a"]
        assert not flags["sensor_bme"] and not flags["sensor_bh1750"]
        # The live planter is drawn from GPU instance batches, not QML nodes.
        planter = root.findChild(QObject, "planter-a")
        assert planter.property("useQmlParts") is False
        assert planter.findChild(QObject, "pot") is None
        batches = [batch for batch in view._inst_batches
                   if any(ident == "planter-a" for ident, _ in batch["entries"])]
        assert batches
        by_part = {part_id: batch for batch in batches
                   for ident, part_id in batch["entries"] if ident == "planter-a"}
        assert by_part["pot"]["castsShadow"]
        assert by_part["leaf_a"]["castsShadow"]
        assert not by_part["sensor_bme"]["castsShadow"]
        assert not by_part["sensor_bh1750"]["castsShadow"]
        for batch in batches:
            model = root.findChild(QObject, "instanceBatch-%d" % batch["index"])
            assert model is not None
            assert bool(model.property("castsShadows")) is batch["castsShadow"]
            assert bool(model.property("receivesShadows")) is batch["castsShadow"]
        # Shared materials are cached once per colour/texture rather than
        # created per part; the aura actor keeps per-part emissive materials.
        shared = root.property("sharedMaterials").toVariant()
        assert 0 < len(shared) <= 10
        assert not [child for child in planter.findChildren(QObject)
                    if "Material" in child.metaObject().className()]
        fuxi = root.findChild(QObject, "fuxi")
        assert [child for child in fuxi.findChildren(QObject)
                if "Material" in child.metaObject().className()]
    finally:
        view.close()
        root.deleteLater()


def test_instance_affine_matches_qt_table_rows():
    """The Python world matrix must pack exactly like Qt's instance table."""
    from PySide6.QtGui import QQuaternion, QVector3D
    from PySide6.QtQuick3D import QQuick3DInstancing

    from pymybot.gui.scene3d import _affine_from_trs, _affine_mul

    _app()
    rot = QQuaternion.fromEulerAngles(12.0, 95.0, -31.0)
    pos = (120.0, -45.0, 310.0)
    scale = (1.5, 2.0, 0.75)
    entry = QQuick3DInstancing.calculateTableEntryFromQuaternion(
        QVector3D(*pos), QVector3D(*scale), rot, "#ffffff")
    expected = [value for row in (entry.row0, entry.row1, entry.row2)
                for value in row.toTuple()]
    local = _affine_from_trs(pos, (rot.scalar(), rot.x(), rot.y(), rot.z()), scale)
    assert local == pytest.approx(expected, abs=1e-4)
    parent = _affine_from_trs((10.0, 20.0, 30.0), (1.0, 0.0, 0.0, 0.0),
                              (2.0, 2.0, 2.0))
    composed = _affine_mul(parent, local)
    assert composed[3] == pytest.approx(10.0 + 2.0 * 120.0)
    assert composed[7] == pytest.approx(20.0 - 2.0 * 45.0)
    assert composed[11] == pytest.approx(30.0 + 2.0 * 310.0)


def test_gpu_instance_batches_merge_instances_and_skip_unchanged_uploads(monkeypatch):
    """Identical rigs share one instance table; a still frame rewrites nothing."""
    from pathlib import Path

    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from pymybot.gui.scene3d import _QML, RobotScene3D
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = _app()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    assert component.isReady(), component.errorString()
    root = component.create()
    assert root is not None, component.errorString()
    demo = Path(__file__).resolve().parents[1] / "demos"
    rig = build_rig_from_spec(load_world_spec(demo / "multi_model_world.toml"))
    view = RobotScene3D()
    monkeypatch.setattr(view, "_set", root.setProperty)
    try:
        snapshot = rig.snapshot()
        assert view.set_scene(snapshot)
        app.processEvents()
        # Two planters with the same parts land in shared batches.
        merged = [batch for batch in view._inst_batches
                  if {"planter-a", "planter-b"} <= {ident for ident, _ in batch["entries"]}]
        assert merged
        # Parts of one rig split across batches by geometry/colour, so each
        # merged batch holds the matching part of both planters.
        for batch in merged:
            older = [ident for ident, _ in batch["entries"] if ident == "planter-a"]
            newer = [ident for ident, _ in batch["entries"] if ident == "planter-b"]
            assert older and len(older) == len(newer)
        shared_parts = [ident for batch in merged for ident, _ in batch["entries"]
                        if ident == "planter-a"]
        assert len(shared_parts) == len(view._inst_part_defs["planter-a"]) == 7
        # Every live non-emissive part appears in exactly one instance row.
        expected = sum(len(parts) for ident, parts in view._inst_part_defs.items()
                       if ident in view._inst_live)
        rows = sum(batch["instancing"].getInstanceBuffer()[1]
                   for batch in view._inst_batches)
        assert rows == expected
        assert "fuxi" not in view._instanced_ids
        assert "planter-a" in view._instanced_ids
        assert len([child for child in root.findChildren(QObject)
                    if child.objectName().startswith("instanceBatch-")]) == len(view._inst_batches)
        # An identical frame leaves every instance buffer untouched.
        before = [batch["instancing"]._buffer for batch in view._inst_batches]
        assert view.set_scene(snapshot)
        app.processEvents()
        assert [batch["instancing"]._buffer for batch in view._inst_batches] == before
        for batch, old in zip(view._inst_batches, before):
            assert batch["instancing"]._buffer is old
    finally:
        view.close()
        root.deleteLater()
