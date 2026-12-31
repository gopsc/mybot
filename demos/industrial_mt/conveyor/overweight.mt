# Halt before the ram when a parcel exceeds the maximum safe push rating.
@Vars
name value;
weight 0;
elapsed 0;
@
@while(weight<=2.8&&elapsed<2)
  line.speed line.ms line.clock line.scale;
  .18 20 $elapsed=t $weight=weight;
@
@if(weight>2.8)
  line.speed line.ram line.ms line.tag;
  0 0 420 91;
@
