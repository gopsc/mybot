# 控制蜘蛛机器人举起一只手，并伸出平衡脚（手和脚需要定义）

# 定义一些动作变量
@Vars
name       value;
step_sub       1;
step_main      4;
itr           20;
itr_max      200;
itr_max0      20;
stay         500;
target_main  180;
target_sub    90;
 start_main    0;
 start_sub    45;
@

@Action
sub_foot_x.A  s2.A                sub_foot.A  s4.A  s5.A                  main_hand.A   s7.A  main_hand_x.A  s9.A  s10.A  spk.F   spk.delay;	# column name
          45     -   $(start_sub+0*step_sub)     -    45    $(start_main+0*step_main)     45              -    90     90     10 $(itr_max0);	# stand
           -     -   $(start_sub+1*step_sub)     -     -    $(start_main+1*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+2*step_sub)     -     -    $(start_main+2*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+3*step_sub)     -     -    $(start_main+3*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+4*step_sub)     -     -    $(start_main+4*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+5*step_sub)     -     -    $(start_main+5*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+6*step_sub)     -     -    $(start_main+6*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+7*step_sub)     -     -    $(start_main+7*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+8*step_sub)     -     -    $(start_main+8*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+9*step_sub)     -     -    $(start_main+9*step_main)     -               -     -      -     10      $(itr);


           -     -  $(target_sub-9*step_sub)     -     -   $(target_main-9*step_main)     -               -     -      -     10  $(itr_max);
           -     -  $(target_sub-8*step_sub)     -     -   $(target_main-8*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-7*step_sub)     -     -   $(target_main-7*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-6*step_sub)     -     -   $(target_main-6*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-5*step_sub)     -     -   $(target_main-5*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-4*step_sub)     -     -   $(target_main-4*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-3*step_sub)     -     -   $(target_main-3*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-2*step_sub)     -     -   $(target_main-2*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-1*step_sub)     -     -   $(target_main-1*step_main)     -               -     -      -     10      $(itr);

           -     -  $(target_sub-0*step_sub)     -     -   $(target_main-0*step_main)     -               -     -      -    500     $(stay);

           -     -  $(target_sub-1*step_sub)     -     -   $(target_main-1*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-2*step_sub)     -     -   $(target_main-2*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-3*step_sub)     -     -   $(target_main-3*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-4*step_sub)     -     -   $(target_main-4*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-5*step_sub)     -     -   $(target_main-5*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-6*step_sub)     -     -   $(target_main-6*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-7*step_sub)     -     -   $(target_main-7*step_main)     -               -     -      -     10      $(itr);
           -     -  $(target_sub-8*step_sub)     -     -   $(target_main-8*step_main)     -               -     -      -     10      $(itr);

           -     -   $(start_sub+12*step_sub)    -     -    $(start_main+12*step_main)    -               -     -      -     10  $(itr_max);
           -     -   $(start_sub+11*step_sub)    -     -    $(start_main+11*step_main)    -               -     -      -     10      $(itr);
           -     -   $(start_sub+10*step_sub)    -     -    $(start_main+10*step_main)    -               -     -      -     10      $(itr);
           -     -   $(start_sub+9*step_sub)     -     -    $(start_main+9*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+8*step_sub)     -     -    $(start_main+8*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+7*step_sub)     -     -    $(start_main+7*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+6*step_sub)     -     -    $(start_main+6*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+5*step_sub)     -     -    $(start_main+5*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+4*step_sub)     -     -    $(start_main+4*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+3*step_sub)     -     -    $(start_main+3*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+2*step_sub)     -     -    $(start_main+2*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+1*step_sub)     -     -    $(start_main+1*step_main)     -               -     -      -     10      $(itr);
           -     -   $(start_sub+0*step_sub)     -     -    $(start_main+0*step_main)     -               -     -      -     10      $(itr);
@
