# 参数拼装与 percent-encode

Source: 摘要自高德开放平台 Web 服务 API 各接口的「请求参数」章节（`lbs.amap.com/api/webservice/`，
2026-12 核对）；path 与 header 的 ASCII 约束来自 `pymybot/hal.py` 的 `_http_request`，
非回环门控来自 `pymybot/runtime.py` 的 `_hal_values`。

## 1. 为什么必须自己 percent-encode

HAL 的 `http_request` 要求 `path` 满足：

- `path.isascii()` 为真，且不含控制字符与空格（`hal.py:793`）；
- 必须相对（不能有 scheme 或 `//` 开头），可以带查询串；
- header 名和值**也必须是纯 ASCII**（`hal.py:807`）。

结论有两条，都会踩：

1. **中文只能 percent-encode**。高德的 `address`、`keywords`、`city`、`poi type` 都可能带中文。
2. **不能靠自定义请求头传 Key**。header 值必须 ASCII，Key 虽然是 ASCII 但塞进 header
   语义也不对，且 `sig` 计算不含 header。Key 一律走 query 串。

HAL 不做任何编码，也不做 URL 规范化——传什么发什么。所以拼串的责任在驱动。

## 2. 编码规则

- 按 **UTF-8 字节**转 `%XX`，大写十六进制。
- **空格写 `%20`，不要写 `+`**。高德文档没声明 `+` 等价于空格，别赌。
- 不要编码这些保留字符：`,`（坐标分隔）、`|`（多值分隔）、`;`（途经点/转换结果分隔）。
  但如果它们出现在 `address` 这类自由文本里，就必须编码。
- 不要重复编码。先判断来源是否已经编码过，否则 `%E5%8C%97` 会变成 `%25E5%258C%25B1`。

Python 侧：

```python
from urllib.parse import quote

def q(value):
    """Query 值编码：保留坐标分隔符，空格用 %20。"""
    return quote(str(value), safe=",|;:/-._~")

# 地址这类自由文本，逗号也要编码
quote("北京市朝阳区阜通东大街6号", safe="")
```

`quote()` 缺省的 `safe="/"` 会把斜杠留下，拼 query 时容易出意外，显式写 `safe=` 更稳。

## 3. 拼装顺序

固定顺序拼，便于复现和排查：`key` 放最后，业务参数在前。

```python
def regeo_path(key, location, extensions="base"):
    return ("/v3/geocode/regeo?location=" + q(location)
            + "&extensions=" + extensions
            + "&key=" + q(key))
```

顺序对**不使用 `sig`** 的请求没有语义影响，但保持固定能让你在对比日志时一眼看出差异。
用 `sig` 时顺序必须严格按参数名升序（见 `security-quota.md`）。

## 4. 坐标格式化

高德要求小数点后不超过 6 位。超了不是报错，而是可能被截断或结果漂移，所以**输出前收敛**：

```python
def coord(lon, lat):
    """经度在前，纬度在后，各保留 6 位，去尾零。"""
    return f"{lon:.6f},{lat:.6f}"
```

- 顺序是**经度在前**。写反了高德不一定报错——可能返回海里的某个点。这是最隐蔽的错。
- 用 `:.6f` 而不是 `round()`：`round` 会把 `116.4814995` 变成 `116.4815` 少几位，
  视觉上没问题但语义不精确；`:.6f` 给出稳定的定长表示。
- `-0.000000` 这种表示合法但难看，必要时 `+ 0.0` 归一。

多个坐标对：

- 坐标转换 `locations`：`|` 分隔，**最多 40 对**。
- 距离测量 `origins`：`|` 分隔，**最多 100 对**（公交场景 20）。
- 驾车 `origin`：最多 3 对（`|` 分隔），每对相距 >2 m，用于判车头方向。
- 驾车 `waypoints`：`;` 分隔，最多 16 个。
- 驾车 `avoidpolygons`：顶点用 `;`、区域用 `|`，最多 32 个区域。

**转换结果用 `;` 分隔**，这是方向相反的陷阱：请求 `|`、响应 `;`。

## 5. 数值参数的坑

来自 `hal.py` 的三条硬约束，写驱动时都会撞：

| 参数 | 合法范围 | 越界行为 |
| --- | --- | --- |
| HTTP `timeout` | 1..60000 ms | 报错。高德偶发慢响应，8000 起步，别低于 3000 |
| 响应体 | ≤ 4 MiB | 超限抛 `ValueError: HTTP response exceeds the size ceiling` |
| header 条数 | ≤ 16 | 报错。别为了「规范化」塞一堆头 |

`request body` 也限 4 MiB，但高德全是 GET，用不上。

**超时不是失败**。HAL 里 `TimeoutError` 会转成 `IOError`，驱动看到的是一次失败调用，
但请求可能已经在服务端执行了——所以超时后**不要盲目重试写操作**。高德接口全是只读 GET，
重试是安全的，只是会消耗配额。

## 6. strategy 与版本

v3 和 v5 的 `strategy` 取值**不通用**，别互抄：

| 意图 | v3 | v5 |
| --- | --- | --- |
| App 默认（推荐） | `10` | `32` |
| 只要一条、速度优先 | `0` | `0` |
| 躲避拥堵 | `4` 或 `12` | `33` |
| 不走高速 | `13` | `35` |
| 高速优先 | `19` | `34` |
| 少收费 | `14` | `36` |
| 大路优先 | 无 | `37` |

v3 的 `0`~`9` 只回一条，`10`~`20` 回多条（`5` 是例外，可能回 1~3 条）。
v5 只有 `0`/`1`/`2` 是单条，其余都多方案。

**v5 不传 `show_fields` 就没有 `duration`**。`route.paths[].distance` 有，
但耗时在 `cost` 类里。只要耗时就写 `show_fields=cost`；要路况加 `tmcs`；
要导航动作加 `navi`；多类用逗号分隔 `show_fields=cost,navi`。

## 7. 从 GPS 到地址的完整串联

```
串口 NMEA（$GPRMC / $GPGGA）
  → 解析出 lat/lon（原始坐标，小数收敛到 6 位）
  → /v3/assistant/coordinate/convert?coordsys=gps   ← 必须显式传
  → 得到高德坐标
  → /v3/geocode/regeo?location=<高德坐标>
  → formatted_address
```

三处容易漏：

1. 解析 NMEA 时纬度是 `DDMM.MMMM`、经度是 `DDDMM.MMMM`，**要除以 60 再拼整数部分**，
   不是直接当度用。
2. `$GPRMC` 的定位状态位（第 3 字段 `A`/`V`）为 `V` 时坐标无效，此时应报
   `NOT_READY`，**不要伪造一个 0,0**。
3. 转换接口返回的是 `;` 分隔串，单个点解析时先按 `;` 取第一段。

## 8. 缓存能省下的钱

同一坐标的逆地理结果在几分钟内几乎不变，缓存是必要的：

- 缓存键：`round(lon, 5) + "," + round(lat, 5)`（约 1 米精度，足够聚合附近的重复请求）。
- TTL：逆地理 5~10 分钟；路径规划 1~3 分钟（受路况影响）；坐标转换**永久**
  （纯数学换算，没有时效性）。
- 不要缓存失败结果，尤其 `10004`（1 分钟超限）——缓存它等于把一次失败放大成长期失败。

配额与计费细节见 `security-quota.md`。
