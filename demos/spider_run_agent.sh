#!/bin/sh
# Agent 驱动四足蜘蛛。原脚本指向已迁 dnfs 的 robots/spider1.sql 并带 --allow-hardware；
# 现改用仓库内的 sim:// 仿真结构 demos/sim_spider/spider_sim.sql，不碰硬件，
# 也不需要 --allow-hardware。在仓库根目录运行，python 需在 PATH 中
# （Windows 虚拟环境是 .venv/Scripts/python，不是 .venv/bin/python）。
set -e

# 静态检查：不需要模型、网络或硬件。
python -m pymybot check \
  --robot demos/sim_spider/spider_sim.sql \
  --module-path demos/sim_spider/modules \
  --input demos/sim_spider/scripts/wave.mt

# Agent 回合：需要 MYBOT_MODEL 与对应的 API key 环境变量（会发出模型请求）。
python -m pymybot --no-gui agent \
  --robot demos/sim_spider/spider_sim.sql \
  --module-path demos/sim_spider/modules \
  --scripts-dir demos/sim_spider/scripts \
  --camera-var spider_cam \
  --task "运行 wave 动作，然后读取机器人状态并描述蜘蛛做了什么"
