---
name: amap-lbs
description: 用经纬度调用高德 Web 服务 API 的写法——坐标转换、逆地理编码（坐标转地址）、地理编码、v3/v5 驾车步行骑行公交路径规划、距离测量、IP 定位。写或改调用高德、amap、restapi.amap.com 的结构 SQL、MT 动作或 Amap 驱动前先读；参数拼装、小数位、v3 与 v5 字段差异、infocode 错误码处置、Key 注入都在 references 里。
---

# 高德 LBS 接口接入

> 供 mybot 智能体按需查阅（read_skill）。命令与结构片段供操作者参考执行。

## 先决路径：不要让 Key 进上下文

**绝不**用 `web_fetch`、`http_request` 或任何把完整 URL 交给模型的方式调高德——`key` 在
query 串里，会随 URL 落进会话日志和模型上下文。

正确链路：`Alias` 占位 → 运行时 `--var-env AMAP_KEY` 注入 → 驱动在进程内拼 query →
HAL `http_request` 发出。Key 始终不出驱动边界，回执里也不能带 Key。

## 三条硬边界（决定了写法，先记住）

1. **非回环主机需要 `--allow-hardware`**。`restapi.amap.com` 不是回环，`run` 必须带该开关；
   agent 模式还要 `--allow-execution`。本地联调把 `base` 换成
   `http://127.0.0.1:<port>` 免开关（见 `references/testing.md`）。
2. **path 必须相对、ASCII、无空格，查询串允许**。所以中文一律 percent-encode（UTF-8 按字节
   转 `%XX`，空格写 `%20` 而不是 `+`）。`base` 不能带凭据、query、fragment。
3. **HAL 对 4xx/5xx 也返回 `result="OK"`**。看到 OK 不等于高德成功，驱动必须再判返回体里的
   `status`。这条是接高德最容易错的点，详见 `references/errors.md`。

## 按任务先读参考文件

| 任务 | 先读 |
| --- | --- |
| 查接口路径、必填参数、取值、返回结构 | `references/endpoints.md` |
| 拼 query 串、v3 与 v5 选型与字段差异 | `references/params.md` |
| 判成功、查 infocode、决定重试还是降级 | `references/errors.md` |
| Key 注入、签名、配额与节流、隐私 | `references/security-quota.md` |
| 无 Key 本地验证、回环假服务器、验收清单 | `references/testing.md` |

## 第一期接口（基础 LBS，150,000 次/月）

| 用途 | 路径 | 必填 |
| --- | --- | --- |
| 坐标转换（GPS → 高德） | `/v3/assistant/coordinate/convert` | `key`、`locations` |
| 逆地理编码（坐标 → 地址） | `/v3/geocode/regeo` | `key`、`location` |
| 地理编码（地址 → 坐标） | `/v3/geocode/geo` | `key`、`address` |
| 驾车路径规划 | `/v3/direction/driving` 或 `/v5/direction/driving` | `key`、`origin`、`destination` |
| 步行 / 骑行 | `/v3/direction/walking`、`/v5/direction/bicycling` | 同上 |
| 公交路径规划 | `/v3/direction/transit/integrated` 或 `/v5/…` | 另需 `city` |
| 距离测量 | `/v3/distance` | `key`、`origins`、`destination` |
| IP 定位 | `/v3/ip` | `key` |

**骑行只有 v5，没有 v4**。它的返回体是标准 `status`/`infocode`，不是 `data`/`errcode`。
POI 搜索、输入提示、天气属「基础搜索」与「其它基础服务」，个人认证配额分别只有
5,000/月，第一期限流使用。

## 坐标纪律

- **经度在前、纬度在后**，逗号分隔，**小数点后不超过 6 位**——输出前收敛，别把 `39.9904751234` 发出去。
- 多坐标对用竖线 `|` 分隔。坐标转换最多 40 对，距离测量 `origins` 最多 100 对（公交仅 20）。
- **转换结果的分隔符是分号 `;`**，不是竖线。解析时别搞混。
- GPS 原始坐标必须先转：`coordsys=gps`。**`coordsys` 的默认值是 `autonavi`（不转换）**，
  不显式传就等于什么都没做。高德返回的坐标不要再转一次。

## 结构脚本骨架

```sql
CREATE TABLE HTTP (name String, base String, timeout Number);
INSERT INTO HTTP (name, base, timeout) VALUES ('amap', 'https://restapi.amap.com', 8000);

CREATE TABLE Alias (name String, alias String);
INSERT INTO Alias (name, alias) VALUES ('AMAP_KEY', 'REPLACE_ME');

CREATE TABLE Amap (name String, HTTP String, apikey String);
INSERT INTO Amap (name, HTTP, apikey) VALUES ('amap0', '$amap', '$AMAP_KEY');
```

- `base` 只写 `https://restapi.amap.com`，**不要**把 `/v3` 写进 base——base path 不参与
  per-request 校验，写进去会让后面拼出的 path 看似正确实则重复。
- 列名叫 `apikey` 而不是 `key`：`key` 在 pymybot 的 SQL 里**不是**保留字（保留字只有
  `CREATE/TABLE/STRING/NUMBER/INSERT/INTO/VALUES/SELECT/FROM/WHERE/AND/SHOW/TABLES/
  DELETE/DROP/UPDATE/SET`），写 `key` 也能过解析。改名是为了**不和 `Alias` 里叫 `key`
  的变量撞名**，也避免和动作参数名混在一起读错。真要叫 `key` 记得一起改驱动取值。
- `REPLACE_ME` 只是占位，运行时用 `--var-env AMAP_KEY` 覆盖；`query` 和 `hardware` 不会回显覆盖值。
- 本地联调把 `base` 改成 `http://127.0.0.1:<port>`，其余不动。

## 动作片段（可直接改写）

逆地理：先转坐标再查地址，两步串起来。

```mt
@Action
amap0.regeo amap0.lat amap0.lon;
$("116.481499,39.990475") $lat=lat $lon=lon;
@
```

横线列 `-` 继承上一拍，所以循环里只换坐标时就只写坐标格。捕获值从**下一行**起可见。

路径规划：v3 与 v5 的 `strategy` 取值不通用，换了版本要一起改。

```mt
@Action
amap0.route amap0.path amap0.strategy amap0.v5;
$("116.481028,39.989643") $("116.465302,40.004717") 32 1;
@
```

示例里的 `32` 是 v5 的「App 默认推荐」；v3 对应的是 `10`，写 `32` 会报 `20000`。
`v5=1` 时驱动补 `show_fields=cost`，否则拿不到 `duration`。

`$("...")` 内的空白、`;`、`#` 不分格，所以带空格的文本是安全的；但表达式
`$(...)` 里不能有空白，要写成 `$(a+b)` 而不是 `$(a + b)`。

## 判成功：两层，缺一不可

```
HTTP status  →  传输层（HAL 已给，4xx/5xx 也是 OK）
     ↓
status == "1"  →  业务层（高德给）
     ↓
infocode 存在时 == "10000"  →  细分层（v3 部分接口不返回该字段）
```

**不能只判 `infocode`**：v3 的坐标转换、驾车、步行返回体里没有这个字段，只判它会全判成失败。
**也不能只判 `status`**：`status="1"` 时 `count` 仍可能是 `0`，代表「查到了但没结果」，
这不是错误，别重试。

## 必须会认的几个 infocode

| infocode | 含义 | 处置 |
| --- | --- | --- |
| `10000` | OK | 成功 |
| `10001` | Key 无效或过期 | err，**不重试** |
| `10002` | 无权限 / **路径拼写错误** | err，先查 path 有没有拼成 `vv3` |
| `10003` | 日访问量超限 | err + 降级到缓存，**不重试** |
| `10004` | 1 分钟访问超限 | 退避后**重试一次**，仍失败则 err |
| `10005` | IP 白名单 | err，提示运维改白名单 |
| `10009` | Key 与平台不符 | err，换成「Web 服务」类型 Key |
| `20001` | 缺必填参数 | err，属拼装 bug |
| `20000` | 参数值非法 | err，与 20001 分开报 |
| `20803` | 起终点距离过长 | err，步行 100 km / 骑行 500 km 上限 |
| `40000` | 配额耗尽 | err + 降级，**不重试** |

完整表与重试矩阵见 `references/errors.md`。

## 回执裁剪

HAL 的响应体上限是 4 MiB，但**不要让整包 JSON 进回执**——agent 读回执，回执越胖越容易读错。
按接口只留用得上的字段：逆地理取 `formatted_address`、`district`、`township`、`adcode`；
路径规划取 `distance`、`duration`、`steps` 概要；POI 取 `name`、`location`。

v5 正好提供了官方裁剪手段：`show_fields` 不传时只返回基础信息类字段，比自己在驱动里删更省事。

## 节流与配额

- 同一坐标的逆地理结果做本地缓存（TTL 几分钟），**不要每一拍都打接口**。
- 个人认证：基础 LBS 150,000/月够用，基础搜索只有 **5,000/月**，周边搜索要省着用。
- 超量按 30 元/万次计费。
- 单个 IP 无白名单时 `10010`（IP 访问超限）**封停后无法自动恢复**，只能提工单。

## 不要做的事

- 不要把 Key 写进 SQL 明文、仓库、日志或回执。
- 不要用 JS / Android / iOS 类型的 Key 调 Web 服务（报 `10009`）。
- 不要伪造 `0,0` 坐标或上一次的旧结果来「兜底」——宁可 `err`。
- 不要把位置转发给高德以外的第三方；经纬度本身就是敏感数据，分享日志前先脱敏。
- 不要在 `destroy` 路径上做网络 I/O。

## 兜底：以官方文档为准

references 按 2026-12 官方文档整理，高德会调整接口和配额。字段语义存疑时查
[lbs.amap.com](https://lbs.amap.com/api/webservice/summary) 对应页；pymybot 侧的
HAL 行为以 `pymybot/hal.py` 与 `pymybot/runtime.py` 为准。
