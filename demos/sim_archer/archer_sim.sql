/* Archer NPC: Hero-compatible six body servos and simulator motion adapter. */
CREATE TABLE UART (name String, path String, baud String, proto String);
INSERT INTO UART (name, path, baud, proto)
  VALUES ('archer-uart', 'sim://archer', '1000000', 'sim');
CREATE TABLE SCSCL (name String, UART String, id String, max String, min String, offset String, allow_burn String);
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn) VALUES ('left_hip', '$archer-uart', '1', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn) VALUES ('left_knee', '$archer-uart', '2', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn) VALUES ('left_foot', '$archer-uart', '3', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn) VALUES ('right_hip', '$archer-uart', '4', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn) VALUES ('right_knee', '$archer-uart', '5', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn) VALUES ('right_foot', '$archer-uart', '6', '1023', '0', '0', '0');
CREATE TABLE I2C (name String, path String, proto String);
INSERT INTO I2C (name, path, proto) VALUES ('i2c-archer', 'sim://archer', 'sim');
CREATE TABLE Motion (name String, I2C String, address String, path String);
INSERT INTO Motion (name, I2C, address, path) VALUES ('motion', '$i2c-archer', '0x30', 'sim://archer');
CREATE TABLE Steer (name String, I2C String, address String, path String);
INSERT INTO Steer (name, I2C, address, path) VALUES ('steer', '$i2c-archer', '0x30', 'sim://archer');
CREATE TABLE Timer (name String);
INSERT INTO Timer (name) VALUES ('beat');
