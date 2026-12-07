"""PCA9685 servo driver: angle -> 50 Hz off-value frames.

It speaks the same register protocol as the real board, so the HAL ``sim``
backend decodes each frame with :class:`pymybot.sim.PCA9685Sim` and updates the
world. One call writes 12 leg channels plus gimbal yaw/pitch.
"""
from pymybot.sim import SPIDER_CHANNELS

CHANNEL = {joint: channel for channel, joint in SPIDER_CHANNELS.items()}
LEGS = (("rb", 0), ("lb", 1), ("lf", 2), ("rf", 3))

# Alternating crawl ("wave") gait: the four legs are a quarter cycle apart, so
# exactly one leg swings forward in the air while the other three stay planted
# and push the body backward one notch. Every hip shares the same horizontal
# axis, so no mirrored mounting sign is needed.
LEG_OFFSET = (180.0, 90.0, 270.0, 0.0)   # rb, lb, lf, rf: swing order rf->lb->rb->lf
STRIDE = 30.0       # hip degrees each way
LIFT = 30.0         # thigh degrees folded while a leg swings
SWING = 90.0        # phase degrees a leg spends in the air (25% duty)
# Turning reuses the crawl but sweeps the two sides in opposite directions.
# SIDE is +1 for the left pair (lb, lf) and -1 for the right pair (rb, rf).
SIDE = (-1.0, 1.0, 1.0, -1.0)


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
        spin = float(data.get("spin", 0) or 0)
        for index, (_name, joint) in enumerate(LEGS):
            forward = 0.0
            lift = 0.0
            if phase is not None:
                local = (float(phase) - LEG_OFFSET[index]) % 360.0
                if local < SWING:
                    # swing: lifted, moving from the back to the front
                    forward = -1.0 + 2.0 * local / SWING
                    lift = 1.0
                else:
                    # stance: planted, sweeping backward one notch per cycle
                    forward = 1.0 - 2.0 * (local - SWING) / (360.0 - SWING)
                if spin:
                    forward *= spin * SIDE[index]
            self._write(fd, CHANNEL[joint * 3], hip + STRIDE * forward)
            self._write(fd, CHANNEL[joint * 3 + 1], thigh - LIFT * lift)
            self._write(fd, CHANNEL[joint * 3 + 2], claw)
        self._write(fd, CHANNEL[12], yaw)
        self._write(fd, CHANNEL[13], pitch)
        return {"result": "OK"}

    def destroy(self, data):
        return {"result": "OK"}