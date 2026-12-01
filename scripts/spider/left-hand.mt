# 控制蜘蛛机器人举起左手（左前方），同时需要额外的支撑


# 定义哪个关节是要举起的手，以及哪个关节是要伸出的平衡脚
@Alias
name      alias;
main_hand    s6;
 sub_foot    s3;
main_hand_x  s8;
 sub_foot_x  s1;
@

@Include
path;
up-hand.mt;
@
