# Daemon 后台采样

Source: 线程模型与分层的权威是 [docs/architecture.md](../../../docs/architecture.md)；本文件只写
Daemon 表字段与消费者写法，实现见 `pymybot/daemon.py`、`modules/lib/sensor_daemon.lua`（采样
chunk）与 `modules/lib/sensor_aggregate.lua`（聚合）。

## 1. Daemon 表（结构 SQL）

### 按名称调度普通驱动或公共 Reflex

```sql
INCLUDE '_behavior.mt';
CREATE TABLE Counter (name String);
INSERT INTO Counter (name) VALUES ('counter');
CREATE TABLE Daemon (name String, target String, interval Number);
INSERT INTO Daemon (name, target, interval) VALUES ('heartbeat', 'Tick', 100);
```

- `target` 可以是已声明的普通 Python / Lua 驱动变量名、结构 `INCLUDE` 导入的 `@Reflex` 名，或相对 `.mt` 动作脚本路径（如 `scripts/walk-fl.mt`）。不是 `$` 引用或模块名；不得指向标量或另一 Daemon。普通变量优先，避免与公共 Reflex 同名。脚本路径禁止绝对路径、`..`、反斜杠、冒号和软链，按结构目录与脚本根解析，每轮按普通动作脚本执行一次并用最后一行回执发布样本；脚本内可用 `spk.delay` 控制节拍。
- 目标无参调用：驱动走正常 `call`（仍有元数据、trigger、controller），Reflex 用块内默认值，条件用 `@if`。各轮不共享局部变量，后台 `?` 不输出到协议流。
- `interval` 为必填整数毫秒，1..3600000。激活成功后开始，单次执行完成后再等相应间隔，不重入，不积压。每轮有 30 秒协作预算。`NOT_READY` 跳过本轮；其他执行失败停止并保留错误，停用机器人会终止任务。
- `read()`、`sample` 读取快照，不会主动重跑。`count` 是成功发布次数，`last` 是最后一条驱动回执（尚无样本时为 null，空 Reflex 返回 `{"result":"OK"}`）；连续数值字段 `v0` 起最多 64 项映射到原数值槽。Agent/MCP 的 `read_variables` 不转发 `last`。
- 实例见 `demos/daemon_reflex/`。原有非空 `chunk` 优先，`target` 即使出现也仍是该 Lua chunk 的自定义参数。旧表无需改写。注意 `-` 可能继承上一行，混合声明时不要用它清空 `chunk`；使用显式空字符串。

### 原有 Lua chunk 方式

```sql
CREATE TABLE Daemon (
    name     String,
    chunk    String,   -- 采样 chunk，模块相对路径，必填（通常为 lib/sensor_daemon.lua）
    driver   String,   -- 器件驱动名（sensor_daemon 必填）
    proto    String,   -- i2c（缺省）/ spi / uart / virt
    path     String,   -- 总线路径（缺省 i2c:/dev/i2c-1，spi:/dev/spidev0.0）
    addr     String,   -- 器件地址（hex 如 '0x40'）
    interval String,   -- 采样间隔毫秒，1..3600000，缺省 5
    fields   String,   -- 'T:f|H:f'：call 结果按序发布为 v0,v1,...（模式见下）
    sign     String,   -- 整数符号扩展基准（s16 字段跟随），64 位范围
    devices  String,   -- 多器件：'驱动@地址@字段,字段|驱动@地址@字段'（仅 i2c/virt）
    sources  String    -- 聚合：先前声明的 daemon 名，逗号或管道分隔
);
```

- 字段模式：空 = 跟随全局 `sign`；`f`/`float` = 原样浮点；`s16` = 16 位符号扩展。
- 字段数缺省上限 64，可经 `maxvals` 列配置至 1024；`fields` 拼错字段名按 tick 错误处理
  （不发布假样本，`count` 停滞即诊断线索）。
- 槽位对消费者暴露：`v0..vN`（按 fields 顺序）+ `count`（另含 `nvals` / `values` 汇总）；
  成功快照的 `status` 恒为字符串 `"OK"`，失败不返回快照而是直接抛 `DriverError`
  （消息携带数值 status 失败码）。
- proto=virt 的守护在虚拟总线上跑真实驱动的 build/call 全链路。
- 聚合（`sources`）用 `lib/sensor_aggregate.lua` chunk：把多个上游 daemon 的槽
  再发布成一个槽。

## 2. 消费者模式

滤波/监视类软件模块通过 `$daemon` 引用读取槽位（`$th0` 的结果表被合并进
本变量元数据，见 `references/structure-sql.md` 第 4 节）：

```sql
CREATE TABLE Ema (name String, alpha String, src String, field String);
INSERT INTO Ema (name, alpha, src, field) VALUES ('eavg', '0.2', '$th0', 'v0');

CREATE TABLE Monitor (name String, src String);
INSERT INTO Monitor (name, src) VALUES ('mon0', '$th0');
```

动作脚本里 `eavg.out` / `mon0.go` 每 play 一次推进一拍滤波/监视。

## 3. 生命周期注意

- 去激活时守护线程先收到停止请求（30s 宽限）再销毁；守护仍在退出时禁止重新激活。
- `interval` 要覆盖驱动 call 的真实耗时（如 CHT8305 call 内含 2×14ms 转换等待，
  interval 取 50ms；再短会溢出）。
