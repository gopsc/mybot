@Include
path;
_motion.mt;
@
@Struct(batch)
{"i":0,"placed":[[],[]],"alarm":0,"held":[0,0]}
@
@while(batch.i<2&&batch.alarm==0)
  @Vars
  name value;
  slot $(batch.i%plan.slots);
  layer $((batch.i-slot)/plan.slots);
  src $(poses.infeed[plan.order[batch.i]]);
  dest $(plan.azimuth[slot]);
  @
  # Reject the recipe before picking if a requested base or wrist
  # target would exceed the smaller of their two travel limits.
  @if(dest>1.5||dest<-1.5)
    arm.ms arm.tag arm.code;
    200 401 $batch.alarm=tag;
  @
  @if(batch.alarm==0)
    move.az move.level;
    $(src) 0;
    - 1;
    @Action
    arm.grip arm.ms arm.sensor;
    $(plan.stroke) 150 $batch.held=held;
    @
    @if(batch.held[plan.order[batch.i]]!=1)
      arm.grip arm.ms arm.tag arm.code;
      0 150 402 $batch.alarm=tag;
      @Action
      move.az;
      $(src);
      @
    @
    @if(batch.alarm==0)
      move.az move.level move.samples;
      $(src) 0 30;
      $(dest) 0 95;
      - $(2+layer) 30;
      @Action
      arm.grip arm.ms arm.xyz;
      0 240 $batch.placed[batch.i]=parts;
      @
      @Action
      move.az;
      $(dest);
      @
      @Action
      arm.tag arm.next;
      $(batch.i+1) $batch.i=tag;
      @
    @
  @
@
@Action
arm.ms;
500;
@
