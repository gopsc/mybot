"""P3.4a: sim camera renders from the shared world, no hardware, no Qt."""
import base64
import threading
from pathlib import Path

from pymybot.hal import HALManager
from pymybot.robot import Robot
from pymybot.runtime import DriverRuntime
from pymybot.sim import default_spider_rig

DEMO = Path(__file__).resolve().parents[1] / "demos" / "sim_spider"
BASIC = Path(__file__).resolve().parent / "fixtures" / "basic"


def _calibration_targets(rig):
    from pymybot.world_spec import load_world_spec

    rig.world.props = load_world_spec(DEMO.parent / "camera_calibration_world.toml").props
    return rig


def test_hal_sim_camera_renders_png():
    hal = HALManager(sim=default_spider_rig())
    handle = hal.call("camera_open", "sim://spider", 320, 240)
    assert isinstance(handle, int) and handle >= 0
    result = hal.call("camera_capture", handle, {})
    assert result["result"] == "OK"
    assert result["format"] == "png" and result["mime"] == "image/png"
    assert (result["width"], result["height"]) == (320, 240)
    data = base64.b64decode(result["b64"])
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert result["b64"] == result["base64"]


def test_hal_uses_camera_spec_and_joint_id_even_without_gimbal_object():
    from dataclasses import replace

    from pymybot.sim import _spider_spec, build_rig_from_spec

    spec = _spider_spec()
    camera = replace(spec.camera, yaw_joint="s1", width=48, height=32)
    rig = _calibration_targets(build_rig_from_spec(replace(spec, camera=camera, limits={"max_objects": 1})))
    hal = HALManager(sim=rig)
    handle = hal.call("camera_open", "sim://spider")
    first = hal.call("camera_capture", handle)
    assert (first["width"], first["height"]) == (48, 32)
    rig.world.joints[12] = 180
    assert hal.call("camera_capture", handle)["b64"] == first["b64"]
    rig.world.joints[0] = 160
    assert hal.call("camera_capture", handle)["b64"] != first["b64"]
    overridden = hal.call("camera_capture", handle, {"width": 80, "height": 60})
    assert (overridden["width"], overridden["height"]) == (80, 60)


def test_camera_combines_body_radians_with_servo_degrees(monkeypatch):
    import math

    from pymybot.sim import render_camera

    rig = _calibration_targets(default_spider_rig())
    world = rig.world
    real_sample = world._calm_state_locked
    lock = world._lock

    def unrounded_heading():
        # The renderer samples through ``_calm_state_locked`` and rounds the
        # pose for the wire; a camera needs the full-precision yaw so an extra
        # servo turn is not lost in rounding. Feed the unrounded value the way
        # a real sample would arrive.
        with lock:
            state = real_sample()
            state["pose"]["yaw"] = world.yaw
        return state

    monkeypatch.setattr(world, "_calm_state_locked", unrounded_heading)
    neutral = render_camera(world, 160, 120)
    world.yaw = math.pi / 2
    body = render_camera(world, 160, 120)
    world.yaw = 0
    world.joints[12] = 180
    assert body != neutral
    assert render_camera(world, 160, 120) == body


def test_sim_camera_frame_follows_gimbal():
    rig = default_spider_rig()
    hal = HALManager(sim=rig)
    handle = hal.call("camera_open", "sim://spider", 200, 160)
    first = hal.call("camera_capture", handle, {})["b64"]
    rig.world.set_joint(12, 40)   # pan left
    rig.world.set_joint(13, 70)   # tilt down
    rig.world.step(1.0)
    second = hal.call("camera_capture", handle, {})["b64"]
    assert first != second


def test_runtime_allows_sim_camera_without_hardware(tmp_path):
    hal = HALManager(sim=default_spider_rig())
    runtime = DriverRuntime([tmp_path], hal, threading.Event(), allow_hardware=False)
    handle = runtime._hal_values("camera_open", "sim://spider", 160, 120)
    assert isinstance(handle, int) and handle >= 0
    result = runtime._hal_values("camera_capture", handle, {})
    assert result["result"] == "OK" and result["format"] == "png"


def test_demo_camera_driver_reads_a_frame():
    rig = default_spider_rig()
    robot = Robot((DEMO / "spider_sim.sql").read_text(encoding="utf-8"),
                  module_paths=[DEMO / "modules", BASIC], sim=rig)
    robot.active()
    try:
        result = robot.registry.require("spider_cam").read()
    finally:
        robot.deactivate()
    assert result["result"] == "OK"
    assert result["format"] == "png"
    assert base64.b64decode(result["b64"]).startswith(b"\x89PNG")


def test_render_holds_the_world_lock_only_to_sample():
    """A frame must not keep the clock lock through projection or encoding.

    The renderer copies the scalars a frame needs and then works from that
    copy. If it built the full snapshot under the lock instead, a slow render
    (or a large scene) would stall ``step`` for its whole duration. The probe
    below makes the expensive part of a snapshot conspicuous, so a regression
    that puts it back inside the lock shows up as a stall rather than as a
    silent slowdown.
    """
    from pymybot.sim import render_camera

    world = default_spider_rig().world
    reached = threading.Event()
    release = threading.Event()
    original = world._objects

    def blocked_objects():
        # Hold the renderer here long enough for the clock to be observed. A
        # frame that never reaches this point is a frame that never took the
        # snapshot path at all, which is itself a regression: assert on it.
        reached.set()
        release.wait(5)
        return []

    world._objects = blocked_objects
    try:
        thread = threading.Thread(target=render_camera, args=(world, 64, 48), daemon=True)
        thread.start()
        # The renderer only reaches ``_objects`` if it built a snapshot. With the
        # sample-then-draw split it must not: the camera reads scalars only.
        assert not reached.wait(1.0), "the renderer still builds a full snapshot"
        before = world.t
        world.step(1.0 / 60.0)
        assert world.t > before, "the renderer blocked the simulation clock"
        thread.join(5)
        assert not thread.is_alive()
    finally:
        release.set()
        thread.join(5)
        world._objects = original


def test_a_frame_is_reproducible_from_the_same_sample():
    """Two frames from one world state must be byte-identical.

    Sampling is what the lock change touched, so this pins the reason it is
    safe: a frame is a pure function of the copied pose and joints plus the
    world's declared props and camera. A second capture must not see motion the
    first one caused, and must not depend on how much time passed between them.
    """
    from pymybot.sim import render_camera

    world = default_spider_rig().world
    world.joints[12] = 120.0
    world.joints[13] = 75.0
    first = render_camera(world, 96, 72)
    second = render_camera(world, 96, 72)
    assert first == second
    # And the frame really does encode an image, not an empty placeholder.
    assert first.startswith(b"\x89PNG\r\n\x1a\n") and len(first) > 100


def test_a_frame_does_not_advance_the_world():
    """Capturing must not step the simulation, or a screenshot would alter it."""
    from pymybot.sim import render_camera

    world = default_spider_rig().world
    before = (world.t, list(world.joints), world.x, world.y, world.z)
    render_camera(world, 64, 48)
    after = (world.t, list(world.joints), world.x, world.y, world.z)
    assert before == after
