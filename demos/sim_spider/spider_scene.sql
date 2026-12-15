/*
 * 场景附属实例用的包装结构：原样引入 spider_sim.sql 的 14 路舵机、
 * PCA9685 与仿真总线，只追加一条普通 Daemon，周期执行已有动作脚本
 * scripts/walk-fl.mt。不复制拓扑，也不另写步态。
 *
 * 非主实例没有 Camera 权限，但 Camera 表保留是为了继续使用同一份
 * spider_sim.sql；不调用抓图即可。
 */
INCLUDE 'spider_sim.sql';

CREATE TABLE Daemon (name String, target String, interval Number);
INSERT INTO Daemon (name, target, interval) VALUES ('walk', 'scripts/walk-fl.mt', 1);
