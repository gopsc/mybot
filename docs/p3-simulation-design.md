# P3 设计：HAL `proto='sim'` 仿真后端（closed-loop）

> 目标：让**传感器返回仿真世界的数据**、**动作驱动仿真世界**，同时**驱动与 Robot 代码不变**；  
> 3D 视图渲染与传感器读取共享**同一份仿真状态**。这是在既有 HAL 抽象内新增一个 backend，  
> 不是推翻 HAL，也不是把仿真逻辑塞进 GUI。

## 1\. 现状锚点（为什么能挂在这里）

-   `pymybot/runtime.py` 的 `DriverRuntime._hal_values` 是统一的 HAL 调用门禁：
    -   `virtual_bus = values[-1] is True or values[0] matches virt-*/sim-*（或 sim:// 前缀）`
    -   `physical = i2c_open/spi_open and not virtual_bus`；`uart_open` 非 `loop://`/virt；`camera_capture` 无 `src` 也算 physical
    -   `physical` 且 `allow_hardware=False` → `DriverError("Physical hardware access requires explicit --allow-hardware confirmation")`
-   `pymybot/hal.py` 的 `HALManager._bus_open(kind, path, baud, virtual)`：`virtual` 或 `virt-*` 路径 → `backend="virtual"`；  
    虚拟模型按 **runtime owner** 挂在 `resource.state["models"][owner]`，通过 `_virt_attach(handle, kind, identity, model)` 绑定。
-   结论：**在 `_bus_open` 增加 `"sim"` backend，并让 `runtime` 把 `proto='sim'` 视为非物理**，即可复用全部驱动/Registry/Robot 逻辑。

## 2\. 架构

```
flowchart LR
    GUI["GUI 3D (QtQuick3D)"] -->|sim.subscribe 通知| SRV["serve"]
    SRV -->|同一进程| SIM["SimWorld (仿真状态+步进)"]
    AGENT["Agent / run MT"] --> EXEC["RobotExecutor"]
    EXEC --> ROBOT["Robot / Registry"]
    ROBOT --> DRV["驱动 build/call/read (不变)"]
    DRV -->|context.call(HAL 操作)| RT["DriverRuntime 门禁"]
    RT --> HAL["HALManager"]
    HAL -->|backend=sim| SIM
    HAL -->|backend=virtual| VIRT["virt 模型 (现有)"]
    HAL -->|backend=serial/ftdi/...| DEV["物理设备"]

```

-   **单一权威状态**：`SimWorld` 只存在于 `serve` 进程（与 `Robot` 同一 owner 线程）、并由固定步长的 stepper 推进。
-   **GUI 只读**：GUI 通过 `serve` 的 `sim.subscribe` 通知拿到 pose/joints/sensors，调用 `scene.set_joints/set_gimbal` 渲染；**不运行任何机器人逻辑**。
-   **驱动不变**：驱动仍调 `context.call("i2c_transfer", ...)` 等；`sim` backend 把寄存器读写映射到器件适配器，适配器再从 `SimWorld` 取/写状态。
-   **非物理**：`sim` 与 `virt` 一样不需要 `--allow-hardware`，但必须**显式**声明（`proto='sim'` 或 `sim://<device>`），绝不自动回退到物理。

## 3\. 组件

### 3.1 `pymybot/sim.py`（新增，纯 Python/无 Qt）

-   `SimWorld`：持有
    -   `pose`（body x/y/z/yaw）、`joints`（舵机目标/当前角）、`gimbal(yaw,pitch)`；
    -   `step(dt)`：把目标角按速度约束推进到当前角；动作只驱动视觉关节，不改机身位姿/倾斜；机身位移与高度只由模拟器专用 `motion` 驱动设置；
    -   `snapshot()`：给 GUI/日志的 bounded JSON。
-   器件适配器（register-map 风格，贴近现有 `*_VIRT` 模型）：
    -   传感器：`ReadOnlyRegisters`（IMU/光照/测距由世界状态算出，例如 pose→加速度/朝向，raycast→距离）；
    -   执行器：`ServoBank`（写位置寄存器 → `joints` 目标）。
-   物理引擎已移除：`game` 分支只保留纯表现层的运动学插值，行走/转向由 `motion` 器件与 `Motion.py` / `Steer.py` 驱动。

### 3.2 `pymybot/hal.py`

-   `_bus_open`：识别 `proto='sim'` / `sim://...` → `backend="sim"`，`endpoint` 保留设备标识。
-   `i2c_transfer/spi_xfer/uart_*`：`backend=="sim"` 时路由到 `SimWorld` 的对应适配器（与 virtual 分支并列）。
-   `HALManager` 注入 `SimWorld`（构造参数或进程内单例），避免全局隐式状态。

### 3.3 `pymybot/runtime.py`

-   `_call` 门禁：把 `sim` 视同 `virt`（`virtual_bus` 判定加上 `sim`），不触发物理授权。

### 3.4 `pymybot/serve.py`

-   启动 `SimWorld` + 固定步长 stepper（如 60 Hz），与 Robot 共用 owner 线程或独立只读快照线程（避免阻塞动作）。
-   新增 RPC：`sim.subscribe` / `sim.unsubscribe`；按 `sim.state` 通知推送 `snapshot()`（bounded、节流）。
-   与现有 `sample` 的关系：`sample` 仍是**驱动状态**通道；`sim.state` 是**世界状态**通道，GUI 优先用后者。

### 3.5 GUI

-   `scene3d.set_joints/set_gimbal` 已就绪（P2）；GUI 订阅 `sim.state` 后直接喂入。
-   无需新增 HAL 概念到 GUI。

## 4\. 关键不变量

-   仿真状态单点权威在 `serve`；GUI 只读，桌面进程不复制状态。
-   `sim` 必须显式；未声明则维持现有 virt/物理行为，**不静默模拟**。
-   动作脚本只写动作（关节目标/视觉姿态），不产生物理效果；行走等位移必须由模拟器专用驱动保持速度完成。
-   固定 `dt` + 有界步进 + 可复现随机种子；传感器值必须是"世界状态"的函数，非随机噪声占位。
-   驱动零改动；所有安全门禁（compile/validate/allow\_hardware）保留。
-   `sim` 下动作仍走 `RobotExecutor` 的审批与故障锁存语义。

## 5\. 分期落地

-   **P3.1（核心）**：`SimWorld` + `sim` backend + I2C 只读传感器适配器 + 门禁放行；纯 pytest 无 Qt。
-   **P3.2（执行器）**：舵机寄存器写入 → 关节目标 + `step`；一条 virt/sim 蜘蛛结构跑通 MT 动作。
-   **P3.3（GUI）**：`sim.subscribe` → `set_joints/set_gimbal`；动作时画面平滑联动。（已实现：
    serve 按位姿变化节流推送 `sim.state`，GUI 订阅并映射 14 关节到 4 腿 + 云台。）
-   **P3.4**：Camera 适配器（sim 渲染取帧）；物理引擎已在 game 分支移除。

## 6\. 验收

-   `pytest`：`test_sim_*`（传感器读值随 pose 变化、舵机写到达目标、门禁、确定性）。
-   `serve`：`sim.subscribe` 通知限流与 bounded；单 owner 不回归。
-   GUI：virt/sim 机器人执行 MT 后 3D 关节与云台同步，物理相机不被打开。