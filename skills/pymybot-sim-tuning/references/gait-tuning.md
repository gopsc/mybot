# 仿真步态调优实战参考

Source: 运动学与支撑模型以 `pymybot/sim.py`（`SimWorld._advance` / `_leg_support` / `_planted` / `_foot` / `joint_max_rate`）为准；结构与关节/舵机约束以 `pymybot/world_spec.py`、`demos/sim_spider/spider_sim.sql`、`demos/sim_spider/spider_world.toml` 为准；真实驱动链路见 `pymybot/robot.py` 与 `tests/fixtures/basic`；示例步态见 [`demos/sim_spider/scripts/walk-fl.mt`](../../../demos/sim_spider/scripts/walk-fl.mt)。

## 1. 模型里必须知道的事实

### 1.1 舵机指令 → 关节值

结构 SQL 的 `Servo` 行按 `Servo.lua` 处理舵机指令 `c`：

1. `a = c + offset`；
2. 钳位到 `[abs(min), abs(max)]`（`min` 为 `-` 时按 0）；
3. 若 `max < 0`：`a = 180 - a`；
4. 再钳位到 `[0, 180]`。

`PCA9685.lua` 把角度转成 12 位 off 计数，`PCA9685Sim.off_to_angle` 再解码回关节目标（约 ±0.1° 量化误差）。世界 spec 中 `mirror = true` 的关节在运动学里会用 `_commanded()`/`_driven()` 再还原安装方向；`neutral` 是静止角，实际位移是 `commanded - neutral`。

对示例蜘蛛：`s1/s5` 的 `max=90`，`s3/s7` 的 `max=-90`（反向），因此四条腿的髋指令有效范围都是 `0..90`，写 `>90` 会全部钳成 90；大腿 `s2/s4/s6/s8` 的中立角为 0，正值抬腿。

### 1.2 运动学与支撑模型（kinematic 后端）

`pymybot/sim.py`：

- 髋摆角 `theta = commanded - neutral`；大腿抬升 `elevation = _thigh_lift(thigh, spec)`；`phi = splay + elevation`。
- 脚在身体系的位置：
  - `x` 在摆髋时**不变**（公式里只有 `hip_x + reach*cos(yaw)`）；
  - `z` 变化 `-body_drop * sin(theta)`，所以**减小髋指令（从 90 往下）让脚相对身体向后（+z）移动**，着地脚会推机体向前（-z）。
- 单腿支撑高度：

```text
height = stand_height
       - body_drop * (1 - cos(theta))
       - limb * (cos(splay) - cos(splay + elevation))
```

  它被钳在 `[0.03*scale, 0.30*scale]`。髋偏离中立角也会降低支撑高度！如果一条腿髋角比其它站立腿大太多，支撑高度差超过 `stance_tolerance`（默认 0.003 m）时，`_planted()` 会把站立的腿误判成离地，导致推进/旋转异常。

- `_support_height()`：`quadruped_kinematic` 取所有腿平均；`static_support` 取最大。`_planted()` 用 `_leg_support(i) >= support_height - stance_tolerance` 判定。
- 着地腿用 `_solve_twist()` 解算刚体平移和 yaw：着地脚相对身体向后扫，机体向前（-z）；不对称的脚位移会产生 yaw 漂移。
- 关节目标变化速度由 `joint_max_rate(index)` 限制：优先该关节 `[[joints]].max_rate`，否则 `[physics].max_rate`（示例蜘蛛 180 deg/s）；目标跳变超过限速时实际关节会滞后。

### 1.3 两后端差异

- `kinematic`：上面的解析模型，确定且快，适合批量搜索。
- `mujoco`：真实刚体动力学；kinematic 里能走的步态（尤其只留下对角双腿支撑的 trot）在 MuJoCo 里可能因无平衡控制而原地不动或摔倒。改脚本前先确认目标场景 `[physics].backend`；`demos/sim_spider/spider_world.toml` 默认 kinematic。

## 2. 可复现的评估工装骨架

核心不是直接读脚本求导，而是复用真正的 `SimWorld`。下面是搜索阶段用的精简流程（评估时把速率/角度语义对齐）：

```python
import math
from pathlib import Path
from pymybot.world_spec import load_world_spec, apply_structure
from pymybot.sim import build_rig_from_spec

root = Path(".")
demo = root / "demos" / "sim_spider"
sql = (demo / "spider_sim.sql").read_text(encoding="utf-8")
spec = apply_structure(load_world_spec(demo / "spider_world.toml"), sql)

# 舵机名 -> 结构 max（按 spider_sim.sql）与关节下标
MAXES = {"s1": 90, "s3": -90, "s5": 90, "s7": -90, **{f"s{i}": 180 for i in (2,4,6,8,9,10,11,12,13,14)}}
NAMES = [f"s{i}" for i in range(1, 15)]

def to_joint(name, command):
    mx = MAXES[name]
    a = max(0.0, min(abs(mx), float(command)))
    if mx < 0:
        a = 180.0 - a
    a = max(0.0, min(180.0, a))
    # 可省略 PCA9685 量化，或用 floor((0.5+2*a/180)*4096/20) 再解码
    return a

def run_rows(rows, delays_ms, cycles=50, discard=5):
    rig = build_rig_from_spec(spec)  # 注意：apply_structure 后的 spec 不再传 structure
    w = rig.world
    idx = {name: w.shape.joint_index(name) for name in NAMES}
    def apply(row):
        for name, cmd in zip(NAMES, row):
            w.set_joint(idx[name], to_joint(name, cmd))
    apply(rows[0])
    marks = []
    for cyc in range(cycles):
        x0, z0 = w.x, w.z
        for i, (row, delay) in enumerate(zip(rows, delays_ms)):
            if not (cyc == 0 and i == 0):
                apply(row)
            w.step(delay / 1000.0)
        if cyc >= discard:
            marks.append((x0 - w.x, z0 - w.z, math.degrees(w.yaw)))
    # 每周期位移 = sum(-dz)/len；同时记录 w.roll/pitch/y 峰值
    return marks
```

要点：

- 直接调用 `world.step(delay)` 复刻节拍；真实运行中每行还有驱动调用开销，最后要用 `Robot` 复核。
- 每个候选都从干净世界开始；至少 50–100 周期才能发现慢性 yaw 漂移/发散。
- 诊断时打印 `w.targets` vs `w.joints`、`w._planted()`、`w._foot(k)`；如果着地集合里出现比抬起腿更低的支撑，检查髋幅度导致的高度差。

## 3. 波 gait 参数化模板

四腿 wave gait（相位差 90°，同一时刻一条腿摆动）的生成方式：

```text
N 行/周期，行延时 = T/N；四腿相位 p[leg] ∈ {0, 0.25, 0.5, 0.75}
对每行 k、每条腿：
  u = (k/N - p[leg]) % 1
  if u < swing_frac:          # 摆动（默认 0.25）
    phi = u / swing_frac      # 0..1
    hip = low + (high-low) * 线性/smooth(phi)   # 低→高，脚向前复位
    thigh = lift * 梯形或正弦包络              # 抬腿
  else:                       # 支撑
    phi = (u - swing_frac) / (1 - swing_frac)
    hip = high - (high-low) * phi             # 高→低，脚后蹬推机体
    thigh = 0
```

`high` 取不超过 `abs(max)` 的值（蜘蛛 90），`low = high - dtheta` 不低于 0。腿的相位顺序可以尝试全部排列（固定第一条避免循环等价重复）；顺序会影响直行性/姿态。

### 推荐搜索范围（示例蜘蛛）

| 参数 | 试过范围 | 经验 |
| --- | --- | --- |
| `N` 行/周期 | 8 / 10 / 12 / 16 | 16 最平滑、速度最好；8 行太粗且在真实链路里每行调用开销占比更高 |
| `T` | 0.4–1.2 s | 太短会撞上 `max_rate`（180°/s），太长则单位时间步数太少 |
| `dtheta` | 10–44° | 超过约 32–36° 时支撑高度差容易让 `_planted()` 误判；先从 24–32° 扫 |
| `lift` | 18–30° | 必须让摆动腿的支撑高度低于 `stance - tolerance`；26° 清晰可见且稳定 |
| 腿序 | 24 排列（固定 rb 后 6 种） | 示例中 `rb → rf → lb → lf` 速度/直行综合最好 |
| 包络 | 梯形/正弦/平台 | 离散采样下梯形/平台通常比正弦推进更足 |

评分示例（按稳态每周期平均）：

```text
speed = mean(-dz) / (T)
lat   = |mean(-dx)| / T
score = speed - 0.5*lat - 0.03*|yaw_end| - 惩罚(roll/pitch/y_range 超阈值)
```

不要只看 `speed`：优化中曾出现更大的 `dtheta` 让 yaw/roll 发散或依赖错误着地判定；把稳定性作为硬约束/惩罚。

## 4. `walk-fl.mt` 实战案例

### 旧脚本（8 行 × 60 ms）

- 髋指令包含 `94, 98, 102`，超过 `s1/s5` 的 90 上限；`s3/s7` 反向安装同样被钳到 90。
- 实际有效髋摆幅只有约 12°，加上落地/抬腿边界不干净，稳态约 `3.05 cm/周期`、`0.064 m/s`（理想仿真）。
- 每行重复写云台 `s9/s10` 和爪夹 `s11..s14`，真实 `Robot.run` 下每轮 120 次驱动调用额外拖慢节拍。

### 新脚本（16 行 × 50 ms = 0.8 s）

- 腿序 `rb → rf → lb → lf`；髋 `[58, 90]`（`dtheta = 32°`）；抬腿大腿 26°；梯形包络。
- 只写 `s1..s8`（髋+大腿）；云台/爪夹由其它动作或初始姿态决定。
- 整数化后 100 周期仿真：约 `6.5 cm/周期`、`0.082 m/s`；稳态 `x` 漂移很小，最大 roll ≈ `0.52°`、pitch ≈ `0.09°`，高度波动约 `9 mm`。
- 真实 `Robot.from_file + Robot.run` 链路（解释执行）每周期约 `0.057–0.065 m`，比旧脚本约 `0.031 m/周期` 明显提升；墙钟每轮约 1 s（理想 0.8 s + 驱动调用开销）。

新脚本内容可直接看 [`demos/sim_spider/scripts/walk-fl.mt`](../../../demos/sim_spider/scripts/walk-fl.mt)。

## 5. 定稿检查清单

1. [ ] 所有舵机指令在 `[abs(min), abs(max)]` 内，反向安装列已按驱动语义核对。
2. [ ] 抬腿阈值：`_planted()` 中只排除当前摆动腿（或预期的摆动组）。
3. [ ] 目标变化速率 ≤ 各关节 `joint_max_rate()`（`[[joints]].max_rate` 或 `[physics].max_rate`）。
4. [ ] 50+ 周期仿真：前进明显、横向/ yaw 漂移可接受、roll/pitch/高度波动稳定。
5. [ ] 循环首尾连续（Daemon 重复执行无跳变）；必要时保留 `spk.delay` 节拍列。
6. [ ] 用真实 `Robot` 链路跑至少 2–3 周期，确认实际位移与耗时；去掉无关驱动列。
7. [ ] `python -m pymybot check --robot <sql> --input <mt> --module-path ... --module-path ...` 通过。
8. [ ] 目标场景若是 MuJoCo，单独在 MuJoCo 后端验证；不要用 kinematic 结果代替。
