# 接口清单与返回结构

Source: 摘要自高德开放平台 Web 服务 API 官方文档（`lbs.amap.com/api/webservice/`，2026-12 核对）：
坐标转换、地理/逆地理编码、路径规划、路径规划 2.0、距离测量、错误码六页。本文件只留拼装与
解析用得上的字段，权威说明以官方页为准。pymybot 侧的调用方式见
[`driver-lua.md`](../../pymybot-scripting/references/driver-lua.md)（HTTP 总线一节）。

主机固定 `https://restapi.amap.com`，全部 GET，除标注外编码 UTF-8，返回 JSON 或 XML
（`output` 参数，缺省 JSON）。**mybot 只解析 JSON**，不传 `output`。

## 1. 通用返回外壳

v3 基础接口（坐标转换、地理编码、逆地理编码、路径规划）返回：

| 字段 | 含义 |
| --- | --- |
| `status` | `"1"` 成功，`"0"` 失败。**字符串**，不是数字 |
| `info` | 成功时 `"OK"`，失败时是错误原因文本 |
| `infocode` | 细分状态码字符串，`"10000"` 为正确。**v3 部分接口不返回该字段**（见下） |
| `count` | 结果条数。仅地理编码、路径规划有 |

**哪些接口有 `infocode`**：v5 全套（驾车/步行/骑行/电动车/公交）都有；v3 的坐标转换、
驾车、步行**没有**——它们的返回体只有 `status`/`info`/`count`/业务数据。所以成功判定
以 `status == "1"` 为准，`infocode` 存在时才额外校验。

`count == "0"` 且 `status == "1"` 是正常情况（查到了但没有结果），不是错误。

## 2. 坐标转换

`GET /v3/assistant/coordinate/convert`

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `key` | 是 | Web 服务 Key |
| `locations` | 是 | 经度在前，纬度在后，逗号分隔，小数 ≤6 位；多对用 `|` 分隔，**最多 40 对** |
| `coordsys` | 否 | `gps` / `mapbar` / `baidu` / `autonavi`。**缺省 `autonavi` 即不转换** |
| `sig` | 否 | 数字签名 |

返回：`status`、`info`、`locations`（转换后坐标，多对用 **`;`** 分隔）。

```
/v3/assistant/coordinate/convert?key=K&coordsys=gps&locations=116.481499,39.990475
```

GPS 模块拿到的原始坐标必须显式传 `coordsys=gps`；不传等于原样返回。

## 3. 逆地理编码（坐标 → 地址）

`GET /v3/geocode/regeo`

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `key` | 是 | |
| `location` | 是 | 经度,纬度，小数 ≤6 位。**单个点**，不支持多点 |
| `poitype` | 否 | POI TYPECODE，多个用 `|`。**仅 `extensions=all` 时生效** |
| `radius` | 否 | POI 搜索半径 0~3000 米，缺省 1000。仅 `extensions=all` 时生效 |
| `extensions` | 否 | `base`（缺省，只回地址）/ `all`（另回 POI、道路、交叉口、AOI） |
| `roadlevel` | 否 | `0` 全部道路 / `1` 仅主干道。仅 `extensions=all` 时生效 |
| `homeorcorp` | 否 | `0`/`1` 居家优先/`2` 公司优先。仅 `extensions=all` 时生效 |
| `sig` | 否 | |

返回 `regeocode` 对象，常用字段：

| 路径 | 含义 |
| --- | --- |
| `regeocode.formatted_address` | 完整地址描述 |
| `regeocode.addressComponent.province` / `.city` / `.district` / `.township` | 省/市/区/乡镇街道 |
| `regeocode.addressComponent.adcode` / `.citycode` / `.towncode` | 编码 |
| `regeocode.addressComponent.streetNumber.street` / `.number` | 门牌所在街道与号码 |
| `regeocode.roads[].name` | 附近道路。**仅 `extensions=all`** |
| `regeocode.pois[]` / `.roadinters[]` / `.aois[]` | 附近 POI / 交叉口 / AOI。**仅 `extensions=all`** |

注意三处坑：**直辖市（北京/上海/天津/重庆）和直辖市县的 `city` 返回空数组 `[]`**，
不是字符串——驱动取值前必须判类型，不能假设是文本；`addressComponent` 里不存在的值
一律可能是数组 `[]` 而非空字符串；`roads` 要道路名就必须开 `extensions=all`，
那会把响应体从几 KB 涨到上百 KB。

## 4. 地理编码（地址 → 坐标）

`GET /v3/geocode/geo`

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `key` | 是 | |
| `address` | 是 | 结构化地址，按「国家省市区城镇乡村街道门牌」顺序。**中文必须 percent-encode** |
| `city` | 否 | 限定城市，可填中文、全拼、`citycode`、`adcode`；不支持县级市 |

返回 `geocodes[]`，每项含 `formatted_address`、`province`、`city`、`district`、
`adcode`、`location`（经纬度）、`level`（匹配级别）。

`level` 直接反映可信度：`门牌号` > `兴趣点` > `道路` > `区县` > `市` > `省` > `国家`。
解析到 `省` 或 `国家` 基本等于没匹配上，别当精确坐标用。

## 5. 路径规划：v3 与 v5 并存

两套都活着，**返回值结构不同**，选一套就别混。

| | v3 | v5 |
| --- | --- | --- |
| 路径 | `/v3/direction/{driving,walking,transit/integrated}` | `/v5/direction/{driving,walking,bicycling,electrobike,transit/integrated}` |
| 骑行 | **无 v4、无 v3** | `/v5/direction/bicycling` |
| 多返回字段 | `extensions=base/all` | `show_fields=a,b,c`（不传只回基础信息） |
| POI ID 参数 | `originid` / `destinationid`（无下划线） | `origin_id` / `destination_id` |
| 限行车牌 | `province` + `number` 两个字段 | `plate` 单字段，如 `京AHA322` |
| 备选路线 | 靠 `strategy=10..20` | 驾车靠 `strategy`，步行/骑行另有 `alternative_route=1|2|3` |

**建议**：坐标转换、逆地理、地理编码只有 v3；路径规划新代码用 v5（`show_fields` 天然
裁剪回执，结构统一）；已有 v3 代码要保留就两者都支持，由驱动参数切换。骑行没有 v3 选项，
只能 v5。

## 6. v3 驾车

`GET /v3/direction/driving`

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `key` | 是 | |
| `origin` | 是 | 经度,纬度。**允许最多 3 个点用 `|` 分隔**（相邻点须相距 >2 m），用于判车头方向，规划按最后一个点 |
| `destination` | 是 | 单点 |
| `strategy` | 否 | 见下。缺省 `0` |
| `waypoints` | 否 | 途经点，`;` 分隔，最多 16 个 |
| `avoidpolygons` | 否 | 避让区域，最多 32 个，每个 ≤16 顶点，单个 ≤81 km² |
| `province` + `number` | 否 | 车牌省简称 + 字母数字，用于限行判断 |
| `cartype` | 否 | `0` 普通 / `1` 纯电 / `2` 插混 |
| `ferry` | 否 | `0` 用轮渡（缺省）/ `1` 不用 |
| `nosteps` | 否 | `1` 时 `steps` 返回空——**只要总里程和耗时时用它** |
| `extensions` | 否 | `base` / `all`（`all` 才回 `taxi_cost`、分段路况等） |

`strategy` 两组，别记混：

- `0`~`9` 只返回一条。`0` 速度优先（**不是 App 默认**）、`1` 费用优先、`2` 常规最快、
  `4` 躲避拥堵、`5` 多策略（**这一条会返回 1~3 条**）、`6` 速度优先不走高速、
  `7` 费用优先不走高速且免收费、`8` 躲避拥堵和收费、`9` 躲避拥堵和收费不走高速。
- `10`~`20` 返回多条。`10` **等同高德 App 默认**（躲避拥堵、路程较短、尽量缩短时间）、
  `11` 时间最短/距离最短/躲避拥堵三条、`12` 躲避拥堵、`13` 不走高速、`14` 避免收费、
  `15` 躲避拥堵+不走高速、`19` 高速优先、`20` 躲避拥堵+高速优先。

只要一条路线又想要 App 同款，用 `strategy=10` 而不是 `0`。`5` 是「只返回一条」组里的例外。

## 7. v3 步行与公交

`GET /v3/direction/walking`：`origin`、`destination`，无 `strategy`。上限 **100 km**。

`GET /v3/direction/transit/integrated`：另需 `city`（城市名或 citycode）；跨城再加 `cityd`；
`strategy` 取值 `0` 最快捷 / `1` 最经济 / `2` 最少换乘 / `3` 最少步行 / `5` 不乘地铁；
`nightflag=1` 算夜班车。返 `transits[]`，每条含 `cost`、`duration`、`walking_distance`、
`segments[]`。

## 8. v5 路径规划

前缀统一 `/v5/direction/`，返回统一为 `status`/`info`/`infocode`/`count`/`route`。
`route.paths[]` 基础字段：`distance`（米）、`steps[]`（每步 `instruction`、
`road_name`、`step_distance`）。

`show_fields` 可选类：`cost`（含 `duration` 秒、`tolls` 过路费、`toll_distance`、
`traffic_lights`）、`tmcs`（分段路况）、`navi`（`action`/`assistant_action` 导航动作）、
`cities`（途经城市）、`polyline`（分段坐标串）。**不传 `show_fields` 就没有 `duration`**——
这是 v5 最容易踩的坑，只要耗时就写 `show_fields=cost`。

v5 驾车 `strategy` 取值换了：`0` 速度优先 / `1` 费用优先 / `2` 常规最快（各只回一条）、
`32` 默认推荐（**同 App 默认**）、`33` 躲避拥堵、`34` 高速优先、`35` 不走高速、
`36` 少收费、`37` 大路优先、`38` 速度最快、`39`~`45` 各种组合。
**v5 的 `32` 对应 v3 的 `10`**，别把 v3 的 `10` 直接搬到 v5。

v5 步行 / 骑行 / 电动车额外支持 `alternative_route`（`1`/`2`/`3` 条）与 `isindoor`（步行）。

## 9. 距离测量

`GET /v3/distance`

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `key` | 是 | |
| `origins` | 是 | 起点，`|` 分隔，**最多 100 个**（公交场景仅 20 个） |
| `destination` | 是 | 单个终点 |
| `type` | 否 | `0` 直线距离 / `1` 驾车导航距离（仅国内坐标） |

`type=1` **考虑实时路况**，同一请求在不同时间结果可能不同，且与 `/v3/direction/driving`
的 `strategy=0` 结果不保证完全一致（算法不同）。要可复现的数值就用 `type=0`。

返回 `results[]`，每项含 `origin_id`、`dest_id`、`distance`（米）、`duration`（秒，仅
`type=1`）。

## 10. IP 定位

`GET /v3/ip`，`key` 必填，`ip` 可选（缺省取请求来源 IP，仅支持国内 IPv4）。
返回 `province`、`city`、`adcode`、`rectangle`（所在区域矩形坐标，**不是精确点**）。
不要用它替代 GPS。

## 11. 二期接口（需更高认证等级，或配额极紧）

| 接口 | 路径 | 必填 |
| --- | --- | --- |
| POI 关键字搜索 | `/v3/place/text` | `key`、`keywords`（或 `types`） |
| POI 周边搜索 | `/v3/place/around` | `key`、`location` |
| POI 详情 | `/v3/place/detail` | `key`、`id` |
| 输入提示 | `/v3/assistant/inputtips` | `key`、`keywords` |
| 天气查询 | `/v3/weather/weatherInfo` | `key`、`city`（adcode） |
| 行政区域 | `/v3/config/district` | `key`、`keywords` |
| 静态地图 | `/v3/staticmap` | `key`、`location`、`zoom` |

这些属「基础搜索服务」与「其它基础服务」，个人认证月配额只有 5,000（天气同理），
机器人场景务必缓存。静态地图返回的是图片二进制，走 HAL 会变成
`body` 里一堆替换字符，**不要在 mybot 里用**。

## 12. 官方的 MCP Server 与 Skill 市场

| 形态 | 能否接入 mybot |
| --- | --- |
| Streamable HTTP `https://mcp.amap.com/mcp?key=…` | **不能**，`pymybot/mcp_client.py` 只支持 stdio |
| Node stdio `npx -y @amap/amap-maps-mcp-server` | 能，env 配 `AMAP_MAPS_API_KEY`，需 Node 22.14+ |

引入 Node 是新依赖，且 MCP 服务器属 operator-owned 代码、默认每次调用都要审批。
第一期用自建驱动 + 本 skill，不引 Node。
