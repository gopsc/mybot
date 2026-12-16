# Simulator-driven walk: the same wave gait as walk-fl.mt plus the
# simulator-only motion driver (forward 0.40 m/s) for actual travel.
# Leg servos animate only; the motion hold moves the body until the final row.
# 前进爬行步态（wave gait）：四条腿按 rb → rf → lb → lf 依次相差 90° 相位。
# 任一时刻只有一条腿抬起前摆（该腿大腿角为 26°），其余三条腿着地后蹬。
# 髋关节只在 [58, 90] 内摆动：s1/s5 上限为 90，s3/s7 为反向安装，
# 因此不再使用会撞上限位的 >90 指令。16 行 × 50 ms = 0.8 s 一个周期。
# 只驱动 s1..s8（髋/大腿）；云台 s9/s10 与爪夹 s11..s14 保持原位。
@Action
s1.A s2.A s3.A s4.A s5.A s6.A s7.A s8.A spk.delay motion.forward;
58 0 79 0 90 0 69 0 50 0.40;
66 26 77 0 87 0 66 0 50 0.40;
74 26 74 0 85 0 63 0 50 0.40;
82 26 71 0 82 0 61 0 50 0.40;
90 0 69 0 79 0 58 0 50 0.40;
87 0 66 0 77 0 66 26 50 0.40;
85 0 63 0 74 0 74 26 50 0.40;
82 0 61 0 71 0 82 26 50 0.40;
79 0 58 0 69 0 90 0 50 0.40;
77 0 66 26 66 0 87 0 50 0.40;
74 0 74 26 63 0 85 0 50 0.40;
71 0 82 26 61 0 82 0 50 0.40;
69 0 90 0 58 0 79 0 50 0.40;
66 0 87 0 66 26 77 0 50 0.40;
63 0 85 0 74 26 74 0 50 0.40;
61 0 82 0 82 26 71 0 50 0.40;
58 0 79 0 90 0 69 0 50 0;
@
