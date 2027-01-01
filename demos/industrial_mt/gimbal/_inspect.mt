@GainGraph(imus)
{
  "algebra":"quaternion", "method":"markley", "root":"main", "trace":true,
  "nodes":[{"id":"main","frame":[1,0,0,0],"self_weight":0.1},
           {"id":"side","frame":[0.7071067811865476,0.7071067811865476,0,0],"self_weight":0.6},
           {"id":"rear","frame":[0.7071067811865476,0,0,0.7071067811865476],"self_weight":0.3}],
  "edges":[{"from":"side","to":"main","weight":6},{"from":"rear","to":"main","weight":3},
           {"from":"main","to":"side","weight":1},{"from":"rear","to":"side","weight":3},
           {"from":"main","to":"rear","weight":1},{"from":"side","to":"rear","weight":6}],
  "deadline":{"slots":1,"slot_ms":1,"max_latency":1,"max_burst_drop":0,"strict":true}
}
@
@GraphControl(stabilize)
{
  "mode":"attitude_force", "graph":"imus", "kinematics":"so3_body", "up_axis":"z",
  "dt":0.01, "max_age_ticks":1, "attitude_kp":1.4, "rate_kd":0.109,
  "torque_limit":0.15, "predict":false, "trace":true
}
@
@Vars
name value;
k 0;
last_bad 0;
vibration $(ripple * (1 - 2 * (k % 2)));
@
@Struct(sample)
{}
@
@Struct(drive)
{"q":[], "complete":false, "target":[1,0,0,0], "torque":[], "error":0}
@

@while(k < 155)
    @Action
    head.read;
    $sample=sample;
    @
    @Action
    imus.obs imus.frame imus.att imus.ready;
    $(sample.obs) $(k) $drive.q=q $drive.complete=all_participated;
    @
    @Action
    stabilize.q stabilize.q_d stabilize.rate stabilize.tick stabilize.u stabilize.err;
    $(drive.q) $(drive.target) $(sample.rate) $(k) $drive.torque=torque $drive.error=error_deg;
    @

    # Arm at 800 ms. Any failed check restarts the 12-sample dwell.
    @if(k < 80 || !drive.complete || drive.error > 0.1 || sample.miss_mm > 3 || sample.speed > 0.004)
        head.stamp head.index;
        1 $last_bad=tick;
    @
    @if(k - last_bad >= 12 && sample.frames == 0)
        head.shutter;
        1;
    @
    @if(sample.tick >= 84 && sample.tick < 88)
        head.torque head.disturbance head.advance;
        $(drive.torque) $(vibration + kick) $k=next_tick;
    @
    @if(sample.tick < 84 || sample.tick >= 88)
        head.torque head.disturbance head.advance;
        $(drive.torque) $(vibration) $k=next_tick;
    @
    @if(sample.tick - last_bad >= 12 && sample.frames == 0)
        head.shutter;
        0;
    @
@
