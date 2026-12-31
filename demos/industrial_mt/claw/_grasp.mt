# The all-dash jaw device emits 0.0. Hold for 200 ms, then read the contact pair.
@Action
jaw.angle gauge.ticks gauge.grip gauge.load;
-         20          $held=held $torque=torque;
@
