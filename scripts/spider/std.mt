# 蜘蛛机器人的标准站立动作
#
@Vars
name   value;
 pos      45;
wait     200;
@
@Action
  s1.A  s2.A    s3.A  s4.A    s5.A  s6.A    s7.A  s8.A  spk.F  spk.delay;	# column name
$(pos)     -  $(pos)     -  $(pos)     -  $(pos)     -     10    $(wait);	# stand
@
