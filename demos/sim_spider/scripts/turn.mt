# 原地转向（交替爬行步态）：四条腿照旧错开 90°，但左右两侧反向扫腿，
# 转艏由脚-地摩擦的刚体约束反推。spin = 1 左转、-1 右转。
@Action
spider.hip spider.thigh spider.claw spider.yaw spider.pitch spider.spin spider.phase t0.ms;
        90         60         25         90         90          1          0       90;
        90         60         25         90         90          1         30       90;
        90         60         25         90         90          1         60       90;
        90         60         25         90         90          1         90       90;
        90         60         25         90         90          1        120       90;
        90         60         25         90         90          1        150       90;
        90         60         25         90         90          1        180       90;
        90         60         25         90         90          1        210       90;
        90         60         25         90         90          1        240       90;
        90         60         25         90         90          1        270       90;
        90         60         25         90         90          1        300       90;
        90         60         25         90         90          1        330       90;
@

# 收尾：落回中立站姿，四脚着地
@Action
spider.hip spider.thigh spider.claw spider.yaw spider.pitch t0.ms;
        90         60         25         90         90      200;
@
