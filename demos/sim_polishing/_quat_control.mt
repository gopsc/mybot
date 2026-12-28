@GainGraph(aligned_retained_half)
{
  "algebra":"quaternion", "method":"aligned", "preset":"retained_half", "root":"r", "trace":true,
  "nodes":[{"id":"r","frame":[1,0,0,0]}, {"id":"a","frame":[0,1,0,0]}, {"id":"b","frame":[0,0,1,0]}],
  "edges":[{"from":"a","to":"r","weight":1}, {"from":"r","to":"a","weight":1},
           {"from":"b","to":"a","weight":1}, {"from":"r","to":"b","weight":1}],
  "deadline":{"slots":12, "slot_ms":1.6666666666666667, "max_latency":4, "max_burst_drop":2,
              "min_guaranteed_share":0.000732421875, "strict":true}
}
@

@GainGraph(aligned_maximin_4link)
{
  "algebra":"quaternion", "method":"aligned", "preset":"maximin_4link", "root":"r", "trace":true,
  "nodes":[{"id":"r","frame":[1,0,0,0]}, {"id":"a","frame":[0,1,0,0]}, {"id":"b","frame":[0,0,1,0]}],
  "edges":[{"from":"a","to":"r","weight":1}, {"from":"r","to":"a","weight":1},
           {"from":"b","to":"a","weight":1}, {"from":"r","to":"b","weight":1}],
  "deadline":{"slots":12, "slot_ms":1.6666666666666667, "max_latency":4, "max_burst_drop":2,
              "min_guaranteed_share":0.06506609774, "strict":true}
}
@

@GainGraph(markley_retained_half)
{
  "algebra":"quaternion", "method":"markley", "preset":"retained_half", "root":"r", "trace":true,
  "nodes":[{"id":"r","frame":[1,0,0,0]}, {"id":"a","frame":[0,1,0,0]}, {"id":"b","frame":[0,0,1,0]}],
  "edges":[{"from":"a","to":"r","weight":1}, {"from":"r","to":"a","weight":1},
           {"from":"b","to":"a","weight":1}, {"from":"r","to":"b","weight":1}],
  "deadline":{"slots":12, "slot_ms":1.6666666666666667, "max_latency":4, "max_burst_drop":2,
              "min_guaranteed_share":0.000732421875, "strict":true}
}
@

@GainGraph(markley_maximin_4link)
{
  "algebra":"quaternion", "method":"markley", "preset":"maximin_4link", "root":"r", "trace":true,
  "nodes":[{"id":"r","frame":[1,0,0,0]}, {"id":"a","frame":[0,1,0,0]}, {"id":"b","frame":[0,0,1,0]}],
  "edges":[{"from":"a","to":"r","weight":1}, {"from":"r","to":"a","weight":1},
           {"from":"b","to":"a","weight":1}, {"from":"r","to":"b","weight":1}],
  "deadline":{"slots":12, "slot_ms":1.6666666666666667, "max_latency":4, "max_burst_drop":2,
              "min_guaranteed_share":0.06506609774, "strict":true}
}
@

@GraphControl(held)
{
  "mode":"attitude_force", "kinematics":"zyx_hinge", "up_axis":"z", "dt":0.02, "max_age_ticks":64,
  "attitude_kp":5, "rate_kd":0.32, "torque_limit":3, "predict":false, "trace":true,
  "force_loop":{"target_n":12, "ki":0.002, "offset_limit_m":0.002, "active_phase":"polish"}
}
@
@GraphControl(predictor)
{
  "mode":"attitude_force", "kinematics":"zyx_hinge", "up_axis":"z", "dt":0.02, "max_age_ticks":64,
  "attitude_kp":5, "rate_kd":0.32, "torque_limit":3, "predict":true, "trace":true,
  "force_loop":{"target_n":12, "ki":0.002, "offset_limit_m":0.002, "active_phase":"polish"}
}
@
