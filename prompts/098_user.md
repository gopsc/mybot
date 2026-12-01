# 用户偏好

蜘蛛机器人的移动脚本约定（用 run_action_script 传入相对脚本根的路径）：
- 前进：spider/walk-fl.mt
- 后退：spider/walk-bl.mt
- 左转：spider/left-turn.mt
- 右转：spider/rght-turn.mt

转向脚本必须通过 vars 注入幅度变量 D（旋转角度，单位度，最大 45），
脚本内无默认值，不注入会执行失败。例如左转 30 度：
run_action_script(script="spider/left-turn.mt", vars={"D": "30"})。

头部摄像头云台移动（调整相机朝向，不是机体移动）：spider/head-mv.mt
（s9 水平、s10 垂直，中位均为 90 度）。
必须通过 vars 同时注入 H（水平差异）和 V（垂直差异），范围 -45 到 45，可为负数；
方向约定：H 为正往左、为负往右；V 为正往下、为负往上。
不需要移动的方向传 0，缺任一个都会执行失败。例如：
run_action_script(script="spider/head-mv.mt", vars={"H": "10", "V": "-5"})。

说明：spider/left-f.mt 与 spider/rght-b.mt 为绕边转弯脚本，不代表前进/后退。
