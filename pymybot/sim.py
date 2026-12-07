"""Deterministic in-process simulation world + HAL device adapters (P3).

This is the *source of truth* behind a ``sim://`` bus. HAL routes I2C/SPI/... to
the adapters here, so drivers stay unchanged; sensor registers are derived from
``SimWorld`` state rather than fixed synthetic constants. No Qt, no hardware.
"""
from __future__ import annotations

import io
import math
import threading
from dataclasses import dataclass, field

MAX_JOINTS = 16
DEFAULT_JOINTS = 4

# dnfs 874 spider1.sql: PCA9685 channel -> joint index
# 4 legs x (hip, thigh, knee) = 12, then gimbal yaw/pitch = 2.
SPIDER_CHANNELS = {
    11: 0, 12: 1, 13: 2,    # rb: hip, thigh, knee
    8: 3, 9: 4, 10: 5,      # lb
    6: 6, 5: 7, 4: 8,       # lf
    14: 9, 15: 10, 7: 11,   # rf
    3: 12, 2: 13,           # gimbal yaw, pitch
}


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
    # One owner thread writes targets while the serve loop steps and snapshots.
    _lock: object = field(default_factory=threading.RLock, repr=False, compare=False)

    def step(self, dt=None):
        """Advance joints toward their targets, bounded by ``max_rate``."""
        dt = self.dt if dt is None else max(0.0, float(dt))
        limit = self.max_rate * dt
        with self._lock:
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
        with self._lock:
            while len(self.targets) <= index:
                self.targets.append(0.0)
            while len(self.joints) <= index:
                self.joints.append(0.0)
            self.targets[index] = float(degrees)

    def snapshot(self):
        with self._lock:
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


class PCA9685Sim:
    """PCA9685 PWM controller: decode OFF codes into SimWorld joint targets.

    Mirrors the write frame used by ``basic/PCA9685.lua``:
    ``[reg, ON_L, ON_H, OFF_L, OFF_H]`` where ``reg = 0x06 + 4*channel`` and the
    driver has already converted degrees to a 12-bit off-time.
    """

    def __init__(self, world, *, address=0x40, channels=None):
        self.world = world
        self.address = int(address)
        self.channels = dict(SPIDER_CHANNELS if channels is None else channels)
        self.regs = {0x00: 0x01, 0xFE: 0x1E}
        self.pointer = 0

    @staticmethod
    def off_to_angle(offval):
        # width = 0.5ms (0 deg) .. 2.5ms (180 deg); offval = width * 4096 / 20ms
        width_ms = offval * 20.0 / 4096.0
        angle = (width_ms - 0.5) / 2.0 * 180.0
        return max(-180.0, min(180.0, angle))

    def _off_value(self, channel):
        base = 0x06 + 4 * channel
        off_low = self.regs.get(base + 2, 0)
        off_high = self.regs.get(base + 3, 0) & 0x0F
        return off_low | (off_high << 8)

    def i2c_write(self, address, data):
        data = list(data or [])
        if not data:
            return True
        reg = data[0] & 0xFF
        self.pointer = reg
        for offset, value in enumerate(data[1:]):
            self.regs[(reg + offset) & 0xFF] = value & 0xFF
        if not 0x06 <= reg <= 0x45:
            return True
        first = (reg - 0x06) // 4
        last = (reg - 0x06 + max(0, len(data) - 2)) // 4
        for channel in range(max(0, first), min(16, last + 1)):
            joint = self.channels.get(channel)
            if joint is not None:
                self.world.set_joint(joint, self.off_to_angle(self._off_value(channel)))
        return True

    def i2c_read(self, address, count):
        return [self.regs.get((self.pointer + index) & 0xFF, 0) for index in range(count)]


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


def default_spider_rig():
    """dnfs 874 layout: one PCA9685 at 0x40 driving 12 leg + 2 gimbal joints."""
    world = SimWorld(joints=[0.0] * 14, targets=[0.0] * 14)
    rig = SimRig(world)
    rig.attach("i2c", 0x40, PCA9685Sim(world))
    return rig


def spider_joint_args(joints):
    """Map 14 flat joint/servo values to ``set_spider`` arguments.

    Layout matches :data:`SPIDER_CHANNELS`: right-back, left-back, left-front,
    right-front, each ``(hip, thigh, knee)``, then gimbal ``(yaw, pitch)``.
    Returns ``None`` when fewer than 14 values are available.
    """
    values = [float(value) for value in (joints or ())]
    if len(values) < 14:
        return None
    return (
        [values[0], values[3], values[6], values[9]],
        [values[1], values[4], values[7], values[10]],
        [values[2], values[5], values[8], values[11]],
        values[12],
        values[13],
    )


def render_camera(world, width=640, height=480, *, device="sim://camera"):
    """Render one deterministic PNG frame from the shared world.

    A stylised top-down view: the pose moves/rotates the body, the 12 leg
    angles bend each leg, and the gimbal line follows the yaw/pitch servos.
    No Qt, no hardware, no randomness.
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:  # pragma: no cover - Pillow is a base dependency
        raise RuntimeError("sim camera needs Pillow") from exc
    try:
        w = max(64, min(4096, int(width)))
        h = max(64, min(4096, int(height)))
    except (TypeError, ValueError):
        raise ValueError("camera width/height must be integers") from None
    state = world.snapshot()
    pose = state.get("pose") or {}
    joints = state.get("joints") or []

    def joint(index, fallback):
        return float(joints[index]) if index < len(joints) else fallback

    image = Image.new("RGB", (w, h), (9, 13, 19))
    draw = ImageDraw.Draw(image)
    step = max(24, w // 16)
    for gx in range(0, w, step):
        draw.line([(gx, 0), (gx, h)], fill=(18, 25, 34))
    for gy in range(0, h, step):
        draw.line([(0, gy), (w, gy)], fill=(18, 25, 34))

    scale = min(w, h) * 0.40
    cx = w / 2 + float(pose.get("x", 0.0)) * scale * 2.0
    cy = h * 0.60 - float(pose.get("y", 0.0)) * scale * 2.0
    yaw = math.radians(float(pose.get("yaw", 0.0)))
    thick = max(3, w // 180)
    thin = max(2, w // 240)

    for leg in range(4):
        base = math.radians(45 + 90 * leg) + yaw
        hip = joint(leg * 3, 90.0)
        thigh = joint(leg * 3 + 1, 60.0)
        knee = joint(leg * 3 + 2, 25.0)
        a1 = base + math.radians((hip - 90.0) * 0.75)
        kx = cx + math.cos(a1) * scale * 0.18
        ky = cy - math.sin(a1) * scale * 0.18
        a2 = a1 + math.radians((thigh - 90.0) * 0.9)
        fx = kx + math.cos(a2) * scale * 0.50
        fy = ky - math.sin(a2) * scale * 0.50
        a3 = a2 + math.radians((knee - 90.0) * 1.0)
        tx = fx + math.cos(a3) * scale * 0.55
        ty = fy - math.sin(a3) * scale * 0.55
        draw.line([(kx, ky), (fx, fy)], fill=(96, 176, 214), width=thick)
        draw.line([(fx, fy), (tx, ty)], fill=(110, 200, 236), width=thin)
        draw.ellipse([tx - thick, ty - thick, tx + thick, ty + thick], fill=(190, 240, 255))

    body = scale * 0.26
    draw.ellipse([cx - body, cy - body * 0.7, cx + body, cy + body * 0.7],
                 fill=(30, 42, 56), outline=(120, 220, 255), width=max(2, w // 200))

    gimbal_yaw = joint(12, 0.0)
    gimbal_pitch = joint(13, 0.0)
    aim = math.radians(90.0 - gimbal_yaw) + yaw
    reach = scale * (0.55 - 0.35 * min(abs(gimbal_pitch), 90.0) / 90.0)
    lx = cx + math.cos(aim) * reach
    ly = cy - math.sin(aim) * reach
    draw.line([(cx, cy), (lx, ly)], fill=(255, 190, 90), width=thin)
    draw.ellipse([lx - thick, ly - thick, lx + thick, ly + thick], fill=(255, 225, 160))

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()