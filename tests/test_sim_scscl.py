"""SCSCL bus servos in the simulator: FT-SCS UART frames over a sim:// bus.

The hero's walking structure uses the same UART/SCSCL hardware variables as a
real robot; only the UART path is ``sim://hero``. These tests cover the world
spec wiring, the FT-SCS frame endpoint, the unmodified Lua driver over the sim
UART backend, and the shipped walk script at full and quarter scale.
"""
import math
from pathlib import Path

import pytest

from pymybot.hal import HALManager
from pymybot.matrix import parse_matrices
from pymybot.robot import Robot
from pymybot.sim import SCSCLSim, build_rig_from_spec, build_robot_rig
from pymybot.world_spec import (WorldSpecError, apply_structure, load_world_spec,
                                parse_structure_topology, parse_world_spec)

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "demos" / "sim_hero" / "hero.toml"
SQL = (ROOT / "demos" / "sim_hero" / "hero_sim.sql").read_text(encoding="utf-8")
WALK = (ROOT / "demos" / "sim_hero" / "scripts" / "walk.mt").read_text(encoding="utf-8")
BACKWARD = (ROOT / "demos" / "sim_hero" / "scripts" / "backward.mt").read_text(encoding="utf-8")
MOVE_LEFT = (ROOT / "demos" / "sim_hero" / "scripts" / "left-move.mt").read_text(encoding="utf-8")
MOVE_RIGHT = (ROOT / "demos" / "sim_hero" / "scripts" / "right-move.mt").read_text(encoding="utf-8")
TURN_LEFT = (ROOT / "demos" / "sim_hero" / "scripts" / "left-turn.mt").read_text(encoding="utf-8")
TURN_RIGHT = (ROOT / "demos" / "sim_hero" / "scripts" / "right-turn.mt").read_text(encoding="utf-8")
ATTACK = (ROOT / "demos" / "sim_hero" / "scripts" / "attack.mt").read_text(encoding="utf-8")
STAND = (ROOT / "demos" / "sim_hero" / "scripts" / "stand.mt").read_text(encoding="utf-8")
BASIC = ROOT / "tests" / "fixtures" / "basic"
SERVOS = {"left_hip": 1, "left_knee": 2, "left_foot": 3,
          "right_hip": 4, "right_knee": 5, "right_foot": 6}


def _minimal(extra=""):
    return ('spec_version = 1\nname = "unit"\n'
            '[[joints]]\nid = "a"\nindex = 0\nneutral = 0.0\nrole = "aux"\n' + extra)


def _scscl_device(bus="uart", path="sim://hero", extra=""):
    return ('\n[[devices]]\nid = "scscl"\ntype = "scscl"\nbus = "%s"\n'
            'path = "%s"\n' % (bus, path) + extra)


def _write_goal(device, servo_id, position, speed=0, time_ms=0):
    raw = max(0, min(1023, int(position)))
    frame = SCSCLSim._frame(servo_id, SCSCLSim.INST_WRITE,
                            bytes([0x2A, raw >> 8, raw & 0xFF,
                                   time_ms >> 8, time_ms & 0xFF,
                                   speed >> 8, speed & 0xFF]))
    return device.uart_write(frame)


def _read_reply(frame):
    assert frame[:2] == b"\xFF\xFF"
    length = frame[3]
    assert len(frame) == length + 4
    assert frame[-1] == (0xFF - (sum(frame[2:-1]) % 0x100))
    return frame[2], frame[4], frame[5:-1]


def test_hero_structure_reads_uart_scscl_topology_and_maps_servo_ids():
    topology = parse_structure_topology(SQL)
    assert ("hero-uart", "sim://hero") in topology.buses
    assert [row[0] for row in topology.scscl_servos] == list(SERVOS)
    assert [row[2] for row in topology.scscl_servos] == ["1", "2", "3", "4", "5", "6"]
    spec = load_world_spec(HERO)
    merged = apply_structure(spec, SQL)
    device = next(d for d in merged.devices if d.type == "scscl")
    assert (device.id, device.bus, device.path) == ("hero-uart-scscl", "uart", "sim://hero")
    bindings = {binding.joint: binding.channel for binding in merged.bindings
                if binding.device == device.id}
    assert bindings == {"left_hip": 1, "left_knee": 2, "left_foot": 3,
                        "right_hip": 4, "right_knee": 5, "right_foot": 6}
    internal = ["waist_roll", "waist_pitch", "attack_yaw", "attack_pitch",
                "attack_stance", "attack_side", "left_hip_roll", "right_hip_roll"]
    assert [joint.id for joint in merged.shape.joints] == [
        "left_hip", "left_knee", "left_foot", "right_hip", "right_knee", "right_foot",
        *internal]
    assert [joint.id for joint in merged.shape.joints if joint.internal] == internal


def test_scscl_world_spec_validation_and_binding_ranges():
    with pytest.raises(WorldSpecError, match="must use bus 'uart'"):
        parse_world_spec(_minimal(_scscl_device(bus="i2c")))
    with pytest.raises(WorldSpecError, match="sim://"):
        parse_world_spec(_minimal(_scscl_device(path="/dev/ttyUSB0")))
    with pytest.raises(WorldSpecError, match="bus 'uart' is only supported"):
        parse_world_spec(_minimal(
            '\n[[devices]]\nid = "d"\ntype = "bh1750"\nbus = "uart"\n'
            'path = "sim://x"\naddress = "0x23"\n'))
    good = _minimal(_scscl_device() + '\n[[bindings]]\ndevice = "scscl"\nchannel = 253\njoint = "a"\n')
    assert parse_world_spec(good).bindings[0].channel == 253
    for bad in (0, 254):
        text = _minimal(_scscl_device()
                        + '\n[[bindings]]\ndevice = "scscl"\nchannel = %d\njoint = "a"\n' % bad)
        with pytest.raises(WorldSpecError, match="channel"):
            parse_world_spec(text)
    # PCA9685 channels stay 0..15.
    with pytest.raises(WorldSpecError, match="channel"):
        parse_world_spec(_minimal(
            '\n[[devices]]\nid = "p"\ntype = "pca9685"\nbus = "i2c"\n'
            'path = "sim://x"\naddress = "0x40"\n'
            '\n[[bindings]]\ndevice = "p"\nchannel = 16\njoint = "a"\n'))


def test_physical_uart_path_needs_explicit_simulation_bus_map():
    spec = load_world_spec(HERO)
    physical = SQL.replace("'sim://hero'", "'/dev/ttyUSB0'")
    with pytest.raises(WorldSpecError, match="map it explicitly"):
        apply_structure(spec, physical)
    mapped = apply_structure(spec, physical, bus_map={"hero-uart": "sim://hero"})
    device = next(d for d in mapped.devices if d.type == "scscl")
    assert device.path == "sim://hero"


def test_scscl_frames_drive_targets_and_answer_ping_and_feedback():
    rig = build_rig_from_spec(load_world_spec(HERO), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    assert isinstance(device, SCSCLSim)
    assert device.channels[1] == 0 and device.channels[6] == 5

    reply = device.uart_write(SCSCLSim._frame(1, SCSCLSim.INST_PING))
    ident, error, params = _read_reply(reply)
    assert (ident, error, params) == (1, 0, b"")
    # Wrong checksum, unknown station and broadcast ping are silent.
    bad = bytearray(SCSCLSim._frame(1, SCSCLSim.INST_PING))
    bad[-1] ^= 0x5A
    assert device.uart_write(bytes(bad)) == b""
    assert device.uart_write(SCSCLSim._frame(99, SCSCLSim.INST_PING)) == b""
    assert device.uart_write(SCSCLSim._frame(0xFE, SCSCLSim.INST_PING)) == b""

    _write_goal(device, 1, 432, speed=300, time_ms=200)
    assert world.targets[0] == pytest.approx(432 * 180.0 / 1024.0, abs=1e-6)
    assert world.targets[3] == pytest.approx(90.0, abs=1e-6)
    read = SCSCLSim._frame(1, SCSCLSim.INST_READ, bytes([0x38, 11]))
    ident, error, data = _read_reply(device.uart_write(read))
    assert (ident, error) == (1, 0) and len(data) == 11
    assert (data[6], data[7], data[8]) == (80, 35, 0)  # voltage, temp, status

    # The HAL sim UART backend routes bytes by bus path and queues replies.
    hal = HALManager(sim=rig)
    try:
        handle = hal.call("uart_open", "sim://hero", 1000000)
        assert isinstance(handle, int) and handle >= 0
        ping = list(SCSCLSim._frame(2, SCSCLSim.INST_PING))
        assert hal.call("uart_write", handle, ping) == len(ping)
        reply = hal.call("uart_read", handle, 64, 100)
        assert reply[:5] == [0xFF, 0xFF, 2, 2, 0]
        write = list(SCSCLSim._frame(2, 3, bytes([0x2A, 0x01, 0xA0])))
        assert hal.call("uart_write", handle, write) == len(write)
        hal.call("uart_flush", handle)
        assert hal.call("uart_read", handle, 64, 100) == []
        assert world.targets[1] == pytest.approx(0x1A0 * 180.0 / 1024.0, abs=1e-6)
    finally:
        hal.close()


def test_unmodified_scscl_lua_driver_moves_the_hero_through_sim_uart():
    robot = Robot(SQL, module_paths=[BASIC, ROOT / "demos" / "sim_spider" / "modules"],
                  world_spec=load_world_spec(HERO))
    with robot:
        world = robot.sim.world
        outputs = robot.run(
            "@Action\n"
            "left_hip.position left_knee.position beat.delay;\n"
            "432             529              20;\n"
            "@\n", timeout=10)
        assert all(row["result"] == "OK" for row in outputs)
        assert outputs[-1]["slept"] == 20
        assert world.targets[0] == pytest.approx(432 * 180.0 / 1024.0, abs=0.02)
        assert world.targets[1] == pytest.approx(529 * 180.0 / 1024.0, abs=0.02)
        feedback = robot.registry.require("left_hip").read()
        assert feedback["result"] == "OK" and feedback["status"] == 0
        assert feedback["id"] == 1
    assert robot.state == "Inactive"
    assert robot.sim is not None


def test_robot_rig_without_a_world_still_recognises_the_scscl_bus():
    rig = build_robot_rig(SQL)
    assert isinstance(rig.device_on_bus("uart", "sim://hero"), SCSCLSim)


def _hero_scene(name, scale=1.0):
    scene = ('spec_version = 1\nname = "%s"\nprimary = "hero"\n'
             '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
             'position = [0.0, 0.0, 0.0]\nscale = %s\n' % (name, scale))
    return parse_world_spec(
        scene, model_resolver=lambda path: (ROOT / "demos" / path).read_bytes())


def _motion_word(value):
    raw = int(round(float(value) * 100.0)) & 0xFFFF
    return [raw >> 8, raw & 0xFF]


def _write_motion(motion, name, param, cell):
    if cell in ("?", "-"):
        return
    value = float(cell)
    if name == "motion" and param == "forward":
        register = 0x31
    elif name == "motion" and param == "right":
        register = 0x33
    elif name == "motion" and param == "height":
        register = 0x37
    elif name == "motion" and param in ("stop", "halt"):
        motion.i2c_write(0x30, [0x31, 0, 0])
        motion.i2c_write(0x30, [0x33, 0, 0])
        motion.i2c_write(0x30, [0x35, 0, 0])
        return
    elif name == "steer" and param in ("yaw_rate", "turn"):
        register = 0x35
    elif name == "steer" and param == "left":
        register = 0x35
    elif name == "steer" and param == "right":
        register = 0x35
        value = -value
    else:
        raise AssertionError(f"unexpected script cell {name}.{param}={cell}")
    motion.i2c_write(0x30, [register, *_motion_word(value)])


def _loop_matrix(text):
    """Extract the repeating body of a ``@while(1==1)`` walk script."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines)
                 if line.strip().startswith("left_hip.position"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "@")
    body = "@Action\n" + "\n".join(lines[start:end]) + "\n@\n"
    return parse_matrices(body)[0]


def _run_hero_matrix(world, device, matrix, dt, motion=None):
    columns = [head.split(".") for head in matrix.header]
    elapsed = 0.0
    frames = 0
    for row in matrix.data:
        delay = 0.0
        for (name, param), cell in zip(columns, row):
            if name == "beat":
                delay = float(cell)
            elif param == "position":
                _write_goal(device, SERVOS[name], int(float(cell)))
            elif name in ("motion", "steer"):
                assert motion is not None
                _write_motion(motion, name, param, cell)
            else:
                raise AssertionError(f"unexpected script cell {name}.{param}={cell}")
        elapsed += delay / 1000.0
        for _ in range(round(delay / 1000.0 / dt)):
            world.step(dt)
            frames += 1
    return elapsed, frames


def _run_hero_script(world, device, text, dt, motion=None):
    elapsed, _frames = _run_hero_matrix(world, device, parse_matrices(text)[0], dt, motion)
    return elapsed


def _forward_side(world, start_pose, yaw):
    # The hero model faces its visual forward (-sin(yaw), cos(yaw)); motion
    # forward must stay aligned with that facing in every heading.
    dx, dz = world.x - start_pose[0], world.z - start_pose[2]
    forward = -dx * math.sin(yaw) + dz * math.cos(yaw)
    side = dx * math.cos(yaw) + dz * math.sin(yaw)
    return forward, side


@pytest.mark.parametrize("scale", [1.0, 0.25])
def test_hero_walk_loop_moves_continuously_until_stand_stops(scale):
    assert "@while(1==1)" in WALK
    assert "motion." not in WALK and "steer." not in WALK
    rig = build_rig_from_spec(_hero_scene("hero-scale", scale), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    motion = rig.device("i2c", 0x30, "sim://hero")
    dt = 1.0 / 60.0
    for _ in range(120):
        world.step(dt)
    start = (world.x, world.y, world.z, world.yaw)
    matrix = _loop_matrix(WALK)
    assert len(matrix.data) == 14
    waist_samples = []
    moving_frames = 0
    columns = [head.split(".") for head in matrix.header]
    # System event binding owns the velocity hold while the key is held; the
    # script only plays the servo animation.
    motion.hold(forward=0.6)
    for row in matrix.data:
        delay = 0.0
        for (name, param), cell in zip(columns, row):
            if name == "beat":
                delay = float(cell)
            elif param == "position":
                _write_goal(device, SERVOS[name], int(float(cell)))
            else:
                raise AssertionError(f"unexpected walk cell {name}.{param}={cell}")
        for _ in range(round(delay / 1000.0 / dt)):
            world.step(dt)
            waist_samples.append(world.joints[6])
            if world._motion_hold is not None:
                moving_frames += 1
    forward, side = _forward_side(world, start, start[3])
    assert forward == pytest.approx(0.98, abs=0.03)
    assert abs(side) < 0.01
    assert moving_frames == len(waist_samples)
    assert world._motion_hold is not None
    # The waist joint visibly sways side to side while walking.
    assert max(waist_samples) - min(waist_samples) > 4.0
    # Releasing the key clears the system hold immediately; stand.mt only
    # restores the pose and never touches motion registers.
    before_stand = (world.x, world.z)
    motion.hold()
    assert world._motion_hold is None
    _run_hero_script(world, device, STAND, dt, motion)
    assert world._motion_hold is None
    assert (world.x, world.z) == pytest.approx(before_stand, abs=1e-9)
    assert world.joints[:6] == pytest.approx([90.0] * 6, abs=1.0)
    assert world.joints[6:] == pytest.approx([0.0] * (len(world.joints) - 6), abs=1.0)
    # Actions drive visuals only; the height is never changed by legs.
    assert world.y == pytest.approx(start[1], abs=1e-9)
    snapshot = world.snapshot()
    assert "robot_geometry" not in snapshot and "claws" not in snapshot
    assert [leg["id"] for leg in snapshot["scene"]["legs"]] == ["left", "right"]
    assert snapshot["scene"]["legs"][0]["y"] == pytest.approx(0.88 * scale * 1000.0, abs=0.1)
    parts = {part["id"]: part for part in snapshot["scene"]["articulatedParts"]}
    assert parts["waist_pivot"]["jointIndex"] == 6
    assert parts["waist_pivot"]["axis"] == "z"
    assert parts["chest_pivot"]["jointIndex"] == 7
    assert parts["left_ankle_pivot"]["joint"] == "left_foot"
    assert parts["right_ankle_pivot"]["joint"] == "right_foot"


@pytest.mark.parametrize("scale", [1.0, 0.25])
def test_hero_backward_loop_moves_backward_continuously_until_stand_stops(scale):
    assert "@while(1==1)" in BACKWARD
    assert "motion." not in BACKWARD and "steer." not in BACKWARD
    rig = build_rig_from_spec(_hero_scene("hero-backward", scale), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    motion = rig.device("i2c", 0x30, "sim://hero")
    dt = 1.0 / 60.0
    for _ in range(120):
        world.step(dt)
    start = (world.x, world.y, world.z, world.yaw)
    matrix = _loop_matrix(BACKWARD)
    assert len(matrix.data) == 14
    columns = [head.split(".") for head in matrix.header]
    moving_frames = 0
    frames = 0
    motion.hold(forward=-0.6)
    for row in matrix.data:
        delay = 0.0
        for (name, param), cell in zip(columns, row):
            if name == "beat":
                delay = float(cell)
            elif param == "position":
                _write_goal(device, SERVOS[name], int(float(cell)))
            else:
                raise AssertionError(f"unexpected backward cell {name}.{param}={cell}")
        for _ in range(round(delay / 1000.0 / dt)):
            world.step(dt)
            frames += 1
            if world._motion_hold is not None:
                moving_frames += 1
    forward, side = _forward_side(world, start, start[3])
    assert forward == pytest.approx(-0.98, abs=0.03)
    assert abs(side) < 0.01
    assert moving_frames == frames
    assert world._motion_hold is not None
    assert world.y == pytest.approx(start[1], abs=1e-9)
    before_stand = (world.x, world.z)
    motion.hold()
    assert world._motion_hold is None
    _run_hero_script(world, device, STAND, dt, motion)
    assert world._motion_hold is None
    assert (world.x, world.z) == pytest.approx(before_stand, abs=1e-9)
    assert world.joints[:6] == pytest.approx([90.0] * 6, abs=1.0)


@pytest.mark.parametrize("scale", [1.0, 0.25])
@pytest.mark.parametrize("script,side_sign", [(MOVE_LEFT, 1.0), (MOVE_RIGHT, -1.0)])
def test_hero_side_move_scripts_strafe_continuously_until_stand_stops(scale, script, side_sign):
    rig = build_rig_from_spec(_hero_scene("hero-side-move", scale), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    motion = rig.device("i2c", 0x30, "sim://hero")
    dt = 1.0 / 60.0
    for _ in range(120):
        world.step(dt)
    assert "@while(1==1)" in script
    assert "motion." not in script and "steer." not in script
    matrix = _loop_matrix(script)
    assert len(matrix.data) == 20
    # The alternating knee-lift visual loop has no both-feet preamble. Moving
    # left leads with the left knee; moving right leads with the right knee.
    for row in matrix.data:
        assert not (row[1] != "512" and row[4] != "512")
    if side_sign > 0:
        assert matrix.data[0][1] != "512" and matrix.data[0][4] == "512"
    else:
        assert matrix.data[0][4] != "512" and matrix.data[0][1] == "512"
    start = (world.x, world.y, world.z, world.yaw)
    motion.hold(right=-side_sign * 0.3)
    elapsed, frames = _run_hero_matrix(world, device, matrix, dt, motion)
    forward, side = _forward_side(world, start, start[3])
    # The real displacement comes from the system movement hold; the script
    # only animates the legs.
    assert abs(forward) < 0.02
    assert side == pytest.approx(side_sign * 0.4, abs=0.02)
    assert abs(math.remainder(world.yaw - start[3], math.tau)) < math.radians(0.5)
    assert elapsed == pytest.approx(1.2, abs=1e-9)
    assert frames == 80
    assert world._motion_hold is not None
    assert world._motion_hold[2] == pytest.approx(0.0, abs=1e-9)
    raw = motion.i2c_read(0x30, 6)
    right = (raw[2] << 8) | raw[3]
    assert (right - 0x10000 if right & 0x8000 else right) / 100.0 == pytest.approx(
        -side_sign * 0.3, abs=0.02)
    # Releasing the key clears the lateral hold at once; stand.mt returns to pose.
    before_stand = (world.x, world.z, world.yaw)
    motion.hold()
    assert world._motion_hold is None
    _run_hero_script(world, device, STAND, dt, motion)
    assert world._motion_hold is None
    assert (world.x, world.z, world.yaw) == pytest.approx(before_stand, abs=1e-9)
    assert world.joints[:6] == pytest.approx([90.0] * 6, abs=1.0)
    assert world.joints[6:] == pytest.approx([0.0] * (len(world.joints) - 6), abs=1.0)


@pytest.mark.parametrize("scale", [1.0, 0.25])
@pytest.mark.parametrize("script,direction", [(TURN_LEFT, -1.0), (TURN_RIGHT, 1.0)])
def test_hero_turn_scripts_loop_continuously_without_double_foot_lift(scale, script, direction):
    rig = build_rig_from_spec(_hero_scene("hero-turn", scale), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    motion = rig.device("i2c", 0x30, "sim://hero")
    dt = 1.0 / 60.0
    for _ in range(120):
        world.step(dt)
    assert "@while(1==1)" in script
    assert "motion." not in script and "steer." not in script
    matrix = _loop_matrix(script)
    assert len(matrix.data) == 20
    # The old two-feet preamble (both feet rotated at once) is gone: only one
    # knee lifts at a time in the alternating turn loop. Left turn leads with
    # the left knee; right turn leads with the right knee.
    for row in matrix.data:
        assert not (row[1] != "512" and row[4] != "512")
    if direction < 0:
        assert matrix.data[0][1] != "512" and matrix.data[0][4] == "512"
    else:
        assert matrix.data[0][4] != "512" and matrix.data[0][1] == "512"
    start = (world.x, world.y, world.z, world.yaw)
    motion.hold(yaw_rate=-direction * 100.0)
    elapsed, _frames = _run_hero_matrix(world, device, matrix, dt, motion)
    dyaw = math.remainder(world.yaw - start[3], math.tau)
    assert direction * dyaw > math.radians(120.0)
    assert direction * dyaw < math.radians(140.0)
    assert 1.0 < elapsed < 1.4
    assert world._motion_hold is not None
    assert world._motion_hold[2] == pytest.approx(direction * math.radians(100.0), abs=0.02)
    assert abs(world.x - start[0]) < 0.01 * scale
    assert abs(world.z - start[2]) < 0.01 * scale
    assert world.y == pytest.approx(start[1], abs=1e-9)
    # Releasing the key stops steering immediately; stand.mt restores the pose.
    stopped_yaw = world.yaw
    motion.hold()
    assert world._motion_hold is None
    _run_hero_script(world, device, STAND, dt, motion)
    assert world._motion_hold is None
    assert world.yaw == pytest.approx(stopped_yaw, abs=1e-9)
    assert world.joints[:6] == pytest.approx([90.0] * 6, abs=1.0)
    assert world.joints[6:] == pytest.approx([0.0] * (len(world.joints) - 6), abs=1.0)


@pytest.mark.parametrize("scale", [1.0, 0.25])
def test_hero_walk_after_turn_keeps_new_heading(scale):
    rig = build_rig_from_spec(_hero_scene("hero-turn-walk", scale), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    motion = rig.device("i2c", 0x30, "sim://hero")
    dt = 1.0 / 60.0
    for _ in range(120):
        world.step(dt)
    motion.hold(yaw_rate=100.0)
    _run_hero_matrix(world, device, _loop_matrix(TURN_LEFT), dt, motion)
    motion.hold()
    _run_hero_script(world, device, STAND, dt, motion)
    assert world._motion_hold is None
    start = (world.x, world.y, world.z, world.yaw)
    motion.hold(forward=0.6)
    _run_hero_matrix(world, device, _loop_matrix(WALK), dt, motion)
    forward, side = _forward_side(world, start, start[3])
    assert forward == pytest.approx(0.98, abs=0.03)
    assert abs(side) < 0.02
    assert abs(math.remainder(world.yaw - start[3], math.tau)) < math.radians(2.0)
    assert world.y == pytest.approx(start[1], abs=1e-9)
    motion.hold()
    _run_hero_script(world, device, STAND, dt, motion)
    assert world._motion_hold is None
    assert world.joints[:6] == pytest.approx([90.0] * 6, abs=1.0)


@pytest.mark.parametrize("scale", [1.0, 0.25])
def test_hero_attack_script_thrusts_spear_and_recovers(scale):
    rig = build_rig_from_spec(_hero_scene("hero-attack", scale), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    dt = 1.0 / 60.0
    for _ in range(120):
        world.step(dt)
    start = (world.x, world.y, world.z, world.yaw)
    matrix = parse_matrices(ATTACK)[0]
    columns = [head.split(".") for head in matrix.header]
    elapsed = 0.0
    peak_pitch = 0.0
    peak_yaw = 0.0
    peak_waist = 0.0
    peak_stance = 0.0
    peak_side = 0.0
    for row in matrix.data:
        delay = 0.0
        for (name, param), cell in zip(columns, row):
            if name == "beat":
                delay = float(cell)
            elif param == "position":
                _write_goal(device, SERVOS[name], int(float(cell)))
            else:
                raise AssertionError(f"unexpected attack cell {name}.{param}={cell}")
        elapsed += delay / 1000.0
        for _ in range(round(delay / 1000.0 / dt)):
            world.step(dt)
            peak_pitch = max(peak_pitch, world.joints[9])
            peak_yaw = min(peak_yaw, world.joints[8])
            peak_waist = max(peak_waist, world.joints[7])
            peak_stance = max(peak_stance, world.joints[10])
            peak_side = max(peak_side, world.joints[11])
    assert 1.0 < elapsed < 1.4
    assert 7.0 < peak_pitch <= 8.5
    assert -25.0 < peak_yaw < -23.0
    assert 46.0 < peak_waist <= 49.0
    # The torso twist stays neutral while the arm/spear carrier slides
    # forward along +Z for a visible lunge.
    assert peak_stance == pytest.approx(0.0, abs=1e-9)
    assert 70.0 < peak_side <= 81.0
    # The whole attack is visual-only: pose stays fixed throughout.
    assert (world.x, world.y, world.z, world.yaw) == pytest.approx(start)
    assert world.joints[:6] == pytest.approx([90.0] * 6, abs=1.0)
    assert world.joints[6:] == pytest.approx([0.0] * (len(world.joints) - 6), abs=1.0)


def test_hero_attack_keeps_parts_attached_and_spear_clear_of_torso():
    np = pytest.importorskip("numpy")
    from pymybot.sim import articulated_part_transforms

    rig = build_rig_from_spec(_hero_scene("hero-attack-attached", 1.0), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    dt = 1.0 / 60.0
    for _ in range(120):
        world.step(dt)
    nodes = world.snapshot()["scene"]["articulatedParts"]
    rest_joints = list(world.joints)
    rest = {part["id"]: (pos, rot, part)
            for part, pos, rot in articulated_part_transforms(nodes, rest_joints)}
    matrix = parse_matrices(ATTACK)[0]
    columns = [head.split(".") for head in matrix.header]
    frames = []
    for row in matrix.data:
        delay = 0.0
        for (name, param), cell in zip(columns, row):
            if name == "beat":
                delay = float(cell)
            elif param == "position":
                _write_goal(device, SERVOS[name], int(float(cell)))
            else:
                raise AssertionError(f"unexpected attack cell {name}.{param}={cell}")
        for _ in range(round(delay / 1000.0 / dt)):
            world.step(dt)
            frames.append(list(world.joints))
    peak_joints = max(frames, key=lambda values: values[7])
    assert peak_joints[7] > 40.0
    peak = {part["id"]: (pos, rot, part)
            for part, pos, rot in articulated_part_transforms(nodes, peak_joints)}
    # Sleeves ride the arm pivots, so they keep their exact attached local
    # placement on the upper arms through the whole wide swing.
    for sleeve, upper in (("left_sleeve", "left_upper_arm"),
                          ("right_sleeve", "right_upper_arm")):
        rest_upper_pos, rest_upper_rot, _ = rest[upper]
        peak_upper_pos, peak_upper_rot, _ = peak[upper]
        rest_rel = rest_upper_rot.T @ (rest[sleeve][0] - rest_upper_pos)
        peak_rel = peak_upper_rot.T @ (peak[sleeve][0] - peak_upper_pos)
        assert peak_rel == pytest.approx(rest_rel, abs=1e-6)
        rest_gap = np.linalg.norm(rest[sleeve][0] - rest_upper_pos)
        peak_gap = np.linalg.norm(peak[sleeve][0] - peak_upper_pos)
        assert peak_gap == pytest.approx(rest_gap, abs=1e-6)
    # Both hands remain on the spear shaft.
    shaft_pos, shaft_rot, shaft_part = peak["spear_shaft"]
    axis = shaft_rot @ np.array([0.0, 1.0, 0.0])
    for hand in ("left_hand", "right_hand"):
        offset = peak[hand][0] - shaft_pos
        distance = float(np.linalg.norm(offset - np.dot(offset, axis) * axis))
        rest_offset = rest[hand][0] - rest["spear_shaft"][0]
        rest_axis = rest["spear_shaft"][1] @ np.array([0.0, 1.0, 0.0])
        rest_distance = float(np.linalg.norm(rest_offset - np.dot(rest_offset, rest_axis) * rest_axis))
        assert distance == pytest.approx(rest_distance, abs=1e-6)
    # The spear never crosses the torso, robe, waist or leg shapes during the
    # whole attack animation.
    shaft_half = float(shaft_part["scale"][1]) * 0.1 / 2.0
    offsets = list(np.linspace(-shaft_half, shaft_half, 81))
    body_names = ("shirt", "tunic_front", "collar_left", "collar_right", "neck", "head",
                  "robe_back", "robe_left_panel", "robe_right_panel", "robe_front_fold",
                  "robe_core", "waist_wrap", "belt_lower", "belt_upper",
                  "left_trouser", "right_trouser", "left_ankle", "right_ankle")
    for index, joints in enumerate(frames):
        if index % 2:
            continue
        frame = {part["id"]: (pos, rot, part)
                 for part, pos, rot in articulated_part_transforms(nodes, joints)}
        shaft_pos, shaft_rot, _ = frame["spear_shaft"]
        axis = shaft_rot @ np.array([0.0, 1.0, 0.0])
        for name in body_names:
            if name not in frame:
                continue
            center, rotation, body_part = frame[name]
            extents = np.array(body_part["scale"]) * 0.1 / 2.0
            for offset in offsets:
                local = rotation.T @ (shaft_pos + axis * offset - center)
                if body_part["primitive"] == "cylinder":
                    inside = ((local[0] / extents[0]) ** 2 + (local[2] / extents[2]) ** 2 < 0.99
                              and abs(local[1]) < extents[1] * 0.99)
                elif body_part["primitive"] == "cube":
                    inside = all(abs(local[i]) < extents[i] * 0.99 for i in range(3))
                else:
                    inside = float(np.sum((local / extents) ** 2)) < 0.99
                assert not inside, f"spear intersects {name} during attack frame {index}"


def test_hero_structure_wires_sim_only_motion_drivers():
    robot = Robot(SQL, module_paths=[BASIC, ROOT / "demos" / "sim_spider" / "modules"],
                  world_spec=load_world_spec(ROOT / "demos" / "hero_world.toml"))
    with robot:
        names = {variable.name for variable in robot.registry.values()}
        assert {"motion", "steer"} <= names
        outputs = robot.run("@Action\nmotion.forward steer.yaw_rate;\n0.4 12;\n@\n",
                            timeout=10)
        assert outputs and all(row["result"] == "OK" for row in outputs)
        world = robot.sim.world
        # Hero +Z-forward frame alignment at the scene's starting heading
        # (180 deg, facing -Z): logical forward maps onto the simulator -Z
        # axis, and logical left yaw maps to negative world yaw.
        assert world._motion_hold is not None
        assert world.vx == pytest.approx(0.0, abs=0.02)
        assert world.vz == pytest.approx(-0.4, abs=0.02)
        assert world._motion_hold[2] == pytest.approx(-math.radians(12.0), abs=0.02)
        assert robot.registry.require("motion").read()["forward"] == pytest.approx(0.4, abs=0.02)
        assert robot.registry.require("steer").read()["yaw_rate"] == pytest.approx(12.0, abs=0.05)
    assert robot.state == "Inactive"


def test_legged_primary_at_ground_position_starts_standing():
    scene = ('spec_version = 1\nname = "hero-ground"\nprimary = "hero"\n'
             '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
             'position = [0.0, 0.0, 0.0]\nscale = 0.25\n')
    spec = parse_world_spec(
        scene, model_resolver=lambda path: (ROOT / "demos" / path).read_bytes())
    assert spec.state["y"] == pytest.approx(0.88 * 0.25)
    rig = build_rig_from_spec(spec, structure=SQL)
    snapshot = rig.world.snapshot()
    assert snapshot["pose"]["y"] == pytest.approx(0.88 * 0.25)


def test_hero_world_ships_motion_device_alongside_scscl_bus():
    spec = load_world_spec(ROOT / "demos" / "hero_world.toml")
    assert [(device.type, device.path) for device in spec.devices] == [
        ("motion", "sim://hero")]
    rig = build_rig_from_spec(spec, structure=SQL)
    assert isinstance(rig.device_on_bus("uart", "sim://hero"), SCSCLSim)
    assert rig.device("i2c", 0x30, "sim://hero") is not None


def test_hero_starts_with_the_default_camera_behind_its_back():
    spec = load_world_spec(ROOT / "demos" / "hero_world.toml")
    rig = build_rig_from_spec(spec, structure=SQL)
    # The default orbit camera sits on +Z (orbit yaw 0) looking toward -Z and
    # a world yaw of pi faces the hero along -Z, back toward the camera.
    assert math.remainder(rig.world.yaw - math.pi, math.tau) == pytest.approx(0.0, abs=1e-9)
    # The model default also faces away from that camera when loaded alone.
    model = load_world_spec(ROOT / "demos" / "sim_hero" / "hero.toml")
    assert math.remainder(model.state["yaw"] - math.pi, math.tau) == pytest.approx(0.0, abs=1e-9)


def test_hero_camera_follow_rotates_during_walk_and_turn_holds():
    rig = build_rig_from_spec(_hero_scene("hero-camera-follow", 1.0), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    motion = rig.device("i2c", 0x30, "sim://hero")
    dt = 1.0 / 60.0
    for _ in range(120):
        world.step(dt)
    # While the continuous walk hold is active, a camera orbit event turns the
    # body to match the camera view so the camera stays behind it, and the walk
    # keeps going along the new facing.
    motion.hold(forward=0.6)
    _run_hero_matrix(world, device, _loop_matrix(WALK), dt, motion)
    assert world._motion_hold is not None
    world.face_camera(90.0)
    assert math.remainder(world.yaw - math.pi / 2, math.tau) == pytest.approx(0.0, abs=1e-9)
    start = (world.x, world.y, world.z, world.yaw)
    _run_hero_matrix(world, device, _loop_matrix(WALK), dt, motion)
    forward, side = _forward_side(world, start, start[3])
    assert forward == pytest.approx(0.98, abs=0.03)
    assert abs(side) < 0.02
    assert math.remainder(world.yaw - start[3], math.tau) == pytest.approx(0.0, abs=1e-9)
    # A turn hold's yaw rate is overridden by a mid-action camera event:
    # the camera-behind heading is not spun away on the following ticks.
    motion.hold(yaw_rate=100.0)
    _run_hero_matrix(world, device, _loop_matrix(TURN_LEFT), dt, motion)
    assert world._motion_hold is not None and abs(world._motion_hold[2]) > 1.0
    world.face_camera(45.0)
    expected = math.remainder(math.pi - math.radians(45.0), math.tau)
    assert math.remainder(world.yaw - expected, math.tau) == pytest.approx(0.0, abs=1e-9)
    assert world._motion_hold is None or abs(world._motion_hold[2]) < 1e-12
    for _ in range(10):
        world.step(dt)
    assert math.remainder(world.yaw - expected, math.tau) == pytest.approx(0.0, abs=1e-9)
    motion.hold()
    _run_hero_script(world, device, STAND, dt, motion)


def test_hero_diagonal_combo_events_have_dedicated_visual_scripts():
    spec = load_world_spec(ROOT / "demos" / "hero_world.toml")
    combos = {frozenset(rule.keys): rule for rule in spec.events if rule.event == "combo"}
    assert set(combos) == {frozenset({"w", "a"}), frozenset({"w", "d"}),
                           frozenset({"s", "a"}), frozenset({"s", "d"})}
    expected = [
        (("w", "a"), "hero/walk-fl.mt", {"forward": 0.2, "right": -0.1}, "left"),
        (("w", "d"), "hero/walk-fr.mt", {"forward": 0.2, "right": 0.1}, "right"),
        (("s", "a"), "hero/walk-bl.mt", {"forward": -0.2, "right": -0.1}, "left"),
        (("s", "d"), "hero/walk-br.mt", {"forward": -0.2, "right": 0.1}, "right"),
    ]
    signatures = set()
    for keys, script, move, lead in expected:
        rule = combos[frozenset(keys)]
        assert rule.script == script and rule.mode == "keep"
        assert rule.final == "hero/stand.mt"
        assert rule.move == move
        # The 2:1 diagonal vector is scaled below the straight 0.6 m/s walk.
        assert math.hypot(move["forward"], move["right"]) < 0.6
        text = (ROOT / "demos" / "sim_hero" / "scripts" / Path(script).name).read_text(
            encoding="utf-8")
        assert "motion." not in text and "steer." not in text
        matrix = _loop_matrix(text)
        assert len(matrix.data) == 16
        assert matrix.header[-1] == "beat.delay"
        assert all(not head.startswith(("motion.", "steer.")) for head in matrix.header)
        first = matrix.data[0]
        if lead == "left":
            assert first[1] != "512" and first[2] != "512"
            assert first[4] == "512" and first[5] == "512"
        else:
            assert first[4] != "512" and first[5] != "512"
            assert first[1] == "512" and first[2] == "512"
        # Only one knee lifts at a time in the diagonal alternating gait.
        for row in matrix.data:
            assert not (row[1] != "512" and row[4] != "512")
        signatures.add(tuple(tuple(row) for row in matrix.data))
    assert len(signatures) == 4


@pytest.mark.parametrize("name,speed", [
    ("walk", 0.6), ("backward", -0.2), ("left-move", 0), ("right-move", 0),
    ("walk-fl", 0.2), ("walk-fr", 0.2), ("walk-bl", -0.2), ("walk-br", -0.2),
])
def test_hero_gait_support_foot_tracks_forward_speed(name, speed):
    script = ROOT / "demos" / "sim_hero" / "scripts" / (name + ".mt")
    rows = [list(map(int, row)) for row in _loop_matrix(script.read_text(encoding="utf-8")).data]
    # Hero hip->knee and knee->ankle lengths, in metres. Include loop seam.
    def ankle(leg):
        hip, knee = [(v - 512) * math.pi / 1024 for v in leg[:2]]
        return -0.55 * math.sin(hip) - 0.23 * math.sin(hip + knee)

    for row, nxt in zip(rows, rows[1:] + rows[:1]):
        assert min(row[1], row[4]) == 512  # no two-knee attack cue
        for i in (0, 3):
            leg, other = row[i:i+3], nxt[i:i+3]
            if not speed:
                assert abs(ankle(leg)) < 0.005  # side steps must not kick backwards
            if leg[1] == 512:
                assert sum(leg) == 3 * 512  # flat supporting boot
                if other[1] == 512:
                    assert ankle(other) - ankle(leg) == pytest.approx(-speed * row[-1] / 1000, abs=0.003)


@pytest.mark.parametrize("right,servo,index,boot", [
    (-0.3, "left_knee", 12, "left_boot"), (0.3, "right_knee", 13, "right_boot"),
])
def test_hero_side_step_spreads_leading_boot_and_settles(right, servo, index, boot):
    pytest.importorskip("numpy")
    from pymybot.sim import articulated_part_transforms

    rig = build_rig_from_spec(_hero_scene("hero-side-reach"), structure=SQL)
    world = rig.world
    device = rig.device_on_bus("uart", "sim://hero")
    motion = rig.device("i2c", 0x30, "sim://hero")
    _write_goal(device, SERVOS[servo], 697)
    for _ in range(30):
        world.step(1 / 120)

    def boot_x():
        return next(pos[0] for part, pos, _ in articulated_part_transforms(
            world.articulated_parts(), world.joints) if part["id"] == boot)

    before = boot_x()
    motion.hold(right=right)
    for _ in range(30):
        world.step(1 / 120)
    direction = -math.copysign(1, right)
    assert direction * world.joints[index] > 8
    assert direction * (boot_x() - before) > 0.09
    assert world.joints[25 - index] == pytest.approx(0.0)
    motion.hold()
    for _ in range(45):
        world.step(1 / 120)
    assert boot_x() == pytest.approx(before, abs=0.001)


def test_hero_walk_and_turn_events_are_keep_with_stand_finish():
    spec = load_world_spec(ROOT / "demos" / "hero_world.toml")
    rules = {rule.key: rule for rule in spec.events if rule.event == "key"}
    moves = {"w": {"forward": 0.6}, "s": {"forward": -0.2},
             "a": {"right": -0.1}, "d": {"right": 0.1}}
    for key, script in (("w", "hero/walk.mt"), ("s", "hero/backward.mt"),
                        ("a", "hero/left-move.mt"), ("d", "hero/right-move.mt")):
        assert rules[key].script == script
        assert rules[key].mode == "keep"
        assert rules[key].final == "hero/stand.mt"
        assert rules[key].move == moves[key]
    assert rules["Space"].move == {}
    assert "j" not in rules
    mouse = [rule for rule in spec.events if rule.event == "mouse"]
    assert len(mouse) == 1
    assert mouse[0].button == "right"
    assert mouse[0].script == "hero/attack.mt"
    assert mouse[0].mode == "press"
    orbit = [rule for rule in spec.events if rule.event == "camera_orbit"]
    assert len(orbit) == 1
    assert orbit[0].follow is True and orbit[0].script == ""
    assert orbit[0].throttle_ms == 40 and orbit[0].deadzone_deg == 0.5
