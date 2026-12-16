# dnfs Python 客户端、拉取与提示词 API

Source: 实现与准确语义以 `pymybot/qsont_notes.py`、`pymybot/source.py`、`pymybot/prompt_dnfs.py` 为准；测试覆盖见 `tests/test_qsont_notes.py`、`tests/test_dnfs_source.py`、`tests/test_prompt_dnfs.py`；文档摘要见 [`docs/cli.md`](../../../docs/cli.md#dnfs-content-source)。

## 1. `pymybot/qsont_notes.py`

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

- 只依赖标准库；默认 opener 绕过系统代理（`ProxyHandler({})`）且**拒绝跟随重定向**（3xx 作为错误返回，`QsontApiError.status == 307/...`）。
- 请求 JSON 体上限 `MAX_REQUEST_BYTES = 10 MiB`；响应读取上限 `MAX_RESPONSE_BYTES = 32 MiB`，raw 读取（如验证码）同样受限；超限抛错而不是截断。
- 自动吸收响应 `Set-Cookie: q4_token=...`，后续请求带 `Cookie: q4_token=...`；有 token 时带 `Authorization: Bearer <token>`。
- 写请求（`add_note`/`update_note`/`delete_note`）强制 `auth=True, target=True`，加 `Target-Url` 头；`_write` 把 `{"success": false}` 转成 `QsontApiError(200, ...)`。

### 认证 API（`ca`）

| 方法 | 说明 |
| --- | --- |
| `get_captcha()` | GET `/captcha/image`，返回 `{"image": bytes, "token": x-captcha-token}` |
| `login(username, password, *, captcha_token=None, captcha_answer=None)` | 存 `self.token`；失败抛 `QsontAuthError` |
| `whoami()` | `{"login": false}` 或身份信息 |
| `refresh_token()` | 换新 token 并保存；失败抛 `QsontAuthError` |
| `logout()` | 撤销当前 token 并清空本地 token/cookie（无论服务端是否成功） |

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

`decode_payload(content)` 返回 `(sp_type, payload)`：

- 不是 `{"_sp"...}` 开头 → `(None, content)`，即普通 Markdown/文本。
- 是信封 → `(document["_sp"], document)`；畸形 JSON 或缺 `_sp` 抛 `QsontNotesError`。
- `_content_to_bytes(content, name)` 的解码规则：

| `_sp` | 落盘字节 |
| --- | --- |
| 无信封 | UTF-8 原文 |
| `code` / `js` | `payload["code"]` 的 UTF-8 |
| `style` | `payload["css"]` 的 UTF-8 |
| `theme` | `json.dumps(payload["vars"], ensure_ascii=False, indent=2)` |
| `file` | `base64.b64decode(payload["data"], validate=True)`，非法抛 `QsontNotesError` |
| 其它 | 原文 UTF-8 |

- `encode_code(code)` 生成 `{"_sp": "code", "code": ...}`；`get_code(node_id)` 仅接受 code 节点；`add_code` / `update_code` 是带 code 信封的快捷方法。

### 通用树镜像（与运行时缓存无关）

- `pull_tree(pid, dest, *, overwrite=True) -> list[dict]`：
  - 把 `pid` 下子树镜像到本地目录；有子节点 → 同名目录（记录 `mkdir`），叶子 → 同名文件（`write`，带 `bytes`）；`overwrite=False` 时已存在文件记 `skip`。
  - 节点标题用 `_safe_name` 校验：非空、不是 `.`/`..`、不含 `< > : " / \ | ? *` 或控制字符、不以点/空格结尾。
  - 适合整棵文档树备份/镜像；**运行时机器人内容加载用 `DnfsSource`，不是 `pull_tree`**。
- `plan_push(pid, src, *, delete_missing=False) -> list[dict]`：纯 dry-run 不修改服务端。
- `push_tree(pid, src, *, delete_missing=False) -> list[dict]`：
  - 本地目录 → 组节点（不存在则 `_create_group` 创建并回查 id）；本地 UTF-8 文本文件 → code 叶子节点（`encode_code`）。
  - 动作：`add-group`、`add`、`update`（用 `_payload_differs` 比较 code 字段）、`noop`、`conflict`（远端文件↔本地目录互冲突时不覆盖）、`skip`（非 UTF-8 或不可读）、`delete` / `skip-delete`（远端有子节点不删）。
  - 写入需要 `login` 后的 token 与可用 `Target-Url` 中继。

## 2. `pymybot/source.py`

```python
config = load_dnfs_config(path=None)          # DnfsConfig
source = DnfsSource(config, refresh=False, client=None, cached_only=False)
layout = source.prepare("robot-name")         # Layout；出错抛 SourceError
source.has_complete_cache("robot-name")       # 仅看磁盘快照，不联网
```

`Layout` 字段：

- `structure: Path`
- `module_paths: tuple[Path, ...]`（缓存 `modules/` 目录存在时）
- `scripts_dir: Path`
- `world: Path | None`、`model_root: Path | None`
- `bindings: Path | None`
- `instance_modules: dict[instance_id, {相对路径: Path}]`
- `resolve_input(value)`: 绝对路径且存在直接返回；否则按 `scripts_dir/value` 查找，找不到抛 `SourceError("action script not found in dnfs scripts: ...")`。

相关函数/类：

- `load_dnfs_config(path=None)`、`discover_config_path()`、`default_config_path()`、`default_cache_root()`。
- `FilesystemSource(structure, module_paths=None, scripts_dir=None, world=None, bindings=None)`：保持本地文件语义的源。
- `DnfsConfig(base_url, target_url, username, cache_root, robots)`、`RobotSpec`、`ScriptSpec`。
- 缓存目录名对域名和机器人名做字符白名单清洗（非字母数字 `._-` 替换为 `_`）。

缓存内部机制见 [`config-cache.md`](config-cache.md)。

## 3. `pymybot/prompt_dnfs.py`

```python
lib = DnfsPromptLibrary(node_spec, config=None, client=None, root=None)
lib.layers / lib.list_layers() / lib.read(layer) / lib.compose(...)
lib.update(layer, content, actor="operator", reason="", expected_hash=None)
lib.flush() -> list[dict]   # 干净退出时回写变更层；从不抛异常
```

- `node_spec`：单个路径/ID 字符串，或列表（按给定顺序组合）；路径支持 `/` 或 `->` 分段，解析时先试机器人 `root`（若传入），再回退 pid 0；纯数字直接当 node id。
- 加载：读取每个节点直接子节点，标题匹配 `^\s*(\d{1,6})` 的进入层，编号按整数归一化（`010_core.md` → `"10"`）；未编号子节点被忽略；每个节点至少要有一层，否则 `SecurityError`。
- 内容只接受普通文本或 `code` 信封，其它 `sp_type` 拒绝；单层 UTF-8 字节数上限 `MAX_LAYER_BYTES = 64 * 1024`。
- 层 ID：单节点沿用纯数字（`"10"`）；多节点时为 `"<slot>:<number>"`（slot 从 0 开始，slot 0 不加前缀）。同 slot 重复层号抛 `SecurityError("duplicate prompt layer id ...")`。
- 组合顺序：`_ORDER = ("0", "10", "operator", "97", "98", "99", "guide", "project", "context", "intent", "100")`；多节点同名层按节点顺序拼接；节点自定义编号按数值插入相邻编号之间或最后一个编号层之后、运行时文本层之前；总长受 `MAX_PROMPT_TOTAL` 限制。
- **无哈希校验**：远端树被当作操作者自己的内容，安全层 0/100 不再比对内置哈希；不设本地 prompt 目录（`home = None`）。
- 内存 `update`：权限表 `operator -> {10,97,98,99}`、`agent -> {97,98,99}`、`stats -> {99}`；`0/100` 不可编辑；`expected_hash` 不匹配报冲突；变更仅在内存并记入 `_changed`。
- `flush()`：对每个变更层按原 `sp_type`（plain 或 code）回写 `update_note`；需要 token（有 `[server].username` 时用 `MYBOT_DNFS_PASSWORD` 登录，或注入已登录 client）；失败逐层返回 `{"layer": ..., "ok": False, "error": ...}`，不会抛异常阻断退出。
- 配置/节点路径错误抛 `SecurityError`。

提示词运行语义与安全边界见 [`agent-tools.md`](agent-tools.md) 与 [`docs/security.md`](../../../docs/security.md#system-prompt-ownership)。
