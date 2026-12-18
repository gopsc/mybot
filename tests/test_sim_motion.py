"""Simulator-only motion source: a hardware variable a structure can write.

``motion`` is a world-spec component (``sim://`` bus only) that sets the
simulated body's velocity hold. Nothing here touches real hardware: the spec
parser rejects any non-``sim://`` path for it, and the HAL routes the bus to
the in-process world.
"""
import math
from dataclasses import replace
from pathlib import Path

import pytest

from pymybot.hal import HALManager
from pymybot.robot import Robot
from pymybot.sim import MotionSim, SimWorld, build_rig_from_spec
from pymybot.world_spec import DeviceSpec, WorldSpecError, load_world_spec, parse_world_spec

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos" / "sim_spider"
BASIC = ROOT / "tests" / "fixtures" / "basic"
BASE_SQL = (DEMO / "spider_sim.sql").read_text(encoding="utf-8")
MOTION_SQL = ("CREATE TABLE Motion (name String, I2C String, address String);\n"
              "INSERT INTO Motion (name, I2C, address) VALUES ('motion', '$i2c-sim', '0x30');\n\n")
STEER_SQL = ("CREATE TABLE Steer (name String, I2C String, address String);\n"
             "INSERT INTO Steer (name, I2C, address) VALUES ('steer', '$i2c-sim', '0x30');\n\n")


def _world_spec(**params):
    text = (DEMO / "spider_world.toml").read_text(encoding="utf-8")
    spec = parse_world_spec(text)
    device = DeviceSpec(id="motion", type="motion", bus="i2c", path="sim://spider",
                        address=0x30, params={"base": 0x30, **params})
    others = tuple(d for d in spec.devices if d.id != "motion")
    return replace(spec, devices=others + (device,))


def _enc(value):
    raw = int(round(value * 100.0)) & 0xFFFF
    return [(raw >> 8) & 0xFF, raw & 0xFF]


def _parse_extra(body):
    return ('\n[[devices]]\nid = "motion"\ntype = "motion"\nbus = "i2c"\n'
            'path = "sim://motion"\naddress = "0x30"\n' + body)


def test_motion_is_sim_path_only_and_rejects_bad_numbers():
    minimal = ('spec_version = 1\nname = "unit"\n[[joints]]\nid = "a"\nindex = 0\n'
               'neutral = 0.0\nrole = "aux"\n')
    spec = parse_world_spec(minimal + _parse_extra('max_speed = 2.5\nmax_yaw_rate = 120.0\nstep_distance = 0.25\n'))
    motion = next(device for device in spec.devices if device.type == "motion")
    assert motion.params["base"] == 0x30
    assert motion.params["max_speed"] == 2.5
    assert motion.params["max_yaw_rate"] == 120.0
    assert motion.params["step_distance"] == 0.25
    defaulted = next(device for device in parse_world_spec(minimal + _parse_extra("")).devices
                     if device.type == "motion")
    assert defaulted.params["step_distance"] == 0.1
    assert defaulted.params["heading_offset"] == 0.0
    assert defaulted.params["yaw_invert"] is False
    aligned = next(device for device in parse_world_spec(minimal + _parse_extra(
        'heading_offset = 90.0\nyaw_invert = true\n')).devices if device.type == "motion")
    assert aligned.params["heading_offset"] == 90.0 and aligned.params["yaw_invert"] is True
    with pytest.raises(WorldSpecError, match="sim://"):
        parse_world_spec(minimal + _parse_extra("").replace("sim://motion", "/dev/i2c-0"))
    with pytest.raises(WorldSpecError, match="max_speed"):
        parse_world_spec(minimal + _parse_extra("max_speed = -1\n"))
    with pytest.raises(WorldSpecError, match="step_distance"):
        parse_world_spec(minimal + _parse_extra("step_distance = -0.1\n"))
    with pytest.raises(WorldSpecError, match="heading_offset"):
        parse_world_spec(minimal + _parse_extra("heading_offset = 400\n"))
    with pytest.raises(WorldSpecError, match="yaw_invert"):
        parse_world_spec(minimal + _parse_extra("yaw_invert = 1\n"))


def test_motion_registers_round_trip_and_clamp():
    world = SimWorld()
    motion = MotionSim(world, base=0x30, max_speed=2.0, max_yaw_rate=90.0)
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.75)])
    assert world._motion_hold == pytest.approx((0.75, 0.0, 0.0))
    assert motion.i2c_read(0x30, 2) == _enc(0.75)
    motion.i2c_write(0x30, [0x30 + 5, *_enc(300.0)])
    assert world._motion_hold[2] == pytest.approx(math.radians(90.0))
    motion.i2c_write(0x30, [0x30 + 3, *_enc(-1.5)])
    assert world._motion_hold == pytest.approx((0.75, -1.5, math.radians(90.0)), abs=0.02)
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.0)])
    assert world._motion_hold == pytest.approx((0.0, -1.5, math.radians(90.0)), abs=0.02)


def test_motion_hold_moves_one_fixed_step_then_stops():
    rig = build_rig_from_spec(_world_spec())
    world = rig.world
    motion = rig.device("i2c", 0x30, "sim://spider")
    assert isinstance(motion, MotionSim)
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.5)])
    for _ in range(60):
        world.step(1 / 60)
    # One command moves exactly step_distance (0.1 m) regardless of duration;
    # speed only changes how long the fixed step takes (0.2 s here).
    assert world.x == pytest.approx(0.1, abs=1e-6)
    assert world.vx == pytest.approx(0.0, abs=1e-6)
    assert world._motion_hold is None
    for _ in range(30):
        world.step(1 / 60)
    assert world.x == pytest.approx(0.1, abs=1e-6)
    # A new nonzero command triggers the next small fixed step.
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.5)])
    for _ in range(30):
        world.step(1 / 60)
    assert world.x == pytest.approx(0.2, abs=1e-6)
    assert world._motion_hold is None
    # Zero still clears a hold before the fixed distance is complete.
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.5)])
    for _ in range(3):
        world.step(1 / 60)
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.0)])
    assert world._motion_hold is None
    assert 0.2 < world.x < 0.3


def test_motion_step_distance_zero_keeps_continuous_hold():
    rig = build_rig_from_spec(_world_spec(step_distance=0))
    world = rig.world
    motion = rig.device("i2c", 0x30, "sim://spider")
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.5)])
    for _ in range(60):
        world.step(1 / 60)
    assert world.x == pytest.approx(0.5, abs=0.02)
    assert world.vx == pytest.approx(0.5, abs=1e-6)
    assert world._motion_hold is not None
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.0)])
    for _ in range(60):
        world.step(1 / 60)
    assert world.vx == pytest.approx(0.0, abs=1e-6)
    assert world._motion_hold is None


def test_motion_yaw_rate_turns_the_body():
    rig = build_rig_from_spec(_world_spec())
    world = rig.world
    motion = rig.device("i2c", 0x30, "sim://spider")
    motion.i2c_write(0x30, [0x30 + 5, *_enc(90.0)])
    for _ in range(60):
        world.step(1 / 60)
    assert world.yaw == pytest.approx(math.radians(90.0), abs=0.02)
    assert motion.i2c_read(0x30, 6)[4:] == _enc(90.0)


def test_motion_heading_offset_and_yaw_invert_align_model_forward():
    world = SimWorld()
    motion = MotionSim(world, base=0x30, heading_offset=90.0, yaw_invert=True)
    # Logical forward moves along the model's visual +Z forward axis, and
    # logical left turn maps to the simulator's negative yaw direction.
    motion.i2c_write(0x30, [0x31, *_enc(0.5)])
    assert world.vx == pytest.approx(0.0, abs=1e-9)
    assert world.vz == pytest.approx(0.5, abs=1e-9)
    motion.i2c_write(0x30, [0x33, *_enc(0.3)])
    # Logical right rotates to the model's visual right (-X at yaw 0).
    assert world.vx == pytest.approx(-0.3, abs=1e-9)
    assert world.vz == pytest.approx(0.5, abs=1e-9)
    assert motion.i2c_read(0x30, 6)[:2] == _enc(0.5)
    motion.i2c_write(0x30, [0x33, *_enc(0.0)])
    assert world.vz == pytest.approx(0.5, abs=1e-9)
    motion.i2c_write(0x30, [0x35, *_enc(30.0)])
    assert world.yaw_rate == pytest.approx(-math.radians(30.0), abs=1e-9)
    assert motion.i2c_read(0x30, 6)[4:] == _enc(30.0)


def test_motion_hold_shares_frame_limits_and_never_uses_fixed_step():
    world = SimWorld()
    motion = MotionSim(world, base=0x30, max_speed=2.0, max_yaw_rate=90.0,
                       heading_offset=90.0, yaw_invert=True)
    motion.hold(forward=5.0, right=0.3, yaw_rate=300.0)
    # Logical +Z forward turns into simulator +Z? With heading_offset=90 the
    # logical forward axis maps to the simulator's +X/+Z rotated frame, same
    # as the register interface, and limits clamp both linear axes and yaw.
    assert world.vx == pytest.approx(-0.3, abs=1e-9)
    assert world.vz == pytest.approx(2.0, abs=1e-9)
    assert world.yaw_rate == pytest.approx(-math.radians(90.0), abs=1e-9)
    motion.hold(forward=0.5)
    assert world.vx == pytest.approx(0.0, abs=1e-9)
    assert world.vz == pytest.approx(0.5, abs=1e-9)
    assert world.yaw_rate == pytest.approx(0.0, abs=1e-9)
    motion.hold()
    assert world._motion_hold is None
    with pytest.raises(ValueError):
        motion.hold(forward=float("nan"))

    rig = build_rig_from_spec(_world_spec(step_distance=0.1))
    device = rig.device("i2c", 0x30, "sim://spider")
    device.hold(forward=0.5)
    for _ in range(60):
        rig.world.step(1 / 60)
    # Unlike a register write, a system hold is continuous until released.
    assert rig.world.x == pytest.approx(0.5, abs=0.03)
    assert rig.world._motion_hold is not None
    device.hold()
    assert rig.world._motion_hold is None


def test_face_camera_sets_heading_rotates_linear_hold_and_clears_yaw_hold():
    world = SimWorld()
    motion = MotionSim(world, base=0x30)
    motion.i2c_write(0x30, [0x31, *_enc(0.5)])  # fixed 0.1 m step along +X
    assert world._motion_hold == pytest.approx((0.5, 0.0, 0.0))
    # Orbit yaw 90 deg places the camera on +X; keeping it behind the body
    # aligns the hero's facing with the camera view (world yaw +90 deg).
    world.face_camera(90.0)
    assert world.yaw == pytest.approx(math.pi / 2, abs=1e-9)
    assert world._motion_hold == pytest.approx((0.0, 0.5, 0.0), abs=1e-9)
    for _ in range(30):
        world.step(1 / 60)
    # The rotating body keeps the active linear hold's logical direction and
    # still completes exactly one fixed step.
    assert world.x == pytest.approx(0.0, abs=1e-6)
    assert world.z == pytest.approx(0.1, abs=1e-6)
    assert world._motion_hold is None

    motion.i2c_write(0x30, [0x35, *_enc(30.0)])
    assert world._motion_hold is not None
    world.face_camera(60.0)
    assert world.yaw == pytest.approx(2 * math.pi / 3, abs=1e-9)
    assert world._motion_hold is None
    world.step(1 / 60)
    assert world.yaw == pytest.approx(2 * math.pi / 3, abs=1e-9)


def test_motion_device_is_bound_to_its_sim_bus_only():
    rig = build_rig_from_spec(_world_spec())
    assert rig.device("i2c", 0x30, "sim://spider") is not None
    assert rig.device("i2c", 0x30, "sim://imu") is None
    hal = HALManager(sim=rig)
    handle = hal.call("i2c_open", "sim://spider")
    assert isinstance(handle, int) and handle >= 0
    hal.call("i2c_transfer", handle, 0x30, [0x30 + 1, *_enc(1.0)], 0)
    assert rig.world._motion_hold == pytest.approx((1.0, 0.0, 0.0))


def test_structure_writes_motion_through_driver_and_mt():
    spec = _world_spec()
    robot = Robot(BASE_SQL.replace("CREATE TABLE Camera", MOTION_SQL + "CREATE TABLE Camera"),
                  module_paths=[DEMO / "modules", BASIC], world_spec=spec)
    robot.active()
    try:
        assert "motion" in [name for name in robot.registry]
        world = robot.sim.world
        result = robot.run("@Action\nmotion.forward;\n0.5;\n@\n",
                           base_dir=str(DEMO / "scripts"), timeout=5)
        assert result == [{"result": "OK", "forward": 0.5, "right": 0.0, "yaw_rate": 0.0}]
        read = robot.registry.require("motion").read()
        assert read["forward"] == pytest.approx(0.5, abs=0.01)
        for _ in range(30):
            world.step(1 / 60)
        assert world.x == pytest.approx(0.1, abs=0.01)
        assert world._motion_hold is None
        read = robot.registry.require("motion").read()
        assert read["forward"] == pytest.approx(0.0, abs=0.01)
    finally:
        robot.deactivate()


def test_structure_steers_with_separate_driver_and_keeps_motion_hold():
    spec = _world_spec(step_distance=0)
    sql = BASE_SQL.replace("CREATE TABLE Camera", MOTION_SQL + STEER_SQL + "CREATE TABLE Camera")
    robot = Robot(sql, module_paths=[DEMO / "modules", BASIC], world_spec=spec)
    robot.active()
    try:
        world = robot.sim.world
        result = robot.run("@Action\nsteer.left;\n30;\n@\n",
                           base_dir=str(DEMO / "scripts"), timeout=5)
        assert result == [{"result": "OK", "yaw_rate": 30.0}]
        assert world._motion_hold == pytest.approx((0.0, 0.0, math.radians(30.0)), abs=0.02)
        # Writing forward must not clear the steering hold owned by Steer.
        robot.run("@Action\nmotion.forward;\n0.5;\n@\n",
                  base_dir=str(DEMO / "scripts"), timeout=5)
        assert world._motion_hold == pytest.approx((0.5, 0.0, math.radians(30.0)), abs=0.02)
        for _ in range(60):
            world.step(1 / 60)
        assert world.x == pytest.approx(0.5, abs=0.03)
        assert world.yaw == pytest.approx(math.radians(30.0), abs=0.03)
        read = robot.registry.require("steer").read()
        assert read["yaw_rate"] == pytest.approx(30.0, abs=0.01)
        # Right/unsigned forms and clearing only the yaw axis.
        robot.run("@Action\nsteer.right;\n15;\n@\n",
                  base_dir=str(DEMO / "scripts"), timeout=5)
        assert world._motion_hold[2] == pytest.approx(math.radians(-15.0), abs=0.02)
        robot.run("@Action\nsteer.yaw_rate;\n0;\n@\n",
                  base_dir=str(DEMO / "scripts"), timeout=5)
        assert world._motion_hold[0] == pytest.approx(0.5, abs=0.02)
        assert world._motion_hold[2] == pytest.approx(0.0, abs=1e-6)
        # A single action row can drive both axes at once. The world-frame
        # hold vector is projected onto the current heading.
        robot.run("@Action\nmotion.forward motion.right steer.yaw_rate;\n0 0 0;\n@\n",
                  base_dir=str(DEMO / "scripts"), timeout=5)
        assert world._motion_hold is None
        robot.run("@Action\nmotion.forward steer.turn;\n0.4 12;\n@\n",
                  base_dir=str(DEMO / "scripts"), timeout=5)
        vx, vz, yaw_rate = world._motion_hold
        cos_y, sin_y = math.cos(world.yaw), math.sin(world.yaw)
        assert vx * cos_y + vz * sin_y == pytest.approx(0.4, abs=0.02)
        assert -vx * sin_y + vz * cos_y == pytest.approx(0.0, abs=0.02)
        assert yaw_rate == pytest.approx(math.radians(12.0), abs=0.02)
    finally:
        robot.deactivate()


def test_motion_driver_stop_clears_all_velocity_axes_but_keeps_height():
    spec = _world_spec(step_distance=0)
    sql = BASE_SQL.replace("CREATE TABLE Camera", MOTION_SQL + STEER_SQL + "CREATE TABLE Camera")
    robot = Robot(sql, module_paths=[DEMO / "modules", BASIC], world_spec=spec)
    robot.active()
    try:
        world = robot.sim.world
        robot.run("@Action\nmotion.forward motion.right steer.left;\n0.5 0.2 30;\n@\n",
                  base_dir=str(DEMO / "scripts"), timeout=5)
        assert world._motion_hold is not None
        robot.run("@Action\nmotion.height;\n0.3;\n@\n",
                  base_dir=str(DEMO / "scripts"), timeout=5)
        assert world.y == pytest.approx(0.32, abs=0.01)
        result = robot.run("@Action\nmotion.stop;\n1;\n@\n",
                           base_dir=str(DEMO / "scripts"), timeout=5)
        assert result == [{"result": "OK", "forward": 0.0, "right": 0.0, "yaw_rate": 0.0}]
        assert world._motion_hold is None
        with world._lock:
            stopped = (world.x, world.y, world.z, world.yaw)
        for _ in range(30):
            world.step(1 / 60)
        assert (world.x, world.z, world.yaw) == pytest.approx(stopped[:1] + stopped[2:])
        assert world.y == pytest.approx(0.32, abs=0.01)
        # Steer.stop clears only the yaw hold; forward stays active.
        robot.run("@Action\nmotion.forward steer.left;\n0.5 30;\n@\n",
                  base_dir=str(DEMO / "scripts"), timeout=5)
        assert world._motion_hold[2] == pytest.approx(math.radians(30.0), abs=0.02)
        result = robot.run("@Action\nsteer.stop;\n1;\n@\n",
                           base_dir=str(DEMO / "scripts"), timeout=5)
        assert result == [{"result": "OK", "yaw_rate": 0.0}]
        assert world._motion_hold[0] == pytest.approx(0.5, abs=0.02)
        assert world._motion_hold[2] == 0.0
    finally:
        robot.deactivate()


def test_motion_devices_are_shipped_by_character_and_spider_models():
    declared = []
    for path in sorted((ROOT / "demos").rglob("*.toml")):
        text = path.read_text(encoding="utf-8")
        if 'type = "motion"' in text or "type = 'motion'" in text:
            declared.append(path.relative_to(ROOT / "demos").as_posix())
    assert declared == ["sim_archer/archer.toml", "sim_hero/hero.toml",
                       "sim_queen/queen.toml", "sim_spider/spider_world.toml",
                       "sim_warrior/warrior.toml"]
    for entry in ("multi_model_world.toml", "weather_world.toml"):
        spec = load_world_spec(ROOT / "demos" / entry)
        assert [(device.id, device.type, device.path) for device in spec.devices] == [
            ("motion", "motion", "sim://spider")]
    hero = load_world_spec(ROOT / "demos" / "hero_world.toml")
    assert [(device.id, device.type, device.path) for device in hero.devices] == [
        ("motion", "motion", "sim://hero")]
    spider = load_world_spec(ROOT / "demos" / "sim_spider" / "spider_world.toml")
    assert [device.type for device in spider.devices if device.id == "motion"] == ["motion"]
