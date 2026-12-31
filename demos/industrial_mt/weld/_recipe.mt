# Re-index only above the table. A force failure leaves power off.
@Vars
name value;
station 0;
@
@while(station<2)
  @Parallel
    @Action
    press.index press.ms press.angleRead;
    $(recipe.angles[station]) 350 $angle=angle;
    - 350 -;
    @
    @Action
    press.down press.pos;
    0 $height=travel;
    - -;
    @
  @
  @if(height<.001&&angle>recipe.angles[station]-.002&&angle<recipe.angles[station]+.002)
    Spot.powerW Spot.pulse Spot.stroke;
    $(recipe.watts[station]) $(recipe.ms[station]) $(recipe.down[station]);
  @
  @Action
  press.tag press.next;
  $(station+1) $station=tag;
  @
@
