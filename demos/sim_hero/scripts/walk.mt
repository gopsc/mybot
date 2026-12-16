# 单步动作（SCSCL 位置值 0..1023，512 ≈ 90°）：只走一步，7 行 × 120 ms = 0.84 s。
# 步行期间由模拟器专用 motion.forward 持续移动固定 0.1 m（速度 0.12 m/s，约 0.83 s 走完自动停下）；
# 后续行用 ? 不重复触发驱动，末行回到中立站姿等待收步完成。
@Action
left_hip.position left_knee.position left_foot.position right_hip.position right_knee.position right_foot.position beat.delay motion.forward;
512              512               512               512              512               512              120 0.12;
501              634               401               516              512               508              120 ?;
475              826               236               527              512               497              120 ?;
448              813               276               541              512               483              120 ?;
432              614               490               557              512               467              120 ?;
430              512               594               571              512               453              120 ?;
435              512               589               582              512               442              120 ?;
512              512               512               512              512               512              800 ?;
@
