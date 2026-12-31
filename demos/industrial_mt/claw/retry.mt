# Under-travel touches both sides with inadequate preload. Retry before enabling lift.
@Vars
name value;
opening 25;
destination 75;
held 0;
torque 0;
gap 0;
@
@Action
jaw.angle gauge.ticks gauge.grip gauge.load;
$(opening) 30 $held=held $torque=torque;
20         20 - -;
@
@if(held==0||torque>-.03)
    @Replay
    path;
    _grasp.mt;
    @
@
@Include
path;
_transfer.mt;
@
