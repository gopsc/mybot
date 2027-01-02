# Commission the optical gauge. Each ticket records the ID visible at row entry.
@Vars
name value;
serial 0x1.8p+2;
zero 0;
@
@Struct(batch)
{"ids":[0,0],"n":0}
@
@Reflex(Ticket)
  @Vars
  name value;
  seq 9;
  @
  logbook.sample logbook.ticket logbook.write;
  $(seq) $("private "+seq) $batch.ids[0]=sample;
@
@Action
line.tag logbook.ticket line.get logbook.sample line.ms;
0x7 $("sample "+serial) $serial=tag - 100;
$(+serial-(-1)) - - $(serial) -;
@
@if(!(serial!=8)&&(serial==8||serial/zero>0))
  @Action
  Ticket.last;
  $batch.ids[1]=sample;
  @
  @Action
  logbook.ticket logbook.sample;
  $("batch "+batch.ids[0]) $(batch.ids[1]);
  @
@
@Parallel
  @Action
  logbook.sample logbook.set;
  10 $serial=sample;
  11 -;
  @
  @Action
  logbook.sample logbook.set;
  $(serial) $serial=sample;
  @
@
@Action
logbook.ticket logbook.sample;
$("committed "+serial) $(serial);
@
@Action
line.speed line.ms;
.12 600;
0 350;
@
