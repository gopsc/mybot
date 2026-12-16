"""Simulator-only steering driver: write the simulated body's yaw rate.

Uses the world ``motion`` device on a ``sim://`` bus (see
``docs/sim-world-spec.md`` §4.5), register ``base+5``: big-endian signed
16-bit, 0.01 deg/s per count. Positive yaw rate turns left (counter-clockwise
seen from above, the simulator's positive yaw); negative turns right. Writing
a rate arms a hold until zero is written to the same register. The driver
never touches real hardware because the HAL routes ``sim://`` to the
in-process simulation world.

Parameters (physical units, deg/s):
- ``yaw_rate`` or ``turn``: signed rate, positive = left
- ``left`` / ``right``: unsigned convenience rates; ``left - right`` is used
  when neither ``yaw_rate`` nor ``turn`` is present
- ``stop = 1`` (or ``halt = 1``): clear only the yaw hold

``Motion.py`` controls forward/lateral speed and height and only writes the
axes named in an action, so both drivers can hold their own axes at the same
time.
"""


class Driver:
    def __init__(self, context):
        self.context = context
        self.fd = -1
        self.address = 0x30
        self.base = 0x30

    def _close(self):
        if self.fd >= 0:
            fd, self.fd = self.fd, -1
            self.context.call("close_handle", fd)

    @staticmethod
    def _word(value):
        raw = int(round(float(value) * 100.0)) & 0xFFFF
        return raw >> 8, raw & 0xFF

    def _write(self, register, value):
        high, low = self._word(value)
        self.context.call("i2c_transfer", self.fd, self.address, [register, high, low], 0)

    def build(self, data):
        self._close()
        self.address = int(str(data["address"]), 0)
        self.base = int(str(data.get("base", data["address"])), 0)
        path = data.get("path", "sim://spider")
        opened = self.context.call("i2c_open", path)
        if isinstance(opened, bool) or not isinstance(opened, int) or opened < 0:
            return {"result": "ERR", "message": self.context.call("last_error") or "Failed to open steering bus"}
        self.fd = opened
        return {"result": "OK"}

    @staticmethod
    def _rate(data):
        if "yaw_rate" in data:
            return float(data["yaw_rate"])
        if "turn" in data:
            return float(data["turn"])
        return float(data.get("left", 0.0)) - float(data.get("right", 0.0))

    def call(self, data):
        if self.fd < 0:
            return {"result": "ERR", "message": "Steering bus not opened (build first)"}
        if data.get("stop") or data.get("halt"):
            self._write(self.base + 5, 0.0)
            return {"result": "OK", "yaw_rate": 0.0}
        rate = self._rate(data)
        self._write(self.base + 5, rate)
        return {"result": "OK", "yaw_rate": rate}

    def read(self, data):
        if self.fd < 0:
            return {"result": "ERR", "message": "Steering bus not opened (build first)"}
        raw = self.context.call("i2c_transfer", self.fd, self.address, [], 8)
        if not isinstance(raw, (bytes, list)) or len(raw) != 8:
            return {"result": "ERR", "message": "Steering register read failed"}
        value = (raw[4] << 8) | raw[5]
        rate = (value - 0x10000 if value & 0x8000 else value) / 100.0
        return {"result": "OK", "yaw_rate": rate}

    def destroy(self, data):
        self._close()
        return {"result": "OK"}
