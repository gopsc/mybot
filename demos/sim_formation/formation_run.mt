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
@GraphControl(steer)
{
  "mode":"planar_formation", "up_axis":"y", "graph":"triangle", "dt":0.05, "max_age_ticks":1,
  "kp_pos":2.0, "kp_yaw":3.0, "max_speed":0.4, "max_yaw_rate":1.5,
  "radius":0.6, "target":[0,0], "trace":true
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
@while(k<100)
    @Action
    fleet.read;
    $sample=sample;
    @
    @Action
    triangle.obs triangle.out;
    $(sample.obs) $goals=states;
    @
    @Action
    steer.node steer.states steer.pose steer.x steer.y steer.turn;
    0 $(goals) $(sample.poses[0]) $u[0][0]=vx $u[0][1]=vy $u[0][2]=yaw_rate;
    1 - $(sample.poses[1]) $u[1][0]=vx $u[1][1]=vy $u[1][2]=yaw_rate;
    2 - $(sample.poses[2]) $u[2][0]=vx $u[2][1]=vy $u[2][2]=yaw_rate;
    @
    @Action
    fleet.commands fleet.advance;
    $(u) $k=next_tick;
    @
@
@Action
fleet.read;
$sample=sample;
@
