# amap-lbs

用经纬度调高德 Web 服务 API 的 skill。**入口是 [SKILL.md](SKILL.md)**，本文件只做目录索引。

## 文件

| 文件 | 读它当你要… |
| --- | --- |
| [`SKILL.md`](SKILL.md) | 先读这个。三条硬边界、接口速览、结构骨架、可跑的动作片段、成功判定、必认错误码 |
| [`references/endpoints.md`](references/endpoints.md) | 查接口路径、必填参数、取值范围、返回字段；v3 与 v5 的差异 |
| [`references/params.md`](references/params.md) | 拼 query 串、percent-encode、坐标格式化、`strategy` 取值、缓存键 |
| [`references/errors.md`](references/errors.md) | 判成功（两层）、查 infocode、决定重试还是降级 |
| [`references/security-quota.md`](references/security-quota.md) | Key 注入、数字签名、配额、隐私与节流 |
| [`references/testing.md`](references/testing.md) | 无 Key 本地验证、回环假服务器、验收清单 |

## 一句话规则

Key 只走 `Alias` 占位 + `--var-env AMAP_KEY` 注入，**绝不让 Key 进模型上下文**；
看到 HAL 的 `result="OK"` 不代表高德成功，还要判返回体的 `status`。
