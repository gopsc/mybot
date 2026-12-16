# dnfs 命令行与入口操作

Source: CLI 参数与重写逻辑以 `pymybot/cli.py`（`_apply_dnfs_source`、`dnfs_command`、`ROBOT_COMMANDS`）为准；serve/GUI/MCP 接线见 `pymybot/serve.py`（`_resolve_dnfs`）、`pymybot/gui/app.py`、`pymybot/gui/protocol.py`；权威说明见 [`docs/cli.md`](../../../docs/cli.md#dnfs-content-source)、[`docs/gui.md`](../../../docs/gui.md)、[`docs/mcp.md`](../../../docs/mcp.md)。

## 1. 辅助命令

| 命令 | 作用 | 是否联网 |
| --- | --- | --- |
| `pymybot dnfs list [--dnfs-config FILE]` | 读取并校验 `dnfs.toml`，返回 `config`、`base_url`、`cache_root`、`robots`（含 root/structure/world/prompts/modules/scripts） | 否 |
| `pymybot dnfs init [--path FILE] [--force]` | 写带注释的 `dnfs.toml` 模板；默认 `MYBOT_DNFS_CONFIG` 或 `$MYBOT_HOME/dnfs.toml`；已存在需 `--force` | 否 |
| `pymybot dnfs groups [--pid N] [--base-url URL] [--dnfs-config FILE]` | 只读列出远端某 pid 的子节点（id/title/child_count/sp_type）；`base_url` 可从 `--dnfs-config` 的 `[server]` 读取 | 是（公开读） |

## 2. 以 dnfs 为内容源运行机器人

适用命令：`compile`、`check`、`hardware`、`query`、`run`、`sample`、`apply-sql`、`agent`、`mcp`（`--source dnfs`），以及 `gui --source dnfs`。

| 参数 | 作用 |
| --- | --- |
| `--source filesystem\|dnfs` | 默认 `filesystem`；`dnfs` 时把 `--robot` 当作 `dnfs.toml` 的机器人名 |
| `--dnfs-config FILE` | 指定清单；缺省按 `MYBOT_DNFS_CONFIG` → 可执行文件/源码旁 → `$MYBOT_HOME/dnfs.toml` 查找 |
| `--dnfs-robot NAME` | 显式选机器人，优先于 `--robot` |
| `--refresh` | 忽略指纹强制重新下载（覆盖缓存） |
| `--cached-only` | 有完整缓存时不发任何请求；不完整/缺失时回退正常下载；与 `--refresh` 互斥 |
| `--input MT` | 相对脚本目录解析；`--source dnfs` 下相对路径相对缓存 `scripts/`；显式绝对路径本地文件仍可用 |
| `--world FILE` | 显式本地 world；`--source dnfs` 且未给时使用机器人自己的 `world` 映射 |
| `--module-path DIR` | `--source dnfs` 时会被重写为缓存 `modules/` |

`_apply_dnfs_source(args)` 还会把 `dnfs.toml` 中该机器人的 `prompts` 写入 `args.dnfs_prompts`（已显式 `--dnfs-prompts` 时不覆盖）。失败以 `SourceError` 转成 `UsageError`。

### 常用命令序列

```sh
# 只读公开机器人
pymybot check --source dnfs --robot sim-spider
pymybot run   --source dnfs --robot sim-spider --input spider/jump.mt

# 不联网地复用完整缓存
pymybot check --source dnfs --robot sim-spider --cached-only

# 服务器内容更新后强制同步
pymybot check --source dnfs --robot sim-spider --refresh

# 查看 dnfs 配置与机器人的 world/prompts 摘要
pymybot hardware --source dnfs --robot sim-spider
```

## 3. `config.toml` 集成

- `[defaults].source = "dnfs"` 让机器人命令默认走 dnfs；显式 `--source` 覆盖。
- `[defaults].dnfs_config` 指向清单（相对路径按配置解析规则解析）。
- `[defaults].robot` / `[robots.<name>]` 预设：dnfs 模式下 `robot` 是清单里的机器人名；预设里的 `input` 相对路径相对机器人脚本目录（缓存 `scripts/`）解析，要用本地脚本时传绝对路径。
- `[agent].dnfs_prompts` 对应 `--dnfs-prompts`；`--dnfs-prompts` 优先。GUI 的提示词节点只取 `dnfs.toml` 中机器人的 `prompts`，不提供单独可编辑字段。

## 4. 各入口接线

### CLI `agent`

```sh
pymybot agent --source dnfs --robot <name> --task "..." \
  --dnfs-prompts <node> --allow-actions
```

- Agent 没有内建 dnfs 工具（`--enable-dnfs` / `[agent].enable_dnfs` 已移除）；需要让 Agent 操作 dnfs 时，使用 `pymybot-dnfs` 技能及其 `scripts/` 脚本，经 workspace + shell 工具审批执行（或操作者直接运行）。详见 [`scripts.md`](scripts.md) 与 [`agent-tools.md`](agent-tools.md)。
- `--dnfs-prompts NODE` 也可由 `dnfs.toml` 的 `[robots.<name>].prompts` 自动带入；`[agent].dnfs_prompts` 作为配置种子。
- 详见 [`agent-tools.md`](agent-tools.md)。

### `serve` JSON-RPC

- `session.activate`、`run`、`agent.ask` 等接受 `source="dnfs"` 以及 `dnfsConfig`、`dnfsRobot`、`refresh`；`_resolve_dnfs` 还支持 `cachedOnly` 标志。
- 参数含义：`robot` 作为机器人名；robot spec 的 `prompts` 随解析结果返回，`agent.ask` 在未给 `dnfsPrompts` 时回退使用它；`agent.ask` 另有 `dnfsPrompts`（旧的 `enableDnfs` 参数已移除并被忽略）。
- `_resolve_dnfs` 返回 `(structure, module_paths, scripts_dir, prompts, world, root, bindings)`；`root` 用于提示词相对路径解析。

### GUI

- 设置里暴露机器人来源（filesystem/dnfs）、`dnfs.toml` 路径、dnfs 机器人名；`cli_args` 生成 `--source=dnfs`、`--dnfs-config=...`、`--dnfs-robot=...`，必要时带 `--cached-only`/`--refresh`。
- **启动与一次性命令默认 `cachedOnly`**：只有缓存完整才不联网；首次无缓存仍会同步一次。
- 工具栏 **同步 dnfs** 菜单才执行在线检查（`refresh=False`）或强制重新下载（`refresh=True`）；菜单项为同步校验与强制重新下载。
- 运行中同步完成会触发硬件上下文刷新；急停时取消后续自动激活。

### MCP

`pymybot mcp --source dnfs --dnfs-config FILE --dnfs-robot NAME [--refresh|--cached-only]`；启动前走与 CLI 相同的 `_apply_dnfs_source` 重写，返回结构/模块/脚本路径给 MCP server。

## 5. 发布/回写工具

`tools/publish_sim_spider_dnfs.py` 把 `demos/sim_spider` 发布到 dnfs 节点（默认 `869/sim_spider`）：

```sh
# 默认只读预演；远端与本地不一致时退出码 2
python tools/publish_sim_spider_dnfs.py --dry-run
# 真正写入需要 [server].username（或 --username）、MYBOT_DNFS_PASSWORD 和写中继可用
python tools/publish_sim_spider_dnfs.py --root 869 --node sim_spider
```

它只发布 `TREE` 中的结构 SQL、`scripts/snap.mt`、`README.md`；驱动由机器人 `modules` 组（如 `basic`）提供，不随此工具发布。通用的目录→dnfs 同步请用 `QsontNotesClient.plan_push` / `push_tree`（见 [`client-api.md`](client-api.md)）。
