"""Four 50 mm radius printing cylinders in a frame rotating at web speed."""
import json
import math


class Driver:
    def __init__(self, context):
        self.tick = 0

    def build(self, data):
        # Angular error relative to the cylinder's nominal quarter-turn offset.
        self.error = [0.08, -0.04, 0.03, -0.07]
        return {"result": "OK"}

    def call(self, data):
        if "print" in data:
            return {"result": "OK", "printed_at": self.tick}
        if "trim" in data:
            rates = json.loads(data["trim"])
            self.error = [angle + 0.02 * rate for angle, rate in zip(self.error, rates, strict=True)]
            self.tick += 1
            if self.tick == 45:
                self.error[3] += 0.045  # Black cylinder slips by 2.25 mm.
            return {"result": "OK", "next_tick": self.tick, "trim_rad_s": rates}

        phase = [angle + i * math.pi / 2 for i, angle in enumerate(self.error)]
        sample = {
            "obs": [[math.cos(a), math.sin(a)] for a in phase],
            "poses": [[0, 0, a] for a in phase],
            "gap_mm": 50 * (max(self.error) - min(self.error)),
        }
        return {"result": "OK", "tick": self.tick, "sample": sample}
