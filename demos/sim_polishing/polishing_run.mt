@Include
path;
_quat_control.mt;
@
@Alias
name alias;
METHOD aligned;
PRESET retained_half;
@
@Vars
name value;
PREDICT 1;
k 0;
@
@Struct(law)
["held","predictor"]
@
@Struct(sample)
{}
@
@Struct(link)
{"fused":[], "received":[], "source":0}
@
@Struct(command)
{"torque":[], "offset":0, "age":0}
@
@while(k<=500)
    @Action
    rig.read;
    $sample=sample;
    @
    @if(k<500)
        $(METHOD+"_"+PRESET).obs $(METHOD+"_"+PRESET).packets $(METHOD+"_"+PRESET).frame $(METHOD+"_"+PRESET).out;
        $(sample.obs) $(sample.packets) $(k) $link.fused=q;
    @
    @Action
    rig.fused rig.q rig.stamp;
    $(link.fused) $link.received=q $link.source=source_tick;
    @
    @Action
    $(law[PREDICT]).q $(law[PREDICT]).source_tick $(law[PREDICT]).tick $(law[PREDICT]).rate $(law[PREDICT]).q_d $(law[PREDICT]).rate_d $(law[PREDICT]).force_n $(law[PREDICT]).phase $(law[PREDICT]).u $(law[PREDICT]).z $(law[PREDICT]).age;
    $(link.received) $(link.source) $(k) $(sample.rate) $(sample.q_d) $(sample.rate_d) $(sample.force_n) $(sample.phase) $command.torque=torque $command.offset=z_offset_m $command.age=age_ticks;
    @
    @Action
    rig.torque rig.offset rig.age rig.advance;
    $(command.torque) $(command.offset) $(command.age) $k=next_tick;
    @
@
