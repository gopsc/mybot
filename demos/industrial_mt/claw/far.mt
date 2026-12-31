# The long sweep is split across two waypoints with a clearance check.
@Vars
name value;
opening 25;
held 0;
torque 0;
gap 0;
@
@Action
jaw.angle gauge.ticks;
$(opening) 30;
@
@Replay
path;
_grasp.mt;
@
@if(held==1&&torque<=-0.03)
    lift.angle gauge.ticks gauge.gap;
    35         80          $gap=clearance;
    @if(gap>0.005)
        slew.angle gauge.ticks gauge.grip;
        70         20          $held=held;
        55         -           -;
        @if(held==1)
            @Replay
            path;
            _release.mt;
            @
            @if(held==0)
                jaw.angle gauge.ticks;
                $(opening) 30;
            @
        @
    @
@
