/*
 * Queen 仿真结构（总线舵机 SCSCL，UART sim://queen）
 *
 * 与真机同构：UART 总线 + 6 路 SCSCL 总线舵机（站号 1..6），
 * 驱动由 dnfs basic 的 UART.py / SCSCL.lua / Timer.lua 提供。
 * Queen 的 queen.toml 中六个腿部关节索引 0..5 对应 SCSCL 通道 1..6；
 * 腰部与手臂等内部关节不映射到舵机通道。
 * UART 路径 sim://queen 由 HAL 路由到进程内 SimWorld 的 SCSCLSim，
 * 按 FT-SCS 帧写入关节目标，不需要 --allow-hardware。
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
  VALUES ('queen-uart', 'sim://queen', '1000000', 'sim');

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
  VALUES ('left_hip',   '$queen-uart', '1', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('left_knee',  '$queen-uart', '2', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('left_foot',  '$queen-uart', '3', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_hip',  '$queen-uart', '4', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_knee', '$queen-uart', '5', '1023', '0', '0', '0');
INSERT INTO SCSCL (name, UART, id, max, min, offset, allow_burn)
  VALUES ('right_foot', '$queen-uart', '6', '1023', '0', '0', '0');

/* Simulator-only locomotion bus: Motion.py / Steer.py write the world's
 * `motion` device registers on sim://queen (I2C address 0x30). */
CREATE TABLE I2C (
	name  String,
	path  String,
	proto String
);
INSERT INTO I2C (name, path, proto) VALUES ('i2c-queen', 'sim://queen', 'sim');

CREATE TABLE Motion (
	name    String,
	I2C     String,
	address String,
	path    String
);
INSERT INTO Motion (name, I2C, address, path)
  VALUES ('motion', '$i2c-queen', '0x30', 'sim://queen');

CREATE TABLE Steer (
	name    String,
	I2C     String,
	address String,
	path    String
);
INSERT INTO Steer (name, I2C, address, path)
  VALUES ('steer', '$i2c-queen', '0x30', 'sim://queen');

/* 动作节拍：beat.delay */
CREATE TABLE Timer (
	name String
);
INSERT INTO Timer (name) VALUES ('beat');
