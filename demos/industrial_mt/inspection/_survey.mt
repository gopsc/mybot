@Alias
name alias;
device tool;
field trial;
@
@Vars
name value;
i 0;
tries 0;
low 6;
high 8;
@
@Vars
name value round precision;
measured 0 2 3;
@
@Struct(grid)
{"x":[-0.06,0,0.06],"y":[-0.03,0.03]}
@
@Struct(log)
{"initial":[0,0,0,0,0,0],"final":[0,0,0,0,0,0],"grade":["","","","","",""],"attempts":[0,0,0,0,0,0]}
@

# A dwell advances the real simulation clock once per command.
@Reflex(dwell)
    @Vars
    name value;
    ticks 14;
    height 0.03;
    @
    @Action
    tool.start tool.now;
    $start=tick $now=tick;
    @
    @while(now-start<ticks)
        tool.x tool.y tool.z tool.clock;
        $(px) $(py) $(height) $now=tick;
    @
@

@Reflex(probe)
    @Vars
    name value;
    attempt 1;
    @
    @Action
    dwell.px dwell.py;
    $(xx) $(yy);
    @
    @Action
    dwell.px dwell.py dwell.height dwell.ticks;
    $(xx) $(yy) $(depth) 16;
    @
    @Action
    $(device).$(field) tool.echo;
    $(attempt) ?;
    @
@

@while(i<6)
    @Vars
    name value;
    xx $(grid.x[i%3]);
    yy $(grid.y[(i-i%3)/3]);
    @
    @Action
    probe.depth probe.a probe.b probe.c;
    $(recipe.first[i]) $log.initial[i]=force $measured=force $tries=trial;
    @
    @if(measured<low||measured>high)
        @while(tries<2&&(measured<low||measured>high))
            probe.depth probe.attempt probe.b probe.c;
            $(recipe.retry[i]) $(tries+1) $measured=force $tries=trial;
        @
    @
    @Action
    tool.frozen;
    $log.final[i]=force;
    @
    @Action
    dwell.px dwell.py;
    $(xx) $(yy);
    @
    @if(measured>=low&&measured<=high)
        tool.verdict tool.number tool.display tool.trial tool.a tool.c tool.next;
        $("accept") $(i+1) $(measured) $(tries) $log.grade[i]=verdict $log.attempts[i]=trial $i=number;
    @
    @if(measured<low||measured>high)
        tool.verdict tool.number tool.display tool.trial tool.a tool.c tool.next;
        $("reject") $(i+1) $(measured) $(tries) $log.grade[i]=verdict $log.attempts[i]=trial $i=number;
    @
@
@Action
tool.report;
$(log);
@
