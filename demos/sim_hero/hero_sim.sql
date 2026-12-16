/*
 * 游侠主角 · 仿真结构（总线舵机 SCSCL，UART sim://hero）
 *
 * 与真机同构：UART 总线 + 6 路 SCSCL 总线舵机（站号 1..6），
 * 驱动由 dnfs basic 的 UART.py / SCSCL.lua / Timer.lua 提供。
 * 与真机唯一区别是 UART 路径改成 sim://hero：HAL 把该路由到进程内
 * SimWorld 的 SCSCLSim，按 FT-SCS 帧写入关节目标，不需要 --allow-hardware。
 *
 * 通道分配（位置值 0..1023，512 约等于 90 度）：
 *   1 left_hip   2 left_knee   3 left_foot
 *   4 right_hip  5 right_knee  6 right_foot
 */
CREATE TABLE UART (
	name  String,
	path  String,
	baud  String,
	proto String
);
INSERT INTO UART (name, path, baud, proto)
  VALUES ('hero-uart', 'sim://hero', '1000000', 'sim');

CREATE TABLE SCSCL (
	name       String,
	UART       String,
	id         String,
	max        String,
	min        String,
	offset     String,
	allow_burn String
);
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('left_hip',   '$hero-uart', '1', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('left_knee',  '$hero-uart', '2', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('left_foot',  '$hero-uart', '3', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_hip',  '$hero-uart', '4', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_knee', '$hero-uart', '5', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_foot', '$hero-uart', '6', '1023', '0', '0', '0');

/* Simulator-only locomotion bus: Motion.py / Steer.py write the world's
 * `motion` device registers on sim://hero (I2C address 0x30). */
CREATE TABLE I2C (
	name  String,
	path  String,
	proto String
);
INSERT INTO I2C (name, path, proto) VALUES ('i2c-hero', 'sim://hero', 'sim');

CREATE TABLE Motion (
	name    String,
	I2C     String,
	address String,
	path    String
);
INSERT INTO Motion (name, I2C, address, path)
  VALUES ('motion', '$i2c-hero', '0x30', 'sim://hero');

CREATE TABLE Steer (
	name    String,
	I2C     String,
	address String,
	path    String
);
INSERT INTO Steer (name, I2C, address, path)
  VALUES ('steer', '$i2c-hero', '0x30', 'sim://hero');

/* 动作节拍：beat.delay */
CREATE TABLE Timer (
	name String
);
INSERT INTO Timer (name) VALUES ('beat');
