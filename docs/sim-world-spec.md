# World spec schema v1

> 状态：**已全部实施**。P0（回归基线 + 统一装配入口）、Q2（一个世界）、Q3（设备绑定总线）、P1（spec 数据层 + 几何数据化 + snapshot v2）、P1.5（结构成为拓扑权威）、P2（spec 接入运行时）、P3（视图解耦）、P4（通用物理）均已实施，各阶段记录见 §8；另有可选 MuJoCo 后端与双指物理爪夹（§4.2）。
> 目的：把 `sim://` 仿真世界从「一只写死的四足蜘蛛」变成「由声明式数据描述的可扩展物品集合」，并为后续 dnfs 分发留出接口。
> 日期：2026-12-11 · 关联：[P3 仿真设计](p3-simulation-design.md) · [架构](architecture.md) · [CLI](cli.md)

---

## 1. 目标与非目标

**目标**

1. 世界里的物理对象、器件、道具、呈现参数都由**一份声明式 spec** 描述，消除 `sim.py` / `robot_scene.qml` / `render_camera` 三处几何副本。
2. 新增一个物品 = 改数据；新增一类物品的行为 = 在仓库注册一个组件类型（可信代码）。
3. 结构 SQL 器件与世界关节之间的**绑定显式化**，取代硬编码的 `SPIDER_CHANNELS`。
4. spec 可由 dnfs 分发，复用现有的缓存 / 指纹 / 离线回退，且不扩大信任边界。
5. 迁移过程中现有蜘蛛行为 **bit-for-bit 不变**（以快照回归基线约束）。

**非目标（本草案明确不做）**

- 默认保留轻量运动学。另有可选 MuJoCo 腿式后端（见 4.2），不支持导入任意 MJCF 文件。
- 不把 Python / Lua / QML 代码放进 dnfs。spec 里没有任何可执行内容。
- 不加载任意 mesh。v1 使用内置 primitive、命名色与经校验的 PNG/JPEG 贴图；场景背景也可使用 `#RRGGBB`。
- 不改 `sim://` 的授权语义：仍属非物理后端，不需要 `--allow-hardware`。
- 不改 MT、结构 SQL、驱动契约。

---

## 2. 设计原则

| # | 原则 | 含义 |
| --- | --- | --- |
| 1 | 数据，不是代码 | spec 是 TOML；`type` 只能取仓库注册表里的枚举值。校验器拒绝任何 `path` / `import` / `exec` / `source` / `url` 类字段。 |
| 2 | 单一真值 | 几何、颜色、位姿只在 spec 里写一次；物理步进、GUI、相机都从 `snapshot().objects` 读。 |
| 3 | 行为留在仓库 | 组件类型的 `step` / `render` / QML delegate 是可信进程内代码；dnfs 只提供实例与参数。 |
| 4 | 显式绑定 | `(bus, path, address, channel) → joint id` 写进 `[[bindings]]`，不再靠数组下标暗示。 |
| 5 | 版本化 + 确定性 | `spec_version`、`seed`、固定 `dt` 必填；`snapshot` 带 `schema_version`。版本不匹配直接报错，不静默迁移。 |
| 6 | 有界 | 对象 / 关节 / 道具数量受 `[limits]` 约束，超时与体积上限复用 `pymybot/security.py` 的 `read_file`。 |

**关于「脚本形式」的取舍**：若「脚本」指文本化描述文件，本草案即采纳；若指可执行脚本，明确拒绝。`docs/security.md` 已声明 Python 驱动是**非沙箱的可信进程内代码**，而 dnfs 是远端内容——把世界描述做成可执行代码等于给远端开一扇进程内执行门，且比现有驱动（尚需过 compile/validate 门禁）更松。QML 从远端加载同理会执行 JS，`--dnfs-prompts` 那种「信任远端树、禁用哈希校验」的豁免不适用于此处。

---

## 3. 文件、发现与信任边界

| 项 | 约定 |
| --- | --- |
| 格式 | TOML（`tomllib`，标准库，与 `config.toml` / `dnfs.toml` 一致，不新增依赖） |
| 文件名 | `*.world.toml`，建议 `world/<name>.world.toml` |
| 本地来源 | `--world FILE`（新增全局选项），或 `[defaults].world` |
| dnfs 来源 | `[robots.<name>]` 新增 `world = "path/to/node.toml"`；**映射由操作者写**，远端树不能自指定 |
| 下载 | 复用 `DnfsSource._resolve_path()` 解析单节点，写入 `cache/world.toml`，纳入现有 `_fingerprint()`；离线回退沿用现逻辑 |
| 读取 | `security.read_file(path, cap=64 * 1024)`；UTF-8，容忍 BOM，与 `load_dnfs_config` 一致 |
| 校验 | 严格白名单：未知键、类型不符、越界、悬空引用、重复 id 一律 `SourceError`，不静默忽略（风格对齐 `_parse_robot`） |
| 禁止 | 任意文件路径、URL、外部 mesh、表达式、代码块。仅允许受校验的相对资源路径；颜色采用命名色，场景背景另支持 `#RRGGBB` |

`Layout` 增加 `world: Path | None`（`pymybot/source.py:106`）；`RobotSpec` 增加同名字段（`source.py:145`）；`_parse_robot()` 增加 `world` 的严格解析（`source.py:194`）。

---

## 4. Schema v1

### 4.1 顶层

| 字段 | 类型 | 必填 | 默认 | 约束 / 说明 |
| --- | --- | --- | --- | --- |
| `spec_version` | int | 是 | — | v1 必须为 `1`；不匹配直接拒绝 |
| `name` | str | 是 | — | `[A-Za-z0-9_-]{1,64}`；用于日志与 `doctor` |
| `seed` | int | 是 | — | 确定性随机源，固定步长复现用 |
| `description` | str | 否 | `""` | ≤ 256 字符，纯文本 |
| `dt` | float | 否 | `1/60` | `0 < dt <= 0.1` |
| `[limits]` | table | 否 | 见下 | 上限约束 |
| `[state]` | table | 否 | 见下 | 初始位姿与速度 |
| `[physics]` | table | 是 | — | 物理模型与参数 |
| `[[joints]]` | array | 是 | — | ≥1 且 ≤ `max_joints` |
| `[[legs]]` | array | 否 | `[]` | v1 四足运动学专用；无腿世界可省略 |
| `[[devices]]` | array | 是 | — | HAL 器件实例 |
| `[[bindings]]` | array | 否 | `[]` | 器件通道 → 关节 |
| `[[props]]` | array | 否 | `[]` | 静态场景物品（相机 + 3D 共享） |
| `[camera]` | table | 否 | — | 仿真相机参数 |
| `[view]` | table | 否 | — | 3D 呈现参数（纯数据） |

### 4.2 `[limits]` / `[state]` / `[physics]`

| 段·字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `limits.max_objects` | int | 64 | `snapshot().objects` 上限 |
| `limits.max_joints` | int | 16 | 对齐现有 `MAX_JOINTS = 16` |
| `limits.max_props` | int | 64 | 防远端数据撑爆 `Repeater3D` |
| `state.x/y/z/yaw` | float | `0/0.12/0/0` | 初始位姿；对齐 `SimWorld` dataclass |
| `state.roll/pitch` | float | `0.0` | 初始姿态角 |
| `physics.backend` | str | `kinematic` | `kinematic` 或 `mujoco`（可选依赖） |
| `physics.model` | str | `quadruped_kinematic` | 轻量支撑算法；`static_support` 仅供 `kinematic` 使用 |
| `physics.gravity/friction` | float | `9.81/2.5` | 对齐 `SimWorld` |
| `physics.substep_hz` | float | `120` | 固定子步。**MuJoCo 后端另设 500 Hz 数值稳定性下限**：实际步长取 `1 / max(500, substep_hz)`，不改变外层 `dt`（见 §4.2） |
| `physics.max_rate` | float | `180.0` | 世界默认关节角速度上限（deg/s）；关节自己的 `max_rate` 优先 |
| `physics.stance_tolerance` | float | `0.003` | 落足判定 |
| `physics.hip_arm/limb/body_drop` | float | `0.080/0.068/0.10` | 连杆尺寸（米） |
| `physics.splay` | float | `10.0` | 中立姿态外倾角（deg） |
| `physics.stand_height` | float | `0.12` | 站立高度基准（米）；仅对**有腿**世界生效 |
| `physics.ground_height` | float | `0.02` | 无腿时身体贴地的高度（米），即无腿世界的支撑高度 |
| `physics.support_groups` | table | — | `left/right/front/back` 各为 leg id 数组。**可选**：声明后按分组平均计算倾侧；不声明则按腿的安装位置做平面拟合 |

#### 启用 MuJoCo（实验性）

在仓库根目录执行 `python -m pip install -e ".[mujoco]"`。将 `demos/multi_model_world.toml` 中的 `[physics]` 下的 `backend` 改为 `"mujoco"`，用 `--world demos/multi_model_world.toml` 加载场景；不需要修改共享物体文件。单模型旧入口仍支持直接设置后端。未指定仍走 `kinematic`，显式指定但依赖不可用会报错，不回退。

- `pymybot/mujoco_backend.py` 根据 `legs`、`hip_arm`、`limb`、`splay` 和 `stand_height` 生成浮动机身和每腿两个铰链。Y 向上，地面为 Y=0，长度用米，姿态用弧度，舵机读数用度。`max_rate`（或关节自己的 `max_rate`）限制位置指令变化率，不硬截实际速度。`friction` 在此后端是地面滑动摩擦系数，不是轻量模型的速度衰减率。
- 每次 `step(dt)` 等分为不超过 `1 / max(500, substep_hz)` 秒的小步。500 Hz 是本实现的数值稳定性设置，不改变外层时钟。机身尺寸参考蜘蛛示例；质量、伺服增益、扭矩限制和接触参数是演示假设，未按真机标定。
- 不使用 `body_drop`、`ground_height`、`stance_tolerance` 等轻量支撑规则；非空 `support_groups` 与 MuJoCo 不兼容，带 `rigid_body` 的模型可保留旧 `static_support` 配置供轻量预览。主机器人与声明碰撞体的实例共用求解器；模型可选双指物理爪夹，云台仍限速更新，无机器人自碰撞。MuJoCo 第一人称 PNG 需要可用的离屏 OpenGL 上下文。抓图时复制当前模型和关节状态，不推进时钟。相机随机身旋转，云台中位朝局部 -Z，正向水平舵量绕 +Y；水平安装偏移取 `view.gimbal.position` 的 X/Z，高度、焦距、俯仰校准和近裁剪取 `camera`。轻量后端仍用原 Pillow 相机。
- 验证：`python -m pytest -q tests/test_sim_mujoco.py`。未装可选依赖时，动力学测试跳过。

#### 动态双足 `[physics.biped]`（MuJoCo）

在模型的 `[physics]` 下增加 `[physics.biped]` 后，MuJoCo 后端会生成带自由关节的动态双足，而不再生成蜘蛛的两铰链腿。模型必须声明恰好两条 `[[legs]]`，且不能同时使用 `[physics.claw]` 或 `[physics.rigid_body]`。六路 SCSCL 舵机仍按 `left_hip/left_knee/left_foot/right_hip/right_knee/right_foot` 绑定到每条腿的髋俯仰、膝、踝俯仰关节（`neutral = 90`，读数 `0..1023` 对应 `0..180°`）；`left_foot`/`right_foot` 现在驱动真实脚踝，3D 视觉的膝/踝枢轴也使用相同轴向与角度。

`[[joints]]` 新增可选字段 `internal = true`：这类 `role = "aux"` 关节由模型或 MuJoCo 后端驱动，不要求结构 SQL 有对应舵机行。`apply_structure` 会把它们保留在合并后的关节表中，因此已有 6 路 SCSCL 结构（如 `demos/sim_hero/hero_sim.sql`）无需改动即可配合带腰部/平衡/攻击内部关节的新模型。没有对应视觉部件的内部关节（髋偏航、髋/踝侧摆）也可以只存在于后端生成的物理模型中；声明在模型里的 `waist_roll`/`waist_pitch` 会通过 `snapshot().joints` 发布实测角度，供 `[view.articulated_parts]` 分层绘制；`attack_yaw`/`attack_pitch`/`attack_stance`/`attack_side` 是攻击动作的可视内部关节，由后端按攻击脚本时间线写入 `snapshot().joints`。

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `thigh` / `shin` / `ankle_height` | `0.55` / `0.23` / `0.12` | 髋→膝、膝→踝、踝关节到鞋底的长度（米，随实例 `scale` 缩放） |
| `hip_height` | `0.90` | 站立时髋关节离地高度；必须等于 `thigh + shin + ankle_height` 且不低于 `stand_height` |
| `foot_length` / `foot_width` / `foot_height` | `0.80` / `0.50` / `0.10` | 脚底碰撞盒尺寸（米，随 `scale` 缩放）；宽长脚底作为隐藏的稳定支撑面（`group = 3`，不参与视觉叠加） |
| `foot_forward` | `0.02` | 脚底碰撞盒相对踝关节的前向偏移（米，随 `scale` 缩放） |
| `pelvis_mass` / `torso_mass` / `head_mass` / `spear_mass` | `1.8` / `0.6` / `0.10` / `0.15` | 上身与骨盆质量（kg，单位尺度值，后端按 `scale³` 缩放） |
| `thigh_mass` / `shin_mass` / `foot_mass` | `0.35` / `0.22` / `0.15` | 腿部质量（kg，同上） |
| `kp` / `kv` / `torque` | `800` / `35` / `80` | 舵机位置伺服刚度、阻尼系数与力矩上限（单位尺度值，后端按 `scale⁴`/`scale⁴·⁵` 缩放） |
| `waist_sway` | `0.20` | 行走时腰部左右 roll 目标相对左右髋参考角差的比例（弧度/弧度），驱动分层上身、双手和长矛同步晃动 |
| `yaw_kp` / `yaw_kd` / `yaw_ki` | `1.0` / `0.05` / `4.0` | 内部髋偏航关节的航向 PD/I 回正增益，把机身拉回目标朝向（初始为场景初始朝向，转向后更新为新航向） |
| `turn_deadband` / `turn_gain` | `0.12` / `2.9` | 转向命令：SCSCL 双腿同向髋偏移（踝关节反向补偿）的共模量超过死区后，按超出量映射为内部偏航目标角；普通行走的共模髋偏移约 `0.11 rad` 以内不触发转向 |
| `turn_kp` / `turn_kd` | `8.0` / `0.5` | 转向旋转阶段的内部髋偏航 PD（独立于直行 `yaw_kp` / `yaw_kd`） |
| `turn_torque` / `turn_stance_gain` | `2.0` / `0.6` | 落脚阶段摆动腿内侧髋偏航卸载回正的力矩上限（单位尺度 N·m，按 `scale⁴` 缩放）与支撑腿航向保持增益 |
| `lateral_kp` / `lateral_kd` | `0.0` / `0.0` | 可选的横向位置保持增益（单位为腿长归一化）；默认关闭，准静态步态本身已稳定 |
| `row_period` | `0.12` | SCSCL 动作行目标变化时的默认线性插值时长（秒）；连续变化时自动采用实测行间隔（`0.02..0.25 s`） |
| `foot_torsion` | `0.5` | 足底扭转摩擦系数；双足场景的地面与足底滑动摩擦至少按 `4.0` 处理，避免准静态支撑脚打滑 |

后端实现要点（`pymybot/mujoco_backend.py`）：

- 动态双足包含自由关节、髋偏航/侧摆/俯仰、膝俯仰、踝俯仰/侧摆、脚掌碰撞体，以及 `waist_pitch`/`waist_roll` 两个内部腰关节；内部髋偏航关节只存在于物理模型，用于航向回正。几何长度已按实例缩放，质量/增益/扭矩和接触 `solref` 按实例尺度换算，内部积分步长随 `scale` 取 `0.001·√scale` 量级，保持四分之一缩放实例的动力学与步态比例。
- 每个子步读取六路 SCSCL 的 `world.targets`（`raw = 180 - value if mirror else value`，再减去 `offset + neutral` 得到弧度目标），目标变化时在 `row_period`/实测行间隔内线性插值，并用 `ctrl = ref + (kv/kp) * ref_vel` 的位置伺服速度前馈跟踪；脚底接触位掩码与 `group = 3` 沿用主机器人约定，MuJoCo 图传只绘制 `[view.articulated_parts]`。
- `waist_roll` 目标为 `waist_sway * (ref_left_hip - ref_right_hip)`；内部髋偏航两关节目标由朝向误差的 PI/PD 给出；其余内部侧摆关节默认保持 0。快照 `joints` 会回读六路舵机关节与内部腰关节的实测角度，`robot_geometry` 给出双足大腿/小腿胶囊连杆列表。
- 原地转向复用同一组 6 路 SCSCL 舵机：动作脚本先让双腿髋目标同向偏移（踝目标反向补偿）一段短时间，后端检测到超过 `turn_deadband` 的共模髋偏置后，把该偏置从物理腿目标中扣除（腿部保持中立）并以 `turn_gain` 映射为内部偏航目标角，通过内部髋偏航关节旋转机身；命令撤销后，脚本中交替抬膝的行让后端检测离地脚，用 `turn_torque` 限制的力矩把该脚髋偏航角回正并落位（支撑腿按 `turn_stance_gain` 保持航向），两脚落位后锁定新航向并恢复正常直行控制，因此转向后可直接接 `walk.mt`。`demos/sim_hero/scripts/left-turn.mt` / `right-turn.mt` 约 `1.85 s` 转约 `15°`（每个实例缩放一致）。
- 长矛攻击：`hero.toml` 的 `attack_yaw` / `attack_pitch` 内部关节挂在 `strike_slide` → `strike_aim` → `strike_pivot` 载具上，双臂与长矛同属该节点组（双手始终落在矛杆轴线上），双袖肩部留在胸枢轴；`attack_stance` 旋转独立的 `torso_pivot`（躯干与头部，约 `70°`）形成侧身，`attack_side` 用 `slide = [0.001, 0, 0]`（米/度）把持矛组件横移约 `0.10 m`，使前刺时长矛从身体侧面经过、矛尾不穿过躯干。脚本让双腿同时下蹲（左右膝目标同时大于 `0.08 rad`）触发后端约 `0.88 s` 的突刺时间线（蓄力后仰 → 前刺约 `84°/88°` → 收回 → 转回正身，同时把实际 `waist_pitch` 目标前倾到约 `0.22 rad`），`demos/sim_hero/scripts/attack.mt` 约 `1.25 s` 完成并回中。行走/转向脚本的交替抬膝不会同时弯曲双膝，因此不会误触发；攻击关节仅驱动可视姿态，不改变碰撞体。`stand` 等其它脚本不会触发。
- 视觉上 `hero.toml` 的手、长矛和头部都挂在 `waist_pivot` → `chest_pivot` 下；双手坐标落在长矛轴线上，因此腰部晃动时双手始终持矛一起运动。`[view]` 缩放同样作用于这些分层关节枢轴。

#### 双指爪夹（仅 MuJoCo，模型可选）

在蜘蛛模型 `[physics.claw]` 中提供 `length`、`radius`、`outset`（指长、胶囊半径、掌部外伸长度，米），`mass`（单指质量，掌部同值，kg），`friction`（滑动摩擦系数），`max_torque`（N·m）和 `kp`、`kv`（弧度制位置伺服增益）。示例采用足端径向外伸、水平对夹的假设，未按实物标定。省略整个表时保持原视觉爪夹。

每腿第三个关节的原舵机经校准后控制总开角；两个反向铰链用等角约束同步，固定腱长为两指角度之和。0° 合拢，25° 是示例初态而非零点。`claws[腿ID]` 输出实际 `opening_deg`、指尖球面间距 `gap_m`、执行器力矩 `torque_nm` 及 `left_contact` / `right_contact`。接触标志包括地面；`shared_instances` 是两指同时接触的实例 ID 有序列表，不含地面。双指接触同一个物体也不等于提起，仍需检查物体离地高度与其他接触。

用 `python -m pytest -q tests/test_sim_mujoco.py -k transports` 复现 `demos/claw_world.toml` 和 `demos/sim_spider/spider_sim.sql` 的抓取循环。6 g 物块初始在右后爪内；按 10 ms 步进，依次设定 s11 25°（0.3 s）、s11 0°（0.2 s）、s2 35°（0.8 s，含保持）、s1 75°（0.4 s）、s11 60°（0.6 s）。动作只写舵机目标，不绑定物体。保持与移位期间逐帧检查旋转后方块最低点、两指接触和无其他支撑，释放后检查仅地面接触。此例不包含自主寻物或对准；修改物块几何、质量或接触参数后须重新验证。

#### 场景天气 `[weather]`（可选）

在 World 入口添加下表；可用于带 `primary` 的场景或独立运行的单文件世界，不写入被引用的模型。旧场景默认晴天。示例见 [`weather_world.toml`](../demos/weather_world.toml)。

```toml
[weather]
rain_mm_h = 35.0      # 0–500 毫米/小时，0 停雨
thunder_mean_s = 8.0  # 平均雷电间隔（仿真秒），2–86400；0 关闭
seed = 7              # 0–2147483647；默认 0，可复现雷电时序
```

两种事件互相独立，省略的字段均为 0。第一次和后续雷电均在平均间隔的 0.5–1.5 倍之间均匀随机取样，例中为 4–12 秒。只在世界步进时推进，暂停、截图或读取传感器不会触发新事件。天气启用时快照顶层 `weather` 给出 `rain_mm_h`、累计雷击序号 `strike` 和闪光强度 `flash`（约 0.8 秒衰减至 0）。

雨丝使用屏幕空间绘制。Qt 第三人称与 MuJoCo 第一人称始终启用来自主光的阴影，不打雷时物品也会按主光方向向地面及其他受光表面投影。闪电另以斜上方冷白定向光照亮地面和物体，迎光面更亮，并按当前几何和姿态叠加动态投影，闪光衰减结束后只关闭闪电投影。Pillow 仅近似调整地面和可见道具的亮度，不计算三维投影。降雨不模拟遮雨、积水、摩擦或湿度变化。GUI 在降雨时循环播放合成雨声，`rain_mm_h` 越大，雨点越密、背景雨声越响；雷声独立叠加。停雨、切换场景或关闭模拟器时停止原雨声。同步或激活 dnfs 资源、模拟器后端未就绪/重启/退出等非正常运行阶段，雨丝、闪电与雷雨声暂停显示和播放，模拟器恢复正常后随世界状态恢复。无音频输出时仍显示天气，PNG 图传不带音轨。低帧率相机可能错过短暂闪光。

从仓库根目录运行：

```sh
python -m pymybot gui --source filesystem --robot demos/sim_spider/spider_sim.sql --world demos/weather_world.toml --module-path demos/sim_spider/modules --module-path tests/fixtures/basic
```

仅看天气不用修改结构。需要脚本读雨强时，在仿真结构 SQL 的 `i2c-sim` 总线定义后加入以下两句，驱动目录包含 [`RainSensor.py`](../demos/sim_spider/modules/RainSensor.py)。选择总线未占用的地址。

```sql
CREATE TABLE RainSensor (name String, I2C String, address String);
INSERT INTO RainSensor (name, I2C, address) VALUES ('rain', '$i2c-sim', '0x31');
```

读取 `rain` 返回 `rain_mm_h`（毫米/小时），晴天为 0。模拟器件 `rain_sensor` 纯读 2 字节，大端无符号数除以 100，分辨率 0.01 mm/h。挂载结构的附属实例读取同一个场景雨强。

### 4.3 `[[joints]]`

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | str | 是 | 稳定标识，如 `rb.hip`；全局唯一 |
| `index` | int | 是 | `snapshot().joints` 数组下标；**v1 兼容字段**，要求 `0..N-1` 连续且唯一，v2 可废弃 |
| `neutral` | float | 是 | 中立角，取代 `SPIDER_NEUTRAL` |
| `role` | str | 是 | 枚举：`hip` / `thigh` / `claw` / `gimbal_yaw` / `gimbal_pitch` / `aux` |
| `mirror` | bool | 否 `false` | 该关节是否前向安装，取代 `THIGH_MIRROR` |
| `leg` | str | 否 | 所属 leg id；`gimbal_*` 与 `aux` 可省略 |
| `limits` | `[float,float]` | 否 | 角度钳制；不写则不钳制（由驱动侧保留钳制职责） |
| `max_rate` | float | 否 | 该关节的角速度上限（deg/s，`0`–`100000`）；不写则继承 `[physics].max_rate`。适用于腿部、云台与 `aux` 关节，以及 kinematic 和 MuJoCo 两个后端；`0` 冻结该关节 |
| `internal` | bool | 否 | `true` 表示模拟器内部平衡关节（通常 `role = "aux"`），结构合并时保留且不要求结构 SQL 有对应舵机行；MuJoCo 双足的腰/平衡关节使用 |

### 4.4 `[[legs]]`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | str | 唯一，如 `rb` |
| `yaw` | float | 安装偏航角（deg），取代 `LEG_GEOMETRY` 第 1 列 |
| `hip_x` / `hip_z` | float | 髋安装位置（米），取代第 2/3 列 |
| `joints` | `[str,str,str]` | 依次引用 hip / thigh / claw 的 joint id；**引用必须存在** |

### 4.5 `[[devices]]` / `[[bindings]]`

`[[devices]]`：`id`（唯一）、`type`（注册表枚举）、`bus`（`i2c`/`spi`）、`path`（必须是 `sim://...` 或 `sim-*`，**禁止物理路径**）、`address`（如 `"0x40"`）、`type` 专属参数（`frame` / `base`）。

v1 注册表：

| type | 对应现有类 | 必需参数 |
| --- | --- | --- |
| `pose_sensor` | `PoseSensor` | `base` |
| `servo_bank` | `ServoBank` | — |
| `pca9685` | `PCA9685Sim` | `frame = "pca9685_v1"` |
| `rain_sensor` | `RainSensorSim` | — |
| `bme280` | `Bme280Sim` | `temperature` / `humidity` / `pressure`（可选） |
| `bh1750` | `Bh1750Sim` | `lux`（可选） |
| `motion` | `MotionSim` | `base` / `max_speed` / `max_yaw_rate`（可选） |
| `scscl` | `SCSCLSim` | `bus = "uart"`，`path` 为 `sim://` UART 总线（`address` 可省，默认 0） |

`scscl` 是总线舵机（飞特 FT-SCS 协议）的仿真端点：结构 SQL 的 `UART` 表接在
`sim://` 路径上，`SCSCL` 表每行声明一个舵机站号 `id`（1..253），世界 spec 的
`[[bindings]]` 以 `channel = 站号` 把舵机绑定到关节（PCA9685 仍是 `0..15` 通道）。
`SCSCLSim` 接受与 `SCSCL.lua` 相同的 `FF FF ID LEN INST 参数 CS` 帧，应答 PING、读取
反馈块（0x38 起 11 字节）并把 `0x2A/0x2B` 大端目标位置（0..1023）线性映射为关节目标
角度（512 约 90°）；`speed` / `time` 只写入寄存器，实际逼近仍受 `max_rate` 约束。
结构 SQL 的 `UART` + `SCSCL` 表由 `parse_structure_topology` / `apply_structure` 推导出
`type = "scscl"` 的设备（每 UART 总线一个）和上述绑定；非 `sim://` 的 UART 路径需
`bus_map` 显式映射。示例见 [`demos/sim_hero/hero_sim.sql`](../demos/sim_hero/hero_sim.sql)
与 [`demos/sim_hero/hero.toml`](../demos/sim_hero/hero.toml)。

`motion` 是**仅模拟器可用**的速度来源：校验器要求它的 `path` 必须是 `sim://` 总线，真实硬件不存在这套寄存器，因此任何结构打开它都只会落到进程内的 `SimWorld`。寄存器为大端有符号 16 位、`100/单位`，相对 `base` 的固定偏移：`+1` 前进速度（m/s×100）、`+3` 右向速度（m/s×100）、`+5` 偏航角速度（deg/s×100，内部换算为 rad/s）、`+7` 离支撑面高度（m×100）。写入 `+1/+3/+5` 之后该速度成为保持量：`kinematic` 后端在每拍钳制摩擦后重新施加，MuJoCo 后端在子步写入自由关节速度；写 `0` 清除该轴。结构 SQL 在 `i2c-sim` 总线上打开这个 bus 并用普通驱动表读写即可，例如 `demos/sim_spider/modules/Motion.py` 负责前进/侧向速度与高度，`demos/sim_spider/modules/Steer.py` 负责转向：它只写 `base+5` 偏航角速度，接受有符号 `yaw_rate`/`turn`（deg/s，正值左转）或无符号 `left`/`right`。`Motion.py` 只写动作里出现的轴，因此两个驱动可在同一动作行里分别保持移动与转向：

```toml
[[devices]]
id = "motion"
type = "motion"
bus = "i2c"
path = "sim://spider"
address = "0x30"
base = "0x30"
max_speed = 2.0
max_yaw_rate = 90.0
```

```sql
CREATE TABLE Motion (name String, I2C String, address String);
INSERT INTO Motion (name, I2C, address) VALUES ('motion', '$i2c-sim', '0x30');
```

```mt
@Action
motion.forward;
0.5;
@
```

动作示例见 `tests/test_sim_motion.py`。未声明 `motion` 的世界行为不变；当前由 `demos/sim_spider/spider_world.toml` 声明该设备，其他场景以蜘蛛为主模型时会随模型继承，蜘蛛作为挂载结构的场景实例时则在子世界内生效。

> 仿真**相机不属于 `[[devices]]`**：现有 `hal.py:1172-1176` 的 `camera_capture` 分支直接调 `render_camera()`，不经过 `SimRig.device()`。它由独立的 `[camera]` 段描述。

`[[bindings]]`：`device`（引用 device id）、`channel`（int）、`joint`（引用 joint id）。校验器保证三者齐全、channel 在合法范围、joint 存在。

> **重要约束**：现有 `HALManager` 按 `(kind, address)` 查设备（`hal.py:469`），不区分 `path`。因此 v1 校验器要求**同一 world 内 `(bus, address)` 唯一**。这直接暴露了现状分叉：`default_rig()` 把 0x40 当 `PoseSensor`，`default_spider_rig()` 把 0x40 当 `PCA9685Sim`。见 §10 开放问题 Q2。

### 4.6 `[[props]]` / `[camera]` / `[view]`

`[[props]]`：`id`、`kind`（`camera_pillar` / `floor_marker`）、`position`（`[x,y,z]`，**统一单位：米**）、`height`（可选）、`color`（命名色枚举）。相机渲染与 QML 场景共用同一份列表。

`[camera]`：`id`、`yaw_joint` / `pitch_joint`（引用 joint id）、`width` / `height`，以及现有 `render_camera()` 里写死的姿态/投影常量——`eye_height`（0.10）、`focal_scale`（0.9）、`near`（0.08）、`grid_extent`（12）、`yaw_neutral` / `pitch_neutral`（90.0 / 90.0）、`pitch_scale`（0.85）、`pitch_offset`（-0.10）、`pitch_limit`（1.35）。纯绘制常量（背景色、地平线线宽）v1 留在代码里，不搬运。

`[view]`：只描述**部件类型 + 位姿 + 尺寸 + 命名色**，QML delegate 仍内置。v1 不做逐颗螺丝建模——gimbal 的层次结构由内置 delegate 固定，参数来自 spec。`view.order` 显式列出腿的渲染顺序，**取代 `spider_joint_args()` 的隐式重排**。

指定 `primary` 的场景可在入口显式声明 `[[props]]`；坐标是世界坐标，列表替换主模型的道具（`props = []` 可明确清空）。省略时保留主模型原有的地面标记，但不继承 `camera_pillar`。相机标定请使用 [`camera_calibration_world.toml`](../demos/camera_calibration_world.toml)，该入口独立声明四根柱子。单文件世界仍可声明自己的道具。

---

`[view].light_intensity` 是 `0.0`–`4.0` 的光照倍率，默认 `1.0`；World 可覆盖主模型的值。该设置同时作用于 Qt 第三人称的场景灯和 MuJoCo 图传的相机补光，不改变光照传感器读数，也不改变背景和不受灯光影响的材质。两种渲染器的曝光、光源和饱和上限不同，不保证同值时像素亮度一致。

可视部件可选 `texture = "textures/example.png"`：完整模型用 `[view.<部件名>]` 或 `[view.articulated_parts.<部件名>]`；轻量模型用 `[parts.<部件名>]`。相对路径从该模型 TOML 所在目录解析，不从场景入口解析。默认使用原来的纯色；不改变碰撞、驱动、质量或关节。支持 PNG 和 JPEG（`.jpg`、`.jpeg`），扩展名须与实际格式一致。在 DNFS 中将图片作为文件节点和模型一起存放，同步时自动下载，离线使用缓存。每张最多 2 MiB、1024×1024 像素，每场景最多 64 张，DNFS 同步总大小最多 16 MiB；缺失或无效的引用会报错。

**物品贴图默认按物理尺寸重复平铺**，已有只写 `texture` 的模型也适用。以下部件的正面宽 40 cm、高 10 cm（`scale` 是 100 mm 基础图元的倍数，不是米）：

```toml
[view.body]
primitive = "cube"
scale = [4.0, 1.0, 2.0]
texture = "textures/wood.png"
texture_mode = "repeat"  # 默认值；整张标志用 "stretch"，此时移除 tile_size
tile_size = 0.1          # 每张图片宽度，单位米，默认 0.1，范围 0.01–100
```

- 图片高度按原图比例换算：2:1 的图在上例每张占 10 × 5 cm，正面铺 4 × 2 张。边缘不满一张时裁切，实例缩放只改变重复次数。拼接是否有明显接缝取决于原图边缘是否连续。
- 长方体各面独立计算；圆柱侧面按周长和高度展开，端盖平面映射。球面和胶囊端部按经纬展开，靠近极点会有收缩。`stretch` 使用归一化坐标铺满各面。两项配置都要求同部件声明 `texture`，不影响地面配置。
- `[view.textures]` 也支持内联表，例如 `"lf.hip" = { texture = "textures/leg.png", tile_size = 0.02 }` 或 `body = { texture = "textures/logo.png", texture_mode = "stretch" }`。同名项优先于 `[view.body]` 等部件定义的贴图及其参数。

主蜘蛛的程序化表面使用 `[view.textures]`，例如 `body = "textures/shell.png"`、`"lf.hip" = "textures/leg.png"`。腿 ID 来自 `[[legs]]`，角色为 `hip`、`thigh`、`palm`、`left`、`right`；MuJoCo 相机只会在实际存在的几何上显示，物理爪未启用时没有对应的爪碰撞几何。Qt 和 MuJoCo 共用图片，但原生图元的 UV、光照不保证逐像素一致。轻量运动学的 Pillow 相机不绘制 3D 贴图。

#### 关节模型的自动摆动

`[view.articulated_parts]` 的节点可加 `sway = { amplitude = [0, 6, 0], period = 3.2, lag = 65 }`。`amplitude` 是局部 X、Y、Z 三轴转角振幅（度），`period` 是仿真秒数（最小 0.01），`lag` 是滞后角（度，默认 0）。每个轴在原 `rotation` 上叠加 `amplitude × sin(360° × t / period − lag)`。父节点带动子节点，逐节增大滞后角就能形成从根部向末端传递的波。示例见 `demos/sim_fuxi/fuxi.toml` 的 `tail_root` 至 `tail_end`。摆动只影响显示，随仿真暂停，不占用舵机通道，也不改变碰撞体。

带 `joint` 的节点还可加 `slide = [x, y, z]`：按该关节相对 `zero` 的每度值平移的局部向量（米/度，位于父节点坐标系，随实例 `scale` 缩放）。`axis` 可取 `"none"` 表示只平移不旋转；不写 `axis` 且给了 `slide` 时默认为 `"none"`。平移同样只影响显示姿态。

#### World 地面与背景

在场景入口或单独运行的世界中设置，不写进 `[[instances]]` 引用的模型。已有 `[view]` 时合并字段，不要重复声明同名表。

```toml
[view]
background_color = "#BFD8ED"  # 也可用 sky、slate_700 等命名色
light_intensity = 0.85

[view.floor]
texture = "textures/stone.jpg"
tile_size = 0.5                # 一张图平铺的边长，单位米
```

- `texture` 相对 **World 入口目录**，不是主模型目录。需提供实际图片，校验、数量、大小限制和 DNFS 缓存规则同部件贴图。`tile_size` 默认 1 米，范围 0.01–100 米，必须搭配贴图；非正方形图片会映射到正方形。贴图替换白砖及黑缝，不覆盖场景标记，也不改变碰撞或摩擦。未设置贴图时保留默认砖面。
- Qt 第三人称和 MuJoCo 第一人称的贴图地面参与场景光照，不打雷时也保留主光投影；闪电只叠加短暂投影。轻量相机对地面单独做透视投影和亮度缩放，远处用平均色简化，不模拟阴影。不同渲染器不保证纹理方向、曝光和像素完全相同。
- `background_color` 可独立配置，影响空白区域，不受 `light_intensity` 控制。省略时沿用原浅灰背景；历史模型中的 `clear_color` 不会覆盖场景背景。闪电不会改变背景色，也不叠加全屏白色遮罩。

### 4.7 `[[instances]]`：可复用的模型与碰撞体

一个世界最多 32 个实例（含主实例）。`primary` 指定玩家默认控制的物体；本地世界中的非主实例可通过 `structure` 独立启动自己的设备和 Daemon。未挂载结构的实例仍是道具；在 MuJoCo 下可使用已声明的固定或动态刚体。

物体文件可在 `[physics.rigid_body]` 声明 `motion = "static"`（默认）或 `"dynamic"`（必须给 `mass`，kg）。`shape` 与 `size` 分别为 `box` 全边长 `[x,y,z]`、`cylinder` `[半径,全高]`（Y 轴）或 `sphere` `[半径]`；`center` 为局部中心坐标，长度均为米。`friction` 是表面滑动摩擦系数，同优先级接触按 MuJoCo 的较大值合并。惯量按均质形状计算，碰撞体与腿式结构互斥。

腿式模型的 `[physics]` 可设置 `chassis_size`（全尺寸，米）、`chassis_mass`、`hip_mass`、`thigh_mass`（kg）、`hip_radius`、`thigh_radius`（米）、`servo_kp`、`servo_kv`（弧度制位置伺服增益）和 `max_torque`（N·m）。示例值为未标定的演示参数。

```toml
[[instances]]
id = "planter-left"
model = "models/planter.toml"
position = [-0.42, 0.0, 0.18]
yaw_deg = 90
```

- `id` 在世界内唯一；同一个模型可引用多次。`position = [x, y, z]` 必填，单位米，Y 向上。`yaw_deg` 默认为 0，按 Qt Quick 3D 的右手规则绕 Y 轴旋转。不会自动避让；位置相同会共享原点，位置不同但间距不足也可能穿插。
- 附属实例和主实例都可用 `scale` 绕模型原点等比缩放，默认 `1.0`，范围 `0.01`–`100`；不改变摆放位置、朝向或模型文件。已声明的 MuJoCo 刚体碰撞尺寸和中心偏移随之缩放，质量仍取模型声明值。主实例缩放还会同步缩放 `[view]` 几何、`[view.articulated_parts]`、`[camera]` 的 `eye_height`/`near`，以及 `[physics]` 的长度量（腿几何、`hip_arm`/`limb`/`body_drop`/`stand_height`/`ground_height`/`stance_tolerance`、半径、`chassis_size` 与爪夹几何），使 kinematic 与 MuJoCo 的物理与 3D 画面一致；角度、时间、质量、摩擦、增益和扭矩保持声明值。带腿的主实例静止高度会随缩放变化，必要时请同时调整实例 `position` 的 `y` 初始高度。
- `model` 相对入口世界所在目录，路径须与实际节点大小写一致（同一入口不能引用仅大小写不同的两个文件）；不允许 URL、绝对路径、`..` 或引用目录外的文件。DNFS 在入口节点所在目录下解析并下载依赖，保留相对路径；配置仍只需映射入口 world。
- 可以直接引用完整的 `spec_version = 1` world：读取并校验整份配置，实例化 `[view]` 中除 `floor` 外的几何以及可选的 `[physics.rigid_body]`。不允许嵌套实例。未挂载 `structure` 时只使用模型数据，不注册其设备。
- 纯几何文件仍支持 `model_version = 1` 和 `[parts.<id>]`，最多 64 个零件。`primitive` 支持 `cube`、`cylinder` 和 `sphere`；`position` 是模型局部坐标（米）；`scale` 以 0.1 米基本几何体为基准；`color` 沿用命名色板。
- `structure` 是相对的 `.sql` 路径：本地场景从场景目录解析，DNFS 场景按机器人 `root` 下的 dnfs 节点路径解析（下载后落在 `instances/<id>/`）。两种来源都不允许跳出各自根目录；`INCLUDE` 相对 SQL 所在目录。支持完整机器人 spec（包括带腿的 `quadruped_kinematic` 模型）：结构 SQL 提供拓扑、通道、限幅与安装反向，模型提供空间、腿与云台几何、物理参数和外观，合并规则与主实例一致。无腿模型仍可用作固定底座；在 MuJoCo 场景中可有静态碰撞外壳，外壳不跟随挥手等关节动作。主实例仍由入口提供结构 SQL。
- 非主实例可用 `[instances.rigid_body]` 为当前摆放声明静态碰撞体，字段与 `[physics.rigid_body]` 相同，只支持 `motion = "static"`。它替换该实例的模型碰撞体，不修改模型本身，也不改变视觉几何；尺寸和中心同样随实例缩放。主实例仍在模型中声明碰撞体。
- 挂载结构的实例用入口配置的驱动目录，但各有独立的变量、设备、Reflex 和 Daemon。设备全部构建后才开始执行 Daemon；预览和静态检查不启动。实例 HAL 不允许真机、宿主网络或命令执行；只使用可信驱动，Python 驱动不因此变成沙箱。
- DNFS 下实例结构可自行解析：按 `root` 解析节点路径并下载到该机器人自己的缓存，驱动仍只能取自 `dnfs.toml` 里该机器人的 `modules` 组；结构需要的驱动在组内找不到时 `prepare` 直接失败，不会启动半套实例。结构里的 `INCLUDE` 从该结构的 dnfs 同名目录下载到 `instances/<id>/` 下，保持相对路径；若缓存缺少这些脚本或实例的驱动副本，`prepare` 会重新下载。CLI 的 `--world` 也以世界文件所在目录为根解析缓存实例，避免 `check` 与服务端加载路径不一致。
- 快照的 `scene.instances` 提供静态摆放、几何和关节绑定；`instance_joints` 按实例 ID 给出当前关节角，`instance_world_poses` 给出结构化子世界的场景位姿（带腿模型的位置已扣除站立基准高度）和四元数。父世界每个 tick 用子世界自己的 `SimWorld` 推进关节、支撑、倾斜、摩擦和 `motion` 保持，但不推进父时钟。Qt 更新实例位姿和关节节点而不重建场景；MuJoCo 抓图使用同一子世界位姿与关节绘制这些实例。结构化实例不进入父世界的刚体碰撞求解；为了让它与主机器人和被动刚体碰撞，MuJoCo 父模型会为未声明 `rigid_body` 的带腿结构化实例自动生成隐藏的运动学（mocap）碰撞代理：每腿从 `[[legs]]` 与关节构造髋/大腿胶囊，加一个底盘盒，每拍跟随子世界位姿和关节角更新。代理是单向的运动学障碍（主机器人会被挡住/推开，不会反过来改变子世界的运动），不含爪指与云台；显式 `[instances.rigid_body]` 外壳仍优先。`instance_poses` 仍只给求解器内刚体实例的位姿。轻量后端的第一人称抓图仍不渲染附属实例。
- 示例：[`autonomous_fuxi_world.toml`](../demos/autonomous_fuxi_world.toml)，主结构仍用 `sim_spider/spider_sim.sql`；两只伏羲加载同一份结构，各自运行 `idle_wave`。在仓库根目录启动：

  ```sh
  python -m pymybot gui --source filesystem --robot demos/sim_spider/spider_sim.sql --world demos/autonomous_fuxi_world.toml --module-path demos/sim_spider/modules --module-path tests/fixtures/basic
  ```

  `gui --world` 仅覆盖此次启动时选中的本地机器人，不写入配置；切到其他机器人按其各自的世界加载。

- 结构化动态实例示例：[`hero_world.toml`](../demos/hero_world.toml) 以英雄为主实例、蜘蛛为挂载 `sim_spider/spider_scene.sql` 的附属实例。蜘蛛包装结构用 `INCLUDE 'spider_sim.sql';` 直接复用原结构的 14 路舵机与 PCA9685，仅追加一条 `Daemon(target = 'scripts/walk-fl.mt')` 周期执行现有动作脚本，不复制拓扑、不另造步态。`Daemon.target` 支持驱动名、公共 Reflex 名，或相对结构目录／脚本根解析的 `.mt` 动作脚本路径。腿部模型的可视化位姿扣除了站立基准高度，静止时脚爪落在地面。启动方式：

  ```sh
  python -m pymybot gui --source filesystem --robot demos/sim_spider/spider_sim.sql --world demos/hero_world.toml --module-path demos/sim_spider/modules --module-path tests/fixtures/basic
  ```

**纯场景入口**：在顶层设置 `primary = "spider"`，指向一个 `[[instances]].id`。除 `spec_version`、`name`、`description`、`primary` 和 `instances` 外，还支持顶层 `dt` 与场景 `[physics]`（仅 `backend`、`gravity`、`friction`、`substep_hz`）。显式字段覆盖主模型同名值，未指定字段兼容旧入口继承规则，不允许在场景重定义物体质量、关节或布线。主实例必须引用完整机器人 spec：该 spec 供应关节、腿、设备、物理、道具和视图配置；实例的位置、朝向与 `scale` 覆盖/缩放主模型，其中位置是机身初始位置。结构 SQL 仍负责接线和校准。主实例走原有机器人渲染路径，不再重复画成静态模型。旧入口不写 `primary`，仍按原规则加载。

**实例事件**：完整模型 TOML 可声明 `[[events]]`，支持按键 `key` 和视角转动 `camera_orbit`，不改变设备到关节的 `[[bindings]]`。纯场景入口不声明规则。加载场景时默认选主实例；在 GUI「事件目标实例」切换后，只装载该实例模型的规则，仍在已有的实例 Robot 上运行。静态实例没有 Robot，不回退到主实例。见[事件绑定用法](Introduce.md#事件绑定按键与相机)。

独立碰撞演示：安装 `pymybot[mujoco]` 后，在仓库根目录启动：

```sh
python -m pymybot gui --source filesystem --robot demos/sim_spider/spider_sim.sql --world demos/mujoco_collision_world.toml --module-path demos/sim_spider/modules --module-path tests/fixtures/basic
```

伏羲会自动挥手。用动作编辑器打开并运行 [`collision_push.mt`](../demos/collision_push.mt)，蜘蛛右前腿会推开花盆。伏羲的盘身使用固定碰撞外壳，手臂只驱动外观。普通场景不受影响。

可运行示例：[`multi_model_world.toml`](../demos/multi_model_world.toml) 直接引用 [`sim_spider/spider_world.toml`](../demos/sim_spider/spider_world.toml) 与 [`sim_planter/planter.toml`](../demos/sim_planter/planter.toml)。DNFS 联调时，把入口放在两份现存 spec 的共同上级目录（也可以同目录），并按实际目录调整 `model`；无需重新上传现存模型。

## 5. Snapshot v2 契约

腿式 MuJoCo 快照另带顶层 `robot_geometry`：机身 `position`、`quat`、`size`（全边长），以及 `links` 中每个 `leg` / `role` 对应的胶囊体 `position`、`quat`、`radius`、`halfLength`。变换均为世界坐标（米、Y 向上、四元数 wxyz），半长不含半球，局部 -Z 端为远端。Qt 只做单位和基本几何轴转换，不再由舵机角重建髋和腿。云台仍是装饰。启用 `[physics.claw]` 后 `physicalClaws = true`，每腿增加 `palm`、`left`、`right` 三个几何体，Qt 不再画旧的装饰夹指。轻量引擎和旧快照不带该字段，沿用关节渲染；动态几何不参与 `scene_revision` 的判定。

现有字段全部保留（GUI 与 6 个测试文件依赖），**追加**两个字段：

```json
{
  "schema_version": 2,
  "t": 0.0,
  "pose": {"x": 0, "y": 0.12, "z": 0, "yaw": 0, "roll": 0, "pitch": 0},
  "velocity": {"x": 0, "y": 0, "z": 0},
  "contact": true,
  "joints": [90.0, 180.0, "..."],
  "gimbal": {"yaw": 90.0, "pitch": 90.0},
  "objects": [
    {"id": "body", "type": "body", "transform": {"x": 0, "y": 0.12, "z": 0}},
    {"id": "rb", "type": "leg", "joints": {"hip": 90, "thigh": 180, "claw": 25}},
    {"id": "pillar_ne_far", "type": "camera_pillar", "position": [2.2, 0, 4.5]}
  ]
}
```

规则：`objects` 有序、`id` 唯一、长度 ≤ `limits.max_objects`、每项 ≤ 2 KiB；`type` 只允许注册表枚举。

已实施（§8.4）：`objects` 实际包含 `body`（带 `transform`）、每条 `leg`（带 `joints` 字典与 `foot` 坐标）、`gimbal`（带 `joints` 字典）与每个 `prop`（带 `position`/`height`/`color`）。顶层 `gimbal` 字段同时接线到真实关节，不再是没人写入的死值。

**`serve.py` 的变更检测 key 必须纳入 `objects`**：否则静态物品变化永远推送不到 GUI。已改为把 `(id, position)` 一并纳入。

---

## 6. 完整示例

[`sim-world-spec.example.toml`](sim-world-spec.example.toml) 是内置蜘蛛世界的 v1 TOML 示例：14 个关节、4 条腿、14 条绑定及相机和呈现参数。道具只有四个地面标记；标定柱只在独立的 [`camera_calibration_world.toml`](../demos/camera_calibration_world.toml) 场景中声明。

回归测试用正式的 spec 加载器解析示例，并与内置蜘蛛世界比对：

```sh
python -m pytest tests/test_world_spec.py -q -k shipped_example
python -m pytest tests/test_world_spec.py::test_the_example_matches_the_built_in_spider_world -q
```

---

## 7. 迁移对照表

> 「阶段」对应 §8。行号基于 `main@b4a3b5f`。**本阶段不改任何代码**，此表供评审与后续排期。

### 7.1 `pymybot/sim.py`

| 位置 | 现状硬编码 | 目标 spec 字段 / 组件 | 阶段 |
| --- | --- | --- | --- |
| `:14-15` | `MAX_JOINTS=16` / `DEFAULT_JOINTS=4` | `[limits].max_joints` / `[[joints]]` 长度 | P1 |
| `:19-25` | `SPIDER_CHANNELS` 通道→下标映射 | `[[bindings]]` + `[[joints]].index` | P1 |
| `:32` | `THIGH_MIRROR` 四元组 | `[[joints]].mirror` | P1 |
| `:33` | `SPIDER_NEUTRAL` 14 个角 | `[[joints]].neutral` | P1 |
| `:37-42` | `LEG_GEOMETRY` 四腿几何 | `[[legs]].yaw/hip_x/hip_z` | P1 |
| `:43-47` | `HIP_ARM/LIMB/SPLAY/BODY_DROP/STANCE_TOLERANCE` | `[physics].hip_arm/limb/splay/body_drop/stance_tolerance` | P1 |
| `:79-99` | `SimWorld` dataclass 默认值 | `[state]` + `[physics]` | P1 |
| `:102-117` | `_leg_support`：`leg*3`、`THIGH_MIRROR[leg]` | 按 `[[legs]].joints` 取 id，读 `joint.mirror` | P1 |
| `:119-120` | `_support_height` 固定 `/4.0` | `len(legs)` | P1 |
| `:141` | `_advance` 的 `range(4)` | `len(legs)` | P1 |
| `:158-163` | left/right/front/back 写死索引 `(1,2)/(0,3)` | `[physics].support_groups` | P1 |
| `:204-218` | `_foot` 读 `LEG_GEOMETRY[leg]` | `legs[id]` | P1 |
| `:220-229` | `_planted` 的 `range(4)` | `len(legs)` | P1 |
| `:242-254` | `snapshot()` 固定字段 | 追加 `schema_version` + `objects` | P1 |
| `:257-280` | `PoseSensor(base=0x40)` | `[[devices]] type="pose_sensor" base=...` | P1 |
| `:283-307` | `ServoBank` 地址 0x20 | `[[devices]] type="servo_bank"` | P1 |
| `:310-357` | `PCA9685Sim` 默认 `SPIDER_CHANNELS` | `[[devices]] type="pca9685"` + `[[bindings]]` 注入 | P1 |
| `:360-375` | `SimRig.attach()` 手工调用 | `build_rig(spec)` 按 spec 构建 | P0/P1 |
| `:378-384` | `default_rig()`（0x40=PoseSensor, 0x20=ServoBank） | 内置 `sim-default.world.toml` | P0 |
| `:387-392` | `default_spider_rig()`（0x40=PCA9685Sim） | 内置 `sim-spider.world.toml` | P0 |
| `:395-413` | `spider_joint_args()` 14→4 腿重排 | 删除；GUI 直接按 `objects[].id` 取值 | P3 |
| `:416-503` | `render_camera` 四根立柱坐标/颜色 | `[[props]] kind="camera_pillar"` | P3 |
| `:479-489` | 地平线网格 `range(-12,13)` | `[camera].grid_extent` | P3 |

### 7.2 `pymybot/gui/assets/robot_scene.qml`

| 位置 | 现状硬编码 | 目标 | 阶段 |
| --- | --- | --- | --- |
| `:10-27` | `legAngles/legHip/legThigh/legThighMirror/legClaw` 五个长度 4 的数组属性 | 由 `objects` 驱动的 `worldObjects` model | P3 |
| `:13-17` | 大腿中立角与镜像数组 | `[[joints]].neutral/mirror`，经 `objects` 传入 | P3 |
| `:71-93` | body / sensor pod 的 `scale`、`position`、色值 | `[view].body` / `[view].sensor_pod` | P3 |
| `:95-226` | 云台 10+ 个 `Model` 的固定坐标 | 内置 gimbal delegate + `[view].gimbal` 参数 | P3 |
| `:232-241` | `Repeater3D { model: 4 }`、`conf[index]` 四腿坐标与 yaw | `Repeater3D { model: worldObjects }` + `[[legs]]` / `[view].order` | P3 |
| `:256, :285, :310` | `legHip[index] - 90`、镜像分支、`legClaw[index]*0.5` | 由 `objects` 的 joint 值驱动；镜像逻辑收敛到一处 | P3 |
| `:343-375` | 地面网格 21×21 | `[view].floor` 参数 | P3 |
| `:378-407` | 4 个地面标记的坐标与色值 | `[[props]] kind="floor_marker"` | P3 |

### 7.3 装配与消费链路

| 位置 | 现状 | 目标 | 阶段 |
| --- | --- | --- | --- |
| `pymybot/hal.py:174-182` | `HALManager.sim` 懒加载 `default_rig()` | 构造时注入由 spec 构建的 rig；去掉隐式默认 | P0 |
| `pymybot/hal.py:468-474` | `self.sim.device("i2c", address)` 按地址查 | v1 不变；spec 校验保证 `(bus,address)` 唯一 | P0 |
| `pymybot/hal.py:533-540` | SPI 分支同理 | 不变 | — |
| `pymybot/hal.py:363-364, :966` | `sim://` 路径识别 | 不变（spec 的 `path` 复用同一正则） | — |
| `pymybot/hal.py:1172-1176` | `render_camera(self.sim.world, ...)` | 从 spec 读取 props 与相机参数 | P3 |
| `pymybot/serve.py:176-182` | `sim_rig()` **无条件** `default_spider_rig()` | `build_rig(world_spec)`，按当前 robot 选 world | P0 |
| `pymybot/serve.py:595-604` | `_sim_stream` 变更 key 只含 joints/pose/gimbal | key 纳入 `objects` | P1 |
| `pymybot/gui/app.py:37, :1102` | `spider_joint_args(state["joints"])` → `set_spider` | 消费 `objects`，按 id 绑定 | P3 |
| `pymybot/gui/scene3d.py:98-111` | `set_spider(hip, thigh, claw, yaw, pitch)` + `_four()` 截断到 4 | 保留为 v1 兼容包装，内部改为遍历 objects | P3 |
| `pymybot/source.py:106-111` | `Layout` 三字段 | 增加 `world: Path \| None` | P2 |
| `pymybot/source.py:145-151` | `RobotSpec` | 增加 `world` | P2 |
| `pymybot/source.py:194-218` | `_parse_robot()` 解析 root/structure/modules/scripts/prompts | 增加 `world` 严格校验 | P2 |
| `pymybot/source.py:378-385` | `_layout()` | 解析 `cache/world.toml` | P2 |
| `pymybot/source.py:388-406` | `_download()` | 复用 `_resolve_path` 下载 world 单节点 | P2 |
| `docs/dnfs.toml.example` | `[robots.*]` 五种字段 | 增加 `world` 说明与示例 | P2 |
| `docs/cli.md` | 全局选项表 | 增加 `--world` | P2 |
| `demos/sim_spider/README.md:77-78` | 注明 CLI 与 GUI rig 不一致 | 迁移后改写该段 | P0 |

---

## 8. 分期与验收

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| **P0 基线** | 先固化回归快照基线；统一 rig 构建入口，消除 `default_rig` / `default_spider_rig` 分叉；内置两份 world spec，行为 bit-for-bit 不变 | 全部 sim 测试与原快照逐字节一致 |
| **P1 数据化** | 实现 spec 解析 + 严格校验 + 组件类型注册表 + `build_rig()`；常量搬进数据；`snapshot` v2 | `tests/test_sim*.py` 全绿；新增 `test_world_spec.py` 覆盖非法键/悬空引用/越界/`(bus,address)` 冲突 |
| **P2 dnfs** | `dnfs.toml` 加 `world`，复用缓存/指纹/离线回退；spec 与 structure SQL 同样过静态门禁 | `tests/test_dnfs_source.py` 扩展；断网时回退到上次缓存 |
| **P3 视图解耦** | QML `Repeater3D` 动态实例；相机按 props 渲染；删除 `spider_joint_args` | `test_gui_scene3d.py` / `test_sim_camera.py` 全绿；加一个⑥腿世界能渲染且相机可见新道具 |
| **P4 物理可插拔** | 通用连杆/约束或接 MuJoCo | 已完成，见 §8.8 |

回归基线文件（P0 前置）：`tests/test_sim.py`、`test_sim_physics.py`（8 项，含确定性）、`test_sim_camera.py`（4 项）、`test_sim_demo.py`（3 项）、`test_gui_scene3d.py`（2 项）、`test_gui_jointmap.py`（3 项）。建议新增 `tests/fixtures/sim_baseline.json` 保存中立姿态 + 一次 `step(1.0)` 后的 `snapshot()`，作为「一字节不变」的判定依据。

### 8.1 P0 实施记录（已完成）

| 改动 | 位置 | 说明 |
| --- | --- | --- |
| 新增统一装配入口 | `pymybot/sim.py`：`build_rig(profile, *, world=None)`，`RIG_PROFILES = ("default", "spider")` | 唯一挂载设备的地方；`default_rig()` / `default_spider_rig()` 降级为兼容别名 |
| 设备按总线寻址 | `pymybot/sim.py`：`SimRig.attach(..., path=None)` / `SimRig.device(kind, identity, path=None)` | 新增 `(kind, path, identity)` 键，保留 `(kind, identity)` 回退，旧 rig 解析结果不变 |
| HAL 走统一入口 | `pymybot/hal.py`：`sim` 懒加载改 `build_rig("default")`；I2C sim 分支按 `(kind, path, address)` 查找 | SPI 分支原本就按 path 查，未改 |
| serve 走统一入口 | `pymybot/serve.py`：`sim_rig()` 改 `build_rig("spider")` | GUI / serve / MCP 共享同一个世界 |
| 回归基线 | 新增 `tests/fixtures/sim_baseline.json`、`tests/test_sim_baseline.py` | 固化中立姿态、PCA9685 解码、一次 `step(1.0)` 后的 snapshot、姿态传感器读值 |
| 装配契约测试 | 新增 `tests/test_sim_rig.py` | 覆盖 profile 设备集、未知 profile 拒绝、调用方自带 world、兼容别名、路径优先查找、HAL 端到端 |

**P0 未做（有意保留）**：`default` profile 的设备未声明总线路径，保持「任意总线可用」的通用语义；`spider` profile 额外绑定 `sim://spider`。Q2 的行为统一随后单独实施，见 §8.2。

### 8.2 Q2 实施记录（已完成，含行为变化）

| 改动 | 位置 | 说明 |
| --- | --- | --- |
| 总线路径决定设备 | `pymybot/sim.py`：`SimRig.attach_bus(kind, path, identity, device)` | 只注册 `(kind, path, identity)`，不替换共享设备 |
| 蜘蛛 rig 成为超集 | `pymybot/sim.py`：`build_rig("spider")` | 挂通用 PoseSensor@0x40、ServoBank@0x20，再挂 `sim://spider` 专用 PCA9685@0x40 |
| HAL 默认用统一 rig | `pymybot/hal.py`：`sim` 懒加载 → `build_rig("spider")` | CLI 与 GUI / serve / MCP 共享同一个世界 |
| 查找语义变化 | `SimRig.device("i2c", 0x40)` | 不带路径返回通用姿态传感器；蜘蛛的 PCA9685 需带 `path="sim://spider"` |
| 端到端验证 | `tests/test_sim_demo.py::test_demo_drives_the_joints_without_an_injected_world` | 不注入 world 的 run 真的写进关节目标 |
| 真实 dnfs 验证 | 手工（qsont.me `sim-spider` 缓存 + 真实 Lua 驱动） | `s1` → 54.76（期望 55）、`s2` → 149.68（期望 150），关节离开中立姿态 |

**行为变化（已在 CHANGELOG 明说）**：CLI `run` 面对 `sim://spider` 结构时，第一次真正驱动关节；此前 0x40 是只读姿态传感器，写入被静默吞掉而回执仍报 OK。`sim://spider` 之外的任何总线语义不变（仍拿到通用姿态传感器）。

### 8.3 Q3 实施记录（已完成，严格绑定）

| 改动 | 位置 | 说明 |
| --- | --- | --- |
| 设备绑定到总线 | `pymybot/sim.py`：`SimRig.attach_bus(kind, path, identity, device)` | 只注册 `(kind, path, identity)`；`attach(kind, identity, device)` 保留为「任意总线可用」的共享设备 |
| 内置 profile 全部绑定 | `pymybot/sim.py`：`build_rig("default" / "spider")` | 姿态传感器 → `sim://imu`、舵机库 → `sim://servo`、PCA9685 → `sim://spider` |
| 查找键 | `pymybot/hal.py` | I2C 按 `(kind, path, address)` 查找，命中失败再回退共享键 |
| 可诊断报错 | `pymybot/hal.py` | `sim I2C device is not attached: address 0x40 on sim://other` |
| 设备清单 | `pymybot/sim.py`：`SimRig.devices()` | 返回 `(kind, path, identity, type)` 行，供 doctor 与诊断使用 |

**行为变化**：结构若访问 rig 未承载的总线（如 `sim://other`），transfer 失败并报出总线与地址，不再静默命中别的芯片。`sim://spider`、`sim://imu`、`sim://servo` 三条既有总线行为不变；真实 dnfs `sim-spider` 资产复验：`s1` → 54.76、`s2` → 149.68，与 Q2 一致。

**与 P1 的衔接**：spec 的 `[[devices]]` 已有 `path` 字段，v1 校验器应把「`(bus,address)` 唯一」收紧为「`(bus,path,address)` 唯一」，正好匹配本阶段的绑定语义。

### 8.4 P1 实施记录（已完成，数据化）

| 改动 | 位置 | 说明 |
| --- | --- | --- |
| 新增数据层 | `pymybot/world_spec.py` | `JointSpec` / `LegSpec` / `PhysicsSpec` / `BodyShape` / `DeviceSpec` / `BindingSpec` / `PropSpec` / `CameraSpec` / `ViewSpec` / `WorldSpec`；`parse_world_spec()` / `load_world_spec()` |
| 严格校验 | 同上 | 白名单键、类型与范围、id 唯一、引用完整、joint index 连续、`(bus,path,address)` 唯一、组件类型与颜色枚举、`path` 只允许 `sim://`；未知项一律 `WorldSpecError` |
| 几何数据化 | `pymybot/sim.py` | `SimWorld` 由 `BodyShape` 驱动：`_leg_support` / `_foot` / `_planted` / `_support_height` / `_advance` 不再写死 4 腿 3 关节与 `LEG_GEOMETRY` / `THIGH_MIRROR` / `SPIDER_NEUTRAL` |
| 组件注册表 | `pymybot/sim.py`：`COMPONENT_REGISTRY` | `pose_sensor` / `servo_bank` / `pca9685` 的行为留在仓库；spec 只能挑名字，不能引入新行为 |
| 统一装配路径 | `pymybot/sim.py`：`build_rig_from_spec(spec)` | 内置 profile 与外部 spec 走同一条装配路径；`build_rig(profile, spec=...)` 亦可 |
| snapshot v2 | `pymybot/sim.py`：`snapshot()` | 追加 `schema_version` 与 `objects`；`gimbal` 字段接线到真实关节 |
| 推送与变更检测 | `pymybot/serve.py` | `sim.state` 的变更检测 key 纳入 `objects` 的 `(id, position)` |
| 测试 | 新增 `tests/test_world_spec.py`（24 项） | 合法/非法 spec、悬空引用、重复 id、越界、设备冲突、未知枚举、示例与内置世界等价、加载后的 rig 与内置 rig 一致 |

**物理行为零变化**：基线对比确认 `pose` / `velocity` / `joints` / `contact` / `t` 逐位一致，只有 `gimbal` 从死值 `{0, 0}` 变为真实关节值 `{90, 90}`，并新增 `schema_version` 与 `objects`。

**内置世界与文档示例同源**：内置蜘蛛世界由 `_spider_spec()` 构造，`docs/sim-world-spec.example.toml` 是它的 TOML 等价物；测试断言二者的 joints / legs / devices / bindings / props / camera / view 完全一致，防止漂移。

**仍未做**：spec 尚无接线入口（CLI `--world` 与 dnfs 加载属 P2）；QML 仍用硬编码几何渲染（属 P3）。

### 8.5 P1.5 实施记录（已完成，结构成为拓扑权威）

| 改动 | 位置 | 说明 |
| --- | --- | --- |
| 读结构拓扑 | `pymybot/world_spec.py`：`parse_structure_topology(text)` | 从结构 SQL 读出舵机、控制器、总线、相机（用项目自带的 `sql.load_structure`） |
| 合并与交叉校验 | `pymybot/world_spec.py`：`apply_structure(spec, structure, bus_map=...)` | 关节、绑定、设备由结构推导；spec 提供空间与物理；矛盾即报错 |
| 物理总线显式映射 | 同上 | `bus_map={"i2c-1": "sim://spider"}`；没有隐式回落 |
| 关节 id 用舵机名 | `pymybot/sim.py`：`SPIDER_SERVO_CHANNELS` | id 归结构（`s1`..`s14`），`index` 归 spec（物理序），两者按名字对齐 |
| 装配支持结构 | `pymybot/sim.py`：`build_rig_from_spec(spec, structure=..., bus_map=...)` | 结构 + spec 与内置 profile 走同一装配路径 |
| 测试 | `tests/test_world_spec.py`（+9 项） | 拓扑推导、物理总线需映射、通道/地址/关节冲突报错、demo 结构 + demo spec 重建的 rig 与内置 rig 完全一致 |

**关节 id 变更**：内置蜘蛛世界的关节 id 从 `rb.hip` 一类物理名改为结构的舵机名 `s1`..`s14`；`index`（物理序）、`neutral`、`role`、`mirror` 与腿分组均不变，因此 `snapshot()` 的 joints 数组与 objects 的内容**逐位不变**（基线测试确认）。

依据与实测见 [拓扑推导分析](sim-world-topology-analysis.md)。

### 8.6 P2 实施记录（已完成，world spec 接入运行时）

| 改动 | 位置 | 说明 |
| --- | --- | --- |
| dnfs world 映射 | `pymybot/source.py`：`RobotSpec.world`、`_parse_robot()` | 每个 robot 可声明一个 world 节点路径 |
| 下载与校验 | `pymybot/source.py`：`DnfsSource._download()` | world 节点随子树下载，**下载后立即过 world spec 校验**，坏 spec 不进缓存 |
| 缓存布局 | `pymybot/source.py`：`Layout.world` | world 落在 `<cache>/world.toml`；离线回退同样可用 |
| 本地来源 | `pymybot/source.py`：`FilesystemSource(world=...)` | 本地文件源可指定 world |
| Robot 装配 | `pymybot/robot.py`：`Robot(world_spec=...)` | 结构 + spec 构建 rig；不给 spec 则沿用内置 profile |
| CLI 入口 | `pymybot/cli.py`：`--world FILE` | dnfs 模式下自动使用 robot 自己的 world |
| serve 入口 | `pymybot/serve.py` | `session.activate` 与 `agent.ask` 接受 `world`；dnfs 模式自动取 robot 的 world；带自己世界的会话会替换进程共享的世界（3D 视图随之切换） |

**缓存失效**：`_fingerprint` 哈希整棵子树，world 节点变化会自动触发重下，无需额外处理。

**测试**：`tests/test_dnfs_source.py` +2（world 下载到缓存、坏 world 被拒且不进缓存）；`tests/test_world_spec.py` +2（Robot 用 spec 构建世界、无 spec 时保持默认 profile）。

### 8.7 P3 实施记录（已完成，视图解耦）

| 改动 | 位置 | 说明 |
| --- | --- | --- |
| 相机读世界道具 | `pymybot/sim.py`：`render_camera(world, ..., camera=...)` | 不再硬编码四根柱子；道具来自 `world.props`，颜色走命名调色板，网格范围/焦距/俯仰参数来自 `CameraSpec` |
| 命名调色板 | `pymybot/sim.py`：`PALETTE` + `palette_rgb()` | spec 只给颜色名，RGB 值在仓库里，远端无法注入任意样式 |
| 场景数据 | `pymybot/sim.py`：`snapshot()["scene"]` | legs（id/坐标/yaw/中立角/镜像）、props、order、clearColor、parts；坐标已换算成视图单位（毫米） |
| 归一化腿角 | `pymybot/gui/jointmap.py`：`scene_legs(state)` | 按 leg id 配对角度，**不再需要位置重排**；只读字典，不依赖仿真 |
| QML 数据驱动 | `pymybot/gui/assets/robot_scene.qml` | `Repeater3D { model: view.sceneLegs.length }`，移除 `model: 4` 与内联 `conf` 数组；按 `conf.id` 解析角度 |
| 前端接线 | `pymybot/gui/scene3d.py`：`set_scene()`；`app.py` | 优先用 `objects` 驱动；`spider_joint_args` 降级为旧协议回退 |
| snapshot 版本 | `pymybot/sim.py` | `schema_version` 1 → 2 |

**行为变化**：3D 场景不再假定四足。世界没有腿时（generic profile）场景就是空的；世界有几条腿就画几条。`spider_joint_args` 保留但只作为旧场景的回退路径。

**测试**：新增 `tests/test_sim_scene.py`（12 项）：道具进入画面、无高度道具不画、相机参数生效、调色板解析、场景腿描述与角度、无腿世界、QML 不再硬编码、按 id 解析、QML 可解析。

**基线**：`tests/fixtures/sim_baseline.json` 更新，比对改为结构化比较（键序与 tuple/list 等价），因为 `scene` 内嵌 dict 的构造顺序有意义。物理、姿态、关节、objects **逐项未变**。

### 8.8 P4 实施记录（已完成，通用物理）

| 改动 | 位置 | 说明 |
| --- | --- | --- |
| 倾侧改为平面拟合 | `pymybot/sim.py`：`SimRig._tilt()` | 用各腿的**安装位置**（`hip_x`/`hip_z`）与支撑高度拟合平面，取斜率作为 roll/pitch；不再写死 `left/right/front/back` |
| 分组仍可选 | 同上 | 世界显式声明 `support_groups` 时优先使用——对"哪条腿和哪条腿配平"的明确陈述高于拟合 |
| 量纲归一 | 同上 | 斜率乘以腿的有效力矩臂，使结果与旧的支撑高差同量纲（旧公式的 1.2 倍左右稳定），避免"短臂抬高"被误读成更大倾斜 |
| 支撑模型可选 | `pymybot/world_spec.py`：`PHYSICS_MODELS` | `quadruped_kinematic`（平均，行走时抬腿会下沉）与 `static_support`（取最高，静态支撑时仍有腿托住） |
| 支撑高度按模型分派 | `pymybot/sim.py`：`_support_height()` | 前者取平均、后者取最大 |

**通用性验证**：3/5/6/8 足均稳定站立且中立姿态无倾斜；抬腿只产生该腿方位对应的倾斜轴（腿 0 在 +x 上时只产生 roll、pitch 恰为 0）；腿越多倾角越小（3 足 2.75° → 4 足 2.06° → 6 足 1.38°）；双腿共轴的退化布局不除零。

**兼容性**：四足的倾侧方向与原公式在六种抬腿情形下**全部一致**；数值为原式的 **0.611 倍**（四种单腿情形下比值恒定，是腿间距决定的几何常数，因平面拟合按全部腿配平，比按两侧配对平均更平滑）；内置蜘蛛世界声明了 `support_groups`，因此行为**逐位不变**。

**测试**：新增 `tests/test_sim_physics_generic.py`（20 项）。

---

## 9. 风险

| 风险 | 缓解 |
| --- | --- |
| 远端 spec 撑爆 `Repeater3D` | `[limits]` + 校验器在加载期拒绝，不进运行时 |
| 双份几何再次漂移 | 单一真值 + `objects` 契约；P3 删除所有重排函数 |
| 确定性被破坏 | `seed` / `dt` / `spec_version` 必填；`test_physics_is_deterministic` 保持 |
| 授权被悄悄放宽 | spec 的 `path` 只允许 `sim://` / `sim-*`；`--allow-hardware` 语义不变 |
| 单位混淆 | spec 统一米；QML 侧只在 delegate 内做 `×1000` 转换，草案已标注现状 mm/m 不一致 |
| 版本漂移 | `spec_version` 不匹配直接报错，不静默迁移 |

---

## 10. 开放问题（需拍板）

| # | 问题 | 我的建议 |
| --- | --- | --- |
| Q1 | v1 物理是否仍限定四足运动学？ | **已被 §4.2 与 §8.8 取代**：`[physics].backend` 可选 `kinematic` / `mujoco`，`[physics].model` 可选 `quadruped_kinematic` / `static_support`。当初限定四足是正确的起步选择，通用物理已按计划在 P4 落地。 |
| Q2 | P0 是「保留两份 world spec」还是「统一成 spider 一份」？ | ✅ **已决定并实施**（见 §8.2）：一个 rig 同时挂通用设备与 `sim://spider` 专用 PCA9685，总线路径决定命中谁。CLI 与 GUI 共用同一世界；CLI `run` 现在真的驱动关节（行为变化，已在 CHANGELOG 明说）。 |
| Q3 | 同一 `0x40` 地址冲突怎么解？ | ✅ **已决定并实施**（见 §8.3）：设备严格绑定到自己的总线，HAL 按 `(kind, path, identity)` 查找，`0x40` 在 `sim://spider` 与 `sim://imu` 上是不同设备。手工 `attach()` 的共享设备仍按地址回退。 |
| Q4 | 呈现参数（颜色/尺寸）是否也放 dnfs？ | **放**。纯数据无执行风险，但 QML delegate 必须内置，`primitive` 与 `color` 走枚举白名单，禁止任意 QML / mesh 路径。 |
| Q5 | `[[joints]].index` 兼容数组要留多久？ | v1 保留（`snapshot().joints` 被 GUI 和测试依赖）；v2 起让消费者全部改用 `objects[].id` 后再废弃。 |
| Q6 | 切换 robot / world 时 `SimWorld` 复用还是重建？ | **每次 activate 重建**，避免上一机器人的 pose/joints 串到下一个。 |
| Q7 | spec 放 dnfs 后是否需要哈希校验？ | 建议**不需要**，与现有 structure SQL 一致（映射由操作者写、内容经静态校验）；但需在 `docs/security.md` 增补一条明确的信任边界说明。 |

---

## 11. 下一步

P0–P4 均已落地。当前剩余事项与已知边界：

| # | 事项 | 状态 |
| --- | --- | --- |
| 1 | 无腿世界的支撑高度 | 已核实：`_support_height()` 在无腿时返回 `ground_height`，无腿世界稳定贴地，不存在被 `stand_height` 顶起的问题 |
| 2 | MuJoCo 物理参数 | **未标定**。质量、伺服增益、扭矩与接触参数仍是演示假设，未按真机测量；现有测试断言这些假设下的站立与抓取稳定性边界，不构成真机精度声明 |
| 3 | 爪夹自主抓取 | 未实现。现有回归只覆盖「预置物块 → 夹紧 → 移位 → 释放」，不含自主寻物与对准 |
| 4 | MuJoCo 第一人称抓图 | 需要可用的离屏 OpenGL 上下文；纯软件渲染环境下不可用，轻量后端不受影响 |
| 5 | 真机与仿真结构漂移 | 见 [拓扑推导分析](sim-world-topology-analysis.md) §5。目前靠 `apply_structure` 的交叉校验暴露矛盾，`--sim` 运行模式仍是独立提案 |
