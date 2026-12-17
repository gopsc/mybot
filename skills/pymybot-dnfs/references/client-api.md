# dnfs 客户端、缓存源与提示词 API

Source: 网络客户端在技能 `skills/pymybot-dnfs/scripts/_dnfs_client.py`；远端拉取/推送/提示词缓存在 `_dnfs_remote.py`、`_dnfs_prompt_cache.py`；程序侧只读缓存实现在 `pymybot/source.py`、`pymybot/prompt_dnfs.py`；测试见 `tests/test_qsont_notes.py`、`tests/test_dnfs_source.py`、`tests/test_prompt_dnfs.py`、`tests/test_dnfs_skill_scripts.py`。

## 1. 技能客户端 `skills/pymybot-dnfs/scripts/_dnfs_client.py`

该模块已从 `pymybot` 包移出，只有技能脚本（以及测试）导入；pymybot 主程序不再 import 它。

### 异常

| 异常 | 含义 |
| --- | --- |
| `QsontNotesError` | 客户端所有失败的基类（传输/解析/标题非法等） |
| `QsontAuthError` | 401：未登录、被拒或 token 失效 |
| `QsontApiError` | 非 2xx，带 `status`、`message`、`payload`、`code` |

### 客户端构造与传输约束

```python
QsontNotesClient(base_url="https://qsont.me", *, target_url="http://127.0.0.1:8006",
                 timeout=30.0, opener=None)
```

- 只依赖标准库；默认 opener 绕过系统代理（`ProxyHandler({})`）且**拒绝跟随重定向**（3xx 作为错误返回）。
- 请求 JSON 体上限 `MAX_REQUEST_BYTES = 10 MiB`；响应读取上限 `MAX_RESPONSE_BYTES = 32 MiB`，raw 读取同样受限；超限抛错而不是截断。
- 自动吸收响应 `Set-Cookie: q4_token=...`；有 token 时带 `Authorization: Bearer <token>`。
- 写请求（`add_note`/`update_note`/`delete_note`）强制 `auth=True, target=True`，加 `Target-Url` 头；`_write` 把 `{"success": false}` 转成 `QsontApiError(200, ...)`。

### 认证 API（`ca`）

| 方法 | 说明 |
| --- | --- |
| `get_captcha()` | GET `/captcha/image`，返回 `{"image": bytes, "token": x-captcha-token}` |
| `login(username, password, *, captcha_token=None, captcha_answer=None)` | 存 `self.token`；失败抛 `QsontAuthError` |
| `whoami()` | `{"login": false}` 或身份信息 |
| `refresh_token()` | 换新 token 并保存；失败抛 `QsontAuthError` |
| `logout()` | 撤销当前 token 并清空本地 token/cookie |

### 笔记 API（`dnfs2`）

| 方法 | 说明 |
| --- | --- |
| `get_notes(pid=0, *, noread=False, page=None, page_size=None)` | 返回节点元数据列表；传分页参数时返回 `{items, total, page, page_size, total_pages}` |
| `iter_children(pid=0, *, page_size=100)` | 自动翻页生成子节点；服务端若忽略分页返回 list 也兼容；始终带 `noread=True` |
| `walk(pid=0, depth=0)` | 深度优先 `(node, depth)`；仅当 `child_count > 0` 递归 |
| `get_note_content(node_id)` | 返回节点原始 `content` 字符串 |
| `add_note(pid, title, content, *, is_public=None, everyone_editable=None)` | 创建子节点（权限为 `None` 时不发送该字段） |
| `update_note(node_id, pid, title, content, *, is_public=_UNSET, everyone_editable=_UNSET)` | 更新；权限标志只在显式传入时发送 |
| `delete_note(node_id)` | 删除无子节点节点（有子节点服务端拒绝） |

### 内容信封与代码助手

`decode_payload(content)` 返回 `(sp_type, payload)`：不是 `{"_sp"...}` 开头 → `(None, content)`；是信封 → `(document["_sp"], document)`；畸形 JSON 或缺 `_sp` 抛 `QsontNotesError`。

`_content_to_bytes(content, name)` 解码规则：

| `_sp` | 落盘字节 |
| --- | --- |
| 无信封 | UTF-8 原文 |
| `code` / `js` | `payload["code"]` 的 UTF-8 |
| `style` | `payload["css"]` 的 UTF-8 |
| `theme` | `json.dumps(payload["vars"], ensure_ascii=False, indent=2)` |
| `file` | `base64.b64decode(payload["data"], validate=True)`，非法抛 `QsontNotesError` |
| 其它 | 原文 UTF-8 |

`encode_code(code)`、`get_code(node_id)`、`add_code`、`update_code` 保持原语义。

### 通用树镜像（与运行时缓存无关）

- `pull_tree(pid, dest, *, overwrite=True)`：有子节点 → 同名目录（`mkdir`），叶子 → 同名文件（`write`，带 `bytes`）；`overwrite=False` 时已存在文件记 `skip`；标题用 `_safe_name` 校验。
- `plan_push(pid, src, *, delete_missing=False)`：纯 dry-run。
- `push_tree(pid, src, *, delete_missing=False)`：本地目录 → 组节点，本地 UTF-8 文本文件 → code 叶子节点；动作含 `add-group`/`add`/`update`/`noop`/`conflict`/`skip`/`delete`/`skip-delete`；写入需要登录 token 与 `Target-Url`。

## 2. 程序只读缓存 `pymybot/source.py`

```python
config = load_dnfs_config(path=None)          # DnfsConfig
source = DnfsSource(config)                   # 只读缓存，无网络/无 refresh/cached_only
layout = source.prepare("robot-name")         # Layout；缓存缺失/不完整抛 SourceError
source.has_complete_cache("robot-name")       # 仅看磁盘快照，不联网
```

- `DnfsSource.prepare` 只校验并返回本地 `$MYBOT_HOME/cache/dnfs/<domain>/<robot>/`；缺失/不完整错误信息包含 `scripts/dnfs_prepare.py --robot <name>` 的刷新提示。
- `Layout` 字段：`structure`、`module_paths`、`scripts_dir`、`world`、`model_root`、`bindings`、`instance_modules`；`resolve_input(value)` 按 `scripts_dir` 解析相对脚本。
- 相关函数/类：`load_dnfs_config`、`discover_config_path`、`default_cache_root`、`cache_base_dir`、`robot_cache_dir`、`FilesystemSource`、`DnfsConfig`、`RobotSpec`、`ScriptSpec`。
- 远端拉取类 `RemoteDnfsSource` 在技能 `scripts/_dnfs_remote.py`；接口与旧下载版类似：`RemoteDnfsSource(config, refresh=False, client=None, cached_only=False).prepare(robot)`，负责指纹、临时目录、安装、离线回退和提示词缓存拉取（由 `dnfs_prepare.py` 调用）。

## 3. 缓存提示词库 `pymybot/prompt_dnfs.py`

```python
lib = DnfsPromptLibrary(node_spec, *, config=None, root=None)
lib = DnfsPromptLibrary.from_payload(node_spec, payload, *, config=None, root=None)
lib.layers / lib.list_layers() / lib.read(layer) / lib.compose(...)
lib.update(layer, content, actor="operator", reason="", expected_hash=None)  # 仅内存
prompt_cache_path(config, node_spec, root=None)  # 本地缓存文件路径
```

- `node_spec`：单个路径/ID 字符串，或列表（按给定顺序组合）；`root` 是机器人根（pid 或标题），与节点列表一起决定缓存键。
- 缓存文件由技能 `scripts/dnfs_prompts.py --pull` 或 `scripts/dnfs_prepare.py` 写入；程序只读。缓存缺失抛 `SecurityError` 并提示运行技能脚本。缓存文件不是有效 JSON/版本/层结构/重复 ID/超 64 KiB/缺 slot 层都会拒绝。
- 层 ID：单节点沿用纯数字（`"10"`）；多节点时为 `"<slot>:<number>"`；编号按整数归一化（`010_core.md` → `"10"`）。
- 组合顺序：`0, 10, operator, 97, 98, 99, guide, project, context, intent, 100`；多节点同名层按节点顺序拼接；自定义编号按数值插入相邻编号之间或最后一个编号层之后、运行时文本层之前。
- **无哈希校验**：安全层 0/100 不再比对内置哈希；`home = None`（无本地 prompt 根目录保护）。
- `update` 权限：`operator -> {10,97,98,99}`、`agent -> {97,98,99}`、`stats -> {99}`；`expected_hash` CAS 冲突检查；**没有 `flush()`，不写回 dnfs 或缓存**。

提示词运行语义与安全边界见 [`agent-tools.md`](agent-tools.md) 与 [`docs/security.md`](../../../docs/security.md#system-prompt-ownership)。
