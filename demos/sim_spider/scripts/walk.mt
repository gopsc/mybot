# 交替爬行步态（wave gait）：四条腿相位错开 90°，同一时刻只有一条腿抬起前摆，
# 另外三条钉在地面缓慢后蹬，机身因此平稳前进。
@Action
spider.hip spider.thigh spider.claw spider.yaw spider.pitch spider.phase t0.ms;
        90         60         25         90         90          0       90;
        90         60         25         90         90         30       90;
        90         60         25         90         90         60       90;
        90         60         25         90         90         90       90;
        90         60         25         90         90        120       90;
        90         60         25         90         90        150       90;
        90         60         25         90         90        180       90;
        90         60         25         90         90        210       90;
        90         60         25         90         90        240       90;
        90         60         25         90         90        270       90;
        90         60         25         90         90        300       90;
        90         60         25         90         90        330       90;
@

# 收尾：落回中立站姿，四脚着地（步态循环里任意相位都有一条腿在空中）
@Action
spider.hip spider.thigh spider.claw spider.yaw spider.pitch t0.ms;
        90         60         25         90         90      200;
@
