"""PCA9685 servo driver: angle -> 50 Hz off-value frames.

It speaks the same register protocol as the real board, so the HAL ``sim``
backend decodes each frame with :class:`pymybot.sim.PCA9685Sim` and updates the
world. One call writes 12 leg channels plus gimbal yaw/pitch.
"""
import math

from pymybot.sim import SPIDER_CHANNELS

CHANNEL = {joint: channel for channel, joint in SPIDER_CHANNELS.items()}
LEGS = (("rb", 0), ("lb", 1), ("lf", 2), ("rf", 3))

# Diagonal trot. TROT is the body-frame direction per leg (rb+lf swing together,
# lb+rf antiphase). Every hip shares the same horizontal axis, so the servo
# angle moves all four feet the same way: no mirrored mounting sign is needed.
TROT = (1.0, -1.0, 1.0, -1.0)
SWEEP = 30.0   # hip degrees each way
LIFT = 28.0    # thigh degrees folded while the leg swings forward


def _off_value(angle):
    angle = max(0.0, min(180.0, float(angle)))
    width = 0.5 + 2.0 * (angle / 180.0)  # 0.5 ms .. 2.5 ms
    return int(width * 4096 / 20.0)


class Driver:
    def __init__(self, context):
        self.context = context
        self.address = 0x40

    def build(self, data):
        address = data.get("address", "0x40")
        self.address = int(address, 0) if isinstance(address, str) else int(address)
        return {"result": "OK"}

    def _write(self, fd, channel, angle):
        off = _off_value(angle)
        frame = [0x06 + 4 * channel, 0, 0, off & 0xFF, (off >> 8) & 0x0F]
        self.context.call("i2c_transfer", fd, self.address, frame, 0)

    def call(self, data):
        fd = data.get("I2C")
        if not isinstance(fd, int) or fd < 0:
            return {"result": "ERR", "message": "Servo row has no I2C handle"}
        hip = float(data.get("hip", 90))
        thigh = float(data.get("thigh", 60))
        # Third joint of each leg is the claw at the foot (legacy column: knee).
        claw = float(data.get("claw", data.get("knee", 25)))
        yaw = float(data.get("yaw", 0))
        pitch = float(data.get("pitch", -5))
        phase = data.get("phase")
        cos_p = sin_p = 0.0
        if phase is not None:
            angle = math.radians(float(phase))
            cos_p = math.cos(angle)
            sin_p = math.sin(angle)
        for index, (_name, joint) in enumerate(LEGS):
            forward = cos_p * TROT[index]          # +1 front, -1 back
            # A leg swings forward while it is lifted; it plants for the other
            # half of the cycle and sweeps backward, pushing the body forward.
            lift = max(0.0, -sin_p * TROT[index])
            self._write(fd, CHANNEL[joint * 3], hip + SWEEP * forward)
            self._write(fd, CHANNEL[joint * 3 + 1], thigh - LIFT * lift)
            self._write(fd, CHANNEL[joint * 3 + 2], claw)
        self._write(fd, CHANNEL[12], yaw)
        self._write(fd, CHANNEL[13], pitch)
        return {"result": "OK"}

    def destroy(self, data):
        return {"result": "OK"}