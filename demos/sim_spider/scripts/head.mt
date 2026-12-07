# 移动头部摄像头云台：H（水平差异，最大 45，最小 -45）、V（垂直差异，最大 45，最小 -45），可为负数。
# 用法：--var H=30 --var V=-15（agent 里对应 vars）；不注入时 H/V 取默认 0，云台回到中位 90/90。
# 数值是相对中位的差值：H=30 → 偏航 120，V=-20 → 俯仰 70。
@Vars
name value;
  H0   90;
  V0   90;
  H     0;
  V     0;
  wait 120;
@
@Action
spider.hip spider.thigh spider.claw spider.yaw spider.pitch t0.ms;
        90         60         25 $(H0+H)  $(V0+V)      $(wait);
@
