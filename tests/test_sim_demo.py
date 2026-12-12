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
            assert not before.devices()
            server.requests[2] = {"hooks": []}
            await server.m_session_activate(2, robot, cancel)
            active = server.active_rig
            assert active is server.robot.hal.sim is server.sim_rig()
            assert active is not before and active.devices()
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
