/*
 * 四足蜘蛛 · 仿真结构（sim://spider）
 *
 * 与 dnfs 874 的真实 I2C 结构分开命名：这里总线显式走 HAL sim backend，
 * 不需要 --allow-hardware，也不会碰真实 /dev/i2c-1。
 * 舵机驱动按真实 PCA9685 帧写入；serve 的 SimWorld 解码成关节目标，
 * 再由 sim.subscribe 推给 GUI 的三维场景。
 */
CREATE TABLE I2C (
	name  String,
	path  String,
	proto String
);
INSERT INTO I2C (name, path, proto) VALUES ('i2c-sim', 'sim://spider', 'sim');

/* address 是结构元数据：PCA9685 固定 0x40；通道映射在 Servo.py 里 */
CREATE TABLE Servo (
	name    String,
	I2C     String,
	address String
);
INSERT INTO Servo (name, I2C, address) VALUES ('spider', '$i2c-sim', '0x40');

CREATE TABLE Timer (
	name String
);
INSERT INTO Timer (name) VALUES ('t0');

/* 仿真相机：从同一个 SimWorld 渲染 PNG，capture_image 可直接读取 */
CREATE TABLE Camera (
	name   String,
	path   String,
	width  Number,
	height Number
);
INSERT INTO Camera (name, path, width, height)
  VALUES ('spider-cam', 'sim://spider', 640, 480);