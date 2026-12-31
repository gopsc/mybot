CREATE TABLE I2C (name String, path String);
INSERT INTO I2C (name,path) VALUES ('line','sim://sort');
CREATE TABLE PCA9685 (name String, I2C String, address String);
INSERT INTO PCA9685 (name,I2C,address) VALUES ('pwm','$line','0x40');
CREATE TABLE Servo (name String, max Number, min Number, offset Number, controller String, channel Number);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('port',90,0,0,'pwm',11);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('elbowA',90,0,0,'pwm',12);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('auxA',90,0,0,'pwm',13);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('starboard',-90,0,0,'pwm',14);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('elbowB',90,0,0,'pwm',15);
INSERT INTO Servo (name,max,min,offset,controller,channel) VALUES ('auxB',90,0,0,'pwm',7);

CREATE TABLE BME280 (name String, I2C String, address String);
INSERT INTO BME280 (name,I2C,address) VALUES ('climate','$line','0x76');
CREATE TABLE BH1750 (name String, I2C String, address String, trigger String);
INSERT INTO BH1750 (name,I2C,address,trigger) VALUES ('overhead','$line','0x23','climate');
INSERT INTO BH1750 (name,I2C,address,trigger) VALUES ('shadow','$line','0x5c','climate');
CREATE TABLE CrateGauge (name String, I2C String);
INSERT INTO CrateGauge (name,I2C) VALUES ('pallet','$line');
