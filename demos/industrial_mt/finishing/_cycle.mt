@Include
path;
_controllers.mt;
@

@Vars
name value;
k 0;
t $((k-75)/350);
sweep $(turns*6.283185307179586);
@
@Struct(sample)
{"load":0}
@
@Struct(link)
{"q":[], "received":[], "source":0}
@
@Struct(command)
{"torque":[], "offset":0, "zero":[0,0,0]}
@

# Smooth approach, elliptical passes and retract at 50 Hz.
@while(k<500&&sample.load<cutoff)
    @if(k<75)
        @Vars
        name value;
        u $(k/75);
        @
        rig.phase rig.progress rig.sweep_rad rig.seconds rig.start_z rig.end_z rig.read;
        $("approach") $(u) 0 1.5 0.055 -0.001 $sample=sample;
    @
    @if(k>=75&&k<425)
        rig.phase rig.progress rig.sweep_rad rig.seconds rig.start_z rig.end_z rig.read;
        $("finish") $(t) $(sweep) 7 $(penetration) $(penetration) $sample=sample;
    @
    @if(k>=425)
        @Vars
        name value;
        u $((k-425)/75);
        @
        rig.phase rig.progress rig.sweep_rad rig.seconds rig.start_z rig.end_z rig.read;
        $("retract") $(u) 0 1.5 -0.001 0.055 $sample=sample;
    @
    @if(sample.load<cutoff)
        @Action
        $(fusion).obs $(fusion).packets $(fusion).frame $(fusion).out;
        $(sample.obs) $(sample.packets) $(k) $link.q=q;
        @
        @Action
        rig.fused rig.q rig.stamp;
        $(link.q) $link.received=q $link.source=source_tick;
        @
        @Action
        $(law).q $(law).source_tick $(law).tick $(law).rate $(law).q_d $(law).rate_d $(law).force_n $(law).phase $(law).u $(law).z;
        $(link.received) $(link.source) $(k) $(sample.rate) $(sample.q_d) $(sample.rate_d) $(sample.load) $(sample.phase) $command.torque=torque $command.offset=z_offset_m;
        @
        @Action
        rig.x rig.y rig.z rig.torque rig.advance;
        $(sample.x) $(sample.y) $(sample.z+command.offset) $(command.torque) $k=next_tick;
        @
    @
@

# Overload latches the current XY target and skips the remaining path.
@if(sample.load>=cutoff)
    @Vars
    name value;
    elapsed 0;
    @
    @Action
    rig.x rig.y rig.z rig.torque rig.advance;
    $(sample.x) $(sample.y) 0.055 $(command.zero) $elapsed=next_tick;
    @
    @while(elapsed-k<30)
        rig.x rig.y rig.z rig.torque rig.advance;
        $(sample.x) $(sample.y) 0.055 $(command.zero) $elapsed=next_tick;
    @
@
