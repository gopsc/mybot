# Give the light carton a 250 ms head start, then extend both strokes.
@Include
path;
_start.mt;
@
@while(k<45&&lux>=200&&temp<=35&&rh<=75)
    @Parallel
        @Action
        elbowA.angle port.angle pallet.ticks pallet.progress;
        15           35         5            $k=tick;
        @
        @Action
        poll.l poll.t poll.h;
        $lux=lux $temp=temp_c $rh=humidity_pct;
        @
    @
@
@while(k<135&&lux>=200&&temp<=35&&rh<=75)
    @Parallel
        @Action
        elbowB.angle starboard.angle pallet.ticks pallet.progress;
        15           35              5            $k=tick;
        @
        @Action
        poll.l poll.t poll.h;
        $lux=lux $temp=temp_c $rh=humidity_pct;
        @
    @
@
@Include
path;
_park.mt;
@
