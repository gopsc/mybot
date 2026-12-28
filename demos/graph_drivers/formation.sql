/* A fixed calibration frame can also be supplied through a driver trigger.
   The controller receives the consensus receipt from the GainGraph row. */
CREATE TABLE GraphControl (name String, spec String, pose String);
INSERT INTO GraphControl (name, spec, pose) VALUES
    ('target', '{"mode":"planar_formation","dt":0.05,"max_age_ticks":1,"kp_pos":2,"kp_yaw":3,"max_speed":0.4,"max_yaw_rate":1.5,"radius":0.6}', '[0,0,0]');

CREATE TABLE GainGraph (name String, spec String, obs String, controller String);
INSERT INTO GainGraph (name, spec, obs, controller) VALUES
    ('fuse', '{"algebra":"complex","root":"a","nodes":[{"id":"a","phase_deg":0,"self_weight":0.5},{"id":"b","phase_deg":180,"self_weight":0.5}],"edges":[{"from":"a","to":"b","weight":1},{"from":"b","to":"a","weight":1}]}', '[[0.4,0],[-0.8,0]]', 'target');
