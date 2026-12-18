-- NPC bow-draw visual uses archer_gesture in the articulated model.
-- The simulator schedules the strike, applies distance-based accuracy and
-- returns the archer to rest; this clip is a reusable pose cue for manual play.
@Action
left_hip.position left_knee.position left_foot.position right_hip.position right_knee.position right_foot.position archer_gesture.position beat.delay;
512 512 512 512 512 512 0 60;
512 512 512 512 512 512 34 180;
512 512 512 512 512 512 0 220;
@
