---
name: pymybot-sim-tuning
description: 在 pymybot 模拟器中量化诊断并改进步态或关节动作脚本（如 walk-fl.mt）；先对齐结构 SQL 的舵机限位/镜像与 SimWorld 运动学，再用可复现的仿真评估脚本搜索参数，最后用真实 Robot 驱动链路与 check 复核。写或调 .mt 步态、发现“走得不好”或关节动作不自然时先读本技能。
---

# pymybot 仿真步态调优

> 目标：把“看起来走得不好”变成可测量、可复现的仿真指标，再据此改脚本，而不是凭感觉猜角度。完整评估代码、公式推导和 `walk-fl.mt` 实战记录见 `references/gait-tuning.md`。

## 适用场景

- 调 `.mt` 步态/摆臂/尾部等周期动作脚本，尤其在 pymybot 仿真或 `sim://` 演示里。
- 症状：位移很小、原地抖动、走偏、腿抬不起来、关节“撞限位”、机身乱歪。
- 前提：脚本通过结构 SQL 的舵机驱动经 HAL sim 写入 `SimWorld`；纯视觉 `sway` 不是物理关节。

## 核心原则

1. **先对齐结构，再看脚本**：脚本列名 → Servo 表 `max/min/offset/channel` → 是否反向安装 → 世界 spec 的关节 `neutral`/`index`/`max_rate`。符号、限位和索引没对齐时，任何参数搜索都是错的。
2. **先测量旧脚本，不先改**：用真实 `SimWorld` 逐拍跑出关节目标/实际值、着地腿、脚位置、前进位移、yaw/roll/pitch，再定位瓶颈。
3. **数据驱动搜索**：把步态参数化，批量仿真筛选；指标同时看前进速度、横向偏移、yaw 漂移、roll/pitch 和高度波动，不能只看速度。
4. **尊重物理/限速**：目标跳变会被 `max_rate` 限速；髋角变化还会改变支撑高度和 `_planted` 判定，过大摆幅会把支撑腿误判成离地。
5. **最后用真实链路复核**：直接 `world.set_joint` 的评估器只用于搜索；定稿后再用 `Robot` + 真实驱动（`Servo.lua`/`PCA9685.lua`/`Timer.lua`）跑一遍，并过 `python -m pymybot check`。

## 工作流

### 1. 对齐脚本列与硬件约定

- 在结构 SQL（例如 `demos/sim_spider/spider_sim.sql`）核对每个舵机的 `max`、`min`、`offset`、`channel`；`max < 0` 表示驱动输出 `180 - a`，对应世界关节 `mirror = true`。
- 对照 world spec 的 `[[joints]]` 看 `index`、`neutral`、`role`；髋/大腿/爪的角色决定运动学里的作用。
- 注意写权限：`s1/s3/s5/s7` 这类髋关节的 `abs(max)` 可能只有 90，脚本写 94/102 会被钳位。

### 2. 搭可复现的评估工装

用 `pymybot.world_spec.load_world_spec` + `pymybot.sim.build_rig_from_spec(spec, structure=sql)` 构造与真实运行一致的 `SimWorld`：

- 按驱动语义把舵机指令映射成关节目标（限位、反向、PCA9685 量化）；
- 每行先设置目标，再 `world.step(delay_ms / 1000)`；
- 跑多个周期（稳态建议 50–100 周期，前几周期丢弃作为瞬态暖机）；
- 记录每周期 `(dx, -dz, dyaw)`、最大 `abs(roll/pitch)`、`y` 波动、实际关节与目标差、`world._planted()`、脚坐标。

### 3. 诊断旧脚本

至少检查：

- 目标指令是否超过 `abs(max)` 被钳位（例如髋指令 `>90`）。
- 实际关节是否跟不上目标（`max_rate` 默认 180 deg/s；看目标/实际差值）。
- 抬腿腿是否真的从 `_planted()` 消失，以及落地时是否仍在前后摆髋（造成反向拖动）。
- 云台/爪夹等未参与运动的列是否每行都在重复调用，实际运行时拖慢节拍。

### 4. 参数化候选并搜索

对四肢 wave gait，典型参数：周期 `T`、每周期行数 `N`、四腿相位顺序、髋摆动区间 `[high-dtheta, high]`、抬腿大腿角 `lift`、抬落曲线（梯形/正弦/平台）、每行延迟 `T/N`。用仿真评分筛选，例如：

```text
score = speed − 0.5·|横向漂移| − 0.03·|yaw|  （同时约束 roll/pitch/y 波动）
```

优先选：位移明显更大、直行性好、姿态平稳、循环首尾连续、所有指令在合法范围内，且目标角速度不超过 `max_rate`。若脚本要给真实机器人复用，还要警惕单腿/双腿抬起的静态稳定性；MuJoCo 和 kinematic 的结果可能完全不同。

### 5. 定稿与复核

- 角度取整后重新仿真确认性能不下降。
- 减少不必要的驱动列（例如走路只写 `s1..s8`）以降低解释执行/驱动调用开销，尤其当脚本由 Daemon 高频重复执行时。
- 用 `Robot.from_file`/`Robot.run` 跑真实链路测量每周期位移与墙钟耗时。
- 用 `python -m pymybot check --robot ... --input ... --module-path ... --module-path ...` 做静态校验，并跑相关 `tests/test_sim_demo.py`。

## 高频翻车点

| 现象 | 根因 | 处理 |
| --- | --- | --- |
| 髋摆幅看着够大但不走 | 指令超过 `abs(max)` 被 `Servo.lua` 钳到 90 | 先反推有效范围，髋只在合法区间内摆 |
| 偶尔原地打滑/倒走 | 抬腿腿未离开 `_planted()` 就开始前摆，或落地时还在摆髋 | 调整抬腿相位和髋摆动窗口；检查 `_planted()` |
| 加大摆幅反而更差 | 髋偏差降低 `_leg_support()`，支撑差超过 `stance_tolerance` | 控制髋幅度，或减小相位间支撑高度差 |
| 脚本理想仿真好，实际运行变慢 | 每行驱动调用过多，延迟被解释执行开销拉长 | 去掉无关列，必要时调整延时并实测墙钟时间 |
| 在 kinematic 里很快，MuJoCo 里倒了 | 两种后端动力学不同，双支撑/对角步态未验证 | 明确目标后端；MuJoCo 场景单独验证稳定性 |

## 参考

- 完整可复现评估脚本、公式、搜索参数、实测对照与 `walk-fl.mt` 案例：`references/gait-tuning.md`。
