# 原生 SQL 图驱动

[English](README.md) · [平面编队示例](../sim_formation/README.zh-CN.md) · [腕部示例](../sim_polishing/README.zh-CN.md)

将此目录作为 `GainGraph` 和 `GraphControl` 表的可信 Python 模块路径。在代码库根目录运行以下固定输入示例。

```sh
pymybot run --robot demos/graph_drivers/formation.sql \
  --module-path demos/graph_drivers --input demos/graph_drivers/run.mt
```

每个 `spec` 列存放对应 [MT 声明](../../docs/mt-formal-spec.zh-CN.md) 的 JSON 正文。如果控制器的 `spec` 指定了 `graph`，请另用 `graph_spec` 列提供该图的 JSON 正文。驱动在构建时检查配置，每个实例独立保留状态，直至机器人停用。MT 声明的状态限于单次运行，并且编译时可执行静态检查。

输入字段可来自 SQL 元数据、MT 参数或关联驱动。跨 SQL 边界传递数组和对象时使用 JSON 字符串。

- `controller` 接收上游回执。示例将 `fuse.states` 传入平面控制器并返回其指令。
- `trigger` 先于接收方驱动执行。JSON 格式的 `inputs` 列可使用 `{"obs":["first.q","second.q","third.q"]}`，按节点顺序从三个触发器回执中选取字段。
- `$fuse` 引用读取并合并最近一次成功的一致性回执。首次采样前会报告驱动尚未就绪。
- `Daemon` 表中设置 `target='fuse'` 和 `interval=20` 即可周期性调用驱动，周期间隔为处理耗时加 20 ms。通过工作线程的 `last` 字段读取调用链上一次的回执。

原生驱动共用 Python 内核。独立 C11 部署可使用 MT 声明块在本地执行图算法，并通过 HAL 提供物理设备输入输出。
