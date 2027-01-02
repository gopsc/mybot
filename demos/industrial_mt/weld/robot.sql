CREATE TABLE Welder (name String);
INSERT INTO Welder (name) VALUES ('press');
CREATE TABLE Gauge (name String);
INSERT INTO Gauge (name) VALUES ('meter');
CREATE TABLE Sample (name String, trigger String, controller String);
INSERT INTO Sample (name, trigger, controller) VALUES ('probe', 'press', 'meter');
INCLUDE '_interlock.mt';
CREATE TABLE Daemon (name String, target String, interval Number);
INSERT INTO Daemon (name, target, interval) VALUES ('watchdog', 'Watch', 5);
