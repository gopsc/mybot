"""Read three Y-up mobile poses, write world-frame commands via standard Motion registers."""
import json
import math
import struct


class Driver:
    def __init__(self, context):
        self.context = context
        self.fd = -1

    def build(self, data):
        if data["path"] != "sim://formation":
            raise ValueError("Fleet requires the simulated formation bus")
        self.fd = self.context.call("i2c_open", data["path"])
        if self.fd < 0:
            raise OSError(self.context.call("last_error"))
        self.tick = 0
        return {"result": "OK"}

    def _transfer(self, address, payload, count=0):
        reply = self.context.call("i2c_transfer", self.fd, address, list(payload), count)
        if not isinstance(reply, list) or len(reply) != count:
            raise OSError(self.context.call("last_error"))
        return bytes(reply)

    def _pose(self, i):
        x, _, z, heading = struct.unpack(">4h", self._transfer(0x30+i, [], 8))
        return [x / 1000, z / 1000, heading / 100]

    def _write(self, i, command):
        vx, vy, omega = command
        angle = self._pose(i)[2]
        s, c = math.sin(angle), math.cos(angle)
        values = c*vx + s*vy, -s*vx + c*vy, math.degrees(omega)
        for register, value in zip((1, 3, 5), values):
            self._transfer(0x40+i, struct.pack(">Bh", 0x40+i+register, round(100 * value)))

    def call(self, data):
        if "commands" not in data:
            poses = [self._pose(i) for i in range(3)]
            return {"result": "OK", "sample": {"poses": poses, "obs": [p[:2] for p in poses],
                                               "states": [[p[:2]] for p in poses]}}
        commands = json.loads(data["commands"])
        if (not isinstance(commands, list) or len(commands) != 3 or
                any(not isinstance(c, list) or len(c) != 3 or
                    any(type(v) not in (int, float) for v in c) or
                    not math.hypot(*c[:2]) <= 0.4 + 1e-12 or not abs(c[2]) <= 1.5
                    for c in commands)):
            raise ValueError("invalid fleet command")
        for i in range(3):
            self._write(i, commands[i])
        self._transfer(0x20, [1])
        self.tick += 1
        return {"result": "OK", "next_tick": self.tick, "commands": commands}

    def safe(self, data):
        for i in range(3):
            self._write(i, (0, 0, 0))
        return {"result": "OK"}

    def destroy(self, data):
        if self.fd >= 0:
            self.context.call("close_handle", self.fd)
            self.fd = -1
        return {"result": "OK"}
