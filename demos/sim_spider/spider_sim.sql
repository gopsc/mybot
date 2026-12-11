/*
 * 四足蜘蛛 · 仿真结构（sim://spider）
 *
 * 与 dnfs 874 A2/spider1.sql 同构：14 路 Servo(s1..s14) 用 controller=pca9685-0
 * 挂到 PCA9685 控制器，舵机角度先经 Servo.lua 的 offset/限位/反向处理，再由
 * PCA9685.lua 写帧。驱动复用 dnfs basic 的 Servo.lua / PCA9685.lua / Timer.lua。
 *
 * 与真机唯一区别是 I2C 路径改成 sim://spider（proto=sim）：HAL 把该总线路由到
 * 进程内 SimWorld，帧由 PCA9685Sim 解码成关节目标，不需要 --allow-hardware。
 */
CREATE TABLE Alias (
	name  String,
	alias String
);
INSERT INTO Alias (name, alias) VALUES (A, angle);

/* 别名：动作脚本里的 s1.A 等价于 s1.angle */

/* 回声：ServoTo 一类的循环体靠它把算出来的值接回来（dummy.echo -> dummy.grab） */
CREATE TABLE dummy (name String);
INSERT INTO dummy (name) VALUES ('dummy');

CREATE TABLE I2C (
	name String,
	path String,
	proto String
);
INSERT INTO I2C (name, path, proto) VALUES ('i2c-sim', 'sim://spider', 'sim');

CREATE TABLE PCA9685 (
	name    String,
	I2C     String,
	address String
);
INSERT INTO PCA9685 (name, I2C, address) VALUES ('pca9685-0', '$i2c-sim', '0x40');

/*
 * 舵机表：14 路，列与 spider1.sql 完全一致
 *   max        限幅上限（取绝对值，负值表示舵机方向反向）
 *   min        限幅下限（取绝对值，"-" 按 0 处理）
 *   offset     中位漂移（先加 offset 再限幅）
 *   controller 挂载的 PWM 控制器名
 *   channel    PCA9685 输出通道
 * 腿标记：rb=右后 lb=左后 lf=左前 rf=右前；关节 0=髋 1=大腿 2=爪夹
 */
CREATE TABLE Servo (
	name 		String,
	max  		String,
	min  		String,
	offset		String,
	controller	String,
	channel		String
);
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s1,    90,   -, -5,  'pca9685-0', 11);	-- rb0 右后腿·髋
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s2,  180,   -,  0,  'pca9685-0', 12);	-- rb1 右后腿·大腿
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s3,   -90,   -,  30, 'pca9685-0', 8); 	-- lb0 左后腿·髋
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s4,   180,   -,  25, 'pca9685-0', 9); 	-- lb1 左后腿·大腿
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s5,    90,   -,  0,  'pca9685-0', 6);		-- lf0 左前腿·髋
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s6,  180,   -,  0,  'pca9685-0', 5);		-- lf1 左前腿·大腿
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s7,   -90,   -,  30,  'pca9685-0', 14);	-- rf0 右前腿·髋
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s8,   180,   -,  0,  'pca9685-0', 15);	-- rf1 右前腿·大腿
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s9,   180,   -,  0,  'pca9685-0', 3);		-- cam0 云台水平
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s10,  180,   -,  0,  'pca9685-0', 2);		-- cam1 云台垂直
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s11,   180,   -,  0,  'pca9685-0', 13);	-- rb2 右后腿·爪夹
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s12,   180,   -,  0,  'pca9685-0', 10);	-- lb2 左后腿·爪夹
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s13, 180,   -,  55, 'pca9685-0', 4); 	-- lf2 左前腿·爪夹
INSERT INTO Servo (name, max, min, offset, controller, channel)  VALUES  (s14,  180,   -,  0,  'pca9685-0', 7); 	-- rf2 右前腿·爪夹

/* 延时表：spk.F / spk.delay（F 仅占位，Timer.lua 用 delay） */
CREATE TABLE Timer (
	name String
);
INSERT INTO Timer (name) VALUES ('spk');

/* 仿真相机：从同一个 SimWorld 渲染 PNG，capture_image 可直接读取 */
CREATE TABLE Camera (
	name   String,
	path   String,
	width  Number,
	height Number
);
INSERT INTO Camera (name, path, width, height)
  VALUES ('spider_cam', 'sim://spider', 640, 480);
