# 移动头部摄像头云台，需定义H（水平差异，最大45，最小-45）和V（垂直差异，最大45，最小-45），可为负数

@Vars
name   value;
  H0      90;
#  H       10;	# 水平差异
  V0      90;
#  V       10;   # 垂直差异
wait     100;	# 等候时间
@
@Action
   s9.A   s10.A  spk.F  spk.delay;
$(H0+H) $(V0+V)     10     $(wait);
@
