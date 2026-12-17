"""End-to-end: spider-isomorphic structure -> real basic drivers -> HAL sim -> SimWorld.

The demo structure is now a copy of dnfs ``A2/spider1.sql`` (14 Servo rows s1..s14
hang off a PCA9685 controller); the drivers are the real ``basic`` Lua drivers
(``Servo.lua`` / ``PCA9685.lua`` / ``Timer.lua``), not a sim-only Python shim.
``tests/fixtures/basic`` holds a trimmed offline copy of those drivers so this
module runs without a network or hardware; production uses the dnfs ``basic``
group (see ``~/.mybot/dnfs.toml``).
"""
from pathlib import Path

from pymybot.robot import Robot
from pymybot.sim import default_spider_rig

DEMO = Path(__file__).resolve().parents[1] / "demos" / "sim_spider"
BASIC = Path(__file__).resolve().parent / "fixtures" / "basic"
MODULE_PATHS = [DEMO / "modules", BASIC]


def _active_robot():
    rig = default_spider_rig()
    robot = Robot((DEMO / "spider_sim.sql").read_text(encoding="utf-8"),
                  module_paths=MODULE_PATHS, sim=rig)
    robot.active()
    return robot, rig


def test_structure_declares_spider_servo_rows():
    robot, _rig = _active_robot()
    try:
        names = {var.name for var in robot.registry.values()}
    finally:
        robot.deactivate()
    for index in range(1, 15):
        assert f"s{index}" in names
    assert {"pca9685-0", "i2c-sim", "spk", "spider_cam"} <= names


def test_servo_pipeline_and_channel_mapping():
    """s*.A goes through Servo.lua (offset/limit/reverse) then PCA9685.lua frames.

    The demo robot is calibrated with no offset, so a command lands as written
    or, on a backwards-mounted servo, mirrored about 180.

    s1 channel 11 -> joint 0, offset 0, max  90 -> 60
    s2 channel 12 -> joint 1, offset 0, max 180 -> 30
    s3 channel 8  -> joint 3, offset 0, max -90 -> 180-30 = 150
    s4 channel 9  -> joint 4, offset 0, max 180 -> 30
    """
    robot, rig = _active_robot()
    try:
        robot.run(
            "@Action\n"
            "s1.A s2.A s3.A s4.A spk.F spk.delay;\n"
            "60   30   30   30   10    20;\n"
            "@\n",
            base_dir=str(DEMO / "scripts"), timeout=15)
    finally:
        robot.deactivate()
    targets = rig.world.targets
    assert abs(targets[0] - 60) <= 2
    assert abs(targets[1] - 30) <= 2
    assert abs(targets[3] - 150) <= 2
    assert abs(targets[4] - 30) <= 2


def test_servo_limit_clamps():
    robot, rig = _active_robot()
    try:
        robot.run(
            "@Action\n"
            "s1.A spk.F spk.delay;\n"
            "120  10    10;\n"
            "@\n",
            base_dir=str(DEMO / "scripts"), timeout=15)
    finally:
        robot.deactivate()
    assert abs(rig.world.targets[0] - 90) <= 2  # max=90 clamps the commanded 120


def test_serve_keeps_execution_rig_separate_from_preview():
    import asyncio
    import io
    import threading

    from pymybot import serve

    async def scenario():
        cancel = threading.Event()
        server = serve.Server(io.StringIO(), cancel, enable_agent=False)
        robot = serve.Params({"robot": str(DEMO / "spider_sim.sql"),
                              "modulePaths": [str(path) for path in MODULE_PATHS]})
        preview = serve.Params({"world": str(DEMO / "spider_world.toml")})
        try:
            assert (await server.m_sim_preview(1, preview, cancel))["ok"]
            before = server.preview_rig
            assert [(row[1], row[3]) for row in before.devices()] == [("sim://spider", "MotionSim")]
            server.requests[2] = {"hooks": []}
            await server.m_session_activate(2, robot, cancel)
            active = server.active_rig
            assert active is server.robot.hal.sim is server.sim_rig()
            assert active is not before
            active_devices = {row[1] for row in active.devices()}
            assert "sim://spider" in active_devices
            assert {row[3] for row in active.devices()} >= {"PCA9685Sim", "ServoBank"}
            assert len(active.devices()) > len(before.devices())
            assert (await server.m_sim_preview(3, preview, cancel))["ok"]
            assert server.preview_rig is not before
            assert server.sim_rig() is active
            await server.m_sim_subscribe(4, serve.Params({"intervalMs": 1000}), cancel)
            await server.m_sim_unsubscribe(5, serve.Params({}), cancel)
            await server.m_session_deactivate(6, serve.Params({}), cancel)
            assert server.sim_rig() is server.preview_rig
            assert active._clock_thread is None
        finally:
            server.requests.clear()
            await server.shutdown()

    asyncio.run(scenario())


def test_multi_model_demo_keeps_static_instances_fixed_when_robot_moves():
    import asyncio
    import io
    import threading

    from pymybot import serve

    async def scenario():
        cancel = threading.Event()
        server = serve.Server(io.StringIO(), cancel, enable_agent=False)
        params = serve.Params({"robot": str(DEMO / "spider_sim.sql"),
                               "world": str(DEMO.parent / "multi_model_world.toml"),
                               "modulePaths": [str(path) for path in MODULE_PATHS]})
        try:
            assert (await server.m_sim_preview(1, params, cancel))["ok"]
            preview_scene = server.sim_rig().snapshot()["scene"]
            assert len(preview_scene["legs"]) == 4
            assert preview_scene["parts"]["gimbal"]["primitive"] == "gimbal_2dof"
            preview = preview_scene["instances"]
            assert [item["id"] for item in preview] == ["planter-a", "planter-b", "fuxi"]
            assert preview[2]["position"] == [0.52, 0, 0.82]
            assert preview[2]["scale"] == 0.25
            assert all(part["jointIndex"] is None for part in preview[2]["restParts"])
            assert [item["position"][0] for item in preview[:2]] == [0.42, -0.42]
            server.requests[2] = {"hooks": []}
            await server.m_session_activate(2, params, cancel)
            rig = server.sim_rig()
            first, second, fuxi = rig.world.instances
            assert fuxi.id == "fuxi"
            assert not any(joint.id == "left_shoulder" for joint in rig.world.shape.joints)
            assert first.source_spec is second.source_spec
            devices = first.source_spec.devices
            assert {(device.type, device.address) for device in devices} == {
                ("bme280", 0x76), ("bh1750", 0x23),
            }
            assert "sensor_bh1750" in first.parts and "floor" not in first.parts
            assert any(row[1] == "sim://spider" for row in rig.devices())
            assert not any(row[1] == "sim://planter" for row in rig.devices())
            before = rig.snapshot()
            with rig.world._lock:
                rig.world.x += 0.25
                rig.world.set_joint(0, 60)
                rig.world.step(0.1)
            after = rig.snapshot()
            assert before["pose"]["x"] != after["pose"]["x"]
            assert before["joints"][0] != after["joints"][0]
            assert before["scene"]["instances"] == after["scene"]["instances"] == preview
        finally:
            server.requests.clear()
            await server.shutdown()

    asyncio.run(scenario())


def test_demo_drives_the_joints_without_an_injected_world():
    """Q2: a run without an injected world still moves the spider.

    The HAL used to build a rig whose 0x40 was a read-only pose sensor, so
    this run reported OK while every joint stayed still. The default rig now
    serves the ``sim://spider`` bus as well.
    """
    robot = Robot((DEMO / "spider_sim.sql").read_text(encoding="utf-8"),
                  module_paths=MODULE_PATHS)
    robot.active()
    try:
        robot.run(
            "@Action\n"
            "s1.A spk.F spk.delay;\n"
            "60   10    250;\n"
            "@\n",
            base_dir=str(DEMO / "scripts"), timeout=15)
        world = robot.hal.sim.world
        assert abs(world.targets[0] - 60) <= 2
        assert world.snapshot()["joints"][0] < 85  # actual angle, not just a written target
        assert world.snapshot()["t"] > 0
    finally:
        robot.deactivate()
    assert robot.hal.sim._clock_thread is None


def _autonomous_spider():
    from pymybot.world_spec import load_world_spec

    return Robot.from_file(DEMO / "spider_sim.sql", module_paths=MODULE_PATHS,
                           world_spec=load_world_spec(DEMO.parent / "autonomous_fuxi_world.toml"))


def test_autonomous_instances_are_independent_and_stop_with_scene():
    import threading

    import pytest

    from pymybot.errors import BudgetExceeded

    robot = _autonomous_spider()
    rig = robot.sim
    left, right = robot._instance_robots.values()
    assert rig._clock_thread is None
    assert left.state == right.state == "Loaded"
    assert list(rig.snapshot()["instance_joints"]) == ["fuxi-left", "fuxi-right"]
    assert not left.registry.values() and not right.registry.values()
    with robot:
        target = left.registry.require("idle_wave")
        other = right.registry.require("idle_wave")
        assert rig._clock_thread.is_alive()
        assert left.sim._clock_thread is right.sim._clock_thread is None
        assert left.sim.device("i2c", 0x40, "sim://fuxi") is not right.sim.device("i2c", 0x40, "sim://fuxi")
        cancel = threading.Event()
        cancel.set()
        with pytest.raises(BudgetExceeded):
            robot.run("@Action\ns1.angle;\n50;\n@\n", cancel=cancel)
        assert target.wait_for_sample(timeout=3)["count"] >= 1
        assert other.wait_for_sample(timeout=3)["count"] >= 1
        # The other Robot can still target its own identically named devices.
        other.destroy()
        right.run("@Action\nright_shoulder.angle;\n140;\n@\n", backend="interpreter")
        with rig.world._lock:
            rig.world.step(1.0)
            snapshot = rig.snapshot()
        assert snapshot["instance_joints"]["fuxi-right"][3] > 135
        assert snapshot["instance_joints"]["fuxi-left"][3] == 90
        assert len(snapshot["joints"]) == 14
        count = target.read()["count"]
        assert target.wait_for_sample(after=count, timeout=4)["count"] == count + 1
        with robot.sim.world._lock:
            assert left.sim.world.t == right.sim.world.t == robot.sim.world.t
    assert not target._thread.is_alive() and not other._thread.is_alive()
    assert left.state == right.state == "Inactive"
    assert rig._clock_thread is None


def test_structured_spider_scene_reuses_sim_structure_and_walk_script():
    import math

    from pymybot.world_spec import load_world_spec, parse_structure_topology

    base = parse_structure_topology((DEMO / "spider_sim.sql").read_text(encoding="utf-8"))
    scene = parse_structure_topology((DEMO / "spider_scene.sql").read_text(encoding="utf-8"),
                                     base_dir=DEMO)
    assert scene.servos == base.servos
    assert scene.controllers == base.controllers
    assert scene.buses == base.buses
    assert scene.cameras == base.cameras
    hero_demo = DEMO.parent / "sim_hero"
    robot = Robot.from_file(hero_demo / "hero_sim.sql", module_paths=MODULE_PATHS,
                            world_spec=load_world_spec(DEMO.parent / "hero_world.toml"))
    child = robot._instance_robots["spider"]
    assert not robot.sim.snapshot()["instance_world_poses"]["spider"]["quat"][2]
    with robot:
        assert child.state == "Active"
        daemon = child.registry.require("walk")
        assert daemon.target == "scripts/walk-drive.mt"
        first = daemon.wait_for_sample(timeout=8)
        second = daemon.wait_for_sample(after=first["count"], timeout=8)
        assert second["count"] != first["count"]
        assert second["last"]["result"] == "OK"
        snap = robot.sim.snapshot()
        pose = snap["instance_world_poses"]["spider"]
        # The simulator-only motion driver moves the body; leg servos animate.
        assert math.hypot(pose["position"][0] + 0.85, pose["position"][2] - 0.18) > 0.03
        assert abs(pose["position"][1]) < 0.05
        assert len(snap["instance_joints"]["spider"]) == 14
        assert any(abs(value - neutral) > 1e-3 for value, neutral in
                   zip(snap["instance_joints"]["spider"], child.sim.world.shape.neutrals))
        assert not any(joint.id == "left_shoulder" for joint in robot.sim.world.shape.joints)
    assert not daemon._thread.is_alive()
    assert child.state == "Inactive"


def test_spider_character_events_use_system_movement_and_diagonal_actions():
    import math

    from pymybot.bindings import resolve_binding_script
    from pymybot.matrix import parse_matrices
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    spec = load_world_spec(DEMO / "spider_world.toml")
    rig = build_rig_from_spec(spec)
    motion = rig.motion()
    assert motion is not None
    # The spider model faces -Z; system forward/right and positive-left yaw
    # follow its visual facing direction rather than simulator +X.
    assert motion.heading_offset == -90.0 and motion.yaw_invert is True
    motion.hold(forward=0.3)
    assert abs(rig.world.vx) < 1e-9 and abs(rig.world.vz + 0.3) < 1e-9
    motion.hold(right=0.2)
    assert abs(rig.world.vx - 0.2) < 1e-9 and abs(rig.world.vz) < 1e-9
    rig.world.step(1 / 60)
    assert abs(rig.world.x - 0.2 / 60) < 1e-9
    motion.hold(yaw_rate=30.0)
    assert abs(rig.world.yaw_rate + math.radians(30.0)) < 1e-9
    motion.hold()

    def action_rows(text):
        matrix = parse_matrices(text)[0]
        while not matrix.data:
            assert len(matrix.children) == 1
            matrix = matrix.children[0]
        return matrix

    script_root = Path(spec.model_path).parent
    for rule in spec.events:
        if rule.script:
            resolve_binding_script(script_root, rule.script)
        if rule.final:
            resolve_binding_script(script_root, rule.final)
    keys = {rule.key: rule for rule in spec.events if rule.event == "key"}
    expected_keys = {
        "w": ("scripts/walk-fl.mt", {"forward": 0.4}),
        "s": ("scripts/backward.mt", {"forward": -0.12}),
        "a": ("scripts/left-move.mt", {"right": -0.06}),
        "d": ("scripts/right-move.mt", {"right": 0.06}),
        "Space": ("scripts/stand.mt", {}),
    }
    assert set(keys) == set(expected_keys)
    for key, (script, move) in expected_keys.items():
        assert keys[key].script == script and keys[key].mode == "keep"
        assert keys[key].move == move
        assert (DEMO / script).is_file()
    assert keys["w"].final == keys["s"].final == "scripts/stand.mt"

    combos = {frozenset(rule.keys): rule for rule in spec.events if rule.event == "combo"}
    expected_combos = [
        (("w", "a"), "scripts/walk-diag-fl.mt", {"forward": 0.12, "right": -0.06}, "left"),
        (("w", "d"), "scripts/walk-diag-fr.mt", {"forward": 0.12, "right": 0.06}, "right"),
        (("s", "a"), "scripts/walk-diag-bl.mt", {"forward": -0.12, "right": -0.06}, "left"),
        (("s", "d"), "scripts/walk-diag-br.mt", {"forward": -0.12, "right": 0.06}, "right"),
    ]
    assert set(combos) == {frozenset(keys) for keys, *_ in expected_combos}
    signatures = set()
    for combo_keys, script, move, lead in expected_combos:
        rule = combos[frozenset(combo_keys)]
        assert rule.script == script and rule.mode == "keep"
        assert rule.final == "scripts/stand.mt"
        assert rule.move == move
        assert math.hypot(move["forward"], move["right"]) < 0.4
        text = (DEMO / script).read_text(encoding="utf-8")
        assert "motion." not in text and "steer." not in text
        assert "@while(1==1)" in text
        matrix = action_rows(text)
        assert len(matrix.data) == 16 and len(matrix.header) == 9
        assert [head.split(".")[0] for head in matrix.header[:8]] == [f"s{i}" for i in range(1, 9)]
        assert matrix.data[0][-1] == "60"
        first = [int(value) for value in matrix.data[0][:8]]
        if lead == "left":
            assert first[3] > 0 or first[5] > 0
        else:
            assert first[1] > 0 or first[7] > 0
        signatures.add(tuple(tuple(row) for row in matrix.data))
    assert len(signatures) == 4

    for name in ("walk-fl.mt", "backward.mt", "left-move.mt", "right-move.mt"):
        text = (DEMO / "scripts" / name).read_text(encoding="utf-8")
        assert "motion." not in text and "steer." not in text
        assert "@while(1==1)" in text
        assert len(action_rows(text).data) == 16
    stand = (DEMO / "scripts" / "stand.mt").read_text(encoding="utf-8")
    assert "@while(1==1)" not in stand and "motion." not in stand and "steer." not in stand
    assert len(action_rows(stand).data) == 1


def test_autonomous_start_failure_stops_waiting_daemons(monkeypatch):
    import pytest

    from pymybot.errors import DriverError

    robot = _autonomous_spider()
    left, right = robot._instance_robots.values()

    def fail(**_):
        raise DriverError("simulated build failure")

    monkeypatch.setattr(right, "_activate", fail)
    with pytest.raises(DriverError, match="fuxi-right.*simulated build failure"):
        robot.active()
    daemon = left.registry.require("idle_wave")
    assert daemon.slot.snapshot()["count"] == 0
    assert not daemon._thread.is_alive()
    assert robot.state == left.state == "Inactive"
    assert robot.sim._clock_thread is None


def test_abort_stops_autonomous_instances_with_the_player():
    robot = _autonomous_spider()
    with robot:
        children = tuple(robot._instance_robots.values())
        workers = [child.registry.require("idle_wave") for child in children]
        result = robot.abort("test scene abort")
        assert result["aborted"]
        assert all(child.state == "Aborted" for child in children)
        assert all(not worker._thread.is_alive() for worker in workers)
        assert robot.sim._clock_thread is None


def test_autonomous_hal_cannot_use_host_network_or_camera():
    robot = _autonomous_spider()
    child = robot._instance_robots["fuxi-left"]
    assert child.allow_hardware is False
    assert child.hal.call("tcp_open", "127.0.0.1", 7) == -1
    assert "simulation-only" in child.hal.call("last_error")
    assert child.hal.call("camera_open", 0) == -1
    assert child.hal.call("uart_open", "loop://", 9600) == -1
