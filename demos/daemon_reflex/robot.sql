-- Pure software example: no camera, network or hardware required.
INCLUDE '_behavior.mt';

CREATE TABLE Counter (name String);
INSERT INTO Counter (name) VALUES ('counter');

CREATE TABLE Daemon (name String, target String, interval Number);
INSERT INTO Daemon (name, target, interval) VALUES ('heartbeat', 'Tick', 100);
