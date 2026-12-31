# The meter triggers climate sampling through SQL. This Reflex returns both.
@Reflex(poll)
    @Alias
    name alias;
    meter overhead;
    @
    $(meter).capture;
    $sample=lux;
@
@Vars
name value;
k 0;
lux 0;
temp 0;
rh 0;
@
@Action
pallet.ticks pallet.progress poll.l poll.t poll.h;
20           $k=tick         $lux=lux $temp=temp_c $rh=humidity_pct;
@
