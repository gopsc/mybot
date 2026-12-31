"""Single-tick gauge and inspection log port on the simulated wrist."""

import json
import struct


class Driver:
    def __init__(self, context):
        self.context = context
        self.fd = -1

    def build(self, data):
        if data["path"] != "sim://gauge":
            raise ValueError("inspection requires sim://gauge")
        self.fd = self.context.call("i2c_open", data["path"])
        if self.fd < 0:
            raise OSError(self.context.call("last_error"))
        self.tick = 0
        return {"result": "OK"}

    def _transfer(self, address, payload, size=0):
        reply = self.context.call("i2c_transfer", self.fd, address, list(payload), size)
        if not isinstance(reply, list) or len(reply) != size:
            raise OSError(self.context.call("last_error"))
        return bytes(reply)

    def call(self, data):
        record = {"result": "OK"}
        if "x" in data:
            x, y, z = (float(data[key]) for key in ("x", "y", "z"))
            if not (-0.1 <= x <= 0.1 and -0.1 <= y <= 0.1 and -0.003 <= z <= 0.05):
                raise ValueError("position exceeds gauge travel")
            self._transfer(0x15, struct.pack(">6d", x, y, z, 0, 0, 0))
            self._transfer(0x16, [1])
            self.tick += 1
            record["command"] = [x, y, z]
        if "trial" in data:
            if data["trial"] not in (1, 2):
                raise ValueError("unknown trial number")
            record["trial"] = data["trial"]
        if "verdict" in data:
            if data["verdict"] not in ("accept", "reject") or data["number"] not in range(1, 7):
                raise ValueError("invalid inspection record")
            record.update(verdict=data["verdict"], number=data["number"], display=data["display"])
        if "report" in data:
            record["report"] = json.loads(data["report"])
        record["tick"] = self.tick
        record["force"] = struct.unpack(">d", self._transfer(0x14, [0], 8))[0]
        return record

    def safe(self, data):
        self._transfer(0x15, struct.pack(">6d", 0, 0, 0.03, 0, 0, 0))
        return {"result": "OK"}

    def destroy(self, data):
        if self.fd >= 0:
            self.context.call("close_handle", self.fd)
            self.fd = -1
        return {"result": "OK"}
