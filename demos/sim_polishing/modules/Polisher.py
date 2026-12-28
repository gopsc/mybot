"""QSBG trial I/O, trajectory and simulated links. The MT program runs both feedback laws."""

import json
import math
import struct

import numpy as np

from pymybot.gain_graph import zyx_quaternion

DT = 0.020
COUNT = 501


def _smooth(u):
    return u**3 * (10 + u * (-15 + 6 * u))


def _reference(t):
    if t < 1.5:
        phase, u, z = "approach", 0, 0.055 - 0.056 * _smooth(t / 1.5)
    elif t < 8.5:
        phase, u, z = "polish", _smooth((t - 1.5) / 7), -0.001
    else:
        phase, u, z = "retract", 1, -0.001 + 0.056 * _smooth((t - 8.5) / 1.5)
    angle = 6 * math.pi * u
    s, c = math.sin(angle), math.cos(angle)
    euler = list(map(math.radians, (168 + 50 * s, 3 * math.sin(angle + 0.4), 4 * c)))
    return phase, [0.055 * c, 0.035 * s, z], euler, zyx_quaternion(*euler)


def _bursts(generator, shape, cap=None):
    """Independent Markov chains across links. Carry burst counters between frames."""
    u = generator.random(shape)
    loss = u[0] < 0.2
    consecutive = np.zeros_like(loss, dtype=int)
    drops = np.empty(shape, dtype=bool)
    for k, row in enumerate(u):
        if k:
            # The artifact thresholds the output-link bad state from the
            # opposite tail. Preserve each trial's paired drop schedule.
            bad = row >= 0.25 if cap is None else row < 0.75
            loss = np.where(loss, bad, row < 1/16)
        drops[k] = loss if cap is None else loss & (consecutive < cap)
        consecutive = np.where(drops[k], consecutive + 1, 0)
    return drops


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        if data["path"] != "sim://wrist":
            raise ValueError("Polisher requires the simulated wrist")
        self.fd = self.context.call("i2c_open", data["path"])
        if self.fd < 0:
            raise OSError(self.context.call("last_error"))
        self.program = [_reference(i * DT) for i in range(COUNT)]
        self.rate_d = np.gradient([record[2] for record in self.program], DT, axis=0, edge_order=2)
        streams = [np.random.default_rng(s) for s in
                   np.random.SeedSequence([int(data["seed"]), int(data["trial"])]).spawn(10)]
        self.force_noise = streams[2].normal(0, 0.30, COUNT)
        self.rate_noise = streams[3].normal(0, math.radians(2), (COUNT, 3))
        # QSBG cascade path. A fused frame sent at k+1 describes acquisition k.
        self.delay = streams[4].integers(2, 7, COUNT - 1)
        self.loss = _bursts(streams[6], (COUNT - 1,))
        self.latency = streams[7].integers(1, 5, (COUNT-1, 12, 4), dtype=np.int8)
        self.drops = _bursts(streams[9], (12*(COUNT - 1), 4), cap=2).reshape(self.latency.shape)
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

    def _sample(self, k):
        phase, _, _, q_d = self.program[k]
        obs = [self._read(addr, 4) for addr in (0x10, 0x11, 0x12)]
        if k == 0:
            self.latest = (0, obs[0])  # local bootstrap, available before the first network result
        force = self._read(0x14, 1)[0]
        packets = ({"latency_slots": self.latency[k].tolist(), "dropped": self.drops[k].tolist()}
                   if k < COUNT - 1 else {})
        return {"result": "OK", "tick": k, "truth": self._read(0x13, 4), "load": force,
                "sample": {"obs": obs, "packets": packets, "phase": phase,
                           "rate": (self._read(0x15, 3) + self.rate_noise[k]).tolist(),
                           "force_n": float(force + self.force_noise[k]),
                           "q_d": q_d, "rate_d": self.rate_d[k].tolist()}}

    def _deliver(self, k, q):
        if k < COUNT - 1 and not self.loss[k]:
            self.arrivals.setdefault(k + 1 + int(self.delay[k]), []).append((k, q))
        # Keep the freshest packet across receive ticks, discarding late arrivals.
        for packet in self.arrivals.pop(k, ()):
            if packet[0] >= self.latest[0]:
                self.latest = packet
        return {"result": "OK", "source_tick": self.latest[0], "q": self.latest[1]}

    def call(self, data):
        k = self.tick
        if "fused" in data:
            return self._deliver(k, json.loads(data["fused"]))
        if "torque" not in data:
            return self._sample(k)
        torque = json.loads(data["torque"])
        x, y, z = self.program[k][1]
        self._transfer(0x15, struct.pack(">6d", x, y, z + data["offset"], *torque))
        if k < COUNT - 1:
            self._transfer(0x16, [1])
        self.tick += 1
        return {"result": "OK", "next_tick": self.tick, "torque": torque,
                "offset": data["offset"], "age": data["age"]}

    def destroy(self, data):
        self.context.call("close_handle", self.fd)
        return {"result": "OK"}
