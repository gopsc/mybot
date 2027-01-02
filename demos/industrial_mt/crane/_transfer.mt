# One tick = 40 ms. Tension measured after a 400 ms stationary preload.
@Struct(s)
{}
@
@Vars
name value;
trip 0.23;
kp 1.4;
ks 3.2;
alarmCode 0;
@
@Reflex(transit)
  @Vars
  name value;
  ux $(kp*(job.x-s.x)+ks*s.sx);
  uy $(kp*(job.y-s.y)+ks*s.sy);
  @
  @if(s.tick>=60&&s.tick<63)
    crane.vx crane.vy crane.wind crane.ticks;
    $(ux) $(uy) $(job.gust) 1;
  @
  @if(s.tick<60||s.tick>=63)
    crane.vx crane.vy crane.ticks;
    $(ux) $(uy) 1;
  @
@
@Action
crane.down crane.ticks crane.read;
$(job.ballast) 10 $s=sample;
@
@if(s.tension>30)
  # Do not raise or traverse when the stationary load exceeds 30 N.
  crane.vx crane.vy crane.down crane.ticks crane.alarm crane.code;
  0 0 $(job.ballast) 10 1 $alarmCode=alarm;
@
@if(alarmCode==0)
  # Raise 150 mm at 0.15 m/s under the measured static load.
  @while(s.tick<35)
    crane.length crane.ticks crane.read;
    $(0.60-(s.tick-9)*0.006) 1 $s=sample;
  @
  # Position error drives travel. Move the trolley toward the deflected
  # load to remove swing energy. The gust affects only the test interval.
  @while(s.tick<205&&s.sway<=trip)
    transit.out;
    $s=sample;
  @
  @if(s.sway>trip)
    # Cancel the destination and capture the actual trolley position.
    # Damp there with the hoist still raised, keeping the load clear.
    crane.vx crane.vy crane.ticks crane.alarm crane.cx crane.cy crane.code crane.read;
    0 0 1 2 $stopX=sample.x $stopY=sample.y $alarmCode=alarm $s=sample;
    @while(s.tick<270)
      crane.vx crane.vy crane.ticks crane.read;
      $(kp*(stopX-s.x)+ks*s.sx) $(kp*(stopY-s.y)+ks*s.sy) 1 $s=sample;
    @
  @
  @if(alarmCode==0)
    # Lower only after the transit completes without a sway trip.
    @while(s.tick<230)
      crane.vx crane.vy crane.length crane.ticks crane.read;
      $(kp*(job.x-s.x)+ks*s.sx) $(kp*(job.y-s.y)+ks*s.sy) $(0.45+(s.tick-204)*0.006) 1 $s=sample;
    @
  @
  crane.vx crane.vy crane.ticks;
  0 0 12;
@
