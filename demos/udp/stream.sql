-- Local-only preview. Starts on activation, stops on deactivation.
INCLUDE '_stream.mt';

-- Open the camera during activation, before the daemon can capture its first frame.
CREATE TABLE Camera (name String, path String, width Number, height Number, open_on_build Number);
INSERT INTO Camera (name, path, width, height, open_on_build) VALUES ('spider_cam', 'sim://spider', 640, 480, 1);

CREATE TABLE VideoStream (name String, peer_host String, peer_port Number, quality Number);
INSERT INTO VideoStream (name, peer_host, peer_port, quality) VALUES ('preview', '127.0.0.1', 9000, 75);

CREATE TABLE Daemon (name String, target String, interval Number);
INSERT INTO Daemon (name, target, interval) VALUES ('video_task', 'Stream', 100);
