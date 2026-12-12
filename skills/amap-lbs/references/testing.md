# 无 Key 验证与验收

Source: 回环假服务器模式来自 `tests/test_qsont.py`（进程内 fake iot-server，免
`--allow-hardware`）；开关与夹具约定见 [`workflow-errors.md`](../../pymybot-scripting/references/workflow-errors.md)
与 [`testing.md`](../../../docs/testing.md)。

## 1. 为什么能免 Key 免开关

高德驱动是 HTTP 驱动，天然没有 virtbus 虚拟模型。它的「无硬件」路径就是**本地回环假服务器**：

- `base` 指向 `http://127.0.0.1:<port>` → `runtime.py` 的 `_loopback_addresses` 认定回环，
  **不需要 `--allow-hardware`**；
- 假服务器返回手工构造的高德 JSON，驱动与判错逻辑照常跑真实代码路径；
- Key 用任意假值（假服务器不校验），真实 Key 一次都不消耗。

这比「关掉开关、跳过网络」强得多：HAL 的 4xx/5xx 语义、path 的 ASCII 校验、超时处理
全部真实执行。

## 2. 假服务器骨架

进程内起，ephemeral 端口，线程随 fixture 退出：

```python
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

class FakeAmap:
    """按 path 分派，返回 (status, payload)。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []          # (path, query) 便于断言拼装是否正确
        self.responder = None       # 可选：强制改某次响应，用于造错误场景

    def handle(self, path, query):
        with self.lock:
            self.requests.append((path, query))
            if self.responder is not None:
                forced = self.responder(path, query)
                if forced is not None:
                    return forced
            if path == "/v3/assistant/coordinate/convert":
                return 200, {"status": "1", "info": "OK",
                             "locations": "116.482345,39.991234"}
            if path == "/v3/geocode/regeo":
                return 200, {"status": "1", "info": "OK", "infocode": "10000",
                             "regeocode": {"formatted_address": "北京市朝阳区阜通东大街6号",
                                           "addressComponent": {"province": "北京市",
                                                                "city": [],          # 直辖市为空数组
                                                                "district": "朝阳区",
                                                                "adcode": "110105"}}}
            return 200, {"status": "0", "info": "INVALID_REQUEST", "infocode": "20003"}


def fake_server(api):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = urlsplit(self.path)
            status, payload = api.handle(parts.path, parse_qs(parts.query))
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01},
                     daemon=True).start()
    return server
```

结构 SQL 里把 `base` 换成 `http://127.0.0.1:<server.server_port>`，其余不动。

**断言要看 `api.requests`**：请求确实带上了 `coordsys=gps`、坐标是 6 位小数、
中文被 percent-encode、`key` 出现在 query 里——这些只有检查服务端收到的内容才能确认。

## 3. 必须覆盖的四个场景

只测「成功」不够，高德的坑全在错误路径上：

| 场景 | 构造方式 | 断言 |
| --- | --- | --- |
| 成功 | 正常响应 | 回执 `result="OK"`，地址/坐标字段正确 |
| **业务失败但 HTTP 200** | `{"status":"0","info":"INVALID_USER_KEY","infocode":"10001"}` | 驱动返回 `ERR`，`infocode="10001"`，**且没有重试**（`len(api.requests)` 对比） |
| **HTTP 429 非 JSON** | 返回 `429` + 纯文本 body | 驱动 `ERR` 且 message 里有 `HTTP 429`，不抛异常穿透 |
| **直辖市 city 为空数组** | `"city": []` | 驱动不把它当字符串拼接，字段为空或省略 |

第三个尤其重要：HAL 对 429 也返回 `result="OK"`，`body` 是纯文本，
直接 `json.loads` 会抛异常。**判错逻辑必须先 catch JSON 解析失败**。

## 4. 真实 Key 冒烟

本地验完之后，真实环境只做三条，别多跑（每次都在烧配额）：

```sh
# 1. 坐标转换：status=1、infocode=10000（或该接口无 infocode 时 status=1）
python -m pymybot run --allow-hardware --robot robots/amap.sql \
  --input scripts/amap_convert.mt --var-env AMAP_KEY

# 2. 坐标转换 + 逆地理串联：回执含 formatted_address
# 3. 故意用错 Key：应拿到 10001，且不重试
python -m pymybot run --allow-hardware --robot robots/amap.sql \
  --input scripts/amap_regeo.mt --var AMAP_KEY=wrong
```

第 3 条是必做的：它同时验证了「错误码被正确解析」和「不会盲目重试」。
用错 Key 的成本只是一次失败的请求，不消耗成功配额。

## 5. 验收清单

| 检查项 | 命令 | 通过标准 |
| --- | --- | --- |
| 结构静态检查 | `python -m pymybot check --robot robots/amap.sql --input scripts/amap.mt` | 不激活驱动，无报错 |
| 回环端到端 | `python -m pymybot run --robot robots/amap_loopback.sql --input scripts/amap.mt` | `result="OK"`，无 `--allow-hardware` |
| 回环错误路径 | 同上，`responder` 强制 10001 | `ERR` + `infocode="10001"`，请求数不变 |
| 真实 Key 冒烟 | 见上节 | `status="1"`；错 Key 得 `10001` |
| 全量回归 | `python -m pytest -q` | 全绿 |
| skill 同步 | `python -I tools/check_docs_skill_sync.py` | `ok` |
| 窄门禁 lint | `python -m ruff check pymybot tests tools` | 无新增问题 |

## 6. 结构文件命名

回环结构与真机结构**必须分开命名**，别用同一个文件改 base：

```
robots/amap_loopback.sql   ← base=http://127.0.0.1:<port>，可进 CI
robots/gps.sql             ← base=https://restapi.amap.com，需 --allow-hardware
```

理由和 `proto='virt'` 与真机分开一样：一个虚拟结果绝不能看起来像真实测量。
如果只有一份 SQL 靠改注释切换，迟早有人把回环结构拿去跑真机，或者反过来——

后者更糟：真机结构指向回环端口时连接会被拒，但如果端口刚好有别的服务在听，
就会得到一份**看起来正常但完全错误**的地址。

## 7. 进 pytest 的门槛

想把高德驱动纳入回归，需要：

- 假服务器代码放进 `tests/`，**不要**指望 CI 访问外网；
- 每个错误码至少一条用例，构造响应体而不是 mock 驱动内部函数；
- 断言 `api.requests` 的实际内容，而不只是最终回执——回执对了但请求拼错了同样危险。

不需要 virt 夹具（`.sql` + `.mt` 成对那套是给 Lua virtbus 驱动用的），
高德驱动的测试形态更接近 `tests/test_qsont.py`。
