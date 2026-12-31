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
    spec = parse_world_spec(minimal + _parse_extra('max_speed = 2.5\nmax_yaw_rate = 120.0\n'))
    motion = next(device for device in spec.devices if device.type == "motion")
    assert motion.params["base"] == 0x30
    assert motion.params["max_speed"] == 2.5
    assert motion.params["max_yaw_rate"] == 120.0
    with pytest.raises(WorldSpecError, match="sim://"):
        parse_world_spec(minimal + _parse_extra("").replace("sim://motion", "/dev/i2c-0"))
    with pytest.raises(WorldSpecError, match="max_speed"):
        parse_world_spec(minimal + _parse_extra("max_speed = -1\n"))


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


def test_motion_hold_moves_the_kinematic_body_and_stops_on_zero():
    rig = build_rig_from_spec(_world_spec())
    world = rig.world
    motion = rig.device("i2c", 0x30, "sim://spider")
    assert isinstance(motion, MotionSim)
    motion.i2c_write(0x30, [0x30 + 1, *_enc(0.5)])
    for _ in range(60):
        world.step(1 / 60)
    assert world.x == pytest.approx(0.5, abs=0.02)
    assert world.vx == pytest.approx(0.5, abs=1e-6)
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
        for _ in range(30):
            world.step(1 / 60)
        assert world.x == pytest.approx(0.25, abs=0.02)
        read = robot.registry.require("motion").read()
        assert read["forward"] == pytest.approx(0.5, abs=0.01)
    finally:
        robot.deactivate()


def test_structure_steers_with_separate_driver_and_keeps_motion_hold():
    spec = _world_spec()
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


def test_mujoco_backend_honors_motion_hold():
    pytest.importorskip("mujoco")
    text = (DEMO / "spider_world.toml").read_text(encoding="utf-8")
    spec = parse_world_spec(text.replace("[physics]", '[physics]\nbackend = "mujoco"'))
    device = DeviceSpec(id="motion", type="motion", bus="i2c", path="sim://spider",
                        address=0x30, params={"base": 0x30, "max_speed": 10.0, "max_yaw_rate": 360.0})
    others = tuple(item for item in spec.devices if item.id != "motion")
    spec = replace(spec, devices=others + (device,))
    rig = build_rig_from_spec(spec, structure=BASE_SQL)
    world = rig.world
    rig.device("i2c", 0x30, "sim://spider").i2c_write(0x30, [0x30 + 1, *_enc(0.5)])
    for _ in range(60):
        world.step(1 / 60)
    assert world.x == pytest.approx(0.5, abs=0.06)
    assert world.vx == pytest.approx(0.5, abs=0.05)


def test_spider_and_formation_motion_device_inventory():
    declared = []
    for path in sorted((ROOT / "demos").rglob("*.toml")):
        text = path.read_text(encoding="utf-8")
        if 'type = "motion"' in text or "type = 'motion'" in text:
            declared.append(path.relative_to(ROOT / "demos").as_posix())
    assert declared == ["industrial_mt/fleet/world.toml", "sim_formation/formation_world.toml",
                        "sim_spider/spider_world.toml"]
    for path in declared[:2]:
        formation = load_world_spec(ROOT / "demos" / path)
        assert [(d.id, d.path, d.address) for d in formation.devices if d.type == "motion"] == [
            ("motion_east", "sim://formation", 0x40),
            ("motion_northwest", "sim://formation", 0x41),
            ("motion_southwest", "sim://formation", 0x42)]
    # Worlds that use the spider as their primary model inherit that single
    # device; hero_world keeps it on its structured child instance only.
    for entry in ("multi_model_world.toml", "weather_world.toml", "claw_world.toml"):
        spec = load_world_spec(ROOT / "demos" / entry)
        assert [(device.id, device.type, device.path) for device in spec.devices] == [
            ("motion", "motion", "sim://spider")]
    hero = load_world_spec(ROOT / "demos" / "hero_world.toml")
    assert all(device.type != "motion" for device in hero.devices)
    spider = load_world_spec(ROOT / "demos" / "sim_spider" / "spider_world.toml")
    assert [device.type for device in spider.devices if device.id == "motion"] == ["motion"]


def test_fleet_uses_distinct_free_joints_in_one_solver():
    import struct

    pytest.importorskip("mujoco")
    root = ROOT / "demos/industrial_mt/fleet"
    rig = build_rig_from_spec(load_world_spec(root / "world.toml"))
    assert not rig.world.instance_worlds
    path = "sim://formation"
    motor = rig.device("i2c", 0x41, path)
    assert not motor.i2c_write(0x41, [0x48, *_enc(1)])
    assert motor.i2c_write(0x41, [0x42, *_enc(0.3)])
    # The northwest vehicle starts at +40 degrees. Read back body-frame axes.
    assert motor.i2c_read(0x41, 4) == _enc(0.3) + _enc(0)
    assert motor.i2c_write(0x41, [0x44, *_enc(-0.08)])
    assert motor.i2c_read(0x41, 4) == _enc(0.3) + _enc(-0.08)
    assert motor.i2c_write(0x41, [0x44, *_enc(0)])
    initial = rig.snapshot()["instance_poses"]
    for _ in range(8):
        assert rig.device("i2c", 0x20, path).i2c_write(0x20, [1])
    actual = rig.snapshot()["instance_poses"]
    for index, name in enumerate(("east", "northwest", "southwest")):
        sensor = rig.device("i2c", 0x30 + index, path)
        x, y, z, _ = struct.unpack(">4h", bytes(sensor.i2c_read(0x30 + index, 8)))
        position = actual[name]["position"]
        assert (x/1000, y/1000, z/1000) == pytest.approx(position, abs=0.00051)
        distance = math.dist(initial[name]["position"], position)
        assert distance == pytest.approx(0.12 if index == 1 else 0, abs=0.005)


def test_fleet_rejects_static_drive_target():
    root = ROOT / "demos/industrial_mt/fleet"
    source = (root / "world.toml").read_text(encoding="utf-8")
    with pytest.raises(WorldSpecError, match="dynamic body"):
        parse_world_spec(source, model_resolver=lambda p: (root / p).read_text().replace('"dynamic"', '"static"'))
