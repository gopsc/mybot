# 回到中立站姿（绑定到 Space 的 keep 事件）；速度保持由系统事件绑定负责清零。
# 本脚本只驱动 s1..s8 做视觉动作，不写 motion / steer 寄存器。
@Action
s1.A s2.A s3.A s4.A s5.A s6.A s7.A s8.A spk.delay;
90 0 90 0 90 0 90 0 300;
@
