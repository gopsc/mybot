# MCP

[MCP（Model Context Protocol）](https://modelcontextprotocol.io) 是模型客户端与工具服务之间的标准协议。本仓库有两个方向：

| 方向 | 入口 | 说明 |
| --- | --- | --- |
| pymybot 作为 MCP 服务端 | `pymybot mcp` | 把同一个机器人会话暴露给 Claude Desktop、Cursor、IDE 或其他 MCP 客户端 |
| Agent 作为 MCP 客户端 | `pymybot agent --mcp-config FILE` | 让内置 Agent 调用外部 MCP 服务提供的工具 |

两端默认都按最小权限工作：服务端只读，客户端逐次审批。它们是可选依赖，不影响
CLI、GUI 和既有 `serve` 协议。

```sh
pip install -e ".[mcp]"          # 仅 MCP 服务端
pip install -e ".[agent,mcp]"    # Agent + MCP 客户端
```

## 1. `pymybot mcp` — 标准 MCP 服务端（stdio / Streamable HTTP）

```sh
pymybot new demo    # 生成 robots/demo.sql、scripts/demo.mt 与 modules/ 驱动骨架
pymybot mcp \
  --robot robots/demo.sql \
  --module-path modules \
  --scripts-dir scripts
```

仓库不再附带顶层 `robots/`、`scripts/` 示例资产（已迁 dnfs）；上面以 `pymybot new`
生成的骨架为基准，也可换成自己的结构/脚本路径。

stdout 只承载 MCP JSON-RPC；诊断、Lua 输出和警告全部走 stderr。客户端断开 stdin
后进程退出；启动失败只写 stderr 并以非零码退出，不会向协议通道写 CLI JSON。

默认传输是 `--transport stdio`。也可以启动 MCP Streamable HTTP 服务：

```sh
pymybot mcp \
  --robot robots/demo.sql \
  --module-path modules \
  --scripts-dir scripts \
  --transport http \
  --host 0.0.0.0 \
  --port 8765
```

- HTTP 端点为 `http://<host>:<port>/mcp`（单个 Streamable HTTP 端点，支持 POST/GET/DELETE）。
- `--host` 默认 `127.0.0.1`（仅本机），`--port` 默认 `8765`（1–65535）；只有 `--transport http`
  才接受 `--host`/`--port`。
- 启动后 stderr 输出监听地址；绑定非回环地址时会额外输出无认证警告。stdout 仍然不写
  CLI JSON 或日志。
- HTTP 模式没有内置认证或 TLS，权限开关对整个进程生效，所有客户端共享同一个执行器、
  回执和故障锁存。不要把启用 `--allow-execution` 或 `--allow-hardware` 的 HTTP 服务暴露到
  不可信网络；需要认证、TLS 或访问控制时，请放在防火墙或认证反向代理之后。

### 工具

| 工具 | 作用 | 激活硬件 |
| --- | --- | --- |
| `get_status` | 读取加载/激活/故障状态、最近一次回执及引发故障的回执 | 否 |
| `list_hardware` | 列出声明的硬件，不激活驱动 | 否 |
| `list_action_scripts` | 列出可信脚本根内的 `.mt` 相对路径，并附带每个脚本首个连续 `#` 注释块（`descriptions`，路径→说明）；`_` 开头的 `.mt` 是 Include/Merge/Replay 片段，不列出（仍可读、可按路径运行） | 否 |
| `read_action_script` | 读取一个 `.mt` 原文，不执行 | 否 |
| `query_sql` | `SHOW TABLES` / `SELECT *`，只读 | 否 |
| `run_action_script` | 执行已有 `.mt`，需要 `--allow-execution` | 是 |
| `read_variables` | 读取 `--read-var` 白名单变量 | 是 |
| `capture_image` | 从 `--camera-var` 白名单相机抓图，返回 MCP 图片内容 | 是 |
| `deactivate` | 释放空闲机器人；不是急停，也不清除故障锁存 | 否 |

所有工具返回同一信封：

```json
{"ok":true,"executed":false,"state":"completed","data":{}}
```

`state` 为 `completed`、`not_executed` 或 `unknown`。`unknown` 表示动作可能已经发生，
**不要重试**；需要操作者先检查机器人。回执同时作为 `structuredContent` 和文本
`content` 返回，图片以 MCP `image` 内容返回。

### 资源

| URI | 内容 |
| --- | --- |
| `mybot://scripts/<path>` | 可信脚本根内的 `.mt` 原文 |
| `mybot://skills/<skill>/<file>` | 操作者技能目录中的 Markdown 参考 |

资源只用于阅读，不授予执行权限。

### 权限

| 开关 | 默认 | 效果 |
| --- | --- | --- |
| — | 只读 | 静态工具可用；执行类工具返回 `not_executed` |
| `--allow-execution` | 关 | 允许动作脚本、变量读取和抓图（仍需各自的变量白名单） |
| `--allow-hardware` | 关 | 打开物理总线、非回环 HTTP 和 Shell 驱动；要求同时给出 `--allow-execution` |
| `--read-var NAME` | 空 | 允许 `read_variables` 读取该变量；可重复 |
| `--camera-var NAME` | 空 | 允许从该 `Camera` 变量抓图；可重复 |
| `--debug-tool-errors` | 关 | 在 stderr 输出限长的驱动错误详情，可能含敏感信息。MCP 回执仍隐藏驱动原文 |
| `--var NAME=VALUE` / `--var-env NAME=ENVVAR` | 空 | 激活前的结构 `Alias`/`Vars` 覆盖与动作绑定 |

`--allow-hardware` 是能力开关，不是安全认证。Lua 驱动是可信代码；Shell 驱动不是沙箱。

`mcp` 也支持 `--source dnfs`、`--dnfs-config`、`--dnfs-robot`、`--refresh` 与
`--cached-only`：
结构/驱动/脚本可从 dnfs 树笔记加载（配置见 [dnfs.toml.example](dnfs.toml.example)）。

### 客户端配置

Claude Desktop（`claude_desktop_config.json`）或 Cursor（`.cursor/mcp.json`）：

```json
{
  "mcpServers": {
    "mybot": {
      "command": "pymybot",
      "args": [
        "mcp",
        "--robot", "/abs/path/robots/demo.sql",
        "--module-path", "/abs/path/modules",
        "--scripts-dir", "/abs/path/scripts",
        "--allow-execution",
        "--read-var", "demo0"
      ]
    }
  }
}
```

支持 Streamable HTTP 的客户端直接配置 URL：

```json
{
  "mcpServers": {
    "mybot": {
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

Source checkout 中可用 `python -m pymybot` 代替 `pymybot`，并用绝对路径避免
客户端工作目录不同。一个服务进程只控制一个结构文件；多机器人请启动多个条目。

### 取消、断开与重连

客户端可用 `notifications/cancelled` 取消指定请求。取消排队中的请求或只读查询不会
中断其他动作。动作一旦派发，取消会请求协作停止。结果不确定时，执行器锁存故障，
`get_status` 的 `fault_receipt` 保留该动作的 `unknown` 回执，即使后续请求已更新
`last_receipt`。操作者应先检查设备。重新发送 `initialize` 或调用 `deactivate` 均不能清除故障。

stdio 模式下关闭 stdin、断开的输出管道或终止信号会结束会话。即使 stdout 已满，
服务端也会停止等待输出并清理驱动。客户端需要启动新进程并重新初始化。新进程没有旧回执，
不会重放旧动作。若断开前没收到回执，请将已派发动作视为结果未知。HTTP 模式下单个会话
关闭或过期不会结束进程，也不会清除执行器的故障锁存；新会话仍可能得到 `unknown` 回执，
不能靠重新 `initialize` 重放已派发动作。

机器人使用的 TCP 与 MCP 传输相互独立。若设备会在若干次请求后断开，请在每次
独立交换前显式执行 `net.connect=1`。配套的 [TCP.py](../tests/fixtures/assets/modules/TCP.py)
会在连接时检查旧套接字，发现 EOF 或重置才重新连接。已部署的驱动（含 dnfs 中的副本）
需与主程序一起更新。发送或接收期间断开不会触发自动重试。

### 限制

- HTTP 模式只提供无认证的 Streamable HTTP `/mcp`；不提供旧版 SSE `/sse` 端点、TLS 或内置
  令牌认证。远程暴露需要自行加防火墙或认证反向代理。
- Agent 的外部 MCP 客户端（`--mcp-config`）仍只支持本地 stdio 服务。
- 不提供会话转录；`--no-session-log` 不适用于 `mcp`。
- 协作者无法中断阻塞中的原生驱动调用；`deactivate` 也只释放空闲会话。

## 2. Agent 调用外部 MCP 服务

```sh
pymybot --no-gui agent \
  --robot robots/demo.sql \
  --module-path modules \
  --scripts-dir scripts \
  --model deepseek:deepseek-chat \
  --mcp-config ./mcp.json \
  --task "先用外部检索工具查资料，再列出机器人硬件"
```

`--mcp-config` 使用与 Claude Desktop、Claude Code、Cursor 相同的 `mcpServers`
结构，只支持本地 stdio 服务：

```json
{
  "mcpServers": {
    "search": {
      "command": "uvx",
      "args": ["mcp-server-fetch"],
      "env": {"API_TOKEN": "${SEARCH_TOKEN}"},
      "cwd": "."
    }
  }
}
```

- 只支持 `command` + `args`；出现 `url` 或 `headers` 会被拒绝（远程 MCP 不在当前威胁模型内）。
- `${VAR}` / `${VAR:-default}` 从环境展开；未定义即报错。
- 服务名 1–32 个字符：首字符必须是字母或数字，其余可为字母、数字、`-`、`_`；重名检查大小写不敏感。工具名会加上 `<server>_` 前缀。
- `env` 与宿主环境合并后传给子进程；`cwd` 相对配置文件解析。
- 配置在创建模型前加载；配置错误不会发出任何模型请求。

### 审批与回执

外部工具默认逐次审批，控制台或 GUI 弹窗显示 `<server>_<tool>` 和完整参数；拒绝后
本次调用不会执行。`--allow-mcp-tools` 可预批准本次会话，但仍需 `--mcp-config` 或
`--role`（角色自带 MCP 配置）。

- 返回给模型的结果按 64 KiB / 单字符串 32 KiB / 单图 2 MiB 限界；
- 传输或服务端异常返回 `state: "unknown"`，不自动重试；
- 子进程退出后，新一轮对话可重新连接。同一 Agent 会话中，模型再次请求结果未知的相同操作时，
  即使启用 `--allow-mcp-tools` 也须操作者单独确认。仅修改动作超时时间仍视为同一操作；
- 工具名、参数和结果写入会话转录（`tool_call`/`tool_result`），密钥不会从环境读取进转录。

### `serve` 与 GUI

`agent.ask` 新增三个可选参数：

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `mcpConfig` | string | 服务端的 `mcpServers` JSON 路径 |
| `allowMcpTools` | boolean | 预批准外部 MCP 工具调用 |
| `historyTurns` | integer | 保留的完整对话轮数（1–20，默认 6） |

GUI 的 **设置 → MCP 配置** 和左侧 **MCP 配置（mcpServers JSON）** 字段可指定路径；
未填写时不启用外部 MCP。

## 安全边界

| 边界 | 规则 |
| --- | --- |
| 模型 → 外部 MCP | 每次调用审批，除非操作者显式预批准；结果只作为不可信数据回给模型 |
| 外部 MCP → 宿主 | stdio 服务以宿主用户权限运行，**不是沙箱**；只加载审阅过的配置 |
| MCP 客户端 → pymybot | 只读默认；执行与物理硬件开关分离；变量/相机白名单独立；HTTP 默认仅监听回环且无内置认证，远程暴露需自行加访问控制 |
| 回执 | 派发后异常一律 `unknown`，不声称回滚；超限结果被截断而不是整包送入模型 |

完整威胁模型见 [security.md](security.md)。
