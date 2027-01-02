# A clockwise packet has three times the weight of a reverse packet.
@GainGraph(level)
{
  "algebra":"complex", "method":"linear", "rounds":4, "root":"a", "trace":true,
  "nodes":[{"id":"a","signature":[1,0],"self_weight":0.5},
           {"id":"b","signature":[0,1],"self_weight":0.5},
           {"id":"c","signature":[-1,0],"self_weight":0.5},
           {"id":"d","signature":[0,-1],"self_weight":0.5}],
  "edges":[{"from":"a","to":"b","gain":[0,1],"weight":3},
           {"from":"b","to":"c","gain":[0,1],"weight":3},
           {"from":"c","to":"d","gain":[0,1],"weight":3},
           {"from":"d","to":"a","gain":[0,1],"weight":3},
           {"from":"b","to":"a","gain":[0,-1],"weight":1},
           {"from":"c","to":"b","gain":[0,-1],"weight":1},
           {"from":"d","to":"c","gain":[0,-1],"weight":1},
           {"from":"a","to":"d","gain":[0,-1],"weight":1}]
}
@
@Vars
name value;
syncGain 0.35;
trip 0.0023;
@
@Struct(s)
{}
@
@Struct(mean)
[]
@
@Action
jacks.stroke;
$(job.stroke);
@
# Preload the pads under gravity for 20 ticks.
@Action
jacks.ms jacks.read;
400 $s=sample;
@
@while(s.tick<120&&s.skew<trip)
    @if(job.drag>0&&s.tick==50)
        jacks.drag;
        $(job.drag);
    @
    @if(job.drag>0&&s.tick==60)
        jacks.drag;
        0;
    @
    @Action
    level.obs level.read;
    $(s.obs) $mean=states;
    @
    # Undo each local quarter-turn before applying a relative position and
    # velocity correction to the common 60 mm/s ramp.
    @Vars
    name value;
    ramp $((s.tick-19)*0.0012);
    da $(mean[0][0]+mean[0][1]-s.obs[0][0]-s.obs[0][1]);
    db $(mean[1][1]-mean[1][0]-s.obs[1][1]+s.obs[1][0]);
    dc $(-mean[2][0]-mean[2][1]+s.obs[2][0]+s.obs[2][1]);
    dd $(-mean[3][1]+mean[3][0]+s.obs[3][1]-s.obs[3][0]);
    @
    @Action
    jacks.a jacks.b jacks.c jacks.d jacks.ms jacks.read;
    $(ramp+syncGain*da) $(ramp+syncGain*db) $(ramp+syncGain*dc) $(ramp+syncGain*dd) 20 $s=sample;
    @
@
@if(s.skew>=trip)
    # Cancel the remaining stroke. Relieve the blocked corner and level there.
    jacks.a jacks.b jacks.c jacks.d jacks.drag jacks.ms jacks.tag;
    $(s.height[0]) $(s.height[0]) $(s.height[0]) $(s.height[0]) 0 500 99;
@
@if(s.skew<trip)
    jacks.a jacks.b jacks.c jacks.d jacks.drag jacks.ms jacks.tag;
    0.12 0.12 0.12 0.12 0 500 1;
@
