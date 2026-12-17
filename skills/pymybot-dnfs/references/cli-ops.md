# dnfs 命令行与入口操作

Source: CLI 参数与缓存重写逻辑以 `pymybot/cli.py`（`_apply_dnfs_source`、`ROBOT_COMMANDS`）为准；serve/GUI/MCP 接线见 `pymybot/serve.py`（`_resolve_dnfs`）、`pymybot/gui/app.py`、`pymybot/gui/protocol.py`；权威说明见 [`docs/cli.md`](../../../docs/cli.md#dnfs-content-source)、[`docs/gui.md`](../../../docs/gui.md)、[`docs/mcp.md`](../../../docs/mcp.md)。

## 1. 先记住：程序只读缓存

- pymybot 主程序**不访问 dnfs 网络**：`--source dnfs` 只读取 `$MYBOT_HOME/cache/dnfs/...`。
- CLI 不再有 `pymybot dnfs` 子命令（`list`/`init`/`groups` 已移除）、不再有 `--refresh`/`--cached-only` 选项；GUI 不再有“同步 dnfs”按钮；serve/MCP 不再处理刷新标志。
- 查看远端/拉取/刷新/推送/提示词缓存全部由技能脚本完成：`scripts/dnfs_inspect.py`、`scripts/dnfs_prepare.py`、`scripts/dnfs_prompts.py`、`scripts/dnfs_pull.py`、`scripts/dnfs_push.py`（详见 [`scripts.md`](scripts.md)）。

## 2. 以缓存 dnfs 为内容源运行机器人

适用命令：`compile`、`check`、`hardware`、`query`、`run`、`sample`、`apply-sql`、`agent`、`mcp`（`--source dnfs`），以及 `gui --source dnfs`。

| 参数 | 作用 |
| --- | --- |
| `--source filesystem\|dnfs` | 默认 `filesystem`；`dnfs` 时把 `--robot` 当作 `dnfs.toml` 的机器人名并读取本地缓存 |
| `--dnfs-config FILE` | 指定清单；缺省按 `MYBOT_DNFS_CONFIG` → 可执行文件/源码旁 → `$MYBOT_HOME/dnfs.toml` 查找 |
| `--dnfs-robot NAME` | 显式选机器人，优先于 `--robot` |
| `--input MT` | 相对脚本目录解析；`--source dnfs` 下相对路径相对缓存 `scripts/`；显式绝对路径本地文件仍可用 |
| `--world FILE` | 显式本地 world；`--source dnfs` 且未给时使用机器人自己的 `world` 缓存 |
| `--module-path DIR` | `--source dnfs` 时会被重写为缓存 `modules/` |

`_apply_dnfs_source(args)` 调用只读的 `DnfsSource(config).prepare(robot_name)` 重写路径参数，并把 `dnfs.toml` 中该机器人的 `prompts` 写入 `args.dnfs_prompts`（已显式 `--dnfs-prompts` 时不覆盖）。缓存缺失/不完整会以 `UsageError` 报错并提示运行技能脚本 `scripts/dnfs_prepare.py --robot <name>`。

### 常用命令序列

```sh
# 首次或内容更新后：用技能脚本拉取/刷新缓存
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot sim-spider
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot sim-spider --refresh

# 程序只读本地缓存运行（不再有 --cached-only / --refresh）
pymybot check --source dnfs --robot sim-spider
pymybot run   --source dnfs --robot sim-spider --input spider/jump.mt
pymybot hardware --source dnfs --robot sim-spider
```

## 3. `config.toml` 集成

- `[defaults].source = "dnfs"` 让机器人命令默认读缓存 dnfs 快照；显式 `--source` 覆盖。
- `[defaults].dnfs_config` 指向清单（相对路径按配置解析规则解析）。
- `[defaults].robot` / `[robots.<name>]` 预设：dnfs 模式下 `robot` 是清单里的机器人名；预设里的 `input` 相对路径相对机器人脚本目录（缓存 `scripts/`）解析，要用本地脚本时传绝对路径。
- `[agent].dnfs_prompts` 对应 `--dnfs-prompts`；`--dnfs-prompts` 优先。提示词从本地缓存读取，必须先用 `dnfs_prompts.py --pull` 或 `dnfs_prepare.py` 写入缓存。GUI 的提示词节点只取 `dnfs.toml` 中机器人的 `prompts`，不提供单独可编辑字段。

## 4. 各入口接线

### CLI `agent`

```sh
pymybot agent --source dnfs --robot <name> --task "..." \
  --dnfs-prompts <node> --allow-actions
```

- Agent 没有内建 dnfs 工具（`--enable-dnfs` / `[agent].enable_dnfs` 已移除）；dnfs 操作通过 `pymybot-dnfs` 技能及其 `scripts/` 脚本，经 workspace + shell 工具审批执行（或操作者直接运行）。
- `--dnfs-prompts NODE` 也可由 `dnfs.toml` 的 `[robots.<name>].prompts` 自动带入；对应提示词缓存文件缺失时 `DnfsPromptLibrary` 报 `SecurityError` 并提示运行技能脚本。运行中内存更新不回写 dnfs/缓存。
- 详见 [`agent-tools.md`](agent-tools.md)。

### `serve` JSON-RPC

- `session.activate`、`run`、`agent.ask`、`gui.load`、`sim.preview` 接受 `source="dnfs"` 以及 `dnfsConfig`、`dnfsRobot`；旧的 `refresh`/`cachedOnly` 参数已移除并忽略（程序仅读缓存）。
- 参数含义：`robot` 作为机器人名；`_resolve_dnfs` 只读缓存并返回 `(structure, module_paths, scripts_dir, prompts, world, root, bindings)`；robot spec 的 `prompts` 随解析结果返回，`agent.ask` 在未给 `dnfsPrompts` 时回退使用它。
- 缓存缺失以 `INVALID_PARAMS` 错误返回，消息包含运行 `dnfs_prepare.py` 的提示。

### GUI

- 设置里保留机器人来源（filesystem/dnfs）、`dnfs.toml` 路径、dnfs 机器人名；`cli_args` 生成 `--source=dnfs`、`--dnfs-config=...`、`--dnfs-robot=...`，不再生成 `--refresh`/`--cached-only`。
- 工具栏不再有“同步 dnfs”按钮；启动、刷新上下文、预览、编辑器检查/运行、Agent 对话都只读本地缓存。缓存缺失时状态栏/提示会显示技能脚本刷新提示。
- 提示词面板读取本地 `prompts/<key>.json` 缓存；面板内更新仅本次内存生效，不回写 dnfs。

### MCP

`pymybot mcp --source dnfs --dnfs-config FILE --dnfs-robot NAME`；启动前走与 CLI 相同的 `_apply_dnfs_source` 只读缓存重写，返回结构/模块/脚本路径给 MCP server。

## 5. 发布/回写

原先的 dnfs 发布工具已移除。发布或同步本地目录到 dnfs 统一使用技能脚本：

```sh
# 默认只读预演（plan_push）
python skills/pymybot-dnfs/scripts/dnfs_push.py --pid 1044 --src ./local-tree
# 真正写入需要 [server].username（或 --username）、MYBOT_DNFS_PASSWORD 和写中继可用
$env:MYBOT_DNFS_PASSWORD = "..."
python skills/pymybot-dnfs/scripts/dnfs_push.py --pid 1044 --src ./local-tree --apply
```

`dnfs_push.py` 把本地 UTF-8 文本文件写成 `{"_sp":"code"}` code 节点、目录写成组节点；`--delete-missing` 只删除 childless 叶子。详见 [`scripts.md`](scripts.md)。
