# This opening shadows the loading aperture only during the replay.
@Vars
name value;
opening 60;
@
@Action
jaw.angle gauge.ticks gauge.grip;
$(opening) 70 $held=held;
@
