@GainGraph(triangle)
{
  "algebra":"complex", "method":"unit_phase", "root":"east", "rounds":24,
  "nodes":[{"id":"east","phase_deg":0,"self_weight":0.5},
           {"id":"northwest","phase_deg":120,"self_weight":0.5},
           {"id":"southwest","phase_deg":240,"self_weight":0.5}],
  "edges":[{"from":"east","to":"northwest","weight":1},
           {"from":"northwest","to":"southwest","weight":1},
           {"from":"southwest","to":"east","weight":1}],
  "trace":true
}
@
@GainGraph(ring)
{
  "algebra":"complex", "method":"linear", "root":"east", "rounds":12,
  "nodes":[{"id":"east","phase_deg":0,"self_weight":0.5},
           {"id":"northwest","phase_deg":120,"self_weight":0.5},
           {"id":"southwest","phase_deg":240,"self_weight":0.5}],
  "edges":[{"from":"east","to":"northwest","weight":1},
           {"from":"northwest","to":"southwest","weight":1},
           {"from":"southwest","to":"east","weight":1}],
  "trace":true
}
@
@GraphControl(steer)
{
  "mode":"planar_formation", "graph":"triangle", "up_axis":"y", "dt":0.05, "max_age_ticks":1,
  "kp_pos":2, "kp_yaw":3, "max_speed":0.4, "max_yaw_rate":1.5, "radius":0.6, "trace":true
}
@
@GraphControl(stage)
{
  "mode":"planar_formation", "graph":"ring", "up_axis":"y", "dt":0.05, "max_age_ticks":1,
  "kp_pos":2, "kp_yaw":3, "max_speed":0.3, "max_yaw_rate":1, "radius":0.45, "trace":true
}
@
@GraphControl(couple)
{
  "mode":"lti_consensus", "graph":"ring", "dt":0.05, "max_age_ticks":1,
  "A":[[1]], "B":[[0.05]], "K":[[10]], "trace":true
}
@
@GraphControl(realign)
{
  "mode":"planar_formation", "up_axis":"y", "dt":0.05, "max_age_ticks":1,
  "kp_pos":3, "kp_yaw":3, "max_speed":0.3, "max_yaw_rate":1.5, "radius":0.6, "trace":true
}
@

@Vars
name value;
k 0;
@
@Struct(sample)
{}
@
@Struct(goals)
[]
@
@Struct(u)
[[0,0,0],[0,0,0],[0,0,0]]
@
@Struct(stop)
[[0,0,0],[0,0,0],[0,0,0]]
@

# Resolve all three commands before advancing the common simulation clock.
@Reflex(dockStep)
    @Action
    fleet.read;
    $sample=sample;
    @
    @Action
    $(net).obs $(net).out;
    $(sample.obs) $goals=states;
    @
    @Action
    $(law).node $(law).states $(law).pose $(law).x $(law).y $(law).turn;
    0 $(goals) $(sample.poses[0]) $u[0][0]=vx $u[0][1]=vy $u[0][2]=yaw_rate;
    1 - $(sample.poses[1]) $u[1][0]=vx $u[1][1]=vy $u[1][2]=yaw_rate;
    2 - $(sample.poses[2]) $u[2][0]=vx $u[2][1]=vy $u[2][2]=yaw_rate;
    @
    @Action
    fleet.commands;
    $(u);
    @
@
