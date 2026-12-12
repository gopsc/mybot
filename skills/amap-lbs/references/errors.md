# 两层状态判定与 infocode 处置

Source: 摘要自高德开放平台「错误码说明」页（`lbs.amap.com/api/webservice/guide/tools/info`，
2026-12 核对）与各接口返回参数章节；HAL 侧 `result` 语义来自 `pymybot/hal.py` 的
`_http_result`（4xx/5xx 也返回 `result="OK"`）。

## 1. 必须判两层

HAL 的 `http_request` 把任何收到的 HTTP 响应都算成功：

```python
# hal.py:823-833 —— 4xx/5xx（乃至 3xx，因为重定向被拒）都走 _http_result
except urllib.error.HTTPError as error:
    with error:
        return self._http_result(error.code, ...)
```

`_http_result` 返回 `{"result": "OK", "status": <int>, "body": ..., "headers": ...}`。
所以：

| 现象 | 含义 |
| --- | --- |
| `result="ERR"` | **传输层**失败：连不上、DNS 失败、超时、取消 |
| `result="OK"`, `status=200`, `body.info="OK"` | 真正成功 |
| `result="OK"`, `status=200`, `body.status="0"` | HTTP 通了，**高德拒绝了请求** |
| `result="OK"`, `status=429` 或 `5xx` | HTTP 层就失败了，body 可能不是 JSON |

驱动必须依次判：`result` → `status`（HTTP）→ `body.status`（业务）→ `body.infocode`。

```python
import json

def judge(resp):
    """把 HAL 回执折成 (ok: bool, infocode: str, info: str)。"""
    if not isinstance(resp, dict) or resp.get("result") != "OK":
        return False, "", "transport: " + str(resp.get("message", "http request failed"))
    try:
        body = json.loads(resp["body"])
    except (ValueError, TypeError):
        return False, "", "HTTP %s: not JSON" % resp.get("status")
    if not isinstance(body, dict):
        return False, "", "HTTP %s: unexpected body" % resp.get("status")
    if str(body.get("status")) != "1":
        return False, str(body.get("infocode") or ""), str(body.get("info") or "")
    code = str(body.get("infocode") or "")
    if code and code != "10000":
        return False, code, str(body.get("info") or "")
    return True, code or "10000", str(body.get("info") or "OK")
```

四步缺一不可：

- 只判 `result` → `status="0"` 全当成功，回执里塞进去一个空地址。
- 只判 HTTP `status` → 高德用 200 返回业务错误，照样错。
- 只判 `body.status` → 漏掉 `infocode` 细分（`status="1"` 但 `infocode` 非 `10000` 的情况少见但存在）。
- 只判 `infocode` → **v3 的坐标转换、驾车、步行根本不返回这个字段**，全部误判为失败。

## 2. 完整 infocode 表

`status="0"` 时 `info` 是原因文本，`infocode` 是机器码。下表按处置分组。

### 配置类：改配置，不要改代码

| infocode | info | 含义 | 处置 |
| --- | --- | --- | --- |
| `10001` | INVALID_USER_KEY | Key 不正确或过期 | err，**不重试**；查 Key 有效期 |
| `10002` | SERVICE_NOT_AVAILABLE | 无该服务权限，或**路径拼写错误** | err；先查 path 有没有写成 `vv3`、大小写、多斜杠 |
| `10005` | INVALID_USER_IP | 服务器出口 IP 不在白名单 | err，运维改白名单 |
| `10006` | INVALID_USER_DOMAIN | 绑定域名无效 | err，控制台重设 |
| `10007` | INVALID_USER_SIGNATURE | 数字签名未通过 | err，查拼接顺序与私钥 |
| `10008` | INVALID_USER_SCODE | MD5 安全码未通过 | 只与 SDK 相关，Web 服务不会出现 |
| `10009` | USERKEY_PLAT_NOMATCH | Key 与绑定平台不符 | err，换成「Web 服务」类型 Key |
| `10012` | INSUFFICIENT_PRIVILEGES | 权限不足，服务被拒 | err；Key 有效但没开该服务，与 `10001` 不同 |
| `10013` | USER_KEY_RECYCLED | Key 被删除 | err，控制台已删该 Key |
| `10026` | INVALID_REQUEST | 账号被封禁 | err，提工单申诉 |
| `10041` | NO_EFFECTIVE_INTERFACE | 接口权限过期 | err，提工单 |

### 限流与配额：降级，谨慎重试

| infocode | info | 含义 | 处置 |
| --- | --- | --- | --- |
| `10003` | DAILY_QUERY_OVER_LIMIT | 日访问量超限 | err + 降级到缓存，**不重试**；次日 0:00 自动解封 |
| `10004` | ACCESS_TOO_FREQUENT | 1 分钟访问超限 | **退避后重试一次**，仍失败则 err；下一分钟自动解封 |
| `10010` | IP_QUERY_OVER_LIMIT | 单 IP 访问超限（无白名单时） | err，**封停后无法自动恢复**，必须提工单 |
| `10014` | QPS_HAS_EXCEEDED_THE_LIMIT | 云图服务 QPS 超限 | 退避 |
| `10015` | GATEWAY_TIMEOUT | 单机 QPS 限流 | 降 QPS 或提工单 |
| `10016` | SERVER_IS_BUSY | 服务器负载过高 | 稍后重试 |
| `10017` | RESOURCE_UNAVAILABLE | 请求的资源不可用 | err |
| `10019` | CQPS_HAS_EXCEEDED_THE_LIMIT | 某服务总 QPS 超限 | 退避 |
| `10020` | CKQPS_HAS_EXCEEDED_THE_LIMIT | 某 Key 对某接口 QPS 超限 | 退避 |
| `10021` | CUQPS_HAS_EXCEEDED_THE_LIMIT | 账号对某接口 QPS 超限 | 退避 |
| `10029` | ABROAD_DAILY_QUERY_OVER_LIMIT | 某 Key QPS 超限（官方文案如此） | 退避 |
| `10044` | USER_DAILY_QUERY_OVER_LIMIT | 账号维度日调用量超限 | err + 降级 |
| `10045` | USER_ABROAD_DAILY_QUERY_OVER_LIMIT | 账号海外服务日调用量超限 | err |

### 参数类：拼装 bug，改代码

| infocode | info | 含义 | 处置 |
| --- | --- | --- | --- |
| `20000` | INVALID_PARAMS | 参数值非法 | err；与 `20001` 分开报，便于定位 |
| `20001` | MISSING_REQUIRED_PARAMS | 缺少必填参数 | err，拼装漏了 |
| `20002` | ILLEGAL_REQUEST | 请求协议非法（如该 GET 却用 POST） | err |
| `20003` | UNKNOWN_ERROR | 其他未知错误 | err |
| `20011` | INSUFFICIENT_ABROAD_PRIVILEGES | 坐标/规划点在海外，无海外权限 | err；逆地理、周边搜索、路径规划都会出 |
| `20012` | ILLEGAL_CONTENT | 查询信息含非法内容 | err，多见于搜索接口的 keywords |

### 路径规划专用：业务无解，不要重试

| infocode | info | 含义 | 处置 |
| --- | --- | --- | --- |
| `20800` | OUT_OF_SERVICE | 规划点不在中国大陆陆地范围内 | err |
| `20801` | NO_ROADS_NEARBY | 起点/终点/途经点附近搜不到路 | err，常见于野外坐标 |
| `20802` | ROUTE_FAIL | 路线计算失败（道路连通关系） | err |
| `20803` | OVER_DIRECTION_RANGE | 起终点距离过长 | err；步行 >100 km、骑行 >500 km 即此 |

### 服务端：唯一值得重试的一类

| infocode | info | 含义 | 处置 |
| --- | --- | --- | --- |
| `300**` | ENGINE_RESPONSE_DATA_ERROR | 服务响应失败 | 先查参数，仍失败则退避重试一次并提工单 |

`30001`、`30002`、`32000`、`32200` 等都归此类。

### 付费配额

| infocode | info | 含义 | 处置 |
| --- | --- | --- | --- |
| `40000` | QUOTA_PLAN_RUN_OUT | 余额耗尽 | err + 降级，**不重试** |
| `40001` | GEOFENCE_MAX_COUNT_REACHED | 围栏个数达上限 | err，与围栏服务相关 |
| `40002` | SERVICE_EXPIRED | 购买服务到期 | err |
| `40003` | ABROAD_QUOTA_PLAN_RUN_OUT | 海外服务余额耗尽 | err |

## 3. 重试决策

只有这几类值得重试，其余重试只会烧配额：

| 类别 | 重试 | 退避 |
| --- | --- | --- |
| `10004` 分钟超限 | 一次 | 至少 60 s（等下一分钟窗口） |
| `10016`、`10015`、`10019`~`10021`、`10029` | 一次 | 指数退避，1 s 起 |
| `300**` | 一次 | 1 s |
| 传输层超时 | 一次（全是幂等 GET） | 0.5 s |
| 其他所有 | **不重试** | — |

上限一条：**任何情况下单次动作最多重试一次**。机器人一拍的时间预算通常不足以做更多，
而且重试对 `10001`/`10009`/`20803` 这类错误完全无效。

## 4. 失败时的返回值

驱动失败用 `err("原因")`（Lua）或 `{"result": "ERR", "message": ...}`（Python）。
建议把 `infocode` 一起带回去，方便 agent 和操作者判断：

```python
return {"result": "ERR", "message": "amap regeo 10001: INVALID_USER_KEY", "infocode": "10001"}
```

**不要把原始响应体整体塞进 `message`**。逆地理开 `extensions=all` 时 body 可能有上百 KB，
进回执会把 agent 的上下文冲掉。截断到几百字符：

```python
note = (body_text or "")[:200]
```

## 5. 不要伪造结果

失败就是失败。以下做法都是错的，且比报错更危险：

- 返回上一次成功的坐标或地址，让上层以为这次也成功了；
- 用 `0,0` 或 `-1` 当占位坐标；
- 把 `count="0"` 当成地址为空字符串返回——应该明确告诉上层「查到了但没有结果」；
- 把 `status="0"` 的 `info` 文本原样当作地址返回。

定位类数据特别经不起伪造：一个假的坐标会让机器人走到完全错误的地方。
无法给出结果时按 `NOT_READY` 语义返回，让上层决定重试还是降级。
