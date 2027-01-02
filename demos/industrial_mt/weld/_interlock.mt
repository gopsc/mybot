@Reflex(Watch)
  probe.capture;
  $load=v0;
@
@Reflex(Spot)
  @Vars
  name value;
  stroke .056;
  pulse 100;
  powerW 1100;
  @
  @Action
  press.down press.ms;
  $(stroke) 160;
  @
  @Action
  Watch.sample;
  $force=v0;
  @
  @if(force>=18&&force<=30)
    press.power press.ms;
    $(powerW) $(pulse);
    0 50;
  @
  @if(force<18||force>30)
    press.power press.tag;
    0 99;
  @
  @Action
  press.down press.ms;
  0 200;
  @
@
