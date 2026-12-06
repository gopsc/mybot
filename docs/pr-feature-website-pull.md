# PR: 从 dnfs 树状菜单加载结构/驱动/脚本与 Agent 提示词，版本迁移到 0.6.0

- **Base**：`main`
- **Head**：`feature/website-pull`
- **创建链接**：https://github.com/gopsc/mybot/compare/main...feature/website-pull?expand=1

## 概述

将结构（structure SQL）、驱动（drivers）、动作脚本（scripts）以及 Agent 提示词（prompts）从本地文件系统迁移到 **dnfs 树状笔记站点** 加载；并把版本号迁移到 **0.6.0**。

## 主要变更

- **dnfs 客户端**（`pymybot.qsont_notes`）：`ca` 认证 + `dnfs2` 笔记 CRUD + 双向文件同步（`pull_tree` / `plan_push` / `push_tree`，支持 dry-run）。传输绕过系统代理并拒绝重定向。
- **内容源抽象**（`pymybot.source`）：`--source dnfs` 从 `dnfs.toml` 加载 structure/drivers/scripts，替代本地路径；**按结构按需预取**——只下载被结构实例化的驱动（外加共享 `lib/` 模块、其 Lua `require` 闭包和全部 Python 驱动）；`(id, updated_at)` 指纹缓存，站点不可达时回退到最近缓存。
- **dnfs 辅助命令**：`pymybot dnfs list / init / groups`（列出/脚手架 `dnfs.toml`、只读查看远端树）。
- **Agent dnfs 工具**：`dnfs_list / dnfs_read / dnfs_add / dnfs_update / dnfs_delete`（`--enable-dnfs` 开启；**每个 add/update/delete 都需宿主审批**）。
- **Agent 提示词从 dnfs 加载**：`--dnfs-prompts`，或在 `dnfs.toml` 的 `[robots.<name>].prompts` 配置；按编号排序、**取消哈希校验**；运行时云端只读、内存可改，干净退出时回写。
- **`--debug-tool-errors`**：可选、脱敏（去空白、截断 300 字符）的驱动错误原因，输出到 stderr 与工具回执。
- **入口覆盖**：`serve`（`session.activate` / `agent.ask`）、`gui`（机器人上下文面板）、`mcp` 均支持上述 dnfs 源、提示词与调试选项。

## 迁移与测试

- 移除已迁移至 dnfs 的顶层资产：`robots/*.sql`、`scripts/spider/*.mt`、`modules/`、`prompts/`（含 `manifest.json`）。
- 测试基础设施：
  - `tests/fixtures/prompts` 提示词夹具包 + `PYMB_PROMPTS_BUNDLE` 环境变量覆盖，使依赖提示词的 agent/serve/gui 测试继续可跑。
  - `tests/known_missing_assets.txt`：在 `modules/`、`robots/`、`scripts/` 缺失时按清单跳过依赖这些资产的既有用例（可逆，资产补回后自动恢复运行）。
- 验证（本分支、资产缺失环境）：
  - 非-GUI 全量：**1756 passed / 548 skipped / 0 failed / 0 errors**。
  - `ruff` 全绿。

## 安全说明

- 当提示词从 dnfs 加载时，安全层（`000_safety_prefix` / `100_safety_suffix`）**不再做哈希校验**，篡改检测按操作者选择有意关闭。详见 `CHANGELOG.md` 的 Security 段。

## 版本

- `pyproject.toml` / `pymybot.__version__` / `CITATION.cff` 统一为 `0.6.0`；`CHANGELOG.md` 新增 `## [0.6.0]` 小节；`docs/versioning.md` 更新当前版本与历史表；`tools/nuitka_build.py` 的 `file/product-version` 更新为 `0.6.0.0`。
- `python tools/check_release_metadata.py` → `{"ok": true, "version": "0.6.0", "changelog": "[0.6.0]"}`。

## 提交列表（相对 `main`）

```
5534178 chore: 版本号迁移到 0.6.0（pyproject/__init__/CITATION 一致，更新 CHANGELOG 与 versioning 文档）
1294d65 feat(dnfs): 支持在 dnfs.toml 的 [robots.<name>] 配置 prompts 提示词节点（等价 --dnfs-prompts，显式参数优先）
19bcdf1 chore(提示词): 移除顶层 prompts/manifest.json，完成提示词迁移（测试使用夹具包）
8c8e7a2 test: 资产缺失时按清单跳过依赖 modules/robots/scripts 的既有用例
60b5909 chore(提示词): 迁移到 dnfs（移除本地 prompts），测试改用夹具包并移除失效的本地提示词测试
f651c5f feat(提示词): Agent 提示词改为从 dnfs 加载并按编号排序，取消哈希校验，干净退出时回写
9d5fe90 chore: 移除已迁移至 dnfs 的脚本与 SQL 定义
3eafed4 feat(dnfs): selective prefetch -- fetch only structure-needed drivers + libs, not the whole modules group
c42fe74 feat(agent): opt-in sanitized driver-error surfacing (--debug-tool-errors)
fca4091 feat(agent): add dnfs tree-note tools (list/read/add/update/delete) with write approval
2a45416 feat(dnfs): add dnfs list/init/groups helpers and document the content source
37d7e3d docs(dnfs): add annotated dnfs.toml.example
f1aae99 feat(dnfs): wire serve/gui/mcp entry points to DnfsSource
3f5ac57 feat(dnfs): load structure/drivers/scripts from dnfs via DnfsSource (Phase 1)
796da7d feat(qsont): add tree-notes HTTP client with two-way file sync
1a72511 chore: remove modules/ migrated to web
482b422 chore: remove robots/*.sql and scripts/spider/*.mt migrated to web
```

## 回归与兼容性

- 默认仍为文件系统模式（`--source filesystem`）；不配置 dnfs 时行为不变。
- dnfs 模式完全可选、显式开启；drivers 仍经过原有编译/校验与 `--allow-hardware` 权限门。
- 因资产迁移导致的本地测试跳过是**可逆**的：把资产放回顶层目录后，跳过清单自动失效。

## Checklist

- [x] 版本三源一致（`pyproject.toml` / `pymybot.__version__` / `CITATION.cff`）
- [x] CHANGELOG 含 `[0.6.0]` 小节
- [x] `ruff` 通过
- [x] 非-GUI 测试通过 / 资产相关用例按清单跳过
- [ ] 评审通过后合并到 `main`
