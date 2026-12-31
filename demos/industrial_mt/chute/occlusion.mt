# Switch to the shaded inspection point after the first 200 ms of motion.
@Include
path;
_start.mt;
@
@while(k<110&&lux>=200&&temp<=35&&rh<=75)
    @Parallel
        @Action
        elbowA.angle port.angle elbowB.angle starboard.angle pallet.ticks pallet.progress;
        15           45         15           45              5            $k=tick;
        @
        @Action
            # The pallet branch has stepped, but its new k is still private.
            @if(k<40)
                poll.l poll.t poll.h;
                $lux=lux $temp=temp_c $rh=humidity_pct;
            @
            # On resumption the shorter branch has published its new k.
            # At tick 40 both meters sample the same pose.
            @if(k>=40)
                poll.meter poll.l poll.t poll.h;
                $("shadow") $lux=lux $temp=temp_c $rh=humidity_pct;
            @
        @
    @
@
@Include
path;
_park.mt;
@
