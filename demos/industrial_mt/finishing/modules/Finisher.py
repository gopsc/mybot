"""Wrist I/O, link emulator and geometric setpoint conversion.

The transport follows the seeded burst model in demos/sim_polishing.
The MT caller selects every phase, position, angular speed and torque.
"""
import json
import math
import struct

import numpy as np

from pymybot.gain_graph import zyx_quaternion


def _bursts(generator, shape, cap=None):
    """Independent Markov loss chains carried across frame boundaries."""
    u = generator.random(shape)
    loss = u[0] < 0.2
    consecutive = np.zeros_like(loss, dtype=int)
    drops = np.empty(shape, dtype=bool)
    for k, row in enumerate(u):
        if k:
            bad = row >= 0.25 if cap is None else row < 0.75
            loss = np.where(loss, bad, row < 1/16)
        drops[k] = loss if cap is None else loss & (consecutive < cap)
        consecutive = np.where(drops[k], consecutive + 1, 0)
    return drops


def _vector(raw, size, limit):
    values = json.loads(raw)
    if (not isinstance(values, list) or len(values) != size or
            any(type(v) not in (int, float) or not -limit <= v <= limit for v in values)):
        raise ValueError("invalid or out-of-bounds vector")
    return values


class Driver:
    def __init__(self, context):
        self.context = context
        self.fd = -1

    def build(self, data):
        if data["path"] != "sim://wrist":
            raise ValueError("simulated wrist bus required")
        self.fd = self.context.call("i2c_open", data["path"])
        if self.fd < 0:
            raise OSError(self.context.call("last_error"))
        streams = [np.random.default_rng(s) for s in
                   np.random.SeedSequence([int(data["seed"]), 0]).spawn(10)]
        self.delay = streams[4].integers(2, 7, 500)
        self.loss = _bursts(streams[6], (500,))
        self.latency = streams[7].integers(1, 5, (500, 12, 4), dtype=np.int8)
        self.drops = _bursts(streams[9], (6000, 4), cap=2).reshape(self.latency.shape)
        self.arrivals = {}
        self.tick = 0
        return {"result": "OK"}

    def _transfer(self, address, payload, amount=0):
        reply = self.context.call("i2c_transfer", self.fd, address, list(payload), amount)
        if not isinstance(reply, list) or len(reply) != amount:
            raise OSError(self.context.call("last_error"))
        return bytes(reply)

    def _read(self, address, count):
        raw = b"".join(self._transfer(address, [offset], min(16, 8 * count - offset))
                       for offset in range(0, count * 8, 16))
        return list(struct.unpack(f">{count}d", raw))

    def _sample(self, k, data):
        # Minimum-jerk interpolation within the requested segment.
        u, sweep, span = (float(data[key]) for key in ("progress", "sweep_rad", "seconds"))
        start, end = float(data["start_z"]), float(data["end_z"])
        if not (0 <= u <= 1 and 0.02 <= span <= 60 and -0.1 <= start <= 0.1 and -0.1 <= end <= 0.1):
            raise ValueError("invalid waypoint")
        blend = u**3 * (10 + u * (-15 + 6*u))
        a, speed = sweep * blend, sweep * 30 * u**2 * (1-u)**2 / span
        if not -32 <= a <= 32 or not -12 <= speed <= 12 or k >= len(self.delay):
            raise ValueError("ellipse or frame out of bounds")
        c, s = math.cos(a), math.sin(a)
        q_d = zyx_quaternion(*map(math.radians, (168+50*s, 3*math.sin(a+0.4), 4*c)))
        rate_d = [math.radians(v*speed) for v in (50*c, 3*math.cos(a+0.4), -4*s)]
        obs = [self._read(addr, 4) for addr in (0x10, 0x11, 0x12)]
        if k == 0:
            self.latest = (0, obs[0])
        packets = {"latency_slots": self.latency[k].tolist(), "dropped": self.drops[k].tolist()}
        return {"result": "OK", "tick": k, "truth": self._read(0x13, 4),
                "sample": {"obs": obs, "packets": packets, "phase": data["phase"],
                           "load": self._read(0x14, 1)[0], "rate": self._read(0x15, 3),
                           "x": 0.055*c, "y": 0.035*s, "z": start + (end-start)*blend,
                           "q_d": q_d, "rate_d": rate_d}}

    def _deliver(self, k, q):
        if not self.loss[k]:
            self.arrivals.setdefault(k + 1 + int(self.delay[k]), []).append((k, q))
        for packet in self.arrivals.pop(k, ()):
            if packet[0] >= self.latest[0]:
                self.latest = packet
        return {"result": "OK", "source_tick": self.latest[0], "q": self.latest[1]}

    def call(self, data):
        if "fused" in data:
            return self._deliver(self.tick, _vector(data["fused"], 4, 1))
        if "torque" not in data:
            return self._sample(self.tick, data)
        torque = _vector(data["torque"], 3, 3)
        pos = [float(data[key]) for key in ("x", "y", "z")]
        if not all(-0.1 <= v <= 0.1 for v in pos):
            raise ValueError("tool position beyond travel")
        self._transfer(0x15, struct.pack(">6d", *pos, *torque))
        self._transfer(0x16, [1])
        self.tick += 1
        return {"result": "OK", "next_tick": self.tick, "torque": torque, "position": pos,
                "load_after": self._read(0x14, 1)[0]}

    def safe(self, data):
        self._transfer(0x15, struct.pack(">6d", 0, 0, 0.055, 0, 0, 0))
        return {"result": "OK"}

    def destroy(self, data):
        if self.fd >= 0:
            self.context.call("close_handle", self.fd)
            self.fd = -1
        return {"result": "OK"}
