"""Send a shared camera frame using MYVC v1; no network activity on build/read."""
import secrets

from pymybot.hal import HALManager
from pymybot.udp_camera import MAX_PIXELS, encoded_jpeg, send_jpeg


class Driver:
    def __init__(self, context):
        self.context = context
        self.handle = None
        self.last = {"result": "OK", "status": "idle"}
        self.session = secrets.randbits(64)
        self.sequence = 0

    def build(self, data):
        host, port = HALManager._udp_address(data.get("peer_host", "127.0.0.1"), data.get("peer_port", 9000))
        local, bind_port = HALManager._udp_address(data.get("bind_host", "127.0.0.1"),
                                                   data.get("bind_port", 0), local=True)
        if local.version != host.version:
            raise ValueError("UDP address families must match")
        self.peer = str(host), port
        self.local = str(local), bind_port
        self.quality = HALManager._integer(data.get("quality", 75), 1, 100)
        return self.read(data)

    def read(self, data):
        return self.last.copy()

    def _send_packet(self, packet, remaining):
        return self.context.call("udp_sendto", self.handle, *self.peer, packet, remaining)

    def call(self, data):
        # A direct MT call passes frame_ref. A $daemon reference supplies last.
        source = data if "frame_ref" in data else data.get("last")
        if source is None and "last" in data:
            return {"result": "ERR", "code": "NOT_READY", "message": "Waiting for the first frame"}
        if not isinstance(source, dict) or not isinstance(source.get("frame_ref"), str):
            raise ValueError("VideoStream needs a shared camera frame_ref")
        reference = source["frame_ref"]
        if reference == getattr(self, "previous", None):
            return {"result": "OK", "status": "duplicate", "v0": 0}
        try:
            frame = self.context.frame(reference)
        except LookupError:
            # The camera already advanced; never mislabel another frame as this one.
            return {"result": "ERR", "code": "NOT_READY", "message": "Frame has expired"}
        width, height = frame.size
        if width * height > MAX_PIXELS:
            raise ValueError("Camera exceeds UDP pixel budget")
        jpeg = encoded_jpeg(frame.data, frame.format, quality=self.quality)
        if self.handle is None:
            handle = self.context.call("udp_open", *self.local)
            if handle < 0:
                raise OSError(self.context.call("last_error"))
            self.handle = handle
        sequence = self.sequence
        self.sequence += 1
        sent = send_jpeg(jpeg, self.session, sequence, self._send_packet)
        self.previous = reference
        self.last = {"result": "OK", "status": "sent" if sent else "timeout", "v0": int(sent),
                     "sequence": sequence, "width": width, "height": height, "bytes": len(jpeg)}
        return self.read(data)

    def destroy(self, data):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            if self.context.call("close_handle", handle) != 0:
                raise OSError(self.context.call("last_error"))
        return {"result": "OK"}
