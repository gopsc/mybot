"""Deterministic in-process simulation world + HAL device adapters (P3).

This is the *source of truth* behind a ``sim://`` bus. HAL routes I2C/SPI/... to
the adapters here, so drivers stay unchanged; sensor registers are derived from
``SimWorld`` state rather than fixed synthetic constants. No Qt, no hardware.
"""
from __future__ import annotations

from dataclasses import dataclass, field

MAX_JOINTS = 16
DEFAULT_JOINTS = 4


def _byte(value):
    return int(value) & 0xFF


@dataclass
class SimWorld:
    """A small deterministic world: pose, joint targets and a gimbal."""

    dt: float = 1.0 / 60.0
    joints: list = field(default_factory=lambda: [0.0] * DEFAULT_JOINTS)
    targets: list = field(default_factory=lambda: [0.0] * DEFAULT_JOINTS)
    gimbal_yaw: float = 0.0
    gimbal_pitch: float = 0.0
    x: float = 0.0
    y: float = 0.120
    z: float = 0.0
    yaw: float = 0.0
    t: float = 0.0
    max_rate: float = 180.0  # degrees per second

    def step(self, dt=None):
        """Advance joints toward their targets, bounded by ``max_rate``."""
        dt = self.dt if dt is None else max(0.0, float(dt))
        limit = self.max_rate * dt
        for index, current in enumerate(self.joints):
            target = self.targets[index] if index < len(self.targets) else current
            delta = target - current
            self.joints[index] = current + max(-limit, min(limit, delta))
        self.t += dt
        return dt

    def set_joint(self, index, degrees):
        index = int(index)
        if index < 0:
            raise IndexError("joint index must be >= 0")
        while len(self.targets) <= index:
            self.targets.append(0.0)
        while len(self.joints) <= index:
            self.joints.append(0.0)
        self.targets[index] = float(degrees)

    def snapshot(self):
        return {
            "t": round(self.t, 4),
            "pose": {"x": self.x, "y": self.y, "z": self.z, "yaw": self.yaw},
            "joints": [round(value, 3) for value in self.joints],
            "gimbal": {"yaw": self.gimbal_yaw, "pitch": self.gimbal_pitch},
        }


class PoseSensor:
    """Read-only register map derived from the world pose (deterministic)."""

    def __init__(self, world, *, base=0x00):
        self.world = world
        self.base = base

    def _registers(self):
        world = self.world
        sample = (int(round(world.x * 1000)), int(round(world.y * 1000)),
                  int(round(world.z * 1000)), int(round(world.yaw * 100)))
        registers = []
        for value in sample:
            value &= 0xFFFF
            registers.extend((value >> 8 & 0xFF, value & 0xFF))
        return registers

    def i2c_read(self, address, count):
        registers = self._registers()
        start = max(0, int(address) - self.base)
        return [registers[i] if i < len(registers) else 0 for i in range(start, start + count)]

    def i2c_write(self, address, data):
        return True  # read-only sensor ignores writes


class ServoBank:
    """Register-mapped servo targets: write ``[index, value_hi, value_lo]``."""

    def __init__(self, world):
        self.world = world

    def i2c_write(self, address, data):
        if len(data) >= 3:
            index = data[0]
            value = (data[1] << 8) | data[2]
            if value & 0x8000:
                value -= 0x10000
            try:
                self.world.set_joint(index, value / 10.0)
            except IndexError:
                return False
        return True

    def i2c_read(self, address, count):
        registers = []
        for angle in self.world.joints:
            value = int(round(angle * 10)) & 0xFFFF
            registers.extend((value >> 8 & 0xFF, value & 0xFF))
        start = max(0, int(address))
        return [registers[i] if i < len(registers) else 0 for i in range(start, start + count)]


class SimRig:
    """One world plus the devices attached to ``sim://`` buses."""

    def __init__(self, world=None):
        self.world = world or SimWorld()
        self._devices = {}

    def attach(self, kind, identity, device):
        self._devices[(kind, identity)] = device
        return device

    def device(self, kind, identity):
        return self._devices.get((kind, identity))

    def snapshot(self):
        return self.world.snapshot()


def default_rig():
    """A ready-to-use rig: a pose sensor at 0x40 and a servo bank at 0x20."""
    world = SimWorld()
    rig = SimRig(world)
    rig.attach("i2c", 0x40, PoseSensor(world, base=0x40))
    rig.attach("i2c", 0x20, ServoBank(world))
    return rig