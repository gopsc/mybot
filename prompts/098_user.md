# 用户偏好

蜘蛛机器人的移动脚本约定（用 run_action_script 传入相对脚本根的路径）：
- 前进：spider/walk-fl.mt
- 后退：spider/walk-bl.mt
- 左转：spider/left-turn.mt
- 右转：spider/rght-turn.mt

转向脚本必须通过 vars 注入幅度变量 D（旋转角度，单位度，最大 45），
脚本内无默认值，不注入会执行失败。例如左转 30 度：
run_action_script(script="spider/left-turn.mt", vars={"D": "30"})。

说明：spider/left-f.mt 与 spider/rght-b.mt 为绕边转弯脚本，不代表前进/后退。
