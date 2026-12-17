/* Warrior NPC companion: six SCSCL body servos, matching Hero order. */
/* Six SCSCL channels mirror the Hero/Queen leg order (positions 0..1023). */
CREATE TABLE UART (
    name String,
    path String,
    baud String,
    proto String
);
INSERT INTO UART (name, path, baud, proto)
  VALUES ('warrior-uart', 'sim://warrior', '1000000', 'sim');
CREATE TABLE SCSCL (
    name String,
    UART String,
    id String,
    max String,
    min String,
    offset String,
    allow_burn String
);
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('left_hip',   '$warrior-uart', '1', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('left_knee',  '$warrior-uart', '2', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('left_foot',  '$warrior-uart', '3', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_hip',  '$warrior-uart', '4', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_knee', '$warrior-uart', '5', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_foot', '$warrior-uart', '6', '1023', '0', '0', '0');

/* Motion adapter used by the simulator's autonomous NPC brain. */
CREATE TABLE I2C (
    name String,
    path String,
    proto String
);
INSERT INTO I2C (name, path, proto) VALUES ('i2c-warrior', 'sim://warrior', 'sim');
CREATE TABLE Motion (
    name String,
    I2C String,
    address String,
    path String
);
INSERT INTO Motion (name, I2C, address, path)
  VALUES ('motion', '$i2c-warrior', '0x30', 'sim://warrior');
CREATE TABLE Steer (
    name String,
    I2C String,
    address String,
    path String
);
INSERT INTO Steer (name, I2C, address, path)
  VALUES ('steer', '$i2c-warrior', '0x30', 'sim://warrior');
CREATE TABLE Timer (name String);
INSERT INTO Timer (name) VALUES ('beat');
