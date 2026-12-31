# 开发工作流、常见错误与速查表

Source: 命令与开关的权威是 [docs/cli.md](../../../docs/cli.md)，测试与 CI 见
[docs/testing.md](../../../docs/testing.md)，环境排查见 [docs/faq.md](../../../docs/faq.md)。

## 1. 推荐路径：从虚拟到真机

```
写驱动（内嵌 _VIRT 模型）
    │
    ▼
写 proto='virt' 结构 + 动作脚本          ← 全程无硬件
    │  pymybot check   （静态：语法/模块/引用）
    │  pymybot run     （端到端：build/call/destroy 全链路）
    │  pymybot sample --name th0   （守护采样链路）
    ▼
（可选）加 tests/fixtures/virt/ 夹具进 pytest
    │  约定：<驱动小写>_virt.sql + <驱动小写>_virt.mt 成对；
    │  机制见 tests/test_migrated_drivers.py（41 对既有夹具）
    ▼
写真机结构（与虚拟 SQL 分别命名！）
    │  pymybot run --allow-hardware --robot robots/<任务>_real.sql ...
```

## 2. 在项目外目录开发

```sh
pymybot check --robot robots/<任务>.sql --input scripts/<任务>.mt \
  --module-path modules --module-path /path/to/pymybot/modules
```

`--module-path` **替换**默认搜索路径——自定义目录与基础 `modules` 都要给出，等价环境变量
`BOT4CJ_MODULE_PATH`（按系统路径分隔符连接），细节见 docs/cli.md。
`@Include` 只能引用动作脚本所在目录内的文件；图片只能来自 `--camera-src-dir`。

## 3. 平台要点

写结构时用得到的路径形态：I2C/SPI 真机是 `ftdi://ftdi:232h/1`（SPI 可带 `?cs=0`）或 Linux
原生 `/dev/i2c-*` / `/dev/spidev*`；UART 在 Windows 是 `COMn`，`loop://` 是无硬件回环；
Camera 的文件输入必须落在 `--camera-src-dir` 内，真机采集的分辨率必须是摄像头支持的模式。
HTTP/TCP 的回环主机（`127.0.0.1` / `localhost` / `[::1]`）默认可用，其余主机要 `--allow-hardware`。

- 可选依赖（`.[linux]` / `.[camera]`）、设备权限与「检测不到硬件」的排查见 docs/faq.md；
  Windows 的 faulthandler 与 UTF-8 行为见 docs/testing.md。
- 指令预算与可取消等待**不能中断阻塞的原生库调用**；进程退出不是物理急停。

## 4. 常见错误对照

| 报错 | 原因与处置 |
| --- | --- |
| `SQL: unexpected end of script` | 语句漏了结尾 `;`（单条也要） |
| `Expected a literal value (quote text containing punctuation)` | 值含标点未加引号 |
| `Reserved name must be quoted` | 表/列名撞保留字 |
| `INSERT into 'X': missing columns [...]` | INSERT 必须列全所有声明列 |
| `Driver module not found: X.py or X.lua` | 表名没有对应驱动文件，或 `--module-path` 不含基础 modules |
| `Lua daemon requires a Lua driver, not Python: X` | Daemon 的 driver/devices 选中了 Python 文件；Daemon chunk 只加载 Lua |
| `'x' references undefined variable 'y'` | `$y` / `$(...)` 引用的目标变量不存在（只查存在不查顺序）；controller/trigger 流向列另要求先声明 |
| `UART path '...' has multiple independent consumers` | 同一串口被两个变量打开；合并为一个或改共享结构 |
| `Single-consumer conflict` | 带 `SINGLE_CONSUMER` 标记的驱动同 `(总线,地址)` 被声明两次 |
| `HTTP access beyond loopback requires explicit --allow-hardware` | base 指向非回环主机；本地联调或加开关 |
| `Host command execution requires explicit --allow-hardware`（Shell build） | Shell 驱动整个能力都要该开关；确认可信后加 `--allow-hardware` |
| `command timed out after N ms`（Shell call） | 命令超时被击杀；调大 `timeout` 列/参数，或检查命令是否等待输入 |
| `HTTP path must be relative to the declared base URL` | http_request 的 path 写了绝对/scheme-relative URL |
| `login failed: HTTP 401 ...`（Qsont build） | user/pass 不对，或服务器不可达（看 status） |
| `Invalid or non-finite numeric literal '...'` | MT 数据格写了裸文本或非法数值字面量；文本要写成 `$("...")` |
| `LLVM execution requires pymybot[compiler]` | 安装编译依赖并检查系统是否允许 JIT。若要解释执行，指定 `--backend interpreter` |
| `is a reserved boolean literal` | 把变量或 Reflex 参数改名，保留小写 `true` 和 `false` 作为布尔字面量 |
| `Action parameter requires` 或 `@Action $(...) cannot produce a boolean result` | 数据格不能直接传布尔。用布尔值控制分支，或用 `$("ok=" + flag)` 生成文本 |
| `expression '==' cannot compare a number with a text` | 跨类型比较；先统一类型 |
| `Hardware 'x' returned a non-table or empty table` | 驱动返回 nil/空表；返回 `{result="OK", ...}` |
| `Hardware 'x' failed: '...'` | 驱动返回 `result≠"OK"`；`'...'` 是 message |
| `@if requires a closed condition` | 检查括号是否配对，左括号紧跟 `@if`，例如 `@if(x > 0)` |
| `proto=virt setup failed: ... no embedded <DRIVER>_VIRT model` | 驱动没内嵌虚拟模型 |
| `Include path must be a relative .mt path ...` | 绝对路径/穿越/反斜杠/冒号 |
| `Matrix line N: got M cells, expected K` | 数据行单元格数与表头不符 |
| `HAL: xxx is not supported by the portable backend` | 用了未迁移的 GPIO/PWM/Speaker 等后端 |

## 附录 A. 速查表

**结构 SQL 值的三种引用**

| 写法 | 出现位置 | 语义 |
| --- | --- | --- |
| `$name` | 任意值列 | 引用先前变量；结果表合并进 data / 标量填列 |
| `$(表达式)` | Number 列、任意值列 | 激活/调用时求数值 |
| `controller` / `trigger`/`controller2`… | **列名** | 值为目标变量名；结果转发 / 预取注入 |
| `-` | 数据格 | 继承上一行同列 |

**MT 数据格取值**

| 写法 | 语义 |
| --- | --- |
| 数字（十进制/`0x`十六进制） | 直接作为参数值 |
| `-` | 继承上一行；尚无继承来源则本拍不发该参数；整列全 `-` 时仍以参数值 0 调用 |
| `?` | 回显：不发参数，仍调用该设备并立即 print 结果 JSON（`-` 可继承再回显） |
| `$(表达式)` | 数字或文本。对象和数组传给驱动时序列化为 JSON，传给图时保留结构。禁止直接传布尔和 null |
| `$var=字段.路径` | 捕获该设备本次结果的字段 |

**驱动入口**

| 函数 | 时机 | 返回 |
| --- | --- | --- |
| `build(data)` | 激活 | `{result="OK"}` 或 `err()`；异常经 `guard_build` 折 ERR 并回滚 |
| `call(data)` | 每次 play | 非空表，推荐 `{result="OK", ...}` |
| `destroy(data)` | 去激活 | 尽力释放；资源不可用仍 `{result="OK"}` |
| `read(data)`（可选） | sample/守护 | 快照表；缺省回退 `call` |
| `safe(data)`（可选） | abort | 尽力安全动作；`mode="safe"`，独立有界预算，失败不阻止 `destroy` |

**限额**

| 项 | 上限 |
| --- | --- |
| 结构/动作/SQL/Include 总字节 | 各 8 MiB |
| MT 块嵌套 / Include 条数与深度 | 各 32 |
| 表达式运算符 / 括号嵌套 | 512 / 128 |
| Merge 输出 | 20000 行、200000 格 |
| Daemon interval | 1..3600000 ms（`target` 模式必填；旧 `chunk` 模式缺省 5） |
| Daemon fields | 缺省 ≤64 个；`maxvals` 列可配置至 1024 |

## 附录 B. 示例索引

| 想看什么 | 位置 |
| --- | --- |
| 纯软件模块 + controller 转发 | `modules/Relay.lua` + `robots/relay-test.sql` + `scripts/relay-test.mt` |
| 软件定时器（参数校验范本） | `modules/Timer.lua` |
| 声明式 I2C 驱动 + 内嵌 VIRT 模型 | `modules/CHT8305.lua` |
| 守护采样 + 滤波 + 监视全链路 | `tests/fixtures/virt/cht8305_virt.sql` + `.mt` |
| 驱动框架源码 | `modules/lib/drv_common.lua` |
| HAL 桥接 | `modules/lib/HAL.lua`、`modules/lib/hal/{i2c,spi}.lua` |
| 虚拟总线 | `modules/lib/virtbus.lua`、`modules/lib/virtbus/regmap.lua` |
| 采样 chunk | `modules/lib/sensor_daemon.lua`、`modules/lib/sensor_aggregate.lua` |
| 逐驱动无硬件夹具（41 对） | `tests/fixtures/virt/`（机制见 `tests/test_migrated_drivers.py`） |
