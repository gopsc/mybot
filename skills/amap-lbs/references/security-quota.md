# Key 注入、签名、配额与隐私

Source: 摘要自高德开放平台「数字签名获取和使用方法」FAQ、
「Web 服务 API 流量限制」页与「服务升级」配额页（`lbs.amap.com`，2026-12 核对）；
注入机制见 [`structure-sql.md`](../../pymybot-scripting/references/structure-sql.md) 第 6 节，
开关语义见 [`security.md`](../../../docs/security.md)。

## 1. Key 只走一个入口

| 做法 | 评价 |
| --- | --- |
| `Alias` 占位 + `--var-env AMAP_KEY` 运行时注入 | **推荐**。Key 不进 SQL 明文、不进仓库 |
| 直接写进 SQL 的 `apikey` 列 | 不推荐。SQL 是版本控制对象 |
| 环境变量在驱动里 `os.getenv` | 不推荐。隐式读取，审计时看不见来源 |
| 放进 `base` 的 query | **禁止**。HAL 会直接拒绝（`HTTP base must not embed … query`） |
| 放进请求头 | 不推荐。header 值必须 ASCII（`hal.py:807`），且 `sig` 不覆盖 header |
| 给 `web_fetch` / 模型拼 URL | **禁止**。Key 进模型上下文与会话日志 |

推荐写法：

```sql
CREATE TABLE Alias (name String, alias String);
INSERT INTO Alias (name, alias) VALUES ('AMAP_KEY', 'REPLACE_ME');

CREATE TABLE Amap (name String, HTTP String, apikey String, sig String);
INSERT INTO Amap (name, HTTP, apikey, sig) VALUES ('amap0', '$amap', '$AMAP_KEY', '-');
```

```sh
python -m pymybot run --allow-hardware --robot robots/gps.sql \
  --input scripts/whereami.mt --var-env AMAP_KEY
```

`--var-env AMAP_KEY`（不带值）从环境变量 `AMAP_KEY` 读，**激活前**覆盖 Alias 行，
所以 `build()` 里就能拿到注入值。`query` 与 `hardware` 回执**不会回显覆盖后的值**——
这是可以放心贴日志的原因。

`REPLACE_ME` 这个名字要显眼：万一漏了注入，请求会带 `REPLACE_ME` 去调，
拿回 `10001`，比一个看起来像真 Key 的假值更容易诊断。

## 2. 数字签名（可选，开了就必填）

开启签名后，每个请求都要带 `sig`，否则报 `10007`。算法：

```
1. 取本次请求的【全部】参数（含 key），不含 sig 自身
2. 按参数名 ASCII 升序排序
3. 拼成 k1=v1&k2=v2&...&kn=vn（值用原始值，不再次 URL 编码）
4. 末尾直接追加私钥（无分隔符）：上一步结果 + 私钥
5. 对整个字符串做 MD5（UTF-8 编码）
6. 取小写十六进制（32 位）
```

```python
import hashlib

def sign(params, private_key):
    """params: dict，不要包含 sig。返回小写十六进制 MD5。"""
    joined = "&".join(f"{k}={params[k]}" for k in sorted(params))
    return hashlib.md5((joined + private_key).encode("utf-8")).hexdigest()
```

四处最容易错：

- 第 3 步**用原始值**，不是 URL 编码后的值。先编码再签名会得到完全不同的结果。
- 排序是**参数名的 ASCII 升序**，不是参数值的顺序，也不是插入顺序。
- 私钥**直接拼在末尾**，不加热任何 `&` 或 `key=` 前缀。
- 输出是**小写**十六进制。

参数名或值含特殊字符（`&`、`=`、中文）时的边界处理，官方 FAQ 有单独说明，
实现时照抄而不是自己推。开启签名前先在本地用固定参数验一次签名结果。

**第一期建议不开签名**。改用「Key + IP 白名单」少一个要保管的秘密；白名单配错报
`10005`，比签名配错报 `10007` 更容易排查。

## 3. 配额（2025-05-20 起生效）

月配额，分三档：

| 服务组 | 个人认证 | 企业认证 | 企业 + 技术服务许可 |
| --- | --- | --- | --- |
| 基础 LBS（路径/距离/编码/转换/行政区/IP/静态图） | 150,000 | 3,000,000 | 9,000,000 |
| 基础地图定位（JS 图面初始化 / 在线定位） | 1,500,000 | 30,000,000 | 90,000,000 |
| 基础搜索（关键字/周边/多边形/详情/输入提示） | **5,000** | 50,000 | 500,000 |
| 天气查询 | **5,000** | 5,000 | 9,000,000 |
| 智能硬件定位 | 0 | 5,000 | 9,000,000 |

- 超量按 **30 元每万次** 计费；基础 LBS 与地图定位有量级折扣（30W 起八折等），
  **基础搜索与其它基础服务不享受折扣**。
- 配额在 API、JS、Android、iOS、微信小程序间共享。
- 非商业用途的个人/企业认证开发者享有 1 年免费月配额（自认证日起算）。

对机器人场景最要紧的一条：**基础搜索只有 5,000 次/月，折合每天约 166 次**。
周边搜索、输入提示都属于它，用起来要像用稀缺资源一样。

官方流量页正文已空，**具体 QPS 数值没有公开**，以控制台为准。别假设一个 QPS 上限去压测。

## 4. 节流策略

- **坐标转换永久缓存**。它是纯数学换算，同一原始坐标永远得到同一结果，没有缓存的理由。
- **逆地理 5~10 分钟 TTL**，键用 5 位小数（约 1 米）聚合。
- **路径规划 1~3 分钟 TTL**，受实时路况影响；只要静态里程时改用
  `/v3/distance?type=0`（直线距离，无路况）。
- **不要每一拍都打接口**。Daemon 采样节拍可能是 50 ms，逆地理一分钟打一次都算频繁。
- 缓存键要包含接口和关键参数，别让 `regeo` 和 `geo` 的结果互相覆盖。
- **不缓存失败**，尤其 `10004`——会把一次瞬时失败放大成持续失败。

## 5. 隐私与合规

位置是敏感数据，在 mybot 里它还会流动到三个额外地方：

| 流向 | 风险 | 对策 |
| --- | --- | --- |
| `session_log` 会话日志 | 经纬度、地址被持久化 | 驱动回执不带 Key；分享日志前先脱敏坐标 |
| agent 上下文 | 回执进模型，可能被转述出去 | 回执只留必要字段（见下） |
| 截图 / GUI 显示 | 地址与坐标可见 | 对外分享前模糊处理 |
| 第三方 | 位置被转发给高德以外的服务 | **不要**转发；高德已是唯一外部接收方 |

回执最小化，按接口定字段白名单：

| 接口 | 回执保留 |
| --- | --- |
| 坐标转换 | `lon`、`lat`（转换后） |
| 逆地理 | `formatted_address`、`district`、`township`、`adcode` |
| 地理编码 | `location`、`level` |
| 路径规划 | `distance`、`duration`、`steps` 概要（条数 + 首末指示），不带完整 `polyline` |
| 距离测量 | `distance`、`duration` |

`polyline` 尤其要裁：一条 20 km 的路线坐标串轻松几万字符，进回执毫无用处还挤占上下文。

## 6. 开关语义（待拍板项）

现在 `--allow-hardware` **同时**管物理总线、非回环网络和宿主命令执行
（`runtime.py:159-179`）。接高德意味着「允许联网」等价于「允许碰硬件」。

一期按现状不拆开关，但要在 `docs/security.md` 里写明这个耦合，
避免有人以为「只放开了网络」。要不要拆出独立的 `--allow-network` 是框架层决策，
涉及 `_hal_values` 与 CLI 参数，不在驱动层解决。

## 7. Key 类型别搞错

必须是**「Web 服务」**类型的 Key。用 JS、Android、iOS 的 Key 调 Web 服务会报 `10009`；
这不是权限问题，是平台绑定问题，改配置不解决，只能换 Key。

同一账号下可以建多个 Key，建议按用途分开：调试一个、生产一个。
调试 Key 的配额耗尽不影响生产，`query`/`hardware` 也不会把哪个 Key 用到超限搞混。
