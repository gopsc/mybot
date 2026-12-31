"""Spherical-inertia spindle with three differently mounted attitude sensors."""
import json
import math

from pymybot.gain_graph import multiply, propagate_rates, zyx_quaternion

C = math.sqrt(0.5)
FRAMES = ([1, 0, 0, 0], [C, C, 0, 0], [C, 0, C, 0])
DT = 0.01
INERTIA = 0.012  # kg m² about each body axis


class Driver:
    def __init__(self, context):
        self.tick = 0

    def build(self, data):
        self.q = zyx_quaternion(0.25, 0.10, -0.22)
        self.rate = [0, 0, 0]
        self.drilled = False
        return {"result": "OK"}

    def call(self, data):
        if "drill" in data:
            self.drilled = True
            return {"result": "OK", "drilled_at": self.tick, "truth": self.q, "rate": self.rate}
        if "torque" in data:
            torque = json.loads(data["torque"])
            self.rate = [r + DT * t / INERTIA for r, t in zip(self.rate, torque, strict=True)]
            self.q = propagate_rates(self.q, [self.rate], DT, "so3_body")
            self.tick += 1
            return {"result": "OK", "next_tick": self.tick, "torque_nm": torque}

        obs = []
        for i, frame in enumerate(FRAMES):
            # Deterministic angular ripple and alternating quaternion signs.
            noise = zyx_quaternion(0.0002 * math.sin(self.tick / 8 + 2 * i), 0, 0)
            local = multiply(frame, multiply(self.q, noise))
            obs.append([-x for x in local] if (self.tick + i) % 2 else local)
        sample = {"obs": obs, "rate": self.rate, "speed": math.hypot(*self.rate), "drilled": self.drilled}
        return {"result": "OK", "tick": self.tick, "sample": sample, "truth": self.q}
