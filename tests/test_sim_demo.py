"""End-to-end: demo MT -> PCA9685 frames -> HAL sim -> shared SimWorld."""
from pathlib import Path

from pymybot.robot import Robot
from pymybot.sim import default_spider_rig, spider_joint_args

DEMO = Path(__file__).resolve().parents[1] / "demos" / "sim_spider"


def test_demo_wave_drives_shared_sim_world():
    rig = default_spider_rig()
    robot = Robot((DEMO / "spider_sim.sql").read_text(encoding="utf-8"),
                  module_paths=[DEMO / "modules"], sim=rig)
    robot.active()
    try:
        outputs = robot.run((DEMO / "scripts" / "wave.mt").read_text(encoding="utf-8"),
                            base_dir=str(DEMO / "scripts"), timeout=15)
    finally:
        robot.deactivate()
    assert outputs and not any(item.get("error") for item in outputs)
    # 最终姿态：hip 90 / thigh 60 / knee 25，四条腿都应收到同一目标
    assert abs(rig.world.targets[0] - 90) <= 1
    assert abs(rig.world.targets[1] - 60) <= 1
    assert abs(rig.world.targets[2] - 25) <= 1
    assert abs(rig.world.targets[9] - 90) <= 1
    rig.world.step(1.0)
    args = spider_joint_args(rig.snapshot()["joints"])
    assert args is not None
    hip, thigh, knee, yaw, pitch = args
    assert all(abs(value - 90) <= 1 for value in hip)
    assert all(abs(value - 60) <= 1 for value in thigh)
    assert all(abs(value - 25) <= 1 for value in knee)
    assert abs(yaw) <= 1 and abs(pitch) <= 1