-- UDP loopback demonstration. Start both endpoints explicitly with MT.
CREATE TABLE Udp (
    name String,
    bind_host String,
    bind_port Number,
    peer_host String,
    peer_port Number
);
INSERT INTO Udp (name, bind_host, bind_port, peer_host, peer_port)
VALUES ('receiver', '127.0.0.1', 19000, '', 0);
INSERT INTO Udp (name, bind_host, bind_port, peer_host, peer_port)
VALUES ('sender', '127.0.0.1', 0, '127.0.0.1', 19000);
