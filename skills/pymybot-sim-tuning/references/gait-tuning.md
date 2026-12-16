# 仿真动作与驱动调优参考（game 分支，纯表现层）

Source: 表现层插值与驱动语义以 `pymybot/sim.py`（`SimWorld._advance` / `_advance_joints` / `_update_visual_aux` / `command_velocity` / `MotionSim`）为准；结构与舵机约束以 `pymybot/world_spec.py`、`demos/sim_spider/spider_sim.sql`、`demos/sim_hero/hero_sim.sql` 及对应 world spec 为准；真实驱动链路见 `pymybot/robot.py` 与 `tests/fixtures/basic`；示例动作见 [`walk-fl.mt`](../../../demos/sim_spider/scripts/walk-fl.mt)、[`walk-drive.mt`](../../../demos/sim_spider/scripts/walk-drive.mt)、[`walk.mt`](../../../demos/sim_hero/scripts/walk.mt)。

## 1. 模型里必须知道的事实

### 1.1 舵机指令 -> 关节值

结构 SQL 的 `Servo` 行按 `Servo.lua` 处理指令 `c`：

1. `a = c + offset`；
2. 钳位到 `[abs(min), abs(max)]`（`min` 为 `-` 时按 0）；
3. 若 `max < 0`：`a = 180 - a`；
4. 再钳位到 `[0, 180]`。

`PCA9685.lua` 把角度转成 12 位 off 计数，`PCA9685Sim.off_to_angle` 解码回关节目标（约 ±0.1° 量化误差）；SCSCL 路径把 `0..1023` 映射到 `0..180°`（512 ≈ 90°）。世界 spec 里 `mirror = true` 的关节在运动学中按 `_commanded()`/`_driven()` 还原安装方向；`neutral` 是静止角。

示例蜘蛛：`s1/s5` 的 `max=90`，`s3/s7` 的 `max=-90`（反向），髋指令有效范围都是 `0..90`；大腿 `s2/s4/s6/s8` 中立角 0，正值表示抬腿。示例英雄：6 路 SCSCL 位置 512 对应 90°，`waist_roll`/`attack_*` 为纯视觉内部关节。

### 1.2 动作语义：纯视觉，不产生物理效果

本分支没有物理引擎（旧 `mujoco_backend` / `mujoco_camera`、`[physics.biped]`、`[physics.claw]`、`[physics.rigid_body]` 已移除，旧字段会在加载 world 时被严格拒绝）：

- `SimWorld.step(dt)` 只按子步把关节 `joints[i]` 以 `joint_max_rate(i)` 向 `targets[i]` 插值；目标由舵机/驱动写入；
- 视觉内部关节（`waist_roll`、`waist_pitch`、`attack_*`）由表现层根据关节目标计算（例如 `waist_roll = 0.20 * (左髋 - 右髋)`，双腿同时下蹲触发约 0.88 s 的长矛突刺时间线，峰值前倾约 40°）；
- 机身 `x/y/z/yaw/roll/pitch` 不因关节动作改变；`roll/pitch` 保持初始值，没有重力、支撑高度、倾侧、脚底摩擦/扭转、接触或碰撞；
- 机身移动只来自模拟器专用 `motion` 器件：在 `sim://` 总线上的 I2C 访问写速度；每次非零前进/侧向写入触发一次固定距离步进（`step_distance` 默认 0.1 m，`0` 为连续保持），走完自动清除线速度保持；速度值只决定走完这段距离要多久。写 `0` 清除对应轴，或 `motion.stop`/`steer.stop` 清零速度/偏航。

### 1.3 `motion` 寄存器

大端有符号 16 位，`100` 计数/单位，相对 `base`（默认与 `address` 相同，如 `0x30`）：

| 相对寄存器 | 含义 | 驱动参数（`Motion.py` / `Steer.py`） |
| --- | --- | --- |
| `base+1` | 前进速度 m/s（世界 +X 基向量按当前 yaw 投影） | `motion.forward` / `speed` / `walk` |
| `base+3` | 右向速度 m/s | `motion.right` |
| `base+5` | 偏航角速度 deg/s（正=左转，内部换算 rad/s） | `steer.yaw_rate` / `turn` / `left` / `right`，或 `motion.yaw_rate`/`turn` |
| `base+7` | 离地高度 m（直接设置 `y = ground_height + height`，不改 `vy`） | `motion.height` |

- `MotionSim._encode/_decode` 负责 100 倍缩放与 16 位补码；写入钳位到器件的 `max_speed` / `max_yaw_rate`；
- `command_velocity(forward=..., right=..., yaw_rate=..., step_distance=...)` 在写入时按当前 `world.yaw` 把机体前向/右向换算成世界系 `(vx, vz)` 并保存保持量；`step_distance > 0` 时线性部分累计走完该路程后自动清除，`yaw_rate` 保持不受影响；
- **固定步进与脚本写法**：`motion` 器件每次收到非零 `+1/+3` 写入都开启一次新的固定步进；若动作后续行继续写同一个非零值，走完会再次触发下一步导致移动过远。**一次性**脚本（如 `walk-drive.mt`）只在首行写非零 `motion.forward/right`，后续行用 `?`（`actions.py` 对 `?` 调用设备但不传参数，`Motion.py` 不写寄存器），末行写 `0`；**按住持续行走**脚本（如英雄 `walk.mt`）在 `@while(1==1)` 循环体内每行写非零速度持续刷新，配合 `mode = "keep"` 事件，松开时立即取消并运行 `final` 清零运动；
- **模型朝向对齐**：`motion` 器件还有 `heading_offset`（度，默认 0）与 `yaw_invert`（默认 false）。仿真器运动轴以 +X 为前进，而以 +Z 为正面的人物模型需配置 `heading_offset = 90`、`yaw_invert = true`，这样 `motion.forward/right` 与人物视觉前后左右一致，`steer.left`/`right` 与人物视觉左右一致；寄存器回读按同一逻辑坐标系换算。
- `Motion.py` 只写动作里出现的轴，缺省列不会清除其他驱动持有的轴；`stop = 1`（或 `halt = 1`）一次清零 `+1/+3/+5`，不动 `+7`；`Steer.py` 的 `stop`/`halt` 只清零 `+5`；
- 线性位移：`forward_dist = dx·cos(yaw) + dz·sin(yaw)`，`side = -dx·sin(yaw) + dz·cos(yaw)`；转向角 `dyaw = yaw_rate(rad/s) × 保持时间`（若持续写同一偏航量）。

### 1.4 结构 SQL 中绑定 motion 驱动

`hero_sim.sql` 与 `spider_scene.sql` 中示例：

```sql
CREATE TABLE I2C (name String, path String, proto String);
INSERT INTO I2C (name, path, proto) VALUES ('i2c-hero', 'sim://hero', 'sim');
CREATE TABLE Motion (name String, I2C String, address String, path String);
INSERT INTO Motion (name, I2C, address, path)
  VALUES ('motion', '$i2c-hero', '0x30', 'sim://hero');
CREATE TABLE Steer (name String, I2C String, address String, path String);
INSERT INTO Steer (name, I2C, address, path)
  VALUES ('steer', '$i2c-hero', '0x30', 'sim://hero');
```

`path` 列传给 `Motion.py`/`Steer.py`；未提供时驱动默认 `sim://spider`（蜘蛛示例依赖该默认值，或显式加法 `path String` 更稳妥）。world spec 必须声明匹配的 `motion` 器件（`path` 必须是 `sim://`，`base`/`max_speed`/`max_yaw_rate` 可调）。

## 2. 可复现的评估工装骨架

复用真实的 `SimWorld`，同时驱动关节与 motion 器件（评估时把速率/角度语义对齐）：

```python
import math
from pathlib import Path
from pymybot.world_spec import load_world_spec, apply_structure
from pymybot.sim import build_rig_from_spec

spec = apply_structure(load_world_spec("demos/sim_spider/spider_world.toml"),
                       Path("demos/sim_spider/spider_sim.sql").read_text(encoding="utf-8"))
rig = build_rig_from_spec(spec)
world = rig.world
motion = rig.device("i2c", 0x30, "sim://spider")

def word(value):
    raw = int(round(value * 100.0)) & 0xFFFF
    return [raw >> 8, raw & 0xFF]

# 示例：前进 0.4 m/s，同时把关节目标设为某个动作行
world.set_joint(0, 58)
motion.i2c_write(0x30, [0x31, *word(0.40)])
for _ in range(60):
    world.step(1 / 60)
# 数值：world.x / world.z / world.yaw；保持量：world._motion_hold
motion.i2c_write(0x30, [0x31, *word(0.0)])  # 清除前进保持
```

要点：

- 直接调用 `world.step(delay)` 复刻节拍；真实运行中每行还有驱动调用开销，最后要用 `Robot` 复核；
- 每个候选都从干净世界开始；比较关节 `world.joints` 是否跟随目标（受 `max_rate` 限制）；
- 用 `world.snapshot()["scene"]` / `joints` 检查视觉角度，不要把旧 `_planted()` / `_leg_support()` / `_tilt()` 当作评估目标（这些物理方法已移除）。

## 3. 视觉步态与驱动参数模板

四腿 wave gait（相位差 90°，同一时刻一条腿摆动）的视觉生成方式：

```text
N 行/周期，行延时 = T/N；四腿相位 p[leg] = {0, 0.25, 0.5, 0.75}
对每行 k、每条腿：
  u = (k/N - p[leg]) % 1
  if u < swing_frac:          # 摆动（默认 0.25）
    phi = u / swing_frac      # 0..1
    hip = low + (high-low) * smooth(phi)   # 脚前摆（低->高）
    thigh = lift * 包络(phi)               # 抬腿
  else:                       # 支撑期视觉
    phi = (u - swing_frac) / (1 - swing_frac)
    hip = high - (high-low) * phi          # 高->低
    thigh = 0
```

`high` 取不超过 `abs(max)` 的值（蜘蛛 90），`low = high - dtheta` 不低到 0。相位顺序可以尝试排列（固定第一条避免循环等价）；顺序会影响视觉节奏与脚本观感。

### 推荐搜索范围（示例蜘蛛）

| 参数 | 试过范围 | 经验 |
| --- | --- | --- |
| `N` 行/周期 | 8 / 10 / 12 / 16 | 16 行视觉更平滑，单行延时 50 ms；行太少在真实链路里驱动调用开销占比更高 |
| `T` | 0.4–1.2 s | 太短会导致相邻目标跳变受 `max_rate` 180°/s 限制而滞后；太长则循环节奏拖沓 |
| `dtheta` | 10°–36° | 先取 24°–32°，避开 `[0, abs(max)]` 边界 |
| `lift` | 18°–40° | 视觉清晰即可；26° 在演示中较平滑 |
| 腿序 | 24 排列（固定首条 6 种） | 示例按 `rb -> rf -> lb -> lf`，节奏均匀 |
| 包络 | 梯形/正弦/平台 | 离散采样下梯形/平台通常更平滑 |
| `step_distance` | 0.02–0.5 m（默认 0.1；0=连续） | 每次非零前进/侧向写入的固定移动距离；0.1 m 为“小步”默认 |
| `motion.forward` | 0.05–1.0 m/s（受 `max_speed` 钳位） | 单次写入时只决定完成 `step_distance` 的耗时；持续循环每行刷新时即为持续行走速度。`walk-drive.mt` 取 0.40，`hero/walk.mt` 循环取 0.6 |
| `steer.yaw_rate` | ±5–120 °/s（受 `max_yaw_rate` 钳位） | 单次写入为角速度保持，持续循环每行刷新时即为持续转向速度；示例英雄循环取 `±100°/s` |

评分示例（按稳态每周期平均）：

```text
forward = mean(dx*cos(yaw0) + dz*sin(yaw0)) / T
lat     = |mean(-dx*sin(yaw0) + dz*cos(yaw0))| / T
dyaw    = remainder(yaw_end - yaw0)
score   = 目标位移/转角达成 - 0.5*lat - 0.03*|yaw 残差| - 惩罚(残留速度/关节滞后/超限)
```

不要只追求速度：还要检查动作视觉是否自然、末行是否清零、`stand.mt` 是否同时清除前进与转向保持。

## 4. `walk-fl.mt` / `walk-drive.mt` / 英雄 `walk.mt` 案例

- `demos/sim_spider/scripts/walk-fl.mt`：16 行 × 50 ms = 0.8 s，腿序 `rb -> rf -> lb -> lf`，髋 `[58, 90]`（`dtheta = 32°`），抬腿大腿 26°，只写 `s1..s8` 与 `spk.delay`。**只写动作、不产生位移**。
- `demos/sim_spider/scripts/walk-drive.mt`：在同样的步态行上增加 `motion.forward` 列，首行 `0.40 m/s` 触发一次固定 0.1 m 步进，中间行 `?` 不重复触发，末行 `0`。`spider_scene.sql` 的 Daemon 每轮执行一次固定小步。
- `demos/sim_hero/scripts/walk.mt`：`@Action` 内 `@while(1==1)` 持续行走循环（14 行 × 120 ms 左右腿交替步态），每行写 `motion.forward = 0.6` 刷新固定步进预算，按住按键期间机身连续移动不停止；`hero.toml` 的 `w` 事件为 `mode="keep"`、`final="hero/stand.mt"`，松开后 BindingController 立即取消循环脚本并调用 `stand.mt` 清零 `motion.forward/right` 与 `steer.yaw_rate`，角色马上停步回站姿。`left-move.mt`/`right-move.mt` 同样是 `@while(1==1)` 持续循环（20 行 × 60 ms 左右腿交替抬膝；左移先抬左腿、右移先抬右腿），每行刷新 `motion.right = ∓0.3 m/s`，`a`/`d` 事件为 `mode="keep"`、`final="hero/stand.mt"`，松开立即取消并清零侧向保持；真实位移只由模拟器 `motion` 器件提供。原 `left-turn.mt`/`right-turn.mt`（每行 `steer.yaw_rate = ±100°/s`）仍保留为脚本但不再绑定 `a`/`d`；`backward.mt` 使用同样的 14 行循环并把每行 `motion.forward` 设为 `-0.6`（绑定到 `s`，`mode="keep"`、`final="hero/stand.mt"`），实现持续后退；`attack.mt`（绑定鼠标右键）只驱动视觉内部关节与腿部姿态，不改机身位姿；突刺时 `waist_pitch` 前倾峰值约 40°、`attack_pitch` -14°→4°、`attack_yaw` +10°→-13°。`hero.toml` 另声明了一条 `camera_orbit` + `follow = true` 镜头跟随绑定（`throttle_ms = 40`、`deadzone_deg = 0.5`）：拖动 3D 视角时由模拟世界直接把机身在镜头前方对齐观察方向（`world yaw = 180° - CAM_YAW`），镜头保持在身后；`hero_world.toml` 游侠初始 `yaw_deg = 180`，默认镜头一开始就在主角身后。不占动作脚本槽，因此行走/攻击/转向期间也会继续旋转。

## 5. 定稿检查清单

1. [ ] 所有舵机指令在 `[abs(min), abs(max)]` 内，反向安装列已按驱动语义核对。
2. [ ] 需要位移的脚本已声明/使用 `motion` / `steer` 驱动列；一次性脚本只在首行写非零速度、后续行用 `?`、末行 `0`，持续循环脚本每行刷新速度并由 keep 事件松开时的 `final` 清零；不需要位移的纯动作脚本不含驱动列。
3. [ ] 目标变化速率不超过各关节 `joint_max_rate()`（`[[joints]].max_rate` 或 `[physics].max_rate`）。
4. [ ] 50+ 周期仿真：位移/转角与 `motion` 参数一致、无残留 `_motion_hold`、关节平滑跟随、视觉范围合理。
5. [ ] 循环首尾连续（Daemon 重复执行无跳变）；必要时保留 `spk.delay`/`beat.delay` 节拍列。
6. [ ] 用真实 `Robot` 链路跑至少 2–5 周期，确认实际位移与耗时；去掉无关驱动列。
7. [ ] `python -m pymybot check --robot <sql> --input <mt> --module-path ... --module-path ...` 通过。
8. [ ] 相关 `tests/test_sim_physics.py`、`tests/test_sim_motion.py`、`tests/test_sim_scscl.py`、`tests/test_sim_demo.py` 通过。
