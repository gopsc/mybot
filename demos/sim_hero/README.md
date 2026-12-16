# 游侠主角仿真演示（SCSCL 总线舵机）

游侠是两足可行走的角色，使用与真机同构的 **UART + SCSCL 总线舵机** 结构变量
（`UART.py` / `SCSCL.lua` / `Timer.lua`），不使用 `motion` / `Steer` 这类仅模拟器
可用的速度器件，也不需要 `--allow-hardware`。唯一区别是 UART 的 `path` 写成
`sim://hero`：HAL 把该 UART 路由到进程内 `SimWorld` 的 `SCSCLSim`，按飞特
FT-SCS 帧（PING / READ / WRITE）驱动关节目标。

## 文件

| 文件 | 作用 |
| --- | --- |
| `hero.toml` | 两足模型：6 个关节（左右髋/膝/脚）、运动学物理参数、分层服饰与腿部枢轴 |
| `hero_sim.sql` | 仿真的等效真机结构：1 条 `sim://hero` UART 总线 + 6 路 SCSCL（站号 1..6）+ Timer `beat` |
| `scripts/walk.mt` | 前进动作：3 个交替步态周期 + 单脚支撑回到中立站姿 |
| `scripts/stand.mt` | 回到中立站姿 |
| `../hero_world.toml` | 场景入口：hero 主实例 + 蜘蛛挂载实例 |

## 通道与位置

SCSCL 动作参数 `position` 为 0..1023 步（结构里的 `max/min/offset` 在
`SCSCL.lua` 内按步数处理）；仿真器把目标位置线性映射到 0..180°，
**512 约等于 90°**（两侧各 ±180° 附近的小数舍入由驱动限幅处理）。

| SCSCL 变量 | 站号 | 关节 | 用途 |
| --- | --- | --- | --- |
| `left_hip` | 1 | `left_hip` | 左髋前后摆 |
| `left_knee` | 2 | `left_knee` | 左膝抬腿 |
| `left_foot` | 3 | `left_foot` | 左脚（预留，步态中保持 512） |
| `right_hip` | 4 | `right_hip` | 右髋前后摆 |
| `right_knee` | 5 | `right_knee` | 右膝抬腿 |
| `right_foot` | 6 | `right_foot` | 右脚（预留） |

## 运行（本地文件系统）

模块路径同时提供 dnfs `basic` 的离线精简副本（含 `UART.py`、`SCSCL.lua`、
`Timer.lua`）和蜘蛛附属实例需要的 `Camera.py` 等模块：

```sh
python -m pymybot run --source filesystem \
  --robot demos/sim_hero/hero_sim.sql \
  --world demos/hero_world.toml \
  --input demos/sim_hero/scripts/walk.mt \
  --module-path demos/sim_spider/modules \
  --module-path tests/fixtures/basic
```

GUI：

```sh
python -m pymybot gui --source filesystem \
  --robot demos/sim_hero/hero_sim.sql \
  --world demos/hero_world.toml \
  --module-path demos/sim_spider/modules \
  --module-path tests/fixtures/basic
```

## 在 dnfs 中运行

需要把本目录的 `hero.toml`、`hero_sim.sql`（作为结构 `hero.sql` 的节点内容）与
`scripts/walk.mt` 发布到 dnfs 树上，并让场景入口 `world` 使用
`backend = "kinematic"`（走路基于运动学支撑/锁地模型）。驱动组使用 `basic`
中的 `UART.py`、`SCSCL.lua`、`Timer.lua`。GUI 的按键绑定脚本可指向
`scripts/walk.mt` 或 `scripts/stand.mt`。
