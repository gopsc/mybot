# Native SQL graph drivers

[简体中文](README.zh-CN.md) · [Planar demo](../sim_formation/README.md) · [Wrist demo](../sim_polishing/README.md)

Use this directory as a trusted Python module path for the `GainGraph` and `GraphControl` tables. Run the fixed-input example from the checkout root.

```sh
pymybot run --robot demos/graph_drivers/formation.sql \
  --module-path demos/graph_drivers --input demos/graph_drivers/run.mt
```

Each `spec` column contains the JSON body of the corresponding [MT declaration](../../docs/mt-formal-spec.md). When a controller's `spec` names a `graph`, provide that graph's JSON body in a separate `graph_spec` column. A driver checks its specification during build. Each instance keeps its own state until the robot deactivates. In contrast, MT declarations have run-local state and support static checking during compilation.

Input fields can come from SQL metadata, MT parameters or linked drivers. Use JSON strings for arrays and objects at the SQL boundary.

- A `controller` receives the upstream receipt. The example routes `fuse.states` into the planar controller and returns its command.
- A `trigger` runs before the receiving driver. A JSON `inputs` column such as `{"obs":["first.q","second.q","third.q"]}` selects fields from three named trigger receipts in node order.
- A `$fuse` reference reads and merges the latest successful consensus receipt. Until the first sample it reports that the driver is not ready.
- A `Daemon` row with `target='fuse'` and `interval=20` schedules calls every 20 ms plus processing time. Read the chain's last receipt through the worker's `last` field.

The native drivers share the Python kernel. Standalone C11 deployments use the declarative MT graph blocks for local execution and provide a HAL for physical I/O.
