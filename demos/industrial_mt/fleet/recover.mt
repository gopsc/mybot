@Include
path;
_formation.mt;
@
@Struct(disturbance)
[[0.3,-0.2,0.8],[0,0,0],[0,0,0]]
@
@Struct(prediction)
[]
@
@while(k<100)
    dockStep.net dockStep.law dockStep.step;
    $("triangle") $("steer") $k=next_tick;
@
# A stuck drive on the east cart overrides its normal velocity for 0.6 s.
@while(k<112)
    fleet.commands fleet.advance;
    $(disturbance) $k=next_tick;
@
# Predict each cart's next complex position under directed consensus.
# The planar loop bounds the actual velocity sent to each motion register.
@while(k<152)
    @Action
    fleet.read;
    $sample=sample;
    @
    @Action
    couple.states couple.out;
    $(sample.states) $prediction=x_next;
    @
    @Action
    realign.pose realign.root realign.x realign.y realign.turn;
    $(sample.poses[0]) $(prediction[0][0]) $u[0][0]=vx $u[0][1]=vy $u[0][2]=yaw_rate;
    $(sample.poses[1]) $(prediction[1][0]) $u[1][0]=vx $u[1][1]=vy $u[1][2]=yaw_rate;
    $(sample.poses[2]) $(prediction[2][0]) $u[2][0]=vx $u[2][1]=vy $u[2][2]=yaw_rate;
    @
    @Action
    fleet.commands fleet.advance;
    $(u) $k=next_tick;
    @
@
@while(k<212)
    dockStep.net dockStep.law dockStep.step;
    $("triangle") $("steer") $k=next_tick;
@
@Replay
path;
_park.mt;
@
