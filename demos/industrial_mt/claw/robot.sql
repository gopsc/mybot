CREATE TABLE I2C (name String, path String);
INSERT INTO I2C (name, path) VALUES ('line', 'sim://pickup');
CREATE TABLE PCA9685 (name String, I2C String, address String);
INSERT INTO PCA9685 (name, I2C, address) VALUES ('pwm', '$line', '0x40');

CREATE TABLE Servo (name String, max Number, min Number, offset Number, controller String, channel Number);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('slew',90,0,0,'pwm',11);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('lift',90,0,0,'pwm',12);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('jaw',90,0,0,'pwm',13);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('hip1',-90,0,0,'pwm',8);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('leg1',90,0,0,'pwm',9);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('pad1',90,0,0,'pwm',10);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('hip2',90,0,0,'pwm',6);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('leg2',90,0,0,'pwm',5);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('pad2',90,0,0,'pwm',4);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('hip3',-90,0,0,'pwm',14);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('leg3',90,0,0,'pwm',15);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('pad3',90,0,0,'pwm',7);

CREATE TABLE PartGauge (name String, I2C String);
INSERT INTO PartGauge (name, I2C) VALUES ('gauge', '$line');
