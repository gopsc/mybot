@Reflex(Close)
  @Vars
  name value;
  resistance 0;
  @
  mill.open mill.jam mill.ms;
  0 $(resistance) 600;
@
@Reflex(Recover)
  # Back the guard off, remove the simulated obstruction, then re-seat it.
  mill.open mill.jam mill.ms mill.tag;
  .15 0 500 71;
  @Action
  Close.measured;
  $inside=door;
  @
@
@Vars
name value;
doorPos 0;
speedRPM 0;
polls 0;
onBed 0;
@
@Action
mill.open mill.ms mill.gap mill.status;
.15 600 $doorPos=door $speedRPM=rpm;
@
@if(doorPos>.145&&speedRPM<1)
  mill.load mill.ms mill.work;
  .36 800 $onBed=x;
  @if(onBed>.359)
    Close.resistance Close.gap;
    $(drag) $doorPos=door;
    @if(doorPos>.002)
      Recover.check;
      $doorPos=door;
    @
  @
@
@if(doorPos<=.002&&onBed>.359&&targetRPM>=500&&targetRPM<=1450)
  @while(speedRPM<targetRPM*.99&&polls<20)
    mill.spin mill.ms mill.tag mill.n mill.status;
    $(targetRPM*3.141592653589793/30) 40 $(polls+1) $polls=tag $speedRPM=rpm;
  @
  @if(speedRPM>=targetRPM*.99)
    mill.feed mill.ms mill.force;
    .075 180 $effort=cut;
    @if(effort>10&&effort<20)
      mill.ms mill.tag;
      $(dwell) 72;
    @
    @Action
    mill.feed mill.ms;
    0 250;
    @
  @
  @while(speedRPM>1&&polls<50)
    mill.spin mill.ms mill.tag mill.n mill.status;
    0 40 $(polls+1) $polls=tag $speedRPM=rpm;
  @
  @if(speedRPM<=1)
    mill.open mill.ms mill.gap;
    .15 600 $doorPos=door;
    @if(doorPos>.145)
      mill.load mill.ms mill.work;
      0 800 $onBed=x;
      @if(onBed<.001)
        Close.check;
        $doorPos=door;
      @
    @
  @
@
