# The optical and weight readings share one acquisition. Only feed advances time.
@Vars
name value;
tick 0;
poll 0;
remaining 0;
rejects 0;
weight 0;
@
@Alias
name alias;
part clear;
@
@Parallel
  @while(tick<duration)
    line.speed line.ms line.tag line.next;
    $(feed) 20 $(tick+1) $tick=tag;
  @
  @while(poll<duration)
    line.tag line.tick line.eye line.scale;
    $(poll+1) $poll=tag $part=beam $weight=weight;
    @if(part!="clear"&&weight>limit&&remaining==0)
      line.ram line.tag line.latch;
      0.24 16 $remaining=tag;
      @Action
      line.tag line.count;
      $(rejects+1) $rejects=tag;
      @
    @
    @if(remaining>0)
      line.tag line.left;
      $(remaining-1) $remaining=tag;
      @if(remaining==0)
        line.ram;
        0;
      @
    @
  @
@
@Action
line.speed line.ram line.ms line.tag;
0 0 600 $(rejects);
@
