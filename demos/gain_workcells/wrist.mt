# Orient the spindle 30 degrees about world Y before drilling.
@GainGraph(encoders)
{
  "algebra":"quaternion", "method":"markley", "root":"base", "trace":true,
  "nodes":[{"id":"base", "frame":[1,0,0,0], "self_weight":0.5},
           {"id":"x", "frame":[0.7071067811865476,0.7071067811865476,0,0], "self_weight":0.4},
           {"id":"y", "frame":[0.7071067811865476,0,0.7071067811865476,0], "self_weight":0.4}],
  "edges":[{"from":"x", "to":"base", "weight":2},
           {"from":"y", "to":"base", "weight":1},
           {"from":"base", "to":"x", "weight":3},
           {"from":"base", "to":"y", "weight":3},
           {"from":"x", "to":"y", "weight":1, "gain":[0.5,-0.5,0.5,0.5]},
           {"from":"y", "to":"x", "weight":1, "gain":[0.5,0.5,-0.5,-0.5]}],
  "deadline":{"slots":6, "slot_ms":1, "max_latency":1, "max_burst_drop":0, "strict":true}
}
@
@GraphControl(align)
{
  "mode":"attitude_force", "graph":"encoders", "kinematics":"so3_body", "up_axis":"z",
  "dt":0.01, "max_age_ticks":1, "attitude_kp":3.8, "rate_kd":0.42,
  "torque_limit":0.25, "predict":false, "trace":true
}
@
@Vars
name value;
k 0;
speed_limit $(0x1p-10);
@
@Struct(sample)
{}
@
@Struct(drive)
{"target":[0.9659258262890683,0,0.25881904510252074,0],"q":[],"complete":false,"torque":[],"error":0}
@
@while(k<120)
    @Action
    tool.read;
    $sample=sample;
    @
    @Action
    encoders.obs encoders.pose encoders.complete;
    $(sample.obs) $drive.q=q $drive.complete=all_participated;
    @
    @Action
    align.q align.q_d align.rate align.tick align.u align.error;
    $(drive.q) $(drive.target) $(sample.rate) $(k) $drive.torque=torque $drive.error=error_deg;
    @
    @if(sample.drilled==false&&drive.complete&&drive.error<0.05&&sample.speed<speed_limit)
        tool.drill;
        1;
    @
    @Action
    tool.torque tool.tick;
    $(drive.torque) $k=next_tick;
    @
@
@Action
tool.read;
$sample=sample;
@
