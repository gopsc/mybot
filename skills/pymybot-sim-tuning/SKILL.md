---
name: pymybot-sim-tuning
description: 在 pymybot 模拟器（game 分支，纯表现层）中量化诊断并改进关节动作脚本或模拟器专用运动驱动参数（如 walk-fl.mt / walk-drive.mt）；先对齐结构 SQL 的舵机限位/镜像/关节映射，再按动作只驱动视觉、机身靠 motion 驱动位移的语义调参，最后用真实 Robot 驱动链路和 check 复核。写或调 .mt 动作、发现“走不动/位移不对/关节动作不自然”时先读本技能。
---

# pymybot 仿真动作与驱动调优（game 分支）

> 目标：把“看起来不对”变成可测量、可复现的仿真指标，再据此改脚本或驱动参数。
> 完整评估脚本、寄存器换算和示例见 `references/gait-tuning.md`。

## 适用场景

- 在 `.mt` 里调步态/摆臂/尾部等动作脚本，或调 `motion.forward` / `steer.yaw_rate` / `motion.height` 驱动参数；
- 症状：动作只摆腿但机身不动、位移方向/速度不对、转向角度不对、关节跟不上目标或“撞限位”；
- 前提：脚本通过结构 SQL 的舵机驱动经 HAL sim 写入 `SimWorld`；`sway`/内部视觉关节只改变画面。

## 核心原则

1. **先分清动作与位移**：本分支没有物理引擎。舵机动作只改变关节值与 3D 视觉，不会推动机身、倾斜、下落或产生接触响应；机身 `x/z/yaw/y` 只由模拟器专用 `motion` 器件（`motion.forward/right`、`steer.yaw_rate`、`motion.height`）的保持量积分。
2. **先对齐结构，再看脚本**：脚本列名对应 `Servo`/`SCSCL` 行的 `max/min/offset/channel` 与世界 spec 关节 `neutral`/`index`/`max_rate`；符号、限位和索引没对齐时，参数搜索无意义。
3. **先测量旧脚本，不先改**：用真实 `SimWorld` 逐拍跑出关节目标/实际值、`motion._motion_hold`、机身 `x/z/yaw/y` 和 `max_rate` 滞后，再定位问题。
4. **尊重限速与固定步进语义**：目标跳变受 `max_rate` 限制；每次非零 `motion.forward/right` 写入只移动器件 `step_distance`（默认 0.1 m）后自动停下，速度只决定耗时；`steer.yaw_rate` 偏航保持仍持续到写 `0`/`stop`。动作脚本只在首行写非零速度、后续行用 `?`（不重复触发），末行写 `0` 清零；`step_distance = 0` 才恢复连续保持。
5. **最后用真实链路复核**：直接 `world.set_joint` + `MotionSim.i2c_write` 的评估器只用于搜索；定稿后用 `Robot` + 真实驱动（`Servo.lua`/`PCA9685.lua`/`SCSCL.lua`/`Timer.lua`/`Motion.py`/`Steer.py`）跑一遍并过 `python -m pymybot check`。

## 工作流

### 1. 对齐脚本列与硬件/关节约定

- 在结构 SQL（例如 `demos/sim_spider/spider_sim.sql`、`demos/sim_hero/hero_sim.sql`）核对每个舵机的 `max`、`min`、`offset`、`channel`；`max < 0` 表示驱动输出 `180 - a`，对应世界关节 `mirror = true`。
- 对照 world spec 的 `[[joints]]` 的 `index`、`neutral`、`role`；`internal = true` 的关节是纯视觉表现层，不要求结构舵机行。
- 注意限位：蜘蛛髋 `s1/s5` 的 `abs(max)` 为 90，`s3/s7` 反向安装，脚本写 >90 会被钳到 90。
- 需要机身位移时，确认结构 SQL 声明了 `Motion`/`Steer` 表（或场景包装里的表），并且对应 `motion` 器件路径与表里 `path` 一致。

### 2. 搭可复现的评估工具

用 `pymybot.world_spec.load_world_spec` + `pymybot.sim.build_rig_from_spec(spec, structure=sql)` 构造与真实运行一致的 `SimWorld`：

- 按驱动语义把舵机指令映射成关节目标（限位、反向、PCA9685/SCSCL 量化）；
- 每行先设置目标，并按动作里的 `motion.*`/`steer.*` 单元格写对应寄存器，再 `world.step(delay_ms / 1000)`；
- 记录每周期 `(dx, dz, dyaw)`、实际关节与目标差、是否残留 `_motion_hold`；
- 检查动作视觉：关节是否平滑到达目标（`max_rate`）、姿态是否自然、是否超出机械限位。

### 3. 诊断旧脚本

至少检查：

- 舵机指令是否超过 `abs(max)` 被钳位；
- 实际关节是否跟不上目标（`max_rate` 默认 180 deg/s，SCSCL/脚本行间隔是否够）；
- 动作是否缺少 `motion.forward`/`steer.yaw_rate` 列（只摆腿不会产生位移）；
- 前进/侧向列是否只在首行写非零值、后续行用 `?`；每行重复写非零值会触发多次固定步进导致越走越远；
- 驱动列是否在末行/站立脚本里清零；`walk-drive.mt` 等循环脚本是否每轮只触发一次固定步进；
- 转向脚本的 `steer.yaw_rate` 符号（正值左转）与期望方向是否一致，持续时间 × 角速度是否等于目标角度。

### 4. 参数化候选并搜索

四足 wave gait 的视觉参数包括周期 `T`、每行延时、相位顺序、髋摆动区间、抬腿大腿角、包络（梯形/正弦/平台）；位移参数包括 `motion` 器件的 `step_distance`（每次固定距离）、触发步进时的速度值（只影响完成耗时）、`steer.yaw_rate` 与持续时间。用仿真评分筛选，例如：

```text
score = 目标位移达成 − 0.5·|横向漂移| − 0.03·|yaw 误差| − 惩罚(残留速度/关节滞后/超限)
```

优先选：位移/转角准确、方向正确、循环首尾连续、所有指令合法、目标角速度不超过 `max_rate`、视觉姿态平稳。若脚本还要给真实机器人复用，注意真机没有 `motion` 驱动，机身不会自动前进。

### 5. 定稿与复核

- 角度取整后重新仿真确认性能不下降；
- 减少无关驱动列（例如走路只写 `s1..s8` 和 `motion.forward`）以降低解释执行/驱动调用开销；
- 用 `Robot.from_file`/`Robot.run` 跑真实链路，测量每周期位移与墙钟耗时；
- 用 `python -m pymybot check --robot ... --input ... --module-path ... --module-path ...` 做静态校验，并跑相关 `tests/test_sim_*.py`。

## 高频翻车点

| 现象 | 根因 | 处理 |
| --- | --- | --- |
| 只摆腿机身不动 | 动作脚本没有写 `motion.*` 驱动列 | 在动作里增加 `motion.forward` 等列，并确认结构有 `Motion` 表 |
| 移动太远/一直走 | 后续行重复写非零 `motion.forward/right` 触发多次固定步进，或 `step_distance = 0` | 只在首行写非零、后续行用 `?`；末行写 `0` 或 `motion.stop`；需要小步就调小 `step_distance` |
| 走了一段就停但脚本还没结束 | 正常：线性命令默认固定走 `step_distance`（0.1 m）后自动停下 | 优化视觉步态节奏与完成的 0.1 m 匹配；连续移动才设 `step_distance = 0` |
| 转向角度不对/反了 | `steer.yaw_rate` 符号或持续时间错 | 正值左转；目标角度 ≈ 角速度 × 有效保持时间 |
| 转向后前进方向偏 | 前进保持按写入时朝向投影；朝向变了需重新写 `motion.forward` | 转向结束后再触发下一次固定步进 |
| 髋摆幅看着够大但不动/被压平 | 指令超过 `abs(max)` 被 `Servo.lua`/`SCSCL.lua` 钳位 | 先反推有效范围，髋只在合法区间内调 |
| 关节动作抖动/跟不上 | 行延时太短、目标跳变超过 `max_rate` | 加大延时或平滑过渡；检查关节 `max_rate` |
| 位移/朝向看起来“穿模”或姿态奇怪 | 动作只驱动视觉，驱动只管机身平移/转向 | 按视觉效果调步态频率与速度匹配，不依赖物理接触 |

## 参考

- 完整可复现评估脚本、寄存器换算、公式与 `walk-fl.mt` / `walk-drive.mt` 案例：`references/gait-tuning.md`。
