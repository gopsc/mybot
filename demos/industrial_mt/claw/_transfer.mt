@if(held==1&&torque<=-0.03)
    # The +1 phase postpones slew until the lift has had 800 ms to settle.
    @Merge
    path phase;
    _slew.mt +1;
    _dwell.mt 0;
    @
    lift.angle;
    35;
    -;
    @if(held==1&&gap>0.005)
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
