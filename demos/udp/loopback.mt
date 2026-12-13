@Action
receiver.open;
1;
@
@Action
sender.open;
1;
@
@Action
sender.send_hex;
$("00FF80");
@
@Action
receiver.recv_hex;
1;
@
@Action
sender.close receiver.close;
1 1;
@
