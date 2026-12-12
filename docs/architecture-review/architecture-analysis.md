# pymybot（mybot）架构分析

> 分析对象：`pymybot` / `mybot` 仓库（版本 `0.5.0+plus`，当前分支 `main`，Python 3.11–3.14，MIT）。
> 分析视角：软件架构师审阅。基于 README、`docs/architecture.md`、`docs/cli.md`、`docs/testing.md`、`skills/pymybot-scripting` 以及 `pymybot/` 核心源码（`cli.py`、`robot.py`、`runtime.py`、`hal.py`、`serve.py`、`agent_executor.py`、`gui/protocol.py`）核对。
> 目的：给出分层、上下文、容器、组件、运行时序、并发/状态机、安全边界与工程评估，并配套可渲染的架构图。

---

## 1. 执行摘要

pymybot 是一个 **跨平台机器人控制框架**，其本质是一个「**DSL 驱动的硬件访问内核 + 多入口适配层**」：

- **内核**由三层声明式脚本组成：结构 SQL（`robots/*.sql`，声明硬件与接线）→ 驱动器（`modules/*.py` 或 `*.lua`，实现 `build/call/destroy`）→ MT 动作（`scripts/*.mt`，矩阵化的逐拍操作）。
- **统一执行栈**：`Robot`（状态机 + 锁）→ `Registry/DriverVariable` → `DriverRuntime`（Python 进程内 / LuaJIT 经 Lupa）→ `HALManager`（I2C/SPI/UART/TCP/HTTP/Camera/Shell）→ 设备。
- **四种入口 + serve**（GUI / CLI / Agent / MCP / stdio JSON-RPC）共享同一执行器与同一套审批、串行化、故障锁存规则，避免为桌面、CI、模型各维护一套逻辑。

**关键架构特征**

| 特征 | 说明 | 评价 |
| --- | --- | --- |
| 关注点分离 | 结构 / 驱动 / 动作三层解耦：换传感器不改剧本，换剧本不碰驱动 | 好，核心价值 |
| 多入口复用 | `RobotExecutor` 是唯一执行中枢，CLI/GUI/serve/MCP/Agent 都汇入 | 好，避免逻辑漂移 |
| 单进程内可信驱动 | Python/Lua 为进程内可信代码，**非沙箱**，预算/取消是协作式 | 明确取舍，但属最大风险面 |
| 默认关闭物理面 | 物理总线/非回环网络/Shell 默认拒绝，需显式 `--allow-hardware` | 好，契合「硬件难撤回」 |
| 可回看的动作回执 | 每次派发/捕获/结果输出单行 JSON；派发后异常锁存「结果未知」 | 好，不假装回滚 |
| 无硬件可测 | `proto='virt'` 虚拟模型 + `loop://` 回环 + 逐驱动夹具 | 好，CI 友好 |

**主要风险（详见第 10、12 节）**

1. **驱动即信任**：Python/Lua 驱动可绕过 HAL 权限直接原生 I/O，威胁模型依赖「只运行审阅过的驱动」。
2. **协作式停止的硬边界**：阻塞原生调用或不合作的 Python 循环无法被硬中断，`abort()` 只能尽力而为。
3. **超大单体模块**：`gui/app.py`、`agent.py`、`cli.py`、`hal.py` 等单文件体量大，维护与测试成本偏高。
4. **提示词/会话等私有数据面**：`~/.mybot` 承载 prompts、sessions、roles，需要持续守住不泄露边界。

---

## 2. 系统上下文（C4 Level 1）

系统的使用者与外部依赖：操作员通过 GUI/CLI/Agent 使用；MCP 客户端（Claude Desktop / Cursor）通过 stdio 接入；Agent 依赖外部 LLM 提供商，并可选接入外部 MCP 服务；内核最终操作真实硬件或网络；私有状态落在 `~/.mybot`。

```mermaid
flowchart TB
    OP["操作员 / 工程师"]
    MC["MCP 客户端<br/>Claude Desktop / Cursor"]
    MODEL["外部 LLM 提供商<br/>OpenAI · Anthropic · DeepSeek"]
    EXT["外部 MCP 服务"]
    subgraph SYS["pymybot 系统边界"]
        ENTRY["四种入口：GUI · CLI · Agent · MCP<br/>（+ serve 长驻 JSON-RPC）"]
    end
    STORE["本地私有存储<br/>~/.mybot（prompts / sessions / roles）"]
    DEV["硬件与网络<br/>I2C · SPI · UART · TCP · HTTP · Camera · Shell"]

    OP -->|桌面 / 终端| ENTRY
    MC -->|stdio JSON-RPC| ENTRY
    ENTRY -->|HTTPS| MODEL
    ENTRY -->|stdio MCP client| EXT
    ENTRY --> STORE
    ENTRY -->|HAL 总线| DEV
```

---

## 3. 容器/进程视图（C4 Level 2）

pymybot 以 **库 + 多进程入口** 形态运行。GUI 不亲自执行机器人逻辑，而是 spawn 一个 `serve` 子进程；CLI、Agent、MCP 各自的进程内都内嵌同一套内核（`RobotExecutor → Robot → HAL`）。

```mermaid
flowchart TB
    subgraph HOST["单机 / 单用户"]
        GUI["GUI 进程<br/>PySide6（Qt 主线程）<br/>ServeClient"]
        subgraph CORE["共享内核（每进程内嵌）"]
            SRV["serve Server<br/>JSON-RPC 2.0"]
            EXEC["RobotExecutor<br/>asyncio + owner 线程池(max=1)"]
            ROB["Robot<br/>状态机 + RLock"]
            ACT["ActionRunner<br/>MT 解释执行"]
            REG["Registry / DriverVariable<br/>Python · Lua · Daemon · Vars · Alias"]
            RT["DriverRuntime / LuaState<br/>Lupa → LuaJIT"]
            HAL["HALManager<br/>句柄 · 归属 · 取消检查"]
        end
        CLI["CLI 控制器进程"]
        AG["Agent 进程<br/>PydanticAI"]
        MCP["MCP Server 进程<br/>stdio"]
        STORE["~/.mybot<br/>sessions / prompts / roles"]
    end
    MODEL["LLM 提供商<br/>HTTPS"]
    EXT["外部 MCP 服务"]
    DEV["设备 / 网络"]

    GUI -->|spawn + stdio JSON-RPC| SRV
    SRV --> EXEC
    EXEC --> ROB
    ROB --> ACT
    ROB --> REG
    REG --> RT
    RT --> HAL
    CLI --> ROB
    AG --> EXEC
    MCP --> EXEC
    HAL --> DEV
    AG -->|HTTPS| MODEL
    AG -->|MCP client| EXT
    EXEC -. 工作区 / 会话 .-> STORE
```

**容器职责**

| 容器 | 运行形态 | 职责 | 是否执行机器逻辑 |
| --- | --- | --- | --- |
| GUI | PySide6 桌面进程 | 编辑器、资源预览、审批弹窗、急停 | 否（仅驱动 serve 子进程） |
| serve | 子进程 / 长驻 | stdio JSON-RPC 2.0，会话生命周期 | 是（经 RobotExecutor） |
| CLI | 短时进程 | 静态检查、运行、采样、查询、诊断 | 是（直连 Robot） |
| Agent | 交互进程 | PydanticAI 工具循环、逐次审批 | 是（经 RobotExecutor） |
| MCP Server | 子进程 | 标准 MCP stdio，默认只读 | 视 `--allow-execution` |

---

## 4. 分层视图

从入口到硬件抽象，系统的依赖方向是**单向向下**的：入口层 → 编排层 → 领域运行时 → 脚本/驱动层 → HAL。

```mermaid
flowchart TB
    subgraph L4["入口层 Entry Points"]
        E1["GUI（PySide6）"]
        E2["CLI 控制器"]
        E3["Agent REPL / task"]
        E4["MCP Server / serve"]
    end
    subgraph L3["编排层 Orchestration"]
        O1["AgentSession / StreamRenderer"]
        O2["RobotExecutor（审批门控 · owner 线程）"]
        O3["serve Server（JSON-RPC · 会话）"]
        O4["prompts / roles / intent / memory / workspace / web"]
    end
    subgraph L2["领域运行时 Domain Runtime"]
        D1["Robot（状态机 · 校验 · 激活）"]
        D2["ActionRunner / Expr / Matrix / Include"]
        D3["Registry / DriverVariable（Python/Lua/Daemon/Vars/Alias）"]
        D4["Daemon worker（后台采样线程）"]
    end
    subgraph L1["脚本与驱动 Scripts & Drivers"]
        S1["结构 SQL 解析（sql.py）"]
        S2["MT 解释（matrix/actions/expr/include）"]
        S3["Python 驱动（native.py）"]
        S4["Lua 驱动（runtime.py · LuaJIT）"]
    end
    subgraph L0["硬件抽象层 HAL"]
        H1["hal.py：I2C · SPI · UART · TCP · HTTP · Camera · Shell"]
    end

    L4 --> L3 --> L2 --> L1 --> L0
    D1 --> D2
    D1 --> D3
    D3 --> D4
```

**三层 DSL 的「舞台 / 演员 / 剧本」隐喻**：结构 SQL 是接线图（舞台），驱动是器件说明书（演员），MT 动作是一轮操作清单（剧本）。三者独立演进是本项目最核心的架构价值。

---

## 5. 组件视图（`pymybot/` 包依赖）

按职责把包内模块分为若干内聚簇，箭头表示主要依赖方向。

```mermaid
flowchart LR
    subgraph ENTRY["入口 / 协议"]
        cli["cli.py"]
        gui["gui/*"]
        serve["serve.py"]
        mcp_s["mcp_server.py"]
        agent["agent.py"]
    end
    subgraph ORCH["Agent 编排"]
        a_exec["agent_executor.py"]
        a_session["agent_context.py<br/>agent_memory.py<br/>agent_intent.py"]
        a_skills["agent_skills.py<br/>agent_workspace.py<br/>agent_web.py<br/>sandbox.py"]
        roles["roles.py<br/>prompts.py<br/>agent_prompt.py"]
        mcp_c["mcp_client.py"]
    end
    subgraph DOMAIN["领域运行时"]
        robot["robot.py"]
        actions["actions.py"]
        expr["expr.py"]
        matrix["matrix.py"]
        daemon["daemon.py"]
        native["native.py"]
        runtime["runtime.py"]
    end
    subgraph PARSER["脚本解析 / 基础"]
        sql["sql.py"]
        include["include.py"]
        security["security.py"]
        paths["paths.py"]
        errors["errors.py"]
        session_log["session_log.py"]
        scaffold["scaffold.py"]
        discover["discover.py"]
    end
    HAL["hal.py"]

    cli --> robot
    gui --> serve
    gui --> cli
    serve --> a_exec
    mcp_s --> a_exec
    agent --> a_exec
    a_exec --> robot
    a_exec --> a_skills
    a_exec --> roles
    a_exec --> session_log
    agent --> a_session
    agent --> roles
    agent --> mcp_c
    robot --> sql
    robot --> actions
    robot --> matrix
    robot --> native
    robot --> runtime
    robot --> daemon
    robot --> HAL
    actions --> expr
    runtime --> HAL
    native --> HAL
    matrix --> include
    cli --> paths
    cli --> discover
    cli --> scaffold
    a_skills --> security
    a_skills --> sandbox
```

**核心模块一览**

| 模块 | 职责 |
| --- | --- |
| `cli.py` | 参数解析、JSON 契约、命令派发（`execute()`） |
| `robot.py` | 结构加载/校验/激活、状态机、HMI、abort |
| `sql.py` / `matrix.py` / `expr.py` / `actions.py` / `include.py` | 三层脚本的解析与执行 |
| `runtime.py` | HAL 桥、Lupa/LuaJIT 引导、Python↔Lua 转换 |
| `native.py` | Python 驱动编译校验、逐行模块/实例、结果契约 |
| `hal.py` | 总线与设备宿主操作、句柄归属、取消 |
| `daemon.py` | 后台 Lua 采样 worker 与快照 |
| `agent.py` / `agent_executor.py` / `agent_workspace.py` / `agent_web.py` | Agent 循环、审批门控工具、受限文件/Shell、HTTPS 抓取 |
| `prompts.py` / `roles.py` / `agent_prompt.py` | 六层提示词、安全哈希、角色与可恢复历史 |
| `serve.py` / `mcp_server.py` / `mcp_client.py` | JSON-RPC 后端、MCP 服务端/客户端 |
| `gui/` | PySide6 前端：协议客户端、设置、审批、编辑器 |

---

## 6. 运行时序：激活 → 执行动作 → 销毁

`Robot.active()` 先 `_validate(tables)` 校验表/引用/控制器图，再逐变量 `build()`；`run()` 在持有机器人锁、开启 registry 会话的情况下解释执行 MT；`deactivate()` 逆序 `destroy()` 并释放 HAL 句柄。

```mermaid
sequenceDiagram
    autonumber
    participant U as CLI / Robot.call
    participant R as Robot
    participant Reg as Registry
    participant D as Driver（Python/Lua）
    participant H as HALManager
    participant Dev as 设备

    U->>R: active()
    R->>R: _validate(tables) 校验引用/控制器图
    R->>D: 每个变量 build(meta)
    D->>H: 打开总线/句柄
    H->>Dev: 配置
    U->>R: run(mt, vars, timeout)
    R->>Reg: 解析变量 / 表达式 / 捕获
    loop 每个 Action 行
        R->>D: call(data)
        D->>H: transfer / read / write
        H->>Dev: I2C/SPI/UART/TCP/HTTP/Camera
        Dev-->>H: 结果
        H-->>D: 结果
        D-->>R: dict {result, ...}
    end
    R-->>U: 单行 JSON 回执
    U->>R: deactivate()
    R->>D: destroy()（逆序）
    D->>H: 释放句柄
    H-->>R: close
```

**契约要点**：整条命令 stdout **只输出一行 JSON**，诊断走 stderr；`check/hardware/scripts/query` **从不激活驱动**；`run/sample/apply-sql` 会激活（激活本身可能写硬件）；驱动调用**按机器人串行化**。

---

## 7. 运行时序：Agent 工具调用与逐次审批

Agent 的一切危险操作经 `RobotExecutor` 执行：模型产出 `tool_call` → 宿主向操作员请求审批 → 批准后在 **owner 线程** 执行 → 结果回填模型。取消/故障不会丢弃可能正在运行的动作，而是返回 `unknown`/`not_executed` 信封。

```mermaid
sequenceDiagram
    autonumber
    participant U as 操作员
    participant S as AgentSession
    participant M as LLM
    participant E as RobotExecutor（owner 线程）
    participant R as Robot

    U->>S: 自然语言任务
    S->>S: 意图路由（--intent auto）收紧工具与预算
    S->>M: 指令 + 工程上下文 + 工具 schema
    M-->>S: tool_call（如 run_action_script）
    S->>U: 审批提示 [y/N]（流事件缓冲，避免串行）
    alt 已批准
        U-->>S: approve
        S->>E: call(tool, params)
        E->>R: active()/run()/sample()
        R-->>E: 执行结果
        E-->>S: {ok, executed, state, outputs}
        S->>M: 工具结果（按 64 KiB 限界）
        M-->>S: 最终答复
    else 拒绝 / 未执行
        S->>M: not_executed 回执（含拒绝原因）
    end
```

---

## 8. 运行时序：GUI ↔ serve（JSON-RPC 2.0）

GUI 与 serve 子进程通过 stdio JSON-RPC 通信；请求/响应与通知分离，GUI 把回调 marshal 回 Qt 主线程，避免跨线程操作 widget。

```mermaid
sequenceDiagram
    autonumber
    participant G as GUI（Qt 主线程）
    participant C as ServeClient
    participant P as serve 子进程
    participant E as RobotExecutor

    G->>C: start_request(method, params)
    C->>P: JSON-RPC request(id, method, params)
    P->>E: 派发到 owner 线程
    E-->>P: result
    P-->>C: JSON-RPC response(id, result)
    C-->>G: 回调 marshaled 到 Qt 线程
    P-->>C: notify(method, params)（异步事件）
    G->>C: cancel(id) / stop
```

---

## 9. Robot 状态机与并发模型

### 9.1 状态机

`Robot` 用锁保护状态迁移；`abort()` 先置 `stop_event` 再取锁，使协作式动作能及时退出；`Aborted` 是**锁存态**，必须新建 `Robot` 才能恢复控制。

```mermaid
stateDiagram-v2
    [*] --> Loaded: Robot(sql_text)
    Loaded --> Active: active()
    Active --> Deactivating: deactivate()
    Deactivating --> Inactive: destroy 完成
    Inactive --> Active: active()
    Active --> Aborting: abort()
    Aborting --> Aborted: safe() + destroy()
    Loaded --> Aborted: abort()
    Inactive --> Aborted: abort()
    Aborted --> [*]: 需新建 Robot（锁存）
    note right of Aborted
        latched：不可重新激活；
        仅供软件尽力停止
    end note
```

### 9.2 线程模型

```mermaid
flowchart TB
    subgraph ASYNCIO["asyncio 事件循环（主线程）"]
        A1["AgentSession / StreamRenderer"]
        A2["Server：JSON-RPC 收发"]
    end
    subgraph OWNER["Robot owner 线程（ThreadPoolExecutor max_workers=1）"]
        B1["Robot 全生命周期：active / run / deactivate"]
        B2["RLock 串行化所有驱动调用"]
    end
    subgraph DAEMON["Daemon worker 线程"]
        C1["独立 LuaState 后台采样"]
    end
    subgraph QT["Qt GUI 主线程"]
        D1["widgets / 回调 marshaling"]
    end
    A1 -->|run_in_executor| B1
    A2 -->|派发| B1
    B1 -->|request_stop / join| C1
    D1 -->|ServeClient 子进程 stdio| A2
```

**并发约束**：`RobotExecutor` 规定「一个 Robot 只由一个 owner 线程访问」，所有硬件工作经单线程池串行；daemon 采样用独立 worker 线程与独立 LuaState；GUI 逻辑运行在 Qt 主线程，跨线程通过信号/回调 marshaling。

---

## 10. 安全与信任边界

这是本项目最需要架构级关注的维度：**模型是外部不可信输入源，驱动是进程内可信代码**，两者之间的边界由审批与 HAL 门控承担。

```mermaid
flowchart LR
    subgraph UNTRUSTED["不可信输入源"]
        M["LLM 输出 / 工具参数"]
        X["外部 MCP 服务"]
        W["外部网页内容"]
    end
    subgraph GATE["审批与门控"]
        AP["RobotExecutor 逐次审批"]
        POL["意图路由 / 预算 / 允许清单"]
        SB["Shell：bubblewrap 只读沙箱"]
    end
    subgraph TRUSTED["受信任、进程内（非沙箱）"]
        DRV["Python / Lua 驱动"]
        HAL["HALManager：--allow-hardware 门控"]
    end
    subgraph HW["默认拒绝的物理面"]
        DEV["物理总线 / 非回环网络 / Shell"]
    end
    M --> AP
    X --> AP
    W --> AP
    AP --> DRV
    AP --> SB
    DRV --> HAL
    HAL -->|默认拒绝| DEV
```

**默认关闭矩阵**

| 能力 | 默认 | 打开方式 |
| --- | --- | --- |
| 物理 I2C/SPI/UART | 关闭 | `--allow-hardware` |
| 非回环 HTTP/TCP | 关闭 | `--allow-hardware` |
| Shell 驱动 | 关闭 | `--allow-hardware` |
| Agent 动作/读变量/拍照 | 逐次确认 | `--allow-actions` 或弹窗 |
| Agent 文件写入 | 关闭 | `--workspace-dir` + `--allow-file-writes` |
| Agent Shell | 关闭 | `--enable-shell` + `--allow-shell`（需 bubblewrap） |
| MCP 服务端执行 | 关闭 | `--allow-execution`（物理硬件另需 `--allow-hardware`） |
| 外部 MCP 工具 | 逐次确认 | `--allow-mcp-tools` |

**信任边界结论**：HAL 权限能约束经 `context.call()` 的操作，但**不能约束驱动的直接原生 I/O**（import、直接打开设备）；Python 预算/取消是协作式的，`abort()` 是「尽力而为的软件停止」，**不是硬件急停**。因此安全前提是「只运行审阅过的驱动」。

---

## 11. 关键设计决策与权衡（ADR 摘要）

| 决策 | 取舍 | 影响 |
| --- | --- | --- |
| 三层声明式 DSL（SQL / 驱动 / MT） | 学习成本 vs 结构清晰、可组合 | 换件与换剧本解耦，利于长期演进 |
| 驱动进程内可信、非沙箱 | 性能/易用 vs 隔离性 | 直接原生 I/O 不受 HAL 权限约束，依赖人工审阅 |
| 单一执行器多入口复用 | 收敛逻辑 vs 单点复杂度 | 避免多入口行为漂移，但 `RobotExecutor` 成为关键路径 |
| 每机器人锁 + owner 线程 | 简单可推理 vs 吞吐低 | 驱动调用严格串行，不适合并行多动作 |
| 动作派发后异常锁存「结果未知」 | 诚实 vs 可恢复性 | 不假装回滚，要求操作员核对现场 |
| 默认拒绝物理面 | 安全 vs 便利 | 首次使用需显式开关，符合硬件不可逆特性 |
| 提示词分层 + 安全哈希 | 完整性 vs 可定制性 | 0/100 层不可改，97/98/99 需单独审批 |

---

## 12. 工程评估与建议

### 12.1 优点

1. **内核边界清晰**：三层分离 + 统一执行栈，是可持续演进的基础。
2. **多入口一致性强**：`mcp` 与 `serve` 共用 `RobotExecutor`，工具回执/故障锁存/串行化规则统一。
3. **测试体系完整**：单元、HAL、虚拟器件、Robot 集成、Agent、MCP、Serve/GUI、打包、文档同步共九层，且可在无硬件下运行。
4. **安全默认值合理**：物理面默认拒绝、审批粒度细、审计与回执到位。

### 12.2 风险与技术债

1. **超大单文件**：`gui/app.py`（≈89 KB）、`agent.py`（≈64 KB）、`cli.py`（≈52 KB）、`hal.py`（≈55 KB）体量大，建议按职责拆分（如 `hal/` 子包、`agent/` 子包），降低认知与合并冲突成本。
2. **驱动信任假设**：文档已明确「非沙箱」，但缺少对驱动原生 I/O 的静态提示/沙箱选项；可考虑在 `check` 阶段增加危险 import/原生调用告警。
3. **协作式取消的硬边界**：阻塞原生调用无法硬中断，建议在 HAL 层对长操作加可抢占的线程超时封装或进程隔离选项。
4. **提示词/会话私有数据**：`~/.mybot` 的权限、清理、跨机迁移策略需长期守住，避免进入共享工作区或版本库。
5. **模块搜索顺序语义**（同根 Python 优先、早根 Lua 优先）易被误用，建议在 `check` 输出中显式回显最终选中的驱动来源。

### 12.3 演进建议（roadmap 对齐）

- 拆分大模块，建立 `hal/`、`agent/` 子包边界。
- 为驱动增加「危险能力」静态标记与可选进程隔离模式。
- 冻结 `serve` JSON-RPC 契约并发布 JSON Schema（roadmap 已列）。
- 多机器人会话引入显式 per-robot 锁（roadmap 已列）。

---

## 13. 架构图清单

| 编号 | 视图 | 用途 |
| --- | --- | --- |
| 图 1 | 系统上下文（C4-L1） | 使用者、外部系统、系统边界 |
| 图 2 | 容器/进程视图（C4-L2） | GUI/serve/CLI/Agent/MCP 与共享内核 |
| 图 3 | 分层视图 | 入口 → 编排 → 运行时 → 脚本/驱动 → HAL |
| 图 4 | 组件依赖（`pymybot/`） | 模块内聚簇与依赖方向 |
| 图 5 | 运行时序（激活/执行/销毁） | `run` 全链路 |
| 图 6 | 运行时序（Agent 审批） | 工具调用与逐次审批 |
| 图 7 | 运行时序（GUI↔serve） | JSON-RPC 请求/响应/通知 |
| 图 8 | Robot 状态机 | 生命周期与 abort 锁存 |
| 图 9 | 并发/线程模型 | owner 线程、daemon、Qt 线程 |
| 图 10 | 安全信任边界 | 不可信输入 → 审批 → 可信驱动 → 硬件 |

---

## 14. 渲染文件

本目录已生成可直接查看的架构图（PNG 位图 + SVG 矢量，均由 Mermaid 真实渲染校验通过）：

| 图 | 视图 | PNG | SVG |
| --- | --- | --- | --- |
| 图 1 | 系统上下文（C4-L1） | [d01.png](diagrams/d01.png) | [d01.svg](diagrams/d01.svg) |
| 图 2 | 容器/进程视图（C4-L2） | [d02.png](diagrams/d02.png) | [d02.svg](diagrams/d02.svg) |
| 图 3 | 分层视图 | [d03.png](diagrams/d03.png) | [d03.svg](diagrams/d03.svg) |
| 图 4 | 组件依赖（`pymybot/`） | [d04.png](diagrams/d04.png) | [d04.svg](diagrams/d04.svg) |
| 图 5 | 运行时序（激活/执行/销毁） | [d05.png](diagrams/d05.png) | [d05.svg](diagrams/d05.svg) |
| 图 6 | 运行时序（Agent 审批） | [d06.png](diagrams/d06.png) | [d06.svg](diagrams/d06.svg) |
| 图 7 | 运行时序（GUI↔serve） | [d07.png](diagrams/d07.png) | [d07.svg](diagrams/d07.svg) |
| 图 8 | Robot 状态机 | [d08.png](diagrams/d08.png) | [d08.svg](diagrams/d08.svg) |
| 图 9 | 并发/线程模型 | [d09.png](diagrams/d09.png) | [d09.svg](diagrams/d09.svg) |
| 图 10 | 安全信任边界 | [d10.png](diagrams/d10.png) | [d10.svg](diagrams/d10.svg) |

> 交互查看页：`architecture.html`（在浏览器中打开即渲染全部图表，依赖同目录 `mermaid.min.js`，完全离线）。

---

## 后续：2026-12-08 全量文档准确性核对（0.6.1）

对 README、docs/、skills/pymybot-scripting/ 与 .github/ 社区文档做了逐条对照代码的核对，示例命令在隔离 `MYBOT_HOME` 下实跑验证。系统性结论：**modules/robots/scripts/prompts 资产迁移 dnfs 后，多处文档未跟进**，已直接修正（资产布局、示例命令改为 `pymybot new` 骨架基准、分支名统一为 main、security.md 补写 dnfs 提示词模式无哈希钉扎/无 prompt 根保护/无本地备份的例外、MT 参考补 `?` 回显格与 @Parallel 示例纠错等）。本文正文仍是 0.5.0+plus 时点的分析快照，未随本次改写。

### 相关问题的后续状态（2026-12-12 更新）

- **serve 丢弃上下文摘要参数：已修复（0.8.0）**：`agent.ask` 的参数白名单漏掉 `summarizeContext`/`summaryTargetTokens`/`summaryKeepRecentTurns`，导致 GUI 设置不生效；现已透传，CLI 路径不受影响。下方原文保留为当时的分析记录。
- **Lua 驱动资产文档无法实证**：driver-lua.md 的 HAL 助手签名/常量（`UART_IO_MAX_BYTES`、i2c_read 大端合并、>6 字节精度）、drv_common 工具、virt_prepare 文案、sensor_daemon 缺省、CHT8305 时序、Qsont op 表、TCP.py MT 字段等，因驱动源码已迁 dnfs 不在本 checkout，只能存疑待资产可得时复核。
- **v0.6.1 标签缺失：已解决**：本地与远端现均存在 `v0.6.1` 标签；当前版本为 0.8.0，标签也已有 `v0.8.0`。
- **远端默认分支与文档口径**：origin/HEAD 目前指向 skill，文档按操作者决定统一写 main；GitHub 仓库设置里的默认分支是否调整由操作者定。
- **structure-sql.md 的 Shell proto=virt/SHELL_VIRT 描述**：Shell 内建驱动已是 Python，Lua 机制描述按保守口径改写，Shell.py 资产迁出后未实证。
