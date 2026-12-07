# 四足蜘蛛仿真演示：12 个腿关节 + 云台 yaw/pitch
# 每行先写舵机角度，再由 t0.ms 停顿，让 serve 的 15 Hz 流把画面推到下一姿态。
# 舵机角度范围 0..180；云台以 0/10 做小幅抬头与侧摆。
@Action
spider.hip spider.thigh spider.knee spider.yaw spider.pitch t0.ms;
        90         60         25          0         0      180;
        70         45         35         30         0      180;
        90         60         25          0         0      180;
       110         75         15          0        10      180;
        90         60         25          0         0      180;
        90         60         25          0         0      180;
@