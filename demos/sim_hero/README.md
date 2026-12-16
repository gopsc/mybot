# 游侠主角仿真演示（MuJoCo 动态双足 + SCSCL 总线舵机）

游侠是两足可行走的角色，使用与真机同构的 **UART + SCSCL 总线舵机** 结构变量
（`UART.py` / `SCSCL.lua` / `Timer.lua`），不使用 `motion` / `Steer` 这类仅模拟器
可用的速度器件，也不需要 `--allow-hardware`。唯一区别是 UART 的 `path` 写成
`sim://hero`：HAL 把该 UART 路由到进程内 `SimWorld` 的 `SCSCLSim`，按飞特
FT-SCS 帧（PING / READ / WRITE）驱动关节目标。

行走由 **MuJoCo 真实刚体动力学** 完成：`hero.toml` 的 `[physics.biped]` 让 MuJoCo
后端生成带自由关节、腰、髋/膝/踝和宽长隐藏脚底的动态双足，机器人靠脚底接触与
内部平衡关节站立、迈步，而不是 kinematic 支撑/贴地规则。行走时：
- 腰部 `waist_roll` 随左右髋参考角差左右晃动保持平衡，3D 模型中上身、头部、
  双臂和长矛都随腰部枢轴一起摆动；
- 长矛竖持在身前，双手（`left_hand`、`right_hand`）坐标落在矛杆轴线上，行走
  全程保持双手持矛姿态；
- 控制器的内部髋偏航关节把机身航向回正到场景初始朝向；
- `left-turn.mt` / `right-turn.mt` 做小幅快速原地转向（约 ±15°，约 1.85 s）：先用双腿
  同向髋偏移发出转向命令并由内部髋偏航旋转机身（腿部保持中立），再用两次交替抬膝把
  双脚重新落位并保持新航向；转向后可继续正常 `walk.mt`；
- `attack.mt` 做长矛突刺（约 1.25 s）：双腿同时下蹲蓄力，上身经内部 `attack_stance`
  侧转约 70°，持矛组件同时横移 0.10 m（`attack_side`），再由 `attack_yaw` /
  `attack_pitch` 带动双臂和长矛从身侧快速向前刺出（矛尖接近水平、矛尾从体侧经过），
  收回后恢复正身；对应按键 `j`。

## 文件

| 文件 | 作用 |
| --- | --- |
| `hero.toml` | 双足模型：6 路 SCSCL 关节（左右髋/膝/踝）、6 个内部关节（腰 `waist_roll`/`waist_pitch`、攻击 `attack_yaw`/`attack_pitch`/`attack_stance`/`attack_side`）、`[physics.biped]` 参数、分层服饰/踝/腰枢轴与双手持矛视觉 |
| `hero_sim.sql` | 仿真等效结构：1 路 `sim://hero` UART + 6 路 SCSCL（站号 1..6）+ Timer `beat`；**不需要增加舵机行** |
| `scripts/walk.mt` | 快走前进动作：8 步 + 收步回到中立站姿，共 64 行（每步 7 行 × 120 ms = 0.84 s，末行停留 2500 ms，约 10.1 秒；满尺寸约走 2.53 m） |
| `scripts/left-turn.mt` | 小幅快速左转（约 15°）：5 行转向命令 + 2 步交替抬膝落位（每步 10 行 × 60 ms）+ 350 ms 回中，共约 1.85 s；对应按键 `a` |
| `scripts/right-turn.mt` | 小幅快速右转（约 15°）：结构同左转，髋偏移方向相反；对应按键 `d` |
| `scripts/attack.mt` | 长矛突刺攻击：15 行 × 60 ms 蓄力/前刺/收回 + 末行 350 ms 回中（共 16 行，约 1.25 s），双腿下蹲配合躯干前倾与双臂/长矛前刺；对应按键 `j` |
| `scripts/stand.mt` | 回到中立站姿（对应按键 `Space`） |
| `../hero_world.toml` | 场景入口：hero 主实例（MuJoCo 后端）+ 蜘蛛挂载实例 |

## 通道与位置

SCSCL 动作参数 `position` 是 0..1023 步（结构里的 `max/min/offset` 在 `SCSCL.lua`
内按步数处理）；仿真器把目标位置线性映射到 0..180°，**512 ≈ 90°**。

| SCSCL 变量 | 站号 | 关节 | 作用 |
| --- | --- | --- | --- |
| `left_hip` | 1 | `left_hip` | 左髋前后摆 |
| `left_knee` | 2 | `left_knee` | 左膝屈伸（>512 向后屈膝） |
| `left_foot` | 3 | `left_foot` | 左脚踝俯仰（补偿脚掌水平） |
| `right_hip` | 4 | `right_hip` | 右髋前后摆 |
| `right_knee` | 5 | `right_knee` | 右膝屈伸 |
| `right_foot` | 6 | `right_foot` | 右脚踝俯仰 |

内部关节不占用 SCSCL 通道：`waist_roll`（index 6，视觉腰枢轴）、`waist_pitch`
（index 7，视觉胸枢轴）由后端驱动并在 `snapshot().joints` 中回读；物理模型中的
髋偏航、髋侧摆、踝侧摆也由平衡控制器驱动。`attack_yaw`（index 8）、
`attack_pitch`（index 9）、`attack_stance`（index 10，躯干/头侧身）与
`attack_side`（index 11，持矛组件侧向滑移）是攻击动作用的可视内部关节，后端按
脚本的双腿同时下蹲信号驱动：`torso_pivot` 负责侧身，`strike_slide`→`strike_aim`
→`strike_pivot` 带动双臂与长矛，双臂和长矛作为同一刚性持矛组件一起运动，双手
全程落在矛杆轴线上；双袖肩部留在胸枢轴上作为肩甲外观。已有 6 站结构 SQL 可直接
使用，因为 `[[joints]]` 的 `internal = true` 关节会在结构合并时保留而不要求结构
有对应舵机行。
后端读取 SCSCL 目标变化后按行间隔线性插值并带速度前馈，因此动作脚本的粗略
120 ms 采样也能平稳驱动伺服；`[physics.biped]` 字段说明见
[`docs/sim-world-spec.md`](../../docs/sim-world-spec.md)。

## 运行（本地文件系统）

模块路径同时提供 dnfs `basic` 的离线精简副本（含 `UART.py`、`SCSCL.lua`、`Timer.lua`）和蜘蛛附属实例需要的 `Camera.py` 等模块：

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

需要确认场景入口 `world`/`world.toml` 的 `[physics]` 为 `backend = "mujoco"`（四分之一
缩放实例同样适用），并把本目录更新后的 `hero.toml`、`scripts/walk.mt`、`scripts/left-turn.mt`、
`scripts/right-turn.mt`、`scripts/attack.mt`、`scripts/stand.mt` 发布到 dnfs 树上对应节点
（`hero.sql` 项目若仍是 6 路 SCSCL 则可保持不变）。事件绑定
默认指向 `hero/walk.mt` 与 `hero/stand.mt`；按键 `w` 前进、`a`/`d` 左右转、`j` 持矛攻击、
`Space` 回中站立。模型现在包含内部腰/平衡/攻击关节，旧结构合并
时不会因为缺少舵机行而报错。若此前为兼容 kinematic 临时把远端/缓存 `world.toml`
改成了 `backend = "kinematic"`，请改回 `"mujoco"` 后重启 GUI/同步。
