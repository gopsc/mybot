/* Simulation only. Each model instance gets its own heartbeat and devices. */
INCLUDE '_wave.mt';

CREATE TABLE I2C (name String, path String, proto String);
INSERT INTO I2C (name, path, proto) VALUES ('fuxi_bus', 'sim://fuxi', 'sim');

CREATE TABLE PCA9685 (name String, I2C String, address String);
INSERT INTO PCA9685 (name, I2C, address) VALUES ('fuxi_pwm', '$fuxi_bus', '0x40');

CREATE TABLE Servo (name String, max String, min String, offset String, controller String, channel String);
INSERT INTO Servo (name, max, min, offset, controller, channel) VALUES ('left_shoulder', 165, 15, 0, 'fuxi_pwm', 0);
INSERT INTO Servo (name, max, min, offset, controller, channel) VALUES ('left_elbow',    165, 55, 0, 'fuxi_pwm', 1);
INSERT INTO Servo (name, max, min, offset, controller, channel) VALUES ('left_wrist',    135, 45, 0, 'fuxi_pwm', 2);
INSERT INTO Servo (name, max, min, offset, controller, channel) VALUES ('right_shoulder',165, 15, 0, 'fuxi_pwm', 3);
INSERT INTO Servo (name, max, min, offset, controller, channel) VALUES ('right_elbow',   165, 55, 0, 'fuxi_pwm', 4);
INSERT INTO Servo (name, max, min, offset, controller, channel) VALUES ('right_wrist',   135, 45, 0, 'fuxi_pwm', 5);

CREATE TABLE Timer (name String);
INSERT INTO Timer (name) VALUES ('wait_pose');

CREATE TABLE Daemon (name String, target String, interval Number);
INSERT INTO Daemon (name, target, interval) VALUES ('idle_wave', 'Wave', 1100);
