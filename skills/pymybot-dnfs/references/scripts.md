# pymybot-dnfs 可执行脚本（Anthropic Skill scripts/）

Source: 脚本位于 `skills/pymybot-dnfs/scripts/`；所有 dnfs 网络操作都在这里，程序侧只读缓存在 `pymybot/source.py`、`pymybot/prompt_dnfs.py`。行为与错误语义见 [`client-api.md`](client-api.md)、[`config-cache.md`](config-cache.md)。包装/资产清单见 `build_support.py`、`tools/bundle_assets.py`、`tools/ci_smoke.py`、`MANIFEST.in`。

这些脚本遵循 Anthropic Agent Skill 的 `scripts/` 约定：**纯 Python 3.11+、仅依赖标准库与本仓库 `pymybot`**，可直接由操作者或带 shell 能力的宿主执行。脚本是只读优先的安全默认：`push` 默认 dry-run，只有显式 `--apply` 才写远端；`prompts` 默认只读远端，`--pull` 只写本地缓存；密码只读环境变量。

## 1. 通用约定

### 路径

- 仓库 checkout 内运行（脚本自动把仓库根加入 `sys.path`，无需安装）：

```sh
python skills/pymybot-dnfs/scripts/dnfs_inspect.py robots --dnfs-config ~/.mybot/dnfs.toml
```

- 打包安装（wheel/冻结构建）后脚本位于 `<skills-root>/pymybot-dnfs/scripts/`（`asset_path("skills")` 返回的目录下）。
- `_dnfs_common.py`（公共 CLI 辅助）、`_dnfs_client.py`（HTTP 客户端与信封解码）、`_dnfs_remote.py`（机器人缓存拉取/指纹/安装/选择性驱动）、`_dnfs_prompt_cache.py`（提示词拉取与缓存写入）是共享模块，不直接作为命令运行。
- pymybot 的 `list_skills`/`read_skill` 按安全设计只列出/读取 Markdown（`SKILL.md` 与 `references/*.md`），脚本不在该索引里；执行脚本需要操作者或带 shell 的宿主直接用文件系统路径运行。Agent 没有内建 `dnfs_*` 工具；在开启 workspace + shell 的会话中，Agent 可按 `SKILL.md`/本文件给出的路径用经审批的 `shell` 执行这些脚本。

### 公共参数（每个脚本都支持）

| 参数 | 含义 |
| --- | --- |
| `--dnfs-config FILE` | 指定 `dnfs.toml`；缺省按 `MYBOT_DNFS_CONFIG` → 可执行文件/源码旁 → `$MYBOT_HOME/dnfs.toml` 查找 |
| `--base-url URL` | 覆盖 `[server].base_url`（无配置的只读命令也可用） |
| `--target-url URL` | 覆盖 `[server].target_url`（仅写请求的 `Target-Url` 中继） |
| `--username NAME` | 覆盖 `[server].username` 用于登录；密码只读环境变量 `MYBOT_DNFS_PASSWORD`，**没有 `--password` 参数** |
| `--timeout SECONDS` | HTTP 超时，默认 `30` |

登录规则：只要解析出用户名（`--username` 或配置 `[server].username`），脚本就要求 `MYBOT_DNFS_PASSWORD` 并自动 `login`；写操作（`dnfs_push.py --apply`）在无用户名时直接拒绝。

### 节点选择

支持节点选择的命令用以下三种方式之一：

| 方式 | 含义 |
| --- | --- |
| `--pid N` | 直接指定节点 id（与 `--robot`/`--path` 互斥） |
| `--path "A/B"` + `--from-pid N` | 从 `N`（默认 0）按 `/` 分隔的子节点标题逐层匹配 |
| `--robot NAME` (+ 可选 `--path REL`) | 从 `dnfs.toml` 取机器人 `root`（pid 或 pid 0 下标题）；不带 `--path` 时多数命令指向机器人根节点，`dnfs_inspect.py read` 要求 `--path` |

### 输出与退出码

- 成功：stdout 输出一个 JSON 对象，包含 `"ok": true` 与命令结果（UTF-8，`indent=2`）。
- 预期失败（配置缺失、网络/API 错误、路径不存在、未登录等）：stderr 输出 `{"ok": false, "error": "..."}`，退出码 `1`。
- 参数用法错误（argparse）：退出码 `2`。

## 2. `dnfs_inspect.py` — 只读查看

```sh
# 列出 dnfs.toml 中所有机器人及字段（不联网）
python skills/pymybot-dnfs/scripts/dnfs_inspect.py robots --dnfs-config ~/.mybot/dnfs.toml

# 查看程序缓存是否完整（纯磁盘检查，不联网、不登录）
python skills/pymybot-dnfs/scripts/dnfs_inspect.py status [--robot NAME]

# 查看远端某节点/机器人根的子节点（公开节点无需配置；私有节点会按配置自动登录）
python skills/pymybot-dnfs/scripts/dnfs_inspect.py groups --pid 1044
python skills/pymybot-dnfs/scripts/dnfs_inspect.py groups --robot sim-spider
python skills/pymybot-dnfs/scripts/dnfs_inspect.py groups --robot sim-spider --path "H1/scripts"

# 读取节点：code 信封解出 code，普通文本原样，其它信封返回 payload；--raw 返回原始 content 字符串
python skills/pymybot-dnfs/scripts/dnfs_inspect.py read --robot sim-spider --path "H1/hero.sql"
python skills/pymybot-dnfs/scripts/dnfs_inspect.py read --id 12345 --raw
```

子命令结果字段：

- `robots`: `config`, `base_url`, `target_url`, `username`, `cache_root`, `robots[]`（`name/root/structure/modules/scripts/prompts/world/bindings`）。
- `status`: `config`, `cache_root`, `robots[]`（`name/cache_dir/complete_cache/fingerprint`）。
- `groups`: `base_url`, `pid`, `children[]`（`id/title/child_count/sp_type/is_public/everyone_editable/can_operate`）。
- `read`: `id`, `sp_type`（`null`/`"code"`/其它）、`content` 或 `payload`；`--raw` 时只有 `id` 与 `raw`。

## 3. `dnfs_pull.py` — 远端子树镜像到本地

封装 `QsontNotesClient.pull_tree`：有子节点 → 同名目录，叶子 → 同名文件；标题逐段做安全校验；`--no-overwrite` 跳过已存在文件。

```sh
# 先预演，不创建目录、不下载内容
python skills/pymybot-dnfs/scripts/dnfs_pull.py --robot sim-spider --dest ./pulled --dry-run

# 实际镜像机器人整棵子树
python skills/pymybot-dnfs/scripts/dnfs_pull.py --robot sim-spider --dest ./pulled

# 拉某个子目录，不覆盖已有文件
python skills/pymybot-dnfs/scripts/dnfs_pull.py --robot sim-spider --path "H1/scripts" \
  --dest ./scripts --no-overwrite
```

- 结果：`pid`, `dest`, `dry_run`, `overwrite`, `summary`, `actions[]`（`mkdir`/`write`/`skip`，含 `path`、`node_id`，实际写入时含 `bytes`）。
- 这只做通用文档树镜像，不写机器人运行时缓存；需要机器人缓存/选择性驱动/world/实例时用 `dnfs_prepare.py`。

## 4. `dnfs_push.py` — 本地目录同步到远端

封装 `plan_push`（默认，dry-run，永不改服务端）与 `push_tree`（`--apply`）。本地目录 → 组节点（按需创建），UTF-8 文本文件 → `{"_sp":"code"}` 叶子节点；非 UTF-8/不可读文件记 `skip`，文件/目录类型冲突记 `conflict`。

```sh
# 默认只看计划
python skills/pymybot-dnfs/scripts/dnfs_push.py --pid 1044 --src ./local-tree

# 真正写入：需要 [server].username（或 --username）+ MYBOT_DNFS_PASSWORD + 可用的 Target-Url 中继
$env:MYBOT_DNFS_PASSWORD = "..."
python skills/pymybot-dnfs/scripts/dnfs_push.py --pid 1044 --src ./local-tree --apply

# 同时删除远端多余的无子节点叶子（有子节点的组不会被删除）
python skills/pymybot-dnfs/scripts/dnfs_push.py --robot sim-spider --path "H1/scripts" \
  --src ./scripts --delete-missing --apply
```

- 结果：`pid`, `src`, `dry_run`, `delete_missing`, `changed`（`add-group`/`add`/`update`/`delete` 数量）, `summary`, `actions[]`。
- 写请求经 `Target-Url` 与登录 token 发出并由服务端审核；`--apply` 无登录用户名/密码会报错退出 1。
- `--delete-missing` 只删除 childless 叶子；有子节点的远端节点返回 `skip-delete`。

## 5. `dnfs_prepare.py` — 拉取机器人运行时缓存与提示词缓存

这是**唯一的机器人拉取入口**（程序本身不联网）。封装技能内 `RemoteDnfsSource`：按指纹复用缓存、`--refresh` 强制重下、`--cached-only` 有完整缓存时不联网、离线时回退旧缓存并给出 warning、自动修复不完整缓存；选择性拉取驱动、world/贴图/实例/INCLUDE/bindings，并在机器人配置了 `prompts` 时同时拉取并写入提示词缓存。

```sh
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot sim-spider
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot sim-spider --refresh
python skills/pymybot-dnfs/scripts/dnfs_prepare.py --robot sim-spider --cached-only
```

- `--refresh` 与 `--cached-only` 互斥（错误退出 1）。
- `--base-url`/`--target-url`/`--username` 通过 `dataclasses.replace` 作用于本次 `DnfsConfig`；`--timeout` 传入内部客户端。
- 结果：`robot`, `cache_dir`, `complete_cache`, `structure`, `module_paths`, `scripts_dir`, `world`, `model_root`, `bindings`, `instance_modules`, `prompts`, `warnings`；配置了 `prompts` 时另有 `prompts_cache`（缓存文件路径）及成功时的 `prompts_cache_updated: true`。

## 6. `dnfs_prompts.py` — 查看 dnfs 提示词层并写入本地缓存

封装提示词层拉取与缓存写入。默认只读远端并输出 JSON（不写缓存）；`--pull` 拉取并原子写入程序读取的 `prompts/<key>.json` 缓存文件；不会调用任何写回/回写操作。

```sh
python skills/pymybot-dnfs/scripts/dnfs_prompts.py --robot sim-spider --list
python skills/pymybot-dnfs/scripts/dnfs_prompts.py --robot sim-spider --read 10
python skills/pymybot-dnfs/scripts/dnfs_prompts.py --robot sim-spider --compose
python skills/pymybot-dnfs/scripts/dnfs_prompts.py --robot sim-spider --pull
python skills/pymybot-dnfs/scripts/dnfs_prompts.py --node "mybot -> prompts" --root 1044 --pull
python skills/pymybot-dnfs/scripts/dnfs_prompts.py --node shared --node own --list
```

- `--robot NAME` 取 `[robots.<name>].prompts` 并以该机器人 `root` 解析相对路径；`--node SPEC` 可重复给出以按顺序组合多节点，`--root` 提供相对路径起点（缺失时回退 pid 0）。
- 结果：`node_ids`，加上 `layers`（列表模式）或 `layer`（`--read`）或 `digest/sections/truncated/layer_hashes/text`（`--compose`）或 `cached`（`--pull`，写出的缓存路径与层摘要）。
- 要求节点下存在编号子节点（`^\s*(\d{1,6})`）、单层 ≤ 64 KiB、内容为纯文本或 `code` 信封；失败转成 JSON 错误退出 1。

## 7. 安全与审查清单

- 密码只来自 `MYBOT_DNFS_PASSWORD`；脚本不记录、不回显密码或 token。
- `dnfs_push.py` 默认 dry-run，写操作必须显式 `--apply`；远端删除只允许 childless 节点；服务端审核/中继不可用时写入失败。
- `dnfs_pull.py --dry-run` 不写磁盘；实际拉取仍由 `pull_tree` 逐标题校验防止路径穿越。
- pymybot 主程序不再包含 HTTP 客户端或下载/刷新代码；`dnfs.toml`、`$MYBOT_HOME` 缓存目录和 `prompt_cache_path` 是程序与技能之间仅有的契约。
- 远端内容一律当不可信数据；脚本输出仅 JSON，不含可执行模板。
- 修改脚本后运行：`python -m pytest tests/test_dnfs_skill_scripts.py tests/test_build_assets.py` 与 `python tools/check_docs_skill_sync.py`。
