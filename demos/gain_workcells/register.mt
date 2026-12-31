# CMYK print register. Each phase trim operates around the common web speed.
@GainGraph(ink)
{
  "algebra":"complex", "method":"unit_phase", "root":"cyan", "rounds":10, "trace":true,
  "nodes":[{"id":"cyan",    "signature":[1,0],  "self_weight":0.5},
           {"id":"magenta", "signature":[0,1],  "self_weight":0.5},
           {"id":"yellow",  "signature":[-1,0], "self_weight":0.5},
           {"id":"black",   "signature":[0,-1], "self_weight":0.5}],
  "edges":[{"from":"cyan",    "to":"magenta", "weight":3, "gain":[0,1]},
           {"from":"magenta", "to":"yellow",  "weight":3, "gain":[0,1]},
           {"from":"yellow",  "to":"black",   "weight":3, "gain":[0,1]},
           {"from":"black",   "to":"cyan",    "weight":3, "gain":[0,1]},
           {"from":"cyan",    "to":"black",   "weight":1, "gain":[0,-1]},
           {"from":"black",   "to":"yellow",  "weight":1, "gain":[0,-1]},
           {"from":"yellow",  "to":"magenta", "weight":1, "gain":[0,-1]},
           {"from":"magenta", "to":"cyan",    "weight":1, "gain":[0,-1]}]
}
@
@GraphControl(trim)
{
  "mode":"planar_formation", "graph":"ink", "dt":0.02, "max_age_ticks":1,
  "kp_pos":0, "kp_yaw":10, "max_speed":1, "max_yaw_rate":0.5, "trace":true
}
@
@Vars
name value;
k 0;
@
@Struct(sample)
{}
@
@Struct(lock)
{"targets":[], "complete":false, "rates":[0,0,0,0]}
@
@while(k<90)
    @Action
    press.read;
    $sample=sample;
    @
    @Action
    ink.obs ink.targets ink.complete;
    $(sample.obs) $lock.targets=states $lock.complete=all_participated;
    @
    @if(lock.complete&&sample.gap_mm<0.05)
        press.print;
        1;
    @
    @Action
    trim.node trim.states trim.pose trim.rate;
    0 $(lock.targets) $(sample.poses[0]) $lock.rates[0]=yaw_rate;
    1 - $(sample.poses[1]) $lock.rates[1]=yaw_rate;
    2 - $(sample.poses[2]) $lock.rates[2]=yaw_rate;
    3 - $(sample.poses[3]) $lock.rates[3]=yaw_rate;
    @
    @Action
    press.trim press.tick;
    $(lock.rates) $k=next_tick;
    @
@
@Action
press.read;
$sample=sample;
@
