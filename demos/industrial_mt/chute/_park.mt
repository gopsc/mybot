# Interrupt the sweep on a bad light or climate sample. Clear the load first.
@if(lux<200||temp>35||rh>75)
    elbowA.angle elbowB.angle port.angle starboard.angle pallet.ticks;
    40           40           90         90              70;
@
# Home both axes. This also returns the raised elbows after a stop.
@Action
port.angle starboard.angle elbowA.angle elbowB.angle pallet.ticks;
90         90              0            0            100;
@
