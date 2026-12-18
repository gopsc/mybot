# World spec schema v1

> 状态：**game 分支（纯表现层）**。P0–P3 的声明式世界、拓扑校验与视图解耦保持；物理引擎（MuJoCo 后端、双足动力学、物理爪夹、刚体动力学）已移除，保留表现层水平圆形碰撞分离。动作脚本只写动作、只驱动视觉关节，不产生物理效果；行走/转向由模拟器专用 `motion` 器件与 `Motion.py` / `Steer.py` 驱动（见 §4.2 与 §12）。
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

- 不提供完整刚体动力学：机身不会因关节动作产生位移、倾斜、下落、推离或动量传递；仅做物体之间的表现层水平圆形碰撞分离（见 §4.2、§4.7 与 §12）。不支持导入任意 MJCF 文件。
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
| `role` | str | 否 | `prop` | 角色：`prop` / `human` / `npc` / `monster`；模型可声明默认值，`[[instances]]` 可覆盖 |
| `display_name` | str | 否 | `name` | 角色头顶名称，1–32 个字符（支持中文，禁止控制字符）；`[[instances]]` 可覆盖 |
| `stats` | table | 否 | 见下 | 角色静态战斗属性：`max_hp`（>0，默认 100）、`attack`（≥0，默认 0）；`[[instances]]` 可局部覆盖 |
| `attack` | table | 否 | 见下 | 前方扇形攻击设置：`range`（米）、`arc`（前方总角度）、`targets`（命中人数）、可选 `damage`（默认取 `stats.attack`）；`[[instances]]` 可局部覆盖 |
| `monster` | table | 否 | 见下 | `role = "monster"` 的追击参数：`speed`、`turn_rate`、`stop_distance` |
| `collision_radius` | float | 否 | 自动 | 水平圆形碰撞半径（米，`0` 禁用）；模型声明默认值，`[[instances]]` 可覆盖 |
| `pushable` | bool | 否 | `false` | 无 `motion` 器件的结构化实例/主实例是否可被碰撞推动（如另设 `collision_mass` 的伏羲）；模型声明默认值，`[[instances]]` 可覆盖 |
| `collision_mass` | float | 否 | `半径²` | 碰撞推动质量（>0，相对值，越大越难被推动）；模型声明默认值，`[[instances]]` 可覆盖 |
| `aura` | table | 否 | 无 | 定时光环/身体光晕：`delay` / `duration` / `radius` / `color` / `intensity`；模型或独立世界声明，`[[instances]]` 可局部覆盖 |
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
| `physics.backend` | str | `kinematic` | 仅允许 `kinematic`；`mujoco` 等值会被严格拒绝 |
| `physics.model` | str | `quadruped_kinematic` | 兼容保留（`quadruped_kinematic` / `static_support`），不再产生物理效果 |
| `physics.gravity/friction` | float | `9.81/2.5` | 兼容保留，无物理效果 |
| `physics.substep_hz` | float | `120` | 固定子步，用于关节插值与 `motion` 速度保持的确定性积分 |
| `physics.max_rate` | float | `180.0` | 世界默认关节角速度上限（deg/s）；关节自己的 `max_rate` 优先 |
| `physics.stance_tolerance` | float | `0.003` | 落足判定 |
| `physics.hip_arm/limb/body_drop` | float | `0.080/0.068/0.10` | 连杆尺寸（米） |
| `physics.splay` | float | `10.0` | 中立姿态外倾角（deg） |
| `physics.stand_height` | float | `0.12` | 站立高度基准（米）；仅对**有腿**世界生效 |
| `physics.ground_height` | float | `0.02` | 无腿时身体贴地的高度（米），即无腿世界的支撑高度 |
| `physics.support_groups` | table | — | `left/right/front/back` 各为 leg id 数组。**可选**：声明后按分组平均计算倾侧；不声明则按腿的安装位置做平面拟合 |

#### 纯表现层动作与模拟器专用驱动（game 分支）

本分支没有物理引擎：`mujoco` 后端、`[physics.biped]`、`[physics.claw]`、
`[physics.rigid_body]`、`chassis_size/chassis_mass/hip_mass/thigh_mass/servo_kp/servo_kv/max_torque`
等字段已删除，旧 TOML 引用它们会直接报 `WorldSpecError`，不会静默忽略。

- **动作脚本只写动作**：舵机/关节目标按 `max_rate` 插值并写入 `snapshot().joints` 与 3D 场景，仅驱动视觉。改变腿部姿态不会使机身移动、倾斜、下落、旋转或产生接触响应。单个目标写入保持按 `max_rate` 的线性限速逼近；若同一关节在 0.5 s 内被脚本关键帧反复重定向（如 60–120 ms 一帧的步态/攻击表），该关节自动切换为临界阻尼平滑跟随，允许最高 4×`max_rate` 的瞬时速度以跟上关键帧，平滑到达后恢复普通模式；`max_rate = 0` 的冻结关节始终不动。
- **机身运动只来自专用驱动**：世界可声明 `[[devices]] type = "motion"`（`path` 必须为 `sim://`），结构 SQL 用普通 I2C 表绑定 `Motion.py` / `Steer.py` 向寄存器写前进/侧向速度、偏航角速度与离地高度，写入即保持直到同轴清零或 `stop`（见 §4.5）。没有 `motion` 命令时机身保持静止（速度清零、高度不变）。
- **场景对象碰撞**：`SimWorld.step` 在父子世界完成步进后按水平圆形碰撞体分离重叠物体。默认半径由模型可见 primitive 水平包围范围 × 实例 `scale` 推导，可用模型/实例 `collision_radius` 覆盖（`0` 禁用）；高道具（`camera_pillar`）默认半径 `0.15` 米，`floor_marker` 不参与，除非显式声明半径。挂载 `motion` 器件的主实例/结构化实例，以及声明 `pushable = true` 的无 `motion` 结构化实例（例如伏羲），为可移动体；静态实例和高道具不可移动。已死亡的角色（怪物、NPC 及主角）自身世界保持冻结（无法移动、转向、出招或修改关节），但其碰撞体仍按原可移动性保留在碰撞求解中，因此尸体可以被其他物体推动、也能把推动传给前方物体。可移动体之间按质量反比（`1 / collision_mass`，默认取半径平方）分担重叠，移动体碰撞静态物时只推开移动体并保留切向滑动；每次步进迭代分离接触直到收敛，被推动的物体继续与其它物体求接触，因此能把推动传递给前方的下一个物体（连锁推动），且结果不受碰撞体列表顺序影响。只作用于 XZ 平面，不计算高度碰撞、动量或刚体动力学。所有可移动体（含被推动的尸体、`motion` 驱动的机身及结构化子世界）的位置都受视图地面范围约束：地面是以原点为中心的正方形，半边长取 `[view.floor].extent / 2`；未声明 `extent` 时按 3D 地面网格 `(grid_lines - 1) × grid_step`（默认 21 × 0.2 m，即半边长 2 m）计算。物体按自身碰撞半径向内收拢，不能走出或被推出地面；碰撞推动到边缘时会被地面挡住，另一方可移动体继续分担剩余分离量。
- **视觉内部关节**：`[[joints]] internal = true`（通常 `role = "aux"`）在结构合并时保留且不要求舵机行，供分层视觉使用。`SimWorld` 的表现层按动作目标计算这些关节并写入 `snapshot().joints`（例如 `waist_roll` 按当前左右髋关节角度差摆动以跟随腿部插值、`waist_pitch` 随突刺前倾，`attack_yaw`/`attack_pitch`/`attack_stance`/`attack_side` 在双腿同时下蹲时播放约 0.88 s 的纯视觉长矛突刺时间线），不改变机身位姿或任何物理量。突刺期间快照顶层追加 `strike`：`{progress: 0..1, phase: "windup" | "thrust" | "recover" | "return"}`，时间线结束后省略。Qt 第三人称据此在主角色长矛上渲染蓄力辉光、能量突刺光柱、顶点闪光/冲击环/火花与脚下蓄力地环，并让长矛和手部材质发光；同时给主角色施加纯视觉前冲位移（蓄力后撤约 0.10 m，突刺前冲约 0.52 m × scale，随收招归零）并同步移动名牌与地环，快照 `pose` 与碰撞位置保持不变。袖子/袖口挂在手臂枢轴上跟随大幅挥矛，效果只读快照，不产生物理效果，Pillow 抓图不绘制。
- **相机**：第一人称抓图始终使用 Pillow 轻量渲染（地面网格/贴图、道具、天气），不需要 OpenGL；MuJoCo 图传路径已移除。
- 验证：`python -m pytest -q tests/test_sim_physics.py tests/test_sim_physics_generic.py tests/test_sim_motion.py tests/test_sim_scscl.py`。

#### 场景天气 `[weather]`（可选）

在 World 入口添加下表；可用于带 `primary` 的场景或独立运行的单文件世界，不写入被引用的模型。旧场景默认晴天。示例见 [`weather_world.toml`](../demos/weather_world.toml)。

```toml
[weather]
rain_mm_h = 35.0      # 0–500 毫米/小时，0 停雨
thunder_mean_s = 8.0  # 平均雷电间隔（仿真秒），2–86400；0 关闭
seed = 7              # 0–2147483647；默认 0，可复现雷电时序
```

两种事件互相独立，省略的字段均为 0。第一次和后续雷电间隔均在平均间隔的 0.5–1.5 倍之间均匀随机取样，例中为 4–12 秒。每个雷电时刻再用同一随机源从 0、1、2、3 中等概率抽取本次连续闪电次数：0 次不产生闪光；多次时相邻两次闪光之间的间隔也在平均间隔的 0.5–1.5 倍之间随机取样，下一次雷电时刻排在本轮最后一次闪光之后的下一个随机间隔处。只在世界步进时推进，暂停、截图或读取传感器不会触发新事件。天气启用时快照顶层 `weather` 给出 `rain_mm_h`、累计闪电序号 `strike`（按实际发生的每次闪光递增）和闪光强度 `flash`（约 0.8 秒衰减至 0，再次闪光时重置为 1）。

雨丝使用屏幕空间绘制。Qt 第三人称始终启用来自主光的阴影，不打雷时物品也会按主光方向向地面及其他受光表面投影。闪电另以斜上方冷白定向光照亮地面和物体，迎光面更亮，并按当前几何和姿态叠加动态投影，闪光衰减结束后只关闭闪电投影。Pillow 相机仅近似调整地面和可见道具的亮度，不计算三维投影。降雨不模拟遮雨、积水、摩擦或湿度变化。GUI 在降雨时循环播放合成雨声，`rain_mm_h` 越大，雨点越密、背景雨声越响；雷声独立叠加。停雨、切换场景或关闭模拟器时停止原雨声。同步或激活 dnfs 资源、模拟器后端未就绪/重启/退出等非正常运行阶段，雨丝、闪电与雷雨声暂停显示和播放，模拟器恢复正常后随世界状态恢复。无音频输出时仍显示天气，PNG 图传不带音轨。低帧率相机可能错过短暂闪光。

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

#### 定时光环/身体光晕 `[aura]`（可选，game 分支）

模型顶层、独立运行的单文件世界或 `[[instances]]` 行内表可声明定时视觉光环（场景入口中的模型/实例表，不写在带 `primary` 的场景顶层）：

```toml
[aura]
delay = 10.0      # 0–86400 秒，首次触发时间（从模拟时间 t=0 起算）；默认 10.0
duration = 4.0    # 0.1–86400 秒，每次触发后光效持续时长；默认 4.0
interval = 10.0   # 0–86400 秒；>0 时每隔 interval 秒再次触发（从 delay 开始），0 为只触发一次；默认 0
radius = 1.4      # 0.05–100 米，决定地面光池/光环扩散半径与点光源衰减；模型默认 0.8，Fuxi 放大到 1.4
color = "amber"   # 命名色或 "#rrggbb"；默认 amber
intensity = 3.2   # 0–20，0 关闭；驱动身体发光与局部 PointLight 亮度；模型默认 2.0，Fuxi 增强到 3.2
heal = 20.0       # 0–1000000；每次触发为光环内（水平距离 ≤ radius）存活的 human/npc 队友恢复的生命值；默认 0
damage = 10.0     # 0–1000000；每次触发对光环内存活的 monster 敌人造成的伤害；默认 0
```

实例级覆盖为局部合并：`[[instances]]` 的 `aura = { delay = 2.0, color = "#00ff80", ... }` 只改列出的字段，其余继承模型默认值；`intensity = 0` 可关闭模型中声明的默认光环。同一场景可有多个实例各自激活（快照按实例列出，最多 32 个活动槽位）。`interval > 0` 时每次触发都会在 `delay + k × interval` 时刻结算一次 `heal`/`damage`（大时间步也会按时间顺序补齐所有错过触发），造成伤害时把敌人对施法者记为记仇对象；施法者死亡期间不触发技能也不显示光环，`intensity = 0` 时整个技能关闭，死亡目标不会被回血或继续受伤；生命值变化写入 `snapshot().actors` 并推送 GUI。

- `fuxi.toml` 默认配置 `delay = 10.0`、`duration = 4.0`、`interval = 10.0`、`radius = 1.4`、`color = "amber"`、`intensity = 3.2`、`heal = 20.0`、`damage = 10.0`：伏羲的技能在仿真时间 10 秒时首次触发，此后每隔 10 秒再次触发；每次触发为光环内（水平距离 ≤ `radius`）存活的队友恢复 20 点生命，并对光环内存活的敌人造成 10 点伤害（伤害会记仇到伏羲）。光效部分每次触发先是伏羲身体被点亮（约 40% 光晕强度），地面出现一个快速增长的光圈（约 0.7 秒扩到 `radius`，随后渐隐）；光圈扩到最大后伏羲成为局部光源（身体发光升到全强度，身体中心 `PointLight` 在约 1.2 秒内渐亮至满亮度，半透明发光球出现并照亮周围角色/道具，地面光池保留）；最后约 30% 进度整体淡出，本次触发 `duration` 后光效收起，到下个 `interval` 时刻重新出现。各阶段按 `progress` 比例缩放，配置更长的 `duration` 会相应放慢。
- 光环时间只随 `SimWorld.step` 推进（暂停、抓图或读取快照不触发）；重载/重建 rig 从 `t = 0` 重新计时。活动光环跟随所属主实例、结构化子世界或静态实例的世界位姿（结构化实例移动时每帧更新位置），不影响机身运动、碰撞、AI、关节或确定性物理数据。
- 只有至少一个 `intensity > 0` 的光环处于活动期时，快照顶层才追加 `auras` 数组：每项含 `id`、`primary`、世界坐标 `x/y/z`（米）、`radius`、`color`、归一化 `r/g/b`、`intensity`、进度 `progress`（0–1）；无活动光环时省略该字段，GUI 同步清空光效。`serve.py` 的 `sim.state` 变更 key 已纳入 `auras`，活动期间进度/位置变化会持续推送。
- 3D GUI（`robot_scene.qml`）负责渲染：主体材质 `emissiveFactor` 先显示伏羲被点亮，再随成为光源升到全强度；每个活动槽位包含 `PointLight`、半透明发光球、地面光池与 16 段环形光圈。`PointLight` 在光圈扩到最大后才渐亮，半透明发光球随光源阶段出现并变大；光源按真实场景毫米单位校正反平方衰减（`quadraticFade = 0.04 / radius²`，距离约等于 `radius` 米时衰减到 1/5），局部点光源满亮度为 `intensity × 3.0`（身体发光系数上限 4.0），以更高亮度向四周地面、角色和道具的 PBR 材质投射同色漫反射光（散射），而不只是绘制光圈贴图。环带渐隐后地面光池仍保留，最后整体淡出并在光环结束时清空。Pillow 第一人称抓图仅绘制地面/道具/天气，不渲染该 3D 光效。

#### 角色名称与战斗属性 `display_name` / `[stats]`（可选，game 分支）

`role` 为 `human` / `npc` / `monster` 的角色可在模型 TOML 声明显示名称和静态战斗属性，并在场景里用 `[[instances]]` 局部覆盖（未写的字段继承模型默认值，`stats` 按字段合并）：

```toml
display_name = "机关蛛"

[stats]
max_hp = 80.0
attack = 8.0
```

```toml
[[instances]]
id = "fuxi"
model = "sim_fuxi/fuxi.toml"
position = [0.7, 0.0, 0.5]
display_name = "小伏羲"
stats = { max_hp = 50.0 }   # attack 仍继承模型的 14.0
```

- `[attack]` 配置前方扇形攻击效果：
  ```toml
  [attack]
  range = 1.4      # 0.01–100 米，默认 1.2
  arc = 90.0       # 1–360 度（前方扇形总角度），默认 90
  targets = 1      # 1–16，默认 1（只打最靠前/最近的敌人）
  damage = 18.0    # ≥0；省略时使用 [stats].attack
  ```
  实例上同样可写 `attack = { range = 0.8 }` 局部合并。攻击时间线推进到命中时刻（约 0.42 s，突刺前冲顶点）时结算一次：以攻击者朝向（模型 +Z）为前方，筛出攻击者阵营的存活敌人（`human`/`npc` 的敌人是 `monster`，`monster` 的敌人是 `human`/`npc`），取水平距离不超过 `range` 且位于 `arc` 前方扇形内、按距离最近的前 `targets` 个目标，各自扣减 `damage`（生命钳制到 0，归零即 `alive = false`）。同一次突刺只结算一次；任何角色（`human` / `npc` / `monster`，包括主角色、NPC 队友和实例）生命归零后都不再作为目标、不能主动移动或做出动作：其 `SimWorld` 冻结（速度与 `motion` 保持清零，关节目标/插值、动作时间线、怪物攻击前扑与 NPC 攻击手势均停止，`command_velocity`/`face_camera`/`set_joint`/`MotionSim` 写入被忽略），3D 名牌随 `alive = false` 隐藏，模型以纯视觉动画向侧面翻滚约 88° 倒下并抬升到贴地位置（主角色分层模型、实例蜘蛛、NPC 与静态角色均支持，非物理刚体效果）。死亡角色的碰撞体不会从碰撞求解中移除：怪物、NPC 与主角的尸体仍可被其他可移动体推动或连锁推动，并同样受视图地面边界限制。玩家控制的角色死亡后，GUI 的 `gui.move`、镜头跟随转向、事件动作与编辑器脚本运行也会被拒绝，已按住的移动在死亡时立即清零；通过 `set_actor_hp` 恢复正生命值可解除冻结。伤害变化写入 `snapshot().actors`，并触发 `serve.py` 的 `sim.state` 推送更新血条。
- 省略 `display_name` 时回退到内置中文映射（`wayfarer-hero` → 游侠、`fuxi` → 伏羲、`sim-spider` → 机关蛛），其余回退到模型 `name`（纯几何零件模型回退到实例 id），因此旧版 dnfs 缓存里的模型也能显示中文名；`[stats]` 省略时旧版缓存里的上述三个模型回退到演示数值（游侠 120/18、伏羲 150/14、机关蛛 80/8），其他模型为 `max_hp = 100.0`、`attack = 0.0`；`[attack]` 省略时使用默认 `range = 1.2`、`arc = 90`、`targets = 1`、`damage` 取 `stats.attack`。`role = "prop"` 的实例不会进入 `snapshot().actors`，也不显示头顶名牌。
- 运行状态的当前生命归 `SimWorld` 所有（初始等于 `max_hp`），TOML 不保存可变状态。`SimWorld.set_actor_hp(ident, hp)` 将当前值钳制到 `[0, max_hp]`，`hp = 0` 即 `alive = false` 并冻结该角色所在世界（恢复正生命值解除冻结）；后续战斗/受击流程可在此基础上扣血。
- 快照顶层在存在可见角色时追加 `actors` 数组（bounded，最多主实例 + 32 个实例）：每项含 `id`、`name`、`role`、`primary`、`position`（世界米，地面基准）、`height`（模型可见高度米，含缩放）、`max_hp`、`hp`、`attack`、`alive`。位置对结构化实例/主实例每 tick 从各自 `SimWorld` 读取，静态 NPC 使用实例摆放位置。`serve.py` 的 `sim.state` 变更检测 key 已纳入 `actors`，掉血/移动/改名都会触发推送。
- 3D GUI 在 Qt 第三人称画面叠加 2D 名牌层：按 `role` 区分边框（`human` 天蓝、`npc` 琥珀、`monster` 红），`human`/`npc` 显示 `display_name` 与按 `hp / max_hp` 缩放的绿色/橙色/红色血条，`monster` 只显示紧凑的红色血条、不显示名字；主实例（`primary = true`）的名牌层级最高，始终覆盖在其他角色名牌之上；锚点取 `(position.x, position.y + height + 0.08, position.z)` 并用 `View3D.mapFrom3DScene` 投影，随镜头环绕/缩放、跟随目标和实例移动刷新；`alive = false` 或移出视野时隐藏。Pillow 第一人称抓图不绘制名牌。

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
| `max_rate` | float | 否 | 该关节的角速度上限（deg/s，`0`–`100000`）；不写则继承 `[physics].max_rate`。适用于腿部、云台与 `aux` 关节；`0` 冻结该关节 |
| `internal` | bool | 否 | `true` 表示纯视觉内部关节（通常 `role = "aux"`），结构合并时保留且不要求结构 SQL 有对应舵机行；由表现层写入视觉角度，不产生物理效果 |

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
| `motion` | `MotionSim` | `base` / `max_speed` / `max_yaw_rate` / `step_distance`（默认 `0.1` 米，`0` 关闭固定距离限制）/ `heading_offset`（默认 `0` 度，把逻辑前进/右向旋转到仿真轴）/ `yaw_invert`（默认 `false`，反转偏航符号以匹配模型视觉左右） |
| `scscl` | `SCSCLSim` | `bus = "uart"`，`path` 为 `sim://` UART 总线（`address` 可省，默认 0） |

`scscl` 是总线舵机（飞特 FT-SCS 协议）的仿真端点：结构 SQL 的 `UART` 表接在
`sim://` 路径上，`SCSCL` 表每行声明一个舵机站号 `id`（1..253），世界 spec 的
`[[bindings]]` 以 `channel = 站号` 把舵机绑定到关节（PCA9685 仍是 `0..15` 通道）。
`SCSCLSim` 接受与 `SCSCL.lua` 相同的 `FF FF ID LEN INST 参数 CS` 帧，应答 PING、读取
反馈块（0x38 起 11 字节）并把 `0x2A/0x2B` 大端目标位置（0..1023）线性映射为关节目标
角度（512 约 90°）；`speed` / `time` 只写入寄存器，实际逼近仍受 `max_rate` 约束（关键帧反复重定向时按上文平滑跟随规则处理）。
结构 SQL 的 `UART` + `SCSCL` 表由 `parse_structure_topology` / `apply_structure` 推导出
`type = "scscl"` 的设备（每 UART 总线一个）和上述绑定；非 `sim://` 的 UART 路径需
`bus_map` 显式映射。示例见 [`demos/sim_hero/hero_sim.sql`](../demos/sim_hero/hero_sim.sql)
与 [`demos/sim_hero/hero.toml`](../demos/sim_hero/hero.toml)。

`motion` 是**仅模拟器可用**的速度来源，也是本分支机身移动的唯一来源：校验器要求它的 `path` 必须是 `sim://` 总线，真实硬件不存在这套寄存器，因此任何结构打开它都只会落到进程内的 `SimWorld`。寄存器为大端有符号 16 位、`100/单位`，相对 `base` 的固定偏移：`+1` 前进速度（m/s×100，+X）、`+3` 右向速度（m/s×100，+Z）、`+5` 偏航角速度（deg/s×100，内部换算为 rad/s）、`+7` 离支撑面高度即离地高度（m×100）。

- **固定距离线性步进**：每次向 `+1` 或 `+3` 写入非零值，都会触发一次固定距离移动，距离取器件的 `step_distance`（默认 `0.1` 米，`0` 表示关闭限制、持续保持）。机身每个子步按当前朝向积分，累计线性路程达到 `step_distance` 后自动清除线速度保持；写入的速度值只决定这 0.1 米走多快（例如 0.5 m/s 需要 0.2 秒）。转向保持（`+5`）不受影响，继续到写 `0`/`stop` 为止。需要连续移动时可把 `step_distance = 0`。
- **重复写入**：固定步进完成后再写一次非零 `+1/+3` 会触发下一步。一次性动作脚本只在第一行写非零速度，后续行用 `?`（不向驱动传参、不写寄存器），末行写 `0` 清除。需要按住持续行走的 `@while(1==1)` 脚本可在循环体每行刷新非零速度以持续移动，不达到单次固定距离即保持连续；配合 `mode = "keep"` 事件，松开时立即取消脚本并运行 `final` 清零运动。`motion.stop`/`steer.stop`（或 `halt`）一键清零。
- **模型朝向对齐**：`heading_offset`（度，默认 `0`）把逻辑前进/右向旋转到仿真器 +X/+Z 轴，`yaw_invert`（默认 `false`）反转偏航指令符号。以 +Z 为正面的人物模型配置 `heading_offset = 90`、`yaw_invert = true` 后，`motion.forward` 沿视觉正前方移动，`steer.left` / `right` 与人物视觉左右一致；以 -Z 为正面的人物模型使用 `heading_offset = -90`、`yaw_invert = true`（蜘蛛模型即如此）。速度寄存器回读也按同一逻辑坐标系换算。
- 写 `0` 可随时清除对应轴；动作脚本的舵机列不会产生任何额外位移。结构 SQL 在 `sim://` 总线上用普通 I2C 表绑定驱动，例如 `demos/sim_spider/modules/Motion.py` 负责前进/侧向速度与高度，`demos/sim_spider/modules/Steer.py` 负责转向（只写 `base+5` 偏航角速度，接受有符号 `yaw_rate`/`turn`，deg/s，正值左转；无符号 `left`/`right` 或 `stop`/`halt` 清零偏航）。`Motion.py` 只写动作里出现的轴，因此两个驱动可在同一动作行里分别保持移动与转向：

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
step_distance = 0.1   # 每次前进/侧向命令固定移动 0.1 米后自动停下；0 为连续保持
heading_offset = 90.0 # 可选：模型 +Z 为正面时把逻辑前进/右向对齐到仿真 +X/+Z 轴
yaw_invert = true     # 可选：反转偏航符号，使 steer.left/right 与模型视觉左右一致
```

```sql
CREATE TABLE Motion (name String, I2C String, address String);
INSERT INTO Motion (name, I2C, address) VALUES ('motion', '$i2c-sim', '0x30');
```

```mt
@Action
motion.forward beat.delay;
0.5            500;   # 触发一次固定 0.1 m 步进（0.5 m/s 时 0.2 s 走完并自动停止）
?              500;   # 后续行用 ?：不重复写驱动，不触发下一步
@
```

动作示例见 `tests/test_sim_motion.py` 与 `demos/sim_spider/scripts/walk-drive.mt`。未声明 `motion` 的世界行为不变；当前由 `demos/sim_spider/spider_world.toml` 与 `demos/sim_hero/hero.toml` 声明该设备，其他场景以它们为主模型时会随模型继承，作为挂载结构的场景实例时则在子世界内生效。

> 仿真**相机不属于 `[[devices]]`**：现有 `hal.py:1172-1176` 的 `camera_capture` 分支直接调 `render_camera()`，不经过 `SimRig.device()`。它由独立的 `[camera]` 段描述。

`[[bindings]]`：`device`（引用 device id）、`channel`（int）、`joint`（引用 joint id）。校验器保证三者齐全、channel 在合法范围、joint 存在。

> **重要约束**：现有 `HALManager` 按 `(kind, address)` 查设备（`hal.py:469`），不区分 `path`。因此 v1 校验器要求**同一 world 内 `(bus, address)` 唯一**。这直接暴露了现状分叉：`default_rig()` 把 0x40 当 `PoseSensor`，`default_spider_rig()` 把 0x40 当 `PCA9685Sim`。见 §10 开放问题 Q2。

### 4.6 `[[props]]` / `[camera]` / `[view]`

`[[props]]`：`id`、`kind`（`camera_pillar` / `floor_marker`）、`position`（`[x,y,z]`，**统一单位：米**）、`height`（可选）、`color`（命名色枚举）、`collision_radius`（可选，米，`0` 禁用）。相机渲染与 QML 场景共用同一份列表。未写 `collision_radius` 时，`camera_pillar` 默认 `0.15` 米参与水平圆形碰撞，`floor_marker` 不参与碰撞。

`[camera]`：`id`、`yaw_joint` / `pitch_joint`（引用 joint id）、`width` / `height`，以及现有 `render_camera()` 里写死的姿态/投影常量——`eye_height`（0.10）、`focal_scale`（0.9）、`near`（0.08）、`grid_extent`（12）、`yaw_neutral` / `pitch_neutral`（90.0 / 90.0）、`pitch_scale`（0.85）、`pitch_offset`（-0.10）、`pitch_limit`（1.35）。纯绘制常量（背景色、地平线线宽）v1 留在代码里，不搬运。

`[view]`：只描述**部件类型 + 位姿 + 尺寸 + 命名色**，QML delegate 仍内置。v1 不做逐颗螺丝建模——gimbal 的层次结构由内置 delegate 固定，参数来自 spec。`view.order` 显式列出腿的渲染顺序，**取代 `spider_joint_args()` 的隐式重排**。

指定 `primary` 的场景可在入口显式声明 `[[props]]`；坐标是世界坐标，列表替换主模型的道具（`props = []` 可明确清空）。省略时保留主模型原有的地面标记，但不继承 `camera_pillar`。相机标定请使用 [`camera_calibration_world.toml`](../demos/camera_calibration_world.toml)，该入口独立声明四根柱子。单文件世界仍可声明自己的道具。

---

`[view].light_intensity` 是 `0.0`–`4.0` 的光照倍率，默认 `1.0`；World 可覆盖主模型的值。该设置作用于 Qt 第三人称场景灯和 Pillow 相机的地面/道具近似亮度，不改变光照传感器读数，也不改变背景和不受灯光影响的材质。两种渲染器的曝光和饱和上限不同，不保证同值时像素亮度一致。

`[view].height` 可选，声明模型局部坐标下（米）的可见高度，用于 `articulated_parts` 分层模型的名牌/血条与光环高度；主实例缩放时同步缩放。省略时按图元局部包围盒估算。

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

主蜘蛛的程序化表面使用 `[view.textures]`，例如 `body = "textures/shell.png"`、`"lf.hip" = "textures/leg.png"`。腿 ID 来自 `[[legs]]`，角色为 `hip`、`thigh`、`palm`、`left`、`right`。Qt 3D 视图按部件绘制图片；Pillow 轻量相机只绘制地面贴图，不绘制 3D 部件贴图。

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
- Qt 第三人称的贴图地面参与场景光照与主光投影；闪电只叠加短暂投影。Pillow 轻量相机对地面单独做透视投影和亮度缩放，远处用平均色简化，不模拟阴影。两种渲染器不保证纹理方向、曝光和像素完全相同。
- `background_color` 可独立配置，影响空白区域，不受 `light_intensity` 控制。省略时沿用原浅灰背景；历史模型中的 `clear_color` 不会覆盖场景背景。闪电不会改变背景色，也不叠加全屏白色遮罩。

### 4.7 `[[instances]]`：可复用的模型与碰撞体

一个世界最多 32 个实例（含主实例）。`primary` 指定玩家默认控制的物体；本地世界中的非主实例可通过 `structure` 独立启动自己的设备和 Daemon。未挂载结构的实例仍是道具。

实例可选 `role` 覆盖模型默认角色（`prop` / `human` / `npc` / `monster`），并可写 `display_name = "小伏羲"`、`stats = { max_hp = 50.0, attack = 6.0 }` 覆盖模型的显示名称与局部战斗属性（未写的字段继承模型值），还可写 `monster = { speed = 0.4, turn_rate = 90.0, stop_distance = 0.45 }` 覆盖模型的怪物参数（未写的字段继承模型值）。`role = "monster"` 的可运行实例必须挂载 `structure` 且模型声明 `motion` 器件；没有结构的被动实例即使模型默认角色是 `monster` 也只作静态外观。显式给无结构实例写 `role = "monster"` 会在解析时被拒绝。实例还可写 `collision_radius` 覆盖模型默认值或自动几何半径（`0` 禁用该实例的碰撞）、`pushable` 覆盖是否可被推动、`collision_mass` 覆盖碰撞质量；模型顶层同名键声明模型默认值。实例还可写 `aura = { delay = 2.0, duration = 3.0, radius = 1.0, color = "#00ff80", intensity = 1.5 }` 局部覆盖模型的 `[aura]` 参数（未写字段继承模型；`intensity = 0` 关闭；同一模型的不同实例可配置不同延迟、颜色和亮度，同步后各自按 `SimWorld` 时间释放；见 §4.2 光环说明）。

物理刚体字段（`[physics.rigid_body]`、`[[instances]].rigid_body`、`chassis_size/chassis_mass/hip_mass/thigh_mass/servo_kp/servo_kv/max_torque` 等）已在 game 分支移除，出现时会报未知键错误。腿式模型 `[physics]` 仍保留 `hip_radius` / `thigh_radius`（米）用于 3D 腿部件外观尺寸。

```toml
[[instances]]
id = "planter-left"
model = "models/planter.toml"
position = [-0.42, 0.0, 0.18]
yaw_deg = 90
```

- `id` 在世界内唯一；同一个模型可引用多次。`position = [x, y, z]` 必填，单位米，Y 向上。`yaw_deg` 默认为 0，按 Qt Quick 3D 的右手规则绕 Y 轴旋转。初始位置可以重叠；`SimWorld.step` 会按水平圆形碰撞体把可移动实例推开或分离，两个静态实例之间不做分离。
- 附属实例和主实例都可用 `scale` 绕模型原点等比缩放，默认 `1.0`，范围 `0.01`–`100`；不改变摆放位置、朝向或模型文件。主实例缩放会同步缩放 `[view]` 几何、`[view.articulated_parts]`、`[camera]` 的 `eye_height`/`near`，以及 `[physics]` 的长度量（腿几何、`hip_arm`/`limb`/`body_drop`/`stand_height`/`ground_height`/`stance_tolerance`、半径），使几何与 3D 画面一致；角度、时间、质量和摩擦字段保持声明值。带腿的主实例静止高度会随缩放变化，必要时请同时调整实例 `position` 的 `y` 初始高度。
- `model` 相对入口世界所在目录，路径须与实际节点大小写一致（同一入口不能引用仅大小写不同的两个文件）；不允许 URL、绝对路径、`..` 或引用目录外的文件。DNFS 在入口节点所在目录下解析并下载依赖，保留相对路径；配置仍只需映射入口 world。
- 可以直接引用完整的 `spec_version = 1` world：读取并校验整份配置，实例化 `[view]` 中除 `floor` 外的几何。不允许嵌套实例。未挂载 `structure` 时只使用模型数据，不注册其设备。
- 纯几何文件仍支持 `model_version = 1` 和 `[parts.<id>]`，最多 64 个零件。`primitive` 支持 `cube`、`cylinder` 和 `sphere`；`position` 是模型局部坐标（米）；`scale` 以 0.1 米基本几何体为基准；`color` 沿用命名色板。
- `structure` 是相对的 `.sql` 路径：本地场景从场景目录解析，DNFS 场景按机器人 `root` 下的 dnfs 节点路径解析（下载后落在 `instances/<id>/`）。两种来源都不允许跳出各自根目录；`INCLUDE` 相对 SQL 所在目录。支持完整机器人 spec（包括带腿的 `quadruped_kinematic` 模型）：结构 SQL 提供拓扑、通道、限幅与安装反向，模型提供空间、腿与云台几何、设备、几何参数和外观，合并规则与主实例一致。无腿模型仍可用作固定底座。主实例仍由入口提供结构 SQL。
- 非主实例的 `[instances.rigid_body]` 已移除并会被校验拒绝。
- 挂载结构的实例用入口配置的驱动目录，但各有独立的变量、设备、Reflex 和 Daemon。设备全部构建后才开始执行 Daemon；预览和静态检查不启动。实例 HAL 不允许真机、宿主网络或命令执行；只使用可信驱动，Python 驱动不因此变成沙箱。
- DNFS 下实例结构可自行解析：按 `root` 解析节点路径并下载到该机器人自己的缓存，驱动仍只能取自 `dnfs.toml` 里该机器人的 `modules` 组；结构需要的驱动在组内找不到时 `prepare` 直接失败，不会启动半套实例。结构里的 `INCLUDE` 从该结构的 dnfs 同名目录下载到 `instances/<id>/` 下，保持相对路径；若缓存缺少这些脚本或实例的驱动副本，`prepare` 会重新下载。CLI 的 `--world` 也以世界文件所在目录为根解析缓存实例，避免 `check` 与服务端加载路径不一致。
- 快照的 `scene.instances` 提供静态摆放、几何和关节绑定；`instance_joints` 按实例 ID 给出当前关节角，`instance_world_poses` 给出结构化子世界的场景位姿（带腿模型的位置已扣除站立基准高度）和四元数。父世界每个 tick 用子世界自己的 `SimWorld` 推进关节插值、视觉内部关节和 `motion` 速度保持，但不推进父时钟；子世界的界面动作不会通过物理影响父世界或其他实例。主实例、结构化子世界、静态实例和高道具共享父世界的水平圆形碰撞分离与地面边界，没有刚体动力学或高度碰撞；已死亡的结构化实例（怪物/NPC 尸体）仍可被推动且不会离开地面范围。Pillow 第一人称抓图不渲染附属实例。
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

**实例事件**：完整模型 TOML 可声明 `[[events]]`，支持按键 `key`、鼠标按钮 `mouse`、组合键 `combo`（`keys = ["w", "a"]`，同时按住一个上下键和一个左右键触发独立斜向动作并接管位移）和视角转动 `camera_orbit`，不改变设备到关节的 `[[bindings]]`。`camera_orbit` 设 `follow = true` 时不写脚本，而由模拟世界直接按镜头方向旋转当前实例机身，使机身对齐镜头观察方向、镜头保持在身后（其它动作运行期间也生效）。`mode = "keep"` 的按键/鼠标规则可声明 `move = { forward = 0.6 }`（可选 `right`、`yaw_rate`），由系统通过 `gui.move` 保持/释放模拟世界速度，脚本只做视觉动作；松开、失焦、重载或脚本失败立即清零，同时按下的多个绑定向量相加。纯场景入口不声明规则。加载场景时默认选主实例；在 GUI「事件目标实例」切换后，只装载该实例模型的规则，仍在已有的实例 Robot 上运行。静态实例没有 Robot，不回退到主实例。见[事件绑定用法](Introduce.md#事件绑定按键鼠标与相机)。

**怪物追击、攻击与记仇逻辑**：`SimWorld.step` 会为每个 `role = "monster"` 的活动实例（主实例或挂载结构的附属实例）运行追击 AI：每个 tick 在当前场景中选择 `role = "human"` 或 `role = "npc"` 的存活目标（主实例位姿、结构化子世界位姿或静态实例初始位置），默认取水平距离最近者；若该怪物曾被某人攻击（生命值因 `[attack]` 扇形攻击或 NPC 攻击而降低），则优先“记仇”最近一次攻击它的存活人类/NPC，即使对方更远或有其他更近目标也持续追击，仇人死亡或不再可选中后恢复就近选择，被新的人攻击时改记新攻击者。按模型 `motion` 器件的 `heading_offset`/`yaw_invert` 计算视觉朝向，以 `turn_rate` 为上限转向目标并用 `speed` 前进接近；距离不大于 `stop_distance` 时停止线速度并继续面对目标，目标消失时释放 `motion` 保持。当目标进入怪物自身 `[attack]` 的前方扇形范围（默认 `range = 1.2`、`arc = 90`）且朝向误差不超过约 12° 时，怪物每 1 秒结算一次攻击：扣减目标生命值（伤害取 `attack.damage`，省略时取 `stats.attack`，钳制到 0，归零即死亡），并记录目标与攻击者的记仇关系；死亡目标不再被追击或攻击。攻击触发时快照顶层追加 `monster_attacks` 数组（每项 `{id, progress}`，约 0.45 秒的蓄力—前扑—收招时间线，结束后省略），Qt 第三人称据此对蜘蛛骨架施加纯视觉前扑位移、抬升和俯仰，不影响快照位姿与碰撞；`serve.py` 的 `sim.state` 变更检测 key 已纳入 `monster_attacks`。速度和转向上限同时受 `motion` 器件 `max_speed` / `max_yaw_rate` 限制。结构性怪物实例在 AI 移动或转向期间还会自动在子 Robot 上运行其模型前向 `keep` 事件（`key = "w"` 且 `move.forward > 0`）绑定的纯视觉循环脚本，停止时取消循环并运行该事件 `final`（缺失时恢复初始关节目标），因此腿部不会只平移；若结构已声明 `.mt` Daemon（兼容旧 `spider_scene.sql`），则保留原 Daemon 动画而不启动第二条脚本。示例见 [`monster_world.toml`](../demos/monster_world.toml)；`sim_hero/hero.toml` 默认 `role = "human"`、`sim_fuxi/fuxi.toml` 默认 `role = "npc"`、`sim_spider/spider_world.toml` 默认 `role = "monster"`。玩家控制的场景可在实例上写 `role = "prop"` 关闭自动追击（如 `multi_model_world.toml` / `autonomous_fuxi_world.toml`）。

物理碰撞演示（`mujoco_collision_world.toml` / `collision_push.mt`）与抓取演示（`claw_world.toml` / `claw_block.toml`）已随物理引擎一起移除；现在所有场景实例默认参与表现层水平圆形碰撞：可移动实例被静态物体挡住并可沿切向滑动，多个移动实例互相分离并可按质量连锁推动前方物体，静止实例不会被推动。`sim_fuxi/fuxi.toml` 声明 `pushable = true` 与 `collision_mass = 0.08`，因此伏羲可被持续推动但明显比普通角色沉，也会把推动传给挡在前面的物体。动作脚本仍只驱动各自动作的视觉关节。

带 `motion` 驱动的行走示例见 [`demos/sim_hero`](../demos/sim_hero/README.md) 与 [`demos/sim_spider`](../demos/sim_spider/README.md)：脚本仍可直接写 `motion.forward` 触发固定距离步进（默认 0.1 m，由 `motion` 器件的 `step_distance` 配置）或供 Daemon 使用；GUI 按键/鼠标事件绑定则用 `move = { forward / right / yaw_rate }` 把位移交给系统 `gui.move` 保持，`sim_hero` 与 `sim_spider` 的直行/后退/侧移脚本为 `@while(1==1)` 纯视觉循环，转向脚本也只做视觉动作，不再写 motion/steer 列。`sim_hero` 的 `w`/`s` 分别带 `move.forward = 0.6` / `-0.2`，`a`/`d` 带 `move.right = ±0.1`，`sim_spider` 对应为前进 `0.4`、后退 `-0.12`、侧移 `±0.06`；同时按住一个上下键和一个左右键触发 `combo` 事件，接管成员键位移并播放独立斜向脚本（`sim_hero` 四组 `forward = ±0.2, right = ±0.1`，`sim_spider` 四组 `forward = ±0.12, right = ±0.06`）。松开立即清掉系统速度保持并运行 `final`（`stand.mt`）回站姿。

可运行示例：[`multi_model_world.toml`](../demos/multi_model_world.toml) 直接引用 [`sim_spider/spider_world.toml`](../demos/sim_spider/spider_world.toml) 与 [`sim_planter/planter.toml`](../demos/sim_planter/planter.toml)；[`monster_world.toml`](../demos/monster_world.toml) 以主实例英雄（human）和伏羲 NPC 为目标，蜘蛛怪物（monster）自动转向最近目标并接近。DNFS 联调时，把入口放在两份现存 spec 的共同上级目录（也可以同目录），并按实际目录调整 `model`；无需重新上传现存模型。

## 5. Snapshot v2 契约

game 分支的快照不再包含 `robot_geometry`、`claws`、`instance_poses` 等物理求解器字段；3D 视图始终按 `scene` 与 `joints` 的关节数据渲染（包括 `articulatedParts` 分层部件）。`instance_joints`、`instance_world_poses` 仍输出结构化子世界的视觉姿态与关节角。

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

**光环字段**：活动光环存在时，快照顶层追加 `auras`（数组，元素结构见 §4.2）；光环激活、进度推进、位置跟随和结束消失都会改变快照内容，`serve.py` 流式推送 key 已包含 `auras`。无活动光环时该字段省略，保持旧快照兼容。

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
| **P4 物理可插拔** | 通用连杆/约束或接 MuJoCo | 已完成（见 §8.8）；game 分支已整体移除物理引擎，改为纯表现层 + `motion` 驱动（§12） |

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
| Q1 | v1 物理是否仍限定四足运动学？ | **game 分支已移除物理引擎**：`[physics].backend` 只接受 `kinematic`，动作只驱动视觉；机身移动由 `motion` 驱动完成。 |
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
| 1 | 纯表现层动作 | 关节动作只更新视觉/快照；机身位移、转向、高度只由 `motion` 驱动设置（§4.5、§12） |
| 2 | 物理引擎字段 | 已移除并在加载时严格拒绝：`backend="mujoco"`、`[physics.biped]`、`[physics.claw]`、`[physics.rigid_body]`、`chassis_*`、`servo_kp/kv`、`max_torque`、`[[instances]].rigid_body` |
| 3 | 第一人称抓图 | 始终使用 Pillow 轻量相机，不需要 OpenGL |
| 4 | 真机与仿真结构漂移 | 见 [拓扑推导分析](sim-world-topology-analysis.md) §5。目前靠 `apply_structure` 的交叉校验暴露矛盾，`--sim` 运行模式仍是独立提案 |

---

## 12. game 分支记录（移除物理引擎，纯表现层）

- **移除**：`pymybot/mujoco_backend.py`、`pymybot/mujoco_camera.py`、`.[mujoco]` 可选依赖、`[physics].biped` / `[physics.claw]` / `[physics.rigid_body]` / `[[instances]].rigid_body` / `chassis_*` / 质量与伺服增益字段、`robot_geometry` / `claws` / `instance_poses` 快照字段以及 MuJoCo 专属 GUI 分支、演示与测试。
- **动作语义**：`SimWorld.step` 做关节按 `max_rate` 向目标插值（驱动快照与 3D 视觉）、纯视觉内部关节（`waist_*`、`attack_*`）计算、`motion` 速度保持积分，以及场景物体的表现层水平圆形碰撞分离；不计算重力、支撑、倾斜、摩擦或刚体动力学，不传递动量或推力。关节动作不改变机身 `x/y/z/yaw/roll/pitch`。
- **行走驱动**：`motion` 器件的 `+1` 前进 / `+3` 右向 / `+5` 偏航 / `+7` 高度寄存器是机身移动的唯一来源；`Motion.py` / `Steer.py` 扩展 `stop`/`halt` 一键清零。每次非零前进/侧向写入触发一次固定距离步进（`step_distance` 默认 0.1 m，`0` 为连续保持），走完自动停下；动作脚本后续行用 `?` 避免重复触发，末行归零。`demos/sim_hero` 与 `demos/sim_spider` 的动作脚本增加 `motion.forward` / `steer.yaw_rate` 列，`demos/sim_spider/scripts/walk-drive.mt` 与 `spider_scene.sql` 的 Daemon 演示驱动行走。
- **测试**：`test_sim_physics.py` / `test_sim_physics_generic.py` 改为验证动作无物理效果；`test_world_spec.py` 验证旧物理字段严格拒绝；`test_sim_scscl.py` 验证英雄行走/转向/攻击纯视觉与 `motion`/`steer` 驱动；删除 `test_sim_mujoco.py` / `test_sim_biped.py`。
