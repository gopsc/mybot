# Sweep in opposite directions with mirrored shoulders for 900 ms.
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
        poll.l poll.t poll.h;
        $lux=lux $temp=temp_c $rh=humidity_pct;
        @
    @
@
@Include
path;
_park.mt;
@
