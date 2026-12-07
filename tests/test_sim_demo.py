"""End-to-end: demo MT -> PCA9685 frames -> HAL sim -> shared SimWorld."""
from pathlib import Path

import pytest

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
    # 最终姿态：hip 90 / thigh 60 / claw 25，四条腿都应收到同一目标
    assert abs(rig.world.targets[0] - 90) <= 1
    assert abs(rig.world.targets[1] - 60) <= 1
    assert abs(rig.world.targets[2] - 25) <= 1
    assert abs(rig.world.targets[9] - 90) <= 1
    rig.world.step(1.0)
    args = spider_joint_args(rig.snapshot()["joints"])
    assert args is not None
    hip, thigh, claw, yaw, pitch = args
    assert all(abs(value - 90) <= 1 for value in hip)
    assert all(abs(value - 60) <= 1 for value in thigh)
    assert all(abs(value - 25) <= 1 for value in claw)
    assert abs(yaw - 90) <= 1 and abs(pitch - 90) <= 1


def _run_phase(phase):
    rig = default_spider_rig()
    robot = Robot((DEMO / "spider_sim.sql").read_text(encoding="utf-8"),
                  module_paths=[DEMO / "modules"], sim=rig)
    robot.active()
    try:
        action = ("@Action\n"
                  "spider.hip spider.thigh spider.claw spider.yaw spider.pitch spider.phase;\n"
                  f"90 60 25 0 0 {phase};\n"
                  "@\n")
        robot.run(action, base_dir=str(DEMO / "scripts"), timeout=10)
    finally:
        robot.deactivate()
    return rig


def test_trot_swings_the_diagonal_pairs_together():
    # phase 0: rb and lf (one diagonal pair) are forward, lb and rf are back
    rig = _run_phase(0)
    assert abs(rig.world.targets[0] - rig.world.targets[6]) <= 1
    assert rig.world.targets[0] - rig.world.targets[3] > 20


def test_trot_lifts_the_forward_swinging_pair():
    # phase 90: lb (leg 1) and rf (leg 3) swing forward and fold their thigh
    rig = _run_phase(90)
    assert rig.world.targets[4] < 55 and rig.world.targets[10] < 55
    assert abs(rig.world.targets[1] - 60) <= 1
    assert abs(rig.world.targets[7] - 60) <= 1


@pytest.mark.parametrize("bindings,yaw,pitch", [
    ({}, 90, 90),                          # no injection: back to centre
    ({"H": "30", "V": "-15"}, 120, 75),    # right + up
    ({"H": "-45", "V": "45"}, 45, 135),    # left + down, at the limits
])
def test_head_mt_injects_horizontal_and_vertical_offsets(bindings, yaw, pitch):
    """head.mt drives only the gimbal: joints 12/13 = 90 + H / 90 + V."""
    rig = default_spider_rig()
    robot = Robot((DEMO / "spider_sim.sql").read_text(encoding="utf-8"),
                  module_paths=[DEMO / "modules"], sim=rig)
    robot.active()
    try:
        robot.run((DEMO / "scripts" / "head.mt").read_text(encoding="utf-8"),
                  base_dir=str(DEMO / "scripts"), vars=bindings, timeout=10)
    finally:
        robot.deactivate()
    assert abs(rig.world.targets[12] - yaw) <= 1.0
    assert abs(rig.world.targets[13] - pitch) <= 1.0
    # the legs stay put: head.mt only moves the camera
    assert all(abs(value - neutral) <= 1.0
               for value, neutral in zip(rig.world.targets[:12],
                                         [90, 60, 25] * 4))