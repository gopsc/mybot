# Load with open jaws. Send the part to the near bin.
@Vars
name value;
opening 25;
destination 75;
held 0;
torque 0;
gap 0;
@
@Action
jaw.angle;
$(opening);
@
@Merge
path phase;
_settle.mt -1;
@
@if(held==0)
    @Replay
    path;
    _grasp.mt;
    @
@
@Include
path;
_transfer.mt;
@
