# Shoulder/elbow angles (rad) for a common radius of 0.3764306 m.
# Heights are 190 mm clear, 25 mm pick and 57/107 mm release.
@Struct(poses)
{
  "s":[0.93436402,0.46311407,0.56376743,0.71396520],
  "e":[-1.65699999,-1.56744811,-1.61194952,-1.65540617],
  "infeed":[-0.29654581,0.29654581]
}
@
# Interpolate from the previous setpoint using 20 ms samples of a cubic.
# Counter-rotate the wrist to keep the workpiece parallel to the pallet.
@Reflex(move)
  @Struct(prev)
  []
  @
  @Vars
  name value;
  az 0;
  level 0;
  samples 30;
  j 0;
  u $((j+1)/samples);
  w $(u*u*(3-2*u));
  base $(prev[0]+w*(az-prev[0]));
  upper $(prev[1]+w*(poses.s[level]-prev[1]));
  lower $(prev[2]+w*(poses.e[level]-prev[2]));
  @
  arm.read;
  $prev=target;
  @while(j<samples)
    arm.yaw arm.shoulder arm.elbow arm.pitch arm.roll arm.turn arm.ms arm.tag arm.index;
    $(base) $(upper) $(lower) $(-upper-lower) 0 $(-base) 20 $(j+1) $j=tag;
  @
  arm.ms;
  120;
@
