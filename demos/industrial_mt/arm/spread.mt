# Verify wrist roll travel at clearance, then load two adjacent slots in reverse order.
@Struct(plan)
{"order":[1,0],"slots":2,"azimuth":[1.01065441,1.32936993],"stroke":0.017}
@
@Action
arm.roll arm.ms;
0.08 160;
-0.08 -;
0 -;
@
@Include
path;
_palletize.mt;
@
