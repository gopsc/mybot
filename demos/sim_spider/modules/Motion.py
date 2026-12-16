"""Simulator-only motion source: write the simulated body's velocity.

The world spec declares a ``motion`` device on a ``sim://`` bus (see
``docs/sim-world-spec.md`` §4.5). The structure SQL opens that bus and binds
this driver at the device address; the driver never touches real hardware
because the HAL routes ``sim://`` to the in-process simulation world.

Registers are big-endian signed 16-bit, scaled by 100: ``base+1`` forward
speed (m/s), ``base+3`` lateral speed +right (m/s), ``base+5`` yaw rate
(deg/s), ``base+7`` clearance above the ground (m). This driver accepts the
physical units directly and converts. It only writes the axes present in an
action so a separate ``Steer.py`` can hold the heading at the same time; the
legacy ``speed`` / ``walk`` and ``yaw_rate`` / ``turn`` aliases are accepted.

Each nonzero forward/right write starts one fixed-distance step configured by
the world ``motion`` device's ``step_distance`` (default 0.1 m): the body
moves exactly that far and stops automatically, regardless of how long the
action stays on the same value. Speed (``forward``/``right``) only controls how
quickly the small step completes. Avoid repeating the same nonzero forward/
right cell on later rows (use ``?`` for no-op rows) or each repeat will start
another fixed step. Pass ``stop = 1`` (or ``halt = 1``) to clear forward,
lateral and yaw holds in one call without touching the height register.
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
            return {"result": "ERR", "message": self.context.call("last_error") or "Failed to open motion bus"}
        self.fd = opened
        return {"result": "OK"}

    def call(self, data):
        if self.fd < 0:
            return {"result": "ERR", "message": "Motion bus not opened (build first)"}
        if data.get("stop") or data.get("halt"):
            self._write(self.base + 1, 0.0)
            self._write(self.base + 3, 0.0)
            self._write(self.base + 5, 0.0)
            return {"result": "OK", "forward": 0.0, "right": 0.0, "yaw_rate": 0.0}
        forward = data.get("forward", data.get("speed", data.get("walk")))
        right = data.get("right")
        yaw = data.get("yaw_rate", data.get("turn"))
        # Write only the axes named by this action. Writing defaults would
        # clear a velocity hold owned by another driver (for example Steer).
        if forward is not None:
            self._write(self.base + 1, forward)
        if right is not None:
            self._write(self.base + 3, right)
        if yaw is not None:
            self._write(self.base + 5, yaw)
        if "height" in data:
            self._write(self.base + 7, data["height"])
        return {"result": "OK", "forward": float(forward or 0.0), "right": float(right or 0.0),
                "yaw_rate": float(yaw or 0.0)}

    def read(self, data):
        if self.fd < 0:
            return {"result": "ERR", "message": "Motion bus not opened (build first)"}
        raw = self.context.call("i2c_transfer", self.fd, self.address, [], 8)
        if not isinstance(raw, (bytes, list)) or len(raw) != 8:
            return {"result": "ERR", "message": "Motion register read failed"}

        def word(index):
            value = (raw[index] << 8) | raw[index + 1]
            return (value - 0x10000 if value & 0x8000 else value) / 100.0

        return {"result": "OK", "forward": word(0), "right": word(2),
                "yaw_rate": word(4), "height": word(6)}

    def destroy(self, data):
        self._close()
        return {"result": "OK"}
