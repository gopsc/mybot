"""Deterministic in-process simulation world + HAL device adapters (P3).

This is the *source of truth* behind a ``sim://`` bus. HAL routes I2C/SPI/... to
the adapters here, so drivers stay unchanged; sensor registers are derived from
``SimWorld`` state rather than fixed synthetic constants. No Qt, no hardware.
"""
from __future__ import annotations

import io
import math
import random
import struct
import threading
import time
from dataclasses import dataclass, field, replace

from .security import SecurityError, read_file
from .world_spec import (BindingSpec, BodyShape, CameraSpec, DeviceSpec,
                         JointSpec, LegSpec, PhysicsSpec, PropSpec, ViewSpec, WeatherSpec,
                         WorldSpec, WorldSpecError, apply_structure, validate_topology)

MAX_JOINTS = 16
DEFAULT_JOINTS = 4

# dnfs 874 spider1.sql: PCA9685 channel -> joint index
# 4 legs x (hip, thigh, claw) = 12, then gimbal yaw/pitch = 2.
SPIDER_CHANNELS = {
    11: 0, 12: 1, 13: 2,    # rb: hip, thigh, claw
    8: 3, 9: 4, 10: 5,      # lb
    6: 6, 5: 7, 4: 8,       # lf
    14: 9, 15: 10, 7: 11,   # rf
    3: 12, 2: 13,           # gimbal yaw, pitch
}

# Servo name -> PCA9685 channel in structure row order (dnfs 874 spider1.sql).
# The structure names the actuators s1..s14 in servo order; the world groups
# them by leg, so the two orders differ and this table is the bridge.
SPIDER_SERVO_CHANNELS = (
    ("s1", 11), ("s2", 12), ("s3", 8), ("s4", 9),
    ("s5", 6), ("s6", 5), ("s7", 14), ("s8", 15),
    ("s9", 3), ("s10", 2), ("s11", 13), ("s12", 10),
    ("s13", 4), ("s14", 7),
)

# Standing pose for the demo rig: 4 legs x (hip, thigh, claw) + gimbal.
# ``mirror`` means the servo is wired backwards, which is what the structure
# says with a negative limit: s2/s6 count their angle the other way round, so a
# command of 0 reads back as 180. Both are the vertical limb.
THIGH_MIRROR = (False, False, False, False)  # rb, lb, lf, rf
# The hips are mounted the same way round as the thighs: the structure gives
# s1/s5 a positive limit and s3/s7 a negative one, so those two count their
# angle the other way. Without this a script that commands one angle for all
# four legs swings two of them the opposite way and the body leans.
HIP_MIRROR = (False, True, False, True)   # rb, lb, lf, rf
# Mechanical zeros from the structure's offset column, keyed by actuator name.
# The driver adds them before limiting and reversing, so a resting pose has to
# pass through the same path or a still robot and an acting one would be
# measured in two different units.
SPIDER_OFFSETS = {
    "s1": 0.0, "s2": 0.0, "s3": 0.0, "s4": 0.0, "s5": 0.0, "s6": 0.0,
    "s7": 0.0, "s8": 0.0, "s9": 0.0, "s10": 0.0, "s11": 0.0, "s12": 0.0,
    "s13": 0.0, "s14": 0.0,
}


def _commanded(angle, joint):
    """Undo the driver so two legs given one command report the same number."""
    reading = 180.0 - angle if joint.mirror else angle
    return reading - joint.offset


def _driven(angle, joint):
    """What a servo reports for a commanded angle.

    Mirrors ``Servo.lua``: add the mechanical offset, clamp to the limit, and
    mirror the result when the servo is wired backwards.
    """
    value = angle + joint.offset
    limit = abs(joint.limits[1]) if joint.limits else 180.0
    value = max(0.0, min(limit, value))
    return 180.0 - value if joint.mirror else value


def _thigh_lift(angle, joint):
    """How far a thigh stands away from the straight-down limb, in degrees.

    The stored angle is what the servo reports, and a backwards-wired servo
    counts the other way: a command of 0 reads back as 180 there. Both mean the
    same upright limb, so undo the wiring before measuring the lift -- then one
    command is one posture on every leg.
    """
    commanded = 180.0 - angle if joint.mirror else angle
    return commanded - joint.offset - joint.neutral
SPIDER_NEUTRAL = [90.0, 0.0, 25.0, 90.0, 0.0, 25.0, 90.0, 0.0, 25.0, 90.0, 0.0, 25.0, 90.0, 90.0]

# Quadruped geometry in metres, matching demo modules and robot_scene.qml.
# Order matches SPIDER_CHANNELS: right-back, left-back, left-front, right-front.
LEG_GEOMETRY = (
    (-5.7, 0.072, 0.088),      # rb: outward yaw (deg), hip x, hip z
    (-174.3, -0.072, 0.088),   # lb
    (174.3, -0.072, -0.088),   # lf
    (5.7, 0.072, -0.088),      # rf
)
HIP_ARM = 0.080      # hip axis -> thigh pivot (outboard)
LIMB = 0.068         # thigh pivot -> claw tip
SPLAY = 10.0         # degrees the neutral limb leans outward
BODY_DROP = 0.10     # hip axis -> claw tip when the leg hangs straight
STANCE_TOLERANCE = 0.003   # a foot this close to the stance height is planted
TILT_GAIN = 2.2           # radians of tilt per metre of support slope

# The built-in worlds are data, assembled from the constants the demo rig has
# always used. A world spec file produces the same objects, so the simulator
# has one shape model and two ways to fill it.
_LEG_ORDER = ("rb", "lb", "lf", "rf")
_LEG_ROLES = ("hip", "thigh", "claw")
_GIMBAL_JOINTS = (("gimbal.yaw", "gimbal_yaw"), ("gimbal.pitch", "gimbal_pitch"))

# Legacy demo floor markers, in metres. Camera targets belong to a calibration scene.
_FLOOR_MARKERS = (
    ("marker_ne", (0.6, 0.001, 0.6), None, "amber"),
    ("marker_nw", (-0.6, 0.001, 0.6), None, "sky"),
    ("marker_se", (0.6, 0.001, -0.6), None, "green"),
    ("marker_sw", (-0.6, 0.001, -0.6), None, "red"),
)


def _spider_shape():
    """The demo quadruped: 14 joints, four legs, one gimbal.

    Joints are named after the structure's actuators (``s1``..``s14``) but
    indexed in physical order, so a structure and a world spec can be matched
    by name while the body keeps its leg grouping.
    """
    channel_to_servo = {channel: servo for servo, channel in SPIDER_SERVO_CHANNELS}
    index_to_servo = {index: channel_to_servo[channel]
                      for channel, index in SPIDER_CHANNELS.items()}
    joints = []
    for leg_index, leg_id in enumerate(_LEG_ORDER):
        for slot, role in enumerate(_LEG_ROLES):
            index = leg_index * 3 + slot
            joints.append(JointSpec(
                id=index_to_servo[index],
                index=index,
                neutral=SPIDER_NEUTRAL[index],
                role=role,
                mirror=(role == "thigh" and THIGH_MIRROR[leg_index])
                       or (role == "hip" and HIP_MIRROR[leg_index]),
                offset=SPIDER_OFFSETS.get(index_to_servo[index], 0.0),
                leg=leg_id))
    for offset, (_joint_id, role) in enumerate(_GIMBAL_JOINTS):
        index = len(_LEG_ORDER) * len(_LEG_ROLES) + offset
        joints.append(JointSpec(id=index_to_servo[index], index=index,
                                neutral=SPIDER_NEUTRAL[index], role=role,
                                offset=SPIDER_OFFSETS.get(index_to_servo[index], 0.0)))
    legs = []
    for leg_index, leg_id in enumerate(_LEG_ORDER):
        yaw, hip_x, hip_z = LEG_GEOMETRY[leg_index]
        legs.append(LegSpec(id=leg_id, yaw=yaw, hip_x=hip_x, hip_z=hip_z,
                             joints=tuple(index_to_servo[leg_index * 3 + slot]
                                          for slot in range(len(_LEG_ROLES)))))
    physics = PhysicsSpec(gravity=9.81, friction=2.5, max_rate=180.0,
                           stance_tolerance=STANCE_TOLERANCE, hip_arm=HIP_ARM,
                           limb=LIMB, body_drop=BODY_DROP, splay=SPLAY,
                           support_groups={"left": ("lb", "lf"), "right": ("rb", "rf"),
                                           "front": ("lf", "rf"), "back": ("rb", "lb")})
    return BodyShape(joints=tuple(joints), legs=tuple(legs), physics=physics)


def _spider_spec():
    """The built-in demo world: the spider rig, its PCA9685 and its scene."""
    shape = _spider_shape()
    devices = (
        DeviceSpec(id="pose-0", type="pose_sensor", bus="i2c", path="sim://imu",
                   address=0x40, params={"base": 0x40}),
        DeviceSpec(id="servo-0", type="servo_bank", bus="i2c", path="sim://servo",
                   address=0x20, params={}),
        DeviceSpec(id="pca9685-0", type="pca9685", bus="i2c", path="sim://spider",
                   address=0x40, params={"frame": "pca9685_v1"}),
    )
    bindings = tuple(BindingSpec(device="pca9685-0", channel=channel, joint=servo)
                      for servo, channel in SPIDER_SERVO_CHANNELS)
    props = tuple(PropSpec(id=name, kind="floor_marker", position=position,
                           height=height, color=color)
                  for name, position, height, color in _FLOOR_MARKERS)
    index_to_servo = {joint.index: joint.id for joint in shape.joints}
    camera = CameraSpec(id="spider_cam", yaw_joint=index_to_servo[12],
                        pitch_joint=index_to_servo[13], width=640, height=480)
    view = ViewSpec(order=("rb", "rf", "lb", "lf"), clear_color="slate_950", parts={
        "body": {"primitive": "cube", "position": (0.0, 0.150, 0.0),
                 "scale": (1.6, 0.6, 2.0), "color": "blue_600"},
        "sensor_pod": {"primitive": "cube", "position": (0.0, 0.188, -0.055),
                       "scale": (0.55, 0.32, 0.55), "color": "cyan_400"},
        "gimbal": {"primitive": "gimbal_2dof", "position": (0.0, 0.214, -0.055)},
        "floor": {"primitive": "rectangle", "extent": 4.0, "grid_lines": 21,
                  "grid_step": 0.2},
    })
    return WorldSpec(name="sim-spider", description="Built-in demo spider world",
                      shape=shape, devices=devices, bindings=bindings, props=props,
                      camera=camera, view=view)


def _default_spec():
    """The built-in generic world: no legs, the two shared device profiles."""
    joints = tuple(JointSpec(id=f"free{index}", index=index, neutral=0.0, role="aux")
                   for index in range(DEFAULT_JOINTS))
    shape = BodyShape(joints=joints, legs=(), physics=PhysicsSpec())
    devices = (
        DeviceSpec(id="pose-0", type="pose_sensor", bus="i2c", path="sim://imu",
                   address=0x40, params={"base": 0x40}),
        DeviceSpec(id="servo-0", type="servo_bank", bus="i2c", path="sim://servo",
                   address=0x20, params={}),
    )
    return WorldSpec(name="sim-default", description="Built-in generic world",
                     shape=shape, devices=devices)


SPIDER_SHAPE = _spider_shape()


def _byte(value):
    return int(value) & 0xFF


def _solve_twist(count, sx, sz, sr2, sdx, sdz, sdxz):
    """Least-squares body twist (bx, bz, dyaw) that keeps planted feet fixed.

    Each planted foot contributes two equations, ``bx - yaw*pz + dx = 0`` and
    ``bz + yaw*px + dz = 0``; three non-collinear feet determine the twist. A
    near-singular set (one foot, or collinear feet) falls back to a pure
    translation, which is what the old model did.
    """
    a, b, c = count, 0.0, -sz
    d, e, f = 0.0, count, sx
    g, h, i = -sz, sx, sr2
    r1, r2, r3 = -sdx, -sdz, sdxz
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if not math.isfinite(det) or abs(det) < 1e-12:
        return (-sdx / count, -sdz / count, 0.0)
    bx = (r1 * (e * i - f * h) - b * (r2 * i - f * r3) + c * (r2 * h - e * r3)) / det
    bz = (a * (r2 * i - f * r3) - r1 * (d * i - f * g) + c * (d * r3 - r2 * g)) / det
    dyaw = (a * (e * r3 - r2 * h) - b * (d * r3 - r2 * g) + r1 * (d * h - e * g)) / det
    return (bx, bz, dyaw)


def _axis_quaternion(axis, degrees):
    half = math.radians(degrees) / 2.0
    s, c = math.sin(half), math.cos(half)
    return (c, *(component * s for component in axis))


def _multiply_quaternions(left, right):
    lw, (lx, ly, lz) = left[0], left[1:]
    rw, (rx, ry, rz) = right[0], right[1:]
    return (lw * rw - lx * rx - ly * ry - lz * rz,
            lw * rx + rw * lx + ly * rz - lz * ry,
            lw * ry + rw * ly + lz * rx - lx * rz,
            lw * rz + rw * lz + lx * ry - ly * rx)


def _pose_quaternion(pose):
    """Pose to [w, x, y, z] with Qt's (pitch, -yaw, roll) scene convention."""
    qy = _axis_quaternion((0.0, 1.0, 0.0), -math.degrees(pose["yaw"]))
    qx = _axis_quaternion((1.0, 0.0, 0.0), math.degrees(pose["pitch"]))
    qz = _axis_quaternion((0.0, 0.0, 1.0), math.degrees(pose["roll"]))
    return list(_multiply_quaternions(_multiply_quaternions(qy, qx), qz))


class _PlanarDrive:
    def command_velocity(self, *, forward=None, right=None, yaw_rate=None):
        """Set a body-frame velocity hold.

        ``forward`` is +X in the body frame (m/s), ``right`` is +Z (the
        model's lateral axis, m/s), and ``yaw_rate`` is radians per second --
        the same unit as ``SimWorld.yaw`` and MuJoCo's angular velocity.
        Omitting an axis leaves it unchanged. The hold is re-applied once per
        world tick by the kinematic backend and fed into the free joint by
        MuJoCo.
        """
        with self._lock:
            heading = self.yaw
            cos_y, sin_y = math.cos(heading), math.sin(heading)
            if self._motion_hold is not None:
                previous_forward = self._motion_hold[0] * cos_y + self._motion_hold[1] * sin_y
                previous_right = -self._motion_hold[0] * sin_y + self._motion_hold[1] * cos_y
            else:
                previous_forward = self.vx * cos_y + self.vz * sin_y
                previous_right = -self.vx * sin_y + self.vz * cos_y
            local_forward = previous_forward if forward is None else float(forward)
            local_right = previous_right if right is None else float(right)
            if yaw_rate is not None:
                local_yaw = float(yaw_rate)
            elif self._motion_hold is not None:
                local_yaw = self._motion_hold[2]
            else:
                local_yaw = self.yaw_rate
            # Body-frame components pass through cos/sin when a hold exists, so
            # a zero command can carry a tiny float residue; treat it as zero so
            # clearing all three axes actually releases the hold.
            if (abs(local_forward) < 1e-12 and abs(local_right) < 1e-12
                    and abs(local_yaw) < 1e-12):
                self.vx = self.vz = 0.0
                self.yaw_rate = 0.0
                self._motion_hold = None
            else:
                self.vx = local_forward * cos_y - local_right * sin_y
                self.vz = local_forward * sin_y + local_right * cos_y
                self.yaw_rate = local_yaw
                self._motion_hold = (self.vx, self.vz, self.yaw_rate)


@dataclass
class _BodyRegisters(_PlanarDrive):
    """Sensor and drive state for one free joint in the parent solver."""
    shape: BodyShape
    _lock: object
    yaw: float
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    vx: float = 0.0
    vz: float = 0.0
    yaw_rate: float = 0.0
    _motion_hold: tuple | None = None


@dataclass
class SimWorld(_PlanarDrive):
    """A small deterministic world: pose, joint targets and a gimbal.

    The geometry comes from ``shape``: which joints exist, which legs they
    form and how the body rests on them. The state below is what moves.
    """

    dt: float = 1.0 / 60.0
    joints: list | None = None
    targets: list | None = None
    shape: BodyShape | None = None
    props: tuple = ()
    view: ViewSpec | None = None
    max_objects: int = 64
    x: float = 0.0
    y: float = 0.120
    z: float = 0.0
    yaw: float = 0.0
    roll: float = 0.0
    pitch: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0
    yaw_rate: float = 0.0
    gravity: float = 9.81
    friction: float = 2.5
    contact: bool = True
    t: float = 0.0
    max_rate: float = 180.0  # degrees per second
    instances: tuple = ()
    weather: WeatherSpec = field(default_factory=WeatherSpec)
    scale: float = 1.0
    instance_worlds: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    # (vx, vz, yaw_rate) commanded by a sim-only MotionSim. The hold stays
    # active until the script writes zero to the same axis.
    _motion_hold: tuple | None = field(default=None, init=False, repr=False, compare=False)
    # Per-joint max_rate overrides (joint index -> deg/s); absent indexes use
    # the world-wide self.max_rate.
    _joint_rate_overrides: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    # Driver threads write targets while the scene clock steps and snapshots.
    _lock: object = field(default_factory=threading.RLock, repr=False, compare=False)

    def __post_init__(self):
        self._init_weather()
        if self.shape is None:
            self.shape = SPIDER_SHAPE
        self._joint_rate_overrides = {joint.index: joint.max_rate
                                      for joint in self.shape.joints
                                      if joint.max_rate is not None}
        if self.joints is None:
            ordered = sorted(self.shape.joints, key=lambda joint: joint.index)
            if [joint.index for joint in ordered] != list(range(len(ordered))):
                raise WorldSpecError("joint indexes must uniquely cover 0..len(joints)-1")
            self.joints = [_driven(j.neutral, j) for j in ordered]
        if self.targets is None:
            self.targets = list(self.joints)
        self._engine = None
        self._floor_atlas = None
        floor = self.view.parts.get("floor", {}) if self.view else {}
        if floor.get("texture") and self.shape.physics.backend == "kinematic":
            self._floor_atlas = _floor_atlas(floor["texture"])
        if self.shape.physics.backend == "mujoco":
            from .mujoco_backend import CartesianWristBackend, MujocoBackend
            backend = CartesianWristBackend if self.shape.physics.model == "cartesian_wrist" else MujocoBackend
            self._engine = backend(self)
        elif self.shape.physics.backend != "kinematic":
            raise WorldSpecError("unknown physics backend")

    def _init_weather(self):
        self._strikes = 0
        self._last_strike = -math.inf
        self._next_strike = math.inf
        if self.weather.thunder_mean_s:
            self._storm = random.Random(self.weather.seed)
            self._next_strike = self.t + self._strike_interval()

    def _strike_interval(self):
        return self.weather.thunder_mean_s * self._storm.uniform(0.5, 1.5)

    def _weather_locked(self):
        if not (self.weather.rain_mm_h or self.weather.thunder_mean_s):
            return None
        age = self.t - self._last_strike
        return {"rain_mm_h": self.weather.rain_mm_h, "strike": self._strikes,
                "flash": round(max(0.0, 1.0 - age / 0.8), 4)}

    def _tilt(self):
        """Roll and pitch a body would take from its legs' support heights.

        Fit a plane ``height = a*x + b*z + c`` through the legs' mounting
        positions and their support heights, then read the slopes as tilt. This
        uses where a leg actually mounts, so three legs, six legs or a wheeled
        body all work, and the ``left``/``right``/``front``/``back`` grouping
        stops being something the simulation has to know.

        With four legs at symmetric corners this reduces to the difference of
        opposite support heights, which is what the hand-written version did.
        A world that declares its own ``support_groups`` keeps them: an explicit
        statement about which legs balance which outranks a plane fit.
        """
        legs = self.shape.legs
        if not legs:
            return 0.0, 0.0
        physics = self.shape.physics
        groups = physics.support_groups
        if groups:
            def group_support(name):
                members = groups.get(name, ())
                if not members:
                    return 0.0
                values = [self._leg_support(self.shape.leg_index(leg_id))
                          for leg_id in members]
                return sum(values) / len(values)

            left = group_support("left")
            right = group_support("right")
            front = group_support("front")
            back = group_support("back")
            gain = TILT_GAIN / self.scale
            return ((right - left) * gain, (front - back) * gain)

        # Least squares on the support heights, centred so the fit is stable
        # for a body whose legs are not symmetric about the origin.
        count = float(len(legs))
        heights = [self._leg_support(index) for index in range(len(legs))]
        mean_x = sum(leg.hip_x for leg in legs) / count
        mean_z = sum(leg.hip_z for leg in legs) / count
        mean_h = sum(heights) / count
        sxx = sxz = szz = sxh = szh = 0.0
        for leg, height in zip(legs, heights):
            dx = leg.hip_x - mean_x
            dz = leg.hip_z - mean_z
            dh = height - mean_h
            sxx += dx * dx
            sxz += dx * dz
            szz += dz * dz
            sxh += dx * dh
            szh += dz * dh
        det = sxx * szz - sxz * sxz
        if abs(det) < 1e-12:
            # Degenerate layout (all legs on one line): fall back to the spread
            # along whichever axis has legs, which is the only tilt it can show.
            slope_x = sxh / sxx if sxx > 1e-12 else 0.0
            slope_z = szh / szz if szz > 1e-12 else 0.0
        else:
            slope_x = (sxh * szz - szh * sxz) / det
            slope_z = (szh * sxx - sxh * sxz) / det
        # Read the slopes against the lever the legs actually have, so the tilt
        # is a support difference rather than a geometric gradient: a leg raised
        # high over a short arm must not read as a steeper tilt than the same
        # lift over a long one. This is what keeps the result comparable to the
        # ``support_groups`` formula it replaces.
        arm = math.sqrt(max(sxx, szz) / count)
        if arm > 1e-9:
            slope_x *= arm
            slope_z *= arm
        # +x is towards the body's right and +z towards its back, so a support
        # surface rising towards +x rolls the body onto its right (positive
        # roll), while one rising towards +z lifts the tail and drops the nose
        # (negative pitch). The ``support_groups`` formula reads pitch as
        # front minus back, which agrees with that sign.
        gain = TILT_GAIN / self.scale
        return (slope_x * gain, -slope_z * gain)

    def _leg_support(self, leg):
        """Height the body can rest at when this leg's joints are at target."""
        spec = self.shape.legs[leg]
        physics = self.shape.physics
        hip_index = self.shape.joint_index(spec.joints[0])
        thigh_index = self.shape.joint_index(spec.joints[1])
        thigh_spec = self.shape.joint_by_id(spec.joints[1])
        hip = self.joints[hip_index] if hip_index < len(self.joints) else 90.0
        thigh = (self.joints[thigh_index] if thigh_index < len(self.joints)
                 else thigh_spec.neutral)
        # The hip swings the leg fore/aft about a horizontal axis, and the thigh
        # leans the limb outward; both shorten the vertical reach. The claw does
        # not change it. Measure lift so a vertical leg reads 0 for either servo
        # mount direction.
        # Each hip is read through its own mount direction: two of the four count
        # their angle the other way, so the same commanded value is a different
        # swing on those legs unless the sign is undone here.
        hip_spec = self.shape.joint_by_id(spec.joints[0])
        theta = math.radians(_commanded(hip, hip_spec) - hip_spec.neutral)
        elevation = _thigh_lift(thigh, thigh_spec)
        phi = math.radians(physics.splay + elevation)
        neutral = math.radians(physics.splay)
        height = (physics.stand_height
                  - physics.body_drop * (1.0 - math.cos(theta))
                  - physics.limb * (math.cos(neutral) - math.cos(phi)))
        # 0.30 m is the spider's ceiling; taller legged models (the wayfarer)
        # may stand much higher, so never cap below twice their stand height.
        upper = max(0.30 * self.scale, 2.0 * physics.stand_height)
        return max(0.03 * self.scale, min(upper, height))

    def _support_height(self):
        legs = self.shape.legs
        if not legs:
            return self.shape.physics.ground_height
        heights = [self._leg_support(leg) for leg in range(len(legs))]
        if self.shape.physics.model == "static_support":
            # A statically supported body rests on its highest support: the
            # tallest leg carries the chassis, so one short leg cannot pull the
            # whole body down. A walking body instead averages, because it stands
            # on all of them at once and a raised leg must lift the frame.
            return max(heights)
        return sum(heights) / len(heights)

    def joint_max_rate(self, index):
        """Angular speed limit (deg/s) for a joint: its own override or the world default."""
        return self._joint_rate_overrides.get(int(index), self.max_rate)

    def _advance_joints(self, span):
        for index, current in enumerate(self.joints):
            target = self.targets[index] if index < len(self.targets) else current
            limit = self.joint_max_rate(index) * span
            self.joints[index] = current + max(-limit, min(limit, target - current))

    def step(self, dt=None):
        """Advance one world using the selected backend.

        On the default kinematic backend, joints move toward targets at their
        ``max_rate`` (per-joint override, else the world default); gravity pulls the body down
        while leg extension defines the support height; left/right and
        front/back support differences produce damped roll/pitch. Horizontal
        velocity decays with friction. Fixed 120 Hz substeps keep it stable.
        """
        dt = self.dt if dt is None else float(dt)
        if not math.isfinite(dt):
            raise ValueError("simulation step must be finite")
        dt = max(0.0, dt)
        with self._lock:
            self._step_locked(dt)
            for world in self.instance_worlds.values():
                with world._lock:
                    # Every structured actor shares the tick but keeps its own
                    # physics and devices; it never advances the parent clock.
                    world._step_locked(dt, clock=False)
                    world.t = self.t
                    world._last_strike, world._strikes = self._last_strike, self._strikes
        return dt

    def _step_locked(self, dt, *, clock=True):
        if self._engine is not None:
            self._engine.step(self, dt)
        else:
            remaining = dt
            while remaining > 1e-9:
                span = min(remaining, 1.0 / self.shape.physics.substep_hz)
                self._advance(span)
                remaining -= span
        if clock:
            self.t += dt
            while self.t >= self._next_strike:
                self._strikes += 1
                self._last_strike = self._next_strike
                self._next_strike += self._strike_interval()

    def _advance(self, span):
        before = [self._foot(leg) for leg in range(len(self.shape.legs))]
        self._advance_joints(span)
        # A MotionSim command is a set-point: re-assert it before each tick and
        # keep the body-frame velocity fixed for the whole tick.
        if self._motion_hold is not None:
            self.vx, self.vz, self.yaw_rate = self._motion_hold

        support = self._support_height()
        if self.y <= support:
            self.vy += ((support - self.y) * 70.0 - self.vy * 14.0) * span
            self.contact = True
        else:
            self.vy -= self.gravity * span
            self.contact = False
        self.y += self.vy * span
        floor = self.shape.physics.ground_height
        if self.y < floor:
            self.y, self.vy = floor, max(0.0, self.vy)

        roll_target, pitch_target = self._tilt()
        roll_target = max(-0.35, min(0.35, roll_target))
        pitch_target = max(-0.35, min(0.35, pitch_target))
        blend = min(1.0, 8.0 * span)
        self.roll += (roll_target - self.roll) * blend
        self.pitch += (pitch_target - self.pitch) * blend

        self.x += self.vx * span
        self.z += self.vz * span
        decay = max(0.0, 1.0 - self.friction * span)
        if self._motion_hold is None:
            self.vx *= decay
            self.vz *= decay
        self.yaw += self.yaw_rate * span
        if self._motion_hold is None:
            self.yaw_rate *= max(0.0, 1.0 - 4.0 * span)

        # Ground friction: a planted foot sticks to the floor, so the motion a
        # leg sweeps out under it moves the body the other way. Solving the
        # rigid-body twist (not just a translation) lets an asymmetric gait turn.
        planted = self._planted() if self.contact else ()
        if planted:
            count = float(len(planted))
            sx = sz = sr2 = sdx = sdz = sdxz = 0.0
            for leg in planted:
                px, pz = before[leg]
                after = self._foot(leg)
                dx = after[0] - px
                dz = after[1] - pz
                sx += px
                sz += pz
                sr2 += px * px + pz * pz
                sdx += dx
                sdz += dz
                sdxz += dx * pz - dz * px
            bx, bz, dyaw = _solve_twist(count, sx, sz, sr2, sdx, sdz, sdxz)
            cap = 0.01 * self.scale
            bx = max(-cap, min(cap, bx))
            bz = max(-cap, min(cap, bz))
            dyaw = max(-0.08, min(0.08, dyaw))
            cos_y, sin_y = math.cos(self.yaw), math.sin(self.yaw)
            self.x += bx * cos_y - bz * sin_y
            self.z += bx * sin_y + bz * cos_y
            self.yaw += dyaw

    def _foot(self, leg):
        """Horizontal foot position in the body frame (metres, +z backwards)."""
        if self._engine is not None:
            return self._engine.foot(leg)
        spec = self.shape.legs[leg]
        physics = self.shape.physics
        hip_index = self.shape.joint_index(spec.joints[0])
        thigh_index = self.shape.joint_index(spec.joints[1])
        thigh_spec = self.shape.joint_by_id(spec.joints[1])
        hip = self.joints[hip_index] if hip_index < len(self.joints) else 90.0
        thigh = (self.joints[thigh_index] if thigh_index < len(self.joints)
                 else thigh_spec.neutral)
        beta = math.radians(spec.yaw)
        hip_spec = self.shape.joint_by_id(spec.joints[0])
        theta = math.radians(_commanded(hip, hip_spec) - hip_spec.neutral)
        elevation = _thigh_lift(thigh, thigh_spec)
        phi = math.radians(physics.splay + elevation)
        reach = physics.hip_arm + physics.limb * math.sin(phi)
        # The hip swings the whole leg about the chassis X axis, so the foot's x
        # never changes: it travels purely fore/aft.
        return (spec.hip_x + reach * math.cos(beta),
                spec.hip_z - reach * math.sin(beta) - physics.body_drop * math.sin(theta))

    def _planted(self):
        """Legs whose foot reaches the ground under the current stance.

        Compares against the average support height rather than the body's
        instantaneous height, so the settle bounce cannot make a short leg look
        planted.
        """
        stance = self._support_height()
        tolerance = self.shape.physics.stance_tolerance
        return [leg for leg in range(len(self.shape.legs))
                if self._leg_support(leg) >= stance - tolerance]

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

    def _joint_value(self, joint):
        if joint.index < len(self.joints):
            return round(self.joints[joint.index], 3)
        return 0.0

    def _objects(self):
        """The body, its legs, its gimbal and the scene props, as data.

        A consumer reads the object list instead of guessing a layout: the id
        is stable, the type says how to read it, and nothing is positional.
        """
        objects = [{"id": "body", "type": "body",
                    "transform": {"x": round(self.x, 4), "y": round(self.y, 4),
                                  "z": round(self.z, 4), "yaw": round(self.yaw, 4),
                                  "roll": round(self.roll, 4), "pitch": round(self.pitch, 4)}}]
        for index, leg in enumerate(self.shape.legs):
            values = {}
            for joint_id in leg.joints:
                joint = self.shape.joint_by_id(joint_id)
                values[joint.role] = self._joint_value(joint)
            foot = self._foot(index)
            objects.append({"id": leg.id, "type": "leg", "joints": values,
                            "foot": [round(foot[0], 4), round(foot[1], 4)]})
        gimbal = {}
        for joint in self.shape.joints:
            if joint.role in ("gimbal_yaw", "gimbal_pitch"):
                gimbal[joint.role] = self._joint_value(joint)
        if gimbal:
            objects.append({"id": "gimbal", "type": "gimbal", "joints": gimbal})
        for prop in self.props:
            objects.append({"id": prop.id, "type": prop.kind,
                            "position": [round(value, 4) for value in prop.position],
                            "height": prop.height, "color": prop.color})
        return objects[:max(1, self.max_objects)]

    def scene(self):
        """Presentation data the 3D view renders, in view units (millimetres).

        The view draws what this describes instead of hard-coding a quadruped:
        the legs it carries, their mounting geometry, the neutral pose that
        separates a leg's resting angle from the commanded one, and the static
        props. A renderer that receives this needs to know nothing about the
        robot.
        """
        view = self.view or ViewSpec()
        physics = self.shape.physics
        legs = []
        for index, leg in enumerate(self.shape.legs):
            hip = self.shape.joint_by_id(leg.joints[0])
            thigh = self.shape.joint_by_id(leg.joints[1])
            claw = self.shape.joint_by_id(leg.joints[2])
            legs.append({
                "id": leg.id,
                # +x is right, +z is back: the scene mirrors x so the robot
                # faces the viewer the way the camera sees it.
                "x": round(leg.hip_x * 1000.0, 1),
                "z": round(leg.hip_z * 1000.0, 1),
                "y": round(physics.stand_height * 1000.0, 1),
                "yaw": round(leg.yaw, 1),
                # Link lengths, so the rendered limb reaches as far as the
                # simulated one. Without these the view draws its own idea of a
                # leg and the feet land somewhere the physics never puts them.
                "armLength": round(physics.hip_arm * 1000.0, 1),
                "limbLength": round(physics.limb * 1000.0, 1),
                "hipNeutral": hip.neutral,
                "hipMirror": bool(hip.mirror),
                "thighNeutral": thigh.neutral,
                "clawNeutral": claw.neutral,
                "thighMirror": bool(thigh.mirror),
                "thighOffset": thigh.offset,
            })
            # Preserve legacy snapshots for models with the default link radii.
            if (physics.hip_radius, physics.thigh_radius) != (PhysicsSpec.hip_radius, PhysicsSpec.thigh_radius):
                legs[-1].update(hipDiameter=physics.hip_radius * 2000, thighDiameter=physics.thigh_radius * 2000)
            if self.scale != 1.0:
                legs[-1]["clawLength"] = round(
                    (physics.claw or {}).get("length", 0.026) * 1000.0, 1)
        props = [{"id": prop.id, "kind": prop.kind,
                  "position": [round(prop.position[0] * 1000.0, 1),
                               round(prop.position[1] * 1000.0, 1),
                               round(prop.position[2] * 1000.0, 1)],
                  "height": None if prop.height is None else round(prop.height * 1000.0, 1),
                  "color": prop.color}
                 for prop in self.props]
        scene = {"legs": legs, "props": props, "order": list(view.order),
                 "clearColor": view.clear_color, "parts": view.parts,
                 "cameraDistance": view.camera_distance,
                 "cameraHeight": view.camera_height,
                 "cameraPitch": view.camera_pitch}
        if self.scale != 1.0:
            scene["scale"] = self.scale
        if view.background_color:
            scene["backgroundColor"] = "#%02x%02x%02x" % palette_rgb(view.background_color)
        if view.light_intensity != 1.0:
            scene["lightIntensity"] = view.light_intensity
        if view.textures:
            scene["textures"] = view.textures
            if view.texture_options:
                scene["textureOptions"] = view.texture_options
        if view.articulated_parts:
            scene["articulatedParts"] = self.articulated_parts()
        if self.instances:
            scene["instances"] = []
            for item in self.instances:
                world = self.instance_worlds.get(item.id)
                entry = {"id": item.id, "position": list(item.position), "yawDeg": item.yaw_deg,
                         "parts": {name: {**part, "position": list(part["position"]),
                                          "scale": list(part["scale"])}
                                   for name, part in item.parts.items()}}
                if item.scale != 1.0:
                    entry["scale"] = item.scale
                if world is not None and world.view.articulated_parts:
                    entry["articulatedParts"] = world.articulated_parts()
                elif item.source_spec and item.source_spec.view.articulated_parts:
                    entry["restParts"] = [{**part, "id": name, "jointIndex": None}
                                          for name, part in item.source_spec.view.articulated_parts.items()]
                scene["instances"].append(entry)
        if any(node.get("sway") for group in (scene, *scene.get("instances", ()))
               for node in (group.get("articulatedParts") or group.get("restParts") or ())):
            scene["timeAnimated"] = True
        return scene

    def articulated_parts(self):
        joints = {joint.id: joint for joint in self.shape.joints}
        parts = []
        for name, part in self.view.articulated_parts.items():
            joint = joints.get(part["joint"])
            parts.append({**part, "id": name, "jointIndex": joint.index if joint else None,
                          "zero": _driven(joint.neutral, joint) if joint else 0.0})
        return parts

    def instance_joints(self):
        """Copy current angles, separately from the static scene description."""
        result = {}
        for ident, world in self.instance_worlds.items():
            with world._lock:
                result[ident] = [round(value, 3) for value in world.joints]
        return result

    def _calm_state_locked(self):
        """Copy the scalar state a renderer needs, and nothing more.

        A caller must already hold ``self._lock``. Keeping this separate from
        :meth:`snapshot` is what lets the camera take a consistent sample
        without holding the lock through projection and PNG encoding: the
        simulation clock keeps ticking at ``dt`` while a frame is drawn, so a
        slow render cannot stall the world.
        """
        return {
            "t": round(self.t, 4),
            "pose": {"x": round(self.x, 4), "y": round(self.y, 4),
                     "z": round(self.z, 4), "yaw": round(self.yaw, 4),
                     "roll": round(self.roll, 4), "pitch": round(self.pitch, 4)},
            "joints": [round(value, 3) for value in self.joints],
        }

    def snapshot(self):
        with self._lock:
            return self._snapshot_locked()

    def _instance_world_poses_locked(self):
        """Raw poses of structured actor worlds; the caller holds ``self._lock``."""
        result = {}
        for ident, world in self.instance_worlds.items():
            with world._lock:
                # Legged models are unlocked around their standing reference:
                # their local scene geometry already contains the standing
                # height, so emitting the body-frame height would lift the
                # whole instance off the floor by one extra body height.
                lift = world.y - world.shape.physics.stand_height if world.shape.legs else world.y
                result[ident] = {
                    "position": [round(world.x, 4), round(lift, 4), round(world.z, 4)],
                    "yaw": round(world.yaw, 4), "roll": round(world.roll, 4),
                    "pitch": round(world.pitch, 4),
                }
        return result

    def _instance_world_poses(self):
        raw = self._instance_world_poses_locked()
        return {ident: {"position": pose["position"], "quat": _pose_quaternion(pose)}
                for ident, pose in raw.items()}

    def _snapshot_locked(self):
        """Build the full snapshot. The caller holds ``self._lock``."""
        gimbal = {}
        for joint in self.shape.joints:
            if joint.role in ("gimbal_yaw", "gimbal_pitch"):
                gimbal[joint.role] = self._joint_value(joint)
        return {
            "schema_version": 2,
            **({"weather": weather} if (weather := self._weather_locked()) else {}),
            "t": round(self.t, 4),
            "pose": {"x": round(self.x, 4), "y": round(self.y, 4),
                     "z": round(self.z, 4), "yaw": round(self.yaw, 4),
                     "roll": round(self.roll, 4), "pitch": round(self.pitch, 4)},
            "velocity": {"x": round(self.vx, 4), "y": round(self.vy, 4),
                         "z": round(self.vz, 4)},
            "contact": bool(self.contact),
            "joints": [round(value, 3) for value in self.joints],
            "gimbal": {"yaw": gimbal.get("gimbal_yaw", 0.0),
                       "pitch": gimbal.get("gimbal_pitch", 0.0)},
            "objects": self._objects(),
            "scene": self.scene(),
            **({"up_axis": "z", "wrist": {"q": self._engine.q.copy(), "rate": self._engine.rate.copy(),
                                          "force_n": self._engine.load}}
               if self.shape.physics.model == "cartesian_wrist" else {}),
            **({"claws": self._engine.claw_state()} if self._engine is not None and self._engine.claws else {}),
            **({"robot_geometry": self._engine.robot_geometry()}
               if self._engine is not None and self.shape.legs else {}),
            **({"instance_poses": self._engine.instance_poses()}
               if self._engine is not None and self.instances else {}),
            **({"instance_joints": self.instance_joints(),
                "instance_world_poses": self._instance_world_poses()}
               if self.instance_worlds else {}),
        }


class SimClock:
    """An explicit I2C tick replaces the wall clock for sampled-data experiments."""

    def __init__(self, world):
        self.world = world

    def i2c_write(self, address, data):
        if list(data) != [1]:
            return False
        self.world.step()
        return True

    def i2c_read(self, address, count):
        return list(struct.pack(">d", self.world.t)[:count])


class _WristRegisters:
    """Big-endian binary64 registers. A one-byte write selects the read offset."""

    def __init__(self, world):
        if world.shape.physics.model != "cartesian_wrist":
            raise WorldSpecError("wrist devices require cartesian_wrist")
        self.world = world
        self.offset = 0

    def i2c_read(self, address, count):
        with self.world._lock:
            sample = self.sample(self.world._engine)
            return list(struct.pack(f">{len(sample)}d", *sample)[self.offset:self.offset + count])

    def i2c_write(self, address, data):
        if len(data) != 1:
            return False
        self.offset = data[0]
        return True


class QuatImuSim(_WristRegisters):
    """Per-frame signed observation s_i (q delta_i) using the QSBG trial streams."""

    def __init__(self, world, seed, *, signature, noise_deg, flip_probability, sensor_index, trial):
        super().__init__(world)
        # Only a MuJoCo world can instantiate this device. Match the two
        # independent noise and sign streams in polishing_gesture.observations.
        import numpy as np

        self.noise, self.toggles = map(np.random.default_rng, np.random.SeedSequence([seed, trial]).spawn(2))
        self.signature = signature
        self.sigma = math.radians(noise_deg)
        self.probability = flip_probability
        self.index = sensor_index
        self.sign = 1
        self.last_time = None

    def sample(self, engine):
        if self.last_time != self.world.t:
            if self.last_time is not None and self.toggles.random(3)[self.index] < self.probability:
                self.sign *= -1
            delta = (self.noise.normal(size=(3, 3))[self.index] * self.sigma).tolist()
            theta = math.hypot(*delta)
            scale = math.sin(theta / 2) / theta if theta else 0.5
            dq = (math.cos(theta / 2), *(x * scale for x in delta))
            noisy = _multiply_quaternions(engine.q, dq)
            self.value = tuple(self.sign * x for x in _multiply_quaternions(self.signature, noisy))
            self.last_time = self.world.t
        return self.value


class ForceSensorSim(_WristRegisters):
    def sample(self, engine):
        return (engine.load,)


class WristTorqueSim(_WristRegisters):
    """Read ZYX hinge rates or write one complete (x,y,z,yaw,pitch,roll) command."""

    def sample(self, engine):
        return engine.rate

    def i2c_write(self, address, data):
        if len(data) != 48:
            return super().i2c_write(address, data)
        values = struct.unpack(">6d", bytes(data))
        if (not all(map(math.isfinite, values)) or max(map(abs, values[:3])) > 1
                or max(map(abs, values[3:])) > self.world.shape.physics.max_torque):
            return False
        with self.world._lock:
            self.world._engine.command(values[:3], values[3:])
        return True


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


class RainSensorSim:
    """Read-only big-endian hundredths of a millimetre per hour."""

    def __init__(self, world):
        self.world = world

    def i2c_read(self, address, count):
        raw = round(self.world.weather.rain_mm_h * 100).to_bytes(2, "big")
        return list(raw[:count].ljust(count, b"\0"))

    def i2c_write(self, address, data):
        return True


class MotionSim:
    """Simulator-only velocity source for the simulated body.

    Registers (all big-endian signed 16-bit, two's complement, fixed 100 per
    unit):

    - ``1``: body-frame forward speed (m/s * 100)
    - ``3``: body-frame lateral speed, +right (m/s * 100)
    - ``5``: yaw rate (deg/s * 100) -- converted to the world's rad/s
    - ``7``: clearance height above the support surface (m * 100)

    A write to a speed register arms a hold for the next tick of the world:
    the kinematic backend re-applies it after friction, and the MuJoCo backend
    feeds it into the free-joint velocity. A zero value clears that axis.
    Writes are clamped to the device's ``max_speed`` / ``max_yaw_rate``. No
    real hardware has this register map; it only exists on ``sim://`` buses.
    """

    SCALE = 100.0

    def __init__(self, world, *, base=0x00, max_speed=10.0, max_yaw_rate=360.0):
        self.world = world
        self.base = int(base)
        self.max_speed = float(max_speed)
        self.max_yaw_rate = float(max_yaw_rate)

    @staticmethod
    def _encode(value):
        raw = int(round(value * MotionSim.SCALE))
        raw = max(-0x8000, min(0x7FFF, raw))
        return [(raw >> 8) & 0xFF, raw & 0xFF]

    @staticmethod
    def _decode(high, low):
        raw = (high << 8) | low
        if raw & 0x8000:
            raw -= 0x10000
        return raw / MotionSim.SCALE

    def _registers(self):
        world = self.world
        speed = min(self.max_speed, math.hypot(world.vx, world.vz))
        angle = math.atan2(world.vz, world.vx) if speed > 0 else 0.0
        # Undo the body-to-world rotation used by command_velocity.
        local_angle = angle - world.yaw
        forward = speed * math.cos(local_angle)
        right = speed * math.sin(local_angle)
        clearance = world.y - world.shape.physics.ground_height
        values = (forward, right, math.degrees(world.yaw_rate), clearance)
        registers = []
        for value in values:
            registers.extend(self._encode(value))
        return registers

    def i2c_read(self, address, count):
        registers = self._registers()
        start = max(0, int(address) - self.base)
        return [registers[index] if index < len(registers) else 0
                for index in range(start, start + count)]

    def i2c_write(self, address, data):
        data = list(data or [])
        if len(data) < 3:
            return True
        # The write frame is a register pointer followed by big-endian pairs.
        # Registers are addressed relative to the device base, so a driver can
        # use the same base..base+8 window it reads.
        register = (data[0] & 0xFF) - self.base
        if register == 1:
            value = max(-self.max_speed, min(self.max_speed, self._decode(data[1], data[2])))
            self.world.command_velocity(forward=value)
        elif register == 3:
            value = max(-self.max_speed, min(self.max_speed, self._decode(data[1], data[2])))
            self.world.command_velocity(right=value)
        elif register == 5:
            # Clamp the raw signed value before scaling: a large command wraps in
            # the 16-bit register (e.g. 1000 deg/s * 100 -> negative), so clamp
            # the scaled register value to the device's limit first.
            raw_deg = self._decode(data[1], data[2])
            value = max(-self.max_yaw_rate, min(self.max_yaw_rate, raw_deg))
            self.world.command_velocity(yaw_rate=math.radians(value))
        elif register == 7:
            target = max(0.0, self._decode(data[1], data[2]))
            world = self.world
            if isinstance(world, _BodyRegisters):
                return False  # height comes from contacts in the common solver
            with world._lock:
                world.y += target - (world.y - world.shape.physics.ground_height)
                world.vy = 0.0
        return True


class Bme280Sim:
    """Bosch BME280: temperature, humidity and pressure over I2C.

    The registers return a fixed, plausible indoor reading rather than a
    random one: a simulation that answers differently on every read makes a
    control loop impossible to reason about, and a deterministic value is what
    lets a test assert on it. The sensor is read-only; writes (the ones a
    driver uses to set oversampling) are accepted and ignored.
    """

    def __init__(self, world, *, temperature=22.5, humidity=58.0,
                 pressure=1013.25, base=0x00):
        self.world = world
        self.temperature = float(temperature)
        self.humidity = float(humidity)
        self.pressure = float(pressure)
        self.base = int(base)

    def _registers(self):
        # The compensation formulas in the datasheet need the calibration block
        # this sensor exposes; returning the raw 20-bit ADC values keeps a real
        # driver's arithmetic meaningful instead of emitting nonsense.
        raw_temp = int(round((self.temperature + 40.0) / 165.0 * 1048576.0)) & 0xFFFFF
        raw_press = int(round((self.pressure - 300.0) / 1100.0 * 1048576.0)) & 0xFFFFF
        raw_hum = int(round(self.humidity / 100.0 * 65536.0)) & 0xFFFF
        registers = [0] * 0x100
        # 0xFA..0xFC pressure, 0xFD..0xFE temperature, 0xFD=temp MSB per datasheet.
        registers[0xFA] = raw_press >> 12 & 0xFF
        registers[0xFB] = raw_press >> 4 & 0xFF
        registers[0xFC] = (raw_press << 4) & 0xF0
        registers[0xFD] = raw_temp >> 12 & 0xFF
        registers[0xFE] = raw_temp >> 4 & 0xFF
        registers[0xFF] = 0
        registers[0xE1] = 0x00
        registers[0xE2] = raw_hum & 0xFF
        registers[0xE3] = raw_hum >> 8 & 0xFF
        return registers

    def i2c_read(self, address, count):
        registers = self._registers()
        start = max(0, int(address) - self.base)
        return [registers[i] if i < len(registers) else 0 for i in range(start, start + count)]

    def i2c_write(self, address, data):
        return True  # configuration writes are accepted and ignored


class Bh1750Sim:
    """Rohm BH1750: ambient light in lux over I2C.

    One-shot and continuous modes are both answered with the same value, which
    is what a steady light level reads like. The 16-bit count is the lux figure
    scaled by the datasheet's 1.2 factor, so a real driver dividing it back out
    reports the lux it was given.
    """

    LUX_PER_COUNT = 1.2

    def __init__(self, world, *, lux=450.0):
        self.world = world
        self.lux = float(lux)

    def _registers(self):
        count = int(round(self.lux / self.LUX_PER_COUNT))
        count = max(0, min(0xFFFF, count))
        return [count >> 8 & 0xFF, count & 0xFF]

    def i2c_read(self, address, count):
        registers = self._registers()
        start = max(0, int(address))
        return [registers[i] if i < len(registers) else 0 for i in range(start, start + count)]

    def i2c_write(self, address, data):
        return True  # a mode command changes nothing: the light level is fixed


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
        affected = set()
        for offset, value in enumerate(data[1:]):
            register = (reg + offset) & 0xFF
            self.regs[register] = value & 0xFF
            if 0x06 <= register <= 0x45:
                channel, slot = divmod(register - 0x06, 4)
                if slot >= 2:  # OFF_L or OFF_H, not an address-only or ON write
                    affected.add(channel)
        for channel in sorted(affected):
            joint = self.channels.get(channel)
            if joint is not None:
                self.world.set_joint(joint, self.off_to_angle(self._off_value(channel)))
        return True

    def i2c_read(self, address, count):
        return [self.regs.get((self.pointer + index) & 0xFF, 0) for index in range(count)]


class SCSCLSim:
    """Feetech SCSCL bus servos on a simulated UART (FT-SCS protocol).

    Mirrors the frames spoken by ``modules/SCSCL.lua``: ``FF FF ID LEN INST``
    parameters and the ``0xFF - sum`` checksum. Each bound station id owns one
    joint; a write to the big-endian goal position (0x2A/0x2B, 0..1023 steps)
    becomes that joint's target. Positions map linearly to degrees with
    ``512 -> 90 deg`` so a neutral servo sits at the model's neutral angle.
    PING and READ answer with a reply frame so the unmodified Lua driver can
    discover and read the bus just like real hardware.
    """

    INST_PING = 0x01
    INST_READ = 0x02
    INST_WRITE = 0x03
    REG_ID = 0x05
    REG_TORQUE = 0x28
    REG_GOAL = 0x2A
    REG_TIME = 0x2C
    REG_SPEED = 0x2E
    REG_LOCK = 0x30
    REG_PRESENT = 0x38
    FEEDBACK_LEN = 11
    _WRITABLE = frozenset((0x05, 0x28, 0x29, 0x2A, 0x2B, 0x2C, 0x2D, 0x2E, 0x2F, 0x30))

    def __init__(self, world, *, channels=None):
        self.world = world
        self.channels = {int(key): int(value) for key, value in (channels or {}).items()}
        self._rx = bytearray()
        self._servos = {}
        for servo_id in self.channels:
            regs = [0] * 0x44
            regs[self.REG_ID] = servo_id
            regs[self.REG_TORQUE] = 1
            joint = self.channels[servo_id]
            angle = world.joints[joint] if joint < len(world.joints) else 0.0
            start = self._angle_to_pos(angle)
            regs[self.REG_GOAL] = (start >> 8) & 0xFF
            regs[self.REG_GOAL + 1] = start & 0xFF
            regs[self.REG_SPEED] = 0x03
            regs[self.REG_SPEED + 1] = 0xE8
            regs[self.REG_LOCK] = 1
            self._servos[servo_id] = regs

    @staticmethod
    def _angle_to_pos(angle):
        return max(0, min(1023, int(round(float(angle) * 1024.0 / 180.0))))

    @staticmethod
    def _pos_to_angle(pos):
        return max(0, min(1023, int(pos))) * 180.0 / 1024.0

    @staticmethod
    def _checksum(values):
        return 0xFF - (sum(values) % 0x100)

    @classmethod
    def _frame(cls, ident, instruction, params=b""):
        body = [ident, len(params) + 2, instruction, *params]
        return bytes([0xFF, 0xFF, *body, cls._checksum(body)])

    @classmethod
    def _reply(cls, ident, error=0, params=b""):
        body = [ident, len(params) + 2, error, *params]
        return bytes([0xFF, 0xFF, *body, cls._checksum(body)])

    def _registers(self, servo_id):
        regs = self._servos[servo_id]
        out = [0] * 0x44
        out[self.REG_ID] = servo_id
        out[self.REG_TORQUE] = regs[self.REG_TORQUE]
        out[self.REG_GOAL:self.REG_GOAL + 2] = regs[self.REG_GOAL:self.REG_GOAL + 2]
        out[self.REG_TIME:self.REG_TIME + 2] = regs[self.REG_TIME:self.REG_TIME + 2]
        out[self.REG_SPEED:self.REG_SPEED + 2] = regs[self.REG_SPEED:self.REG_SPEED + 2]
        out[self.REG_LOCK] = regs[self.REG_LOCK]
        with self.world._lock:
            joint = self.channels[servo_id]
            angle = self.world.joints[joint] if joint < len(self.world.joints) else 0.0
        present = self._angle_to_pos(angle)
        goal = (regs[self.REG_GOAL] << 8) | regs[self.REG_GOAL + 1]
        out[self.REG_PRESENT] = (present >> 8) & 0xFF
        out[self.REG_PRESENT + 1] = present & 0xFF
        out[0x3E] = 80      # 8.0 V
        out[0x3F] = 35      # 35 C
        out[0x41] = 0       # status OK
        out[0x42] = 1 if present != goal else 0
        return out

    def _write_regs(self, servo_id, address, data):
        if not data:
            return False
        if any((address + offset) not in self._WRITABLE for offset in range(len(data))):
            return False
        regs = self._servos[servo_id]
        for offset, value in enumerate(data):
            regs[address + offset] = value & 0xFF
        if address <= self.REG_GOAL + 1 and address + len(data) > self.REG_GOAL:
            goal = (regs[self.REG_GOAL] << 8) | regs[self.REG_GOAL + 1]
            goal = max(0, min(1023, goal))
            self.world.set_joint(self.channels[servo_id], self._pos_to_angle(goal))
        return True

    def _handle(self, frame):
        rid = frame[2]
        instruction = frame[4]
        params = frame[5:-1]
        if instruction == self.INST_PING:
            if rid in self._servos:
                return self._reply(rid, 0, b"")
            return b""
        if instruction == self.INST_READ:
            if rid not in self._servos or len(params) < 2:
                return b""
            address, count = params[0], params[1]
            if count < 1 or count > 32:
                return b""
            registers = self._registers(rid)
            if address + count > len(registers):
                return b""
            return self._reply(rid, 0, bytes(registers[address:address + count]))
        if instruction == self.INST_WRITE:
            if len(params) < 2:
                return b""
            address, data = params[0], params[1:]
            if rid == 0xFE:
                if not all(self._write_regs(sid, address, data) for sid in self._servos):
                    return b""
                return b""
            if rid not in self._servos or not self._write_regs(rid, address, data):
                return b""
            return self._reply(rid, 0, b"")
        return b""

    def uart_write(self, data):
        """Feed UART bytes from the driver; return reply bytes for this write."""
        self._rx.extend(bytes(data))
        if len(self._rx) > 4096:
            del self._rx[:-1024]
        replies = bytearray()
        while len(self._rx) >= 4:
            if self._rx[0] != 0xFF or self._rx[1] != 0xFF:
                index = self._rx.find(b"\xFF\xFF")
                if index < 0:
                    self._rx.clear()
                    break
                del self._rx[:index]
                if len(self._rx) < 4:
                    break
            length = self._rx[3]
            total = length + 4
            if length < 2 or total > 520:
                del self._rx[0]
                continue
            if len(self._rx) < total:
                break
            frame = bytes(self._rx[:total])
            if frame[-1] != self._checksum(frame[2:-1]):
                del self._rx[0]
                continue
            del self._rx[:total]
            replies.extend(self._handle(frame))
        return bytes(replies)


class SimRig:
    """One world plus the devices attached to ``sim://`` buses."""

    def __init__(self, world=None, *, camera=None, module_resolver=None):
        self.world = world or SimWorld()
        self.camera = camera
        # Instance ID -> (structure path, SQL text, isolated device rig, module resolver).
        self.instances = {}
        self.primary = None
        self.event_model = None
        self.event_rules = ()
        self.module_resolver = module_resolver
        self._devices = {}
        self._clock_lock = threading.Lock()
        self._clock_owner = None
        self._clock_stop = None
        self._clock_thread = None
        self.manual_clock = False

    def start_clock(self, owner):
        """Run fixed physics ticks for exactly one execution owner."""
        if self.manual_clock:
            return
        with self._clock_lock:
            if self._clock_owner is owner:
                return
            if self._clock_owner is not None:
                raise RuntimeError("simulation rig already has a clock owner")
            dt = self.world.dt
            if not math.isfinite(dt) or dt <= 0:
                raise ValueError("simulation clock requires a finite positive step")
            stop = threading.Event()
            thread = threading.Thread(target=self._tick, args=(stop, dt),
                                      name="pymybot-sim", daemon=True)
            thread.start()
            self._clock_owner = owner
            self._clock_stop, self._clock_thread = stop, thread

    def _tick(self, stop, dt):
        deadline = time.monotonic() + dt
        while not stop.wait(max(0.0, deadline - time.monotonic())):
            # Cap catch-up after a suspend or a slow physics tick.
            now = time.monotonic()
            if now - deadline >= 8 * dt:
                deadline = now - 7 * dt
            self.world.step(dt)
            deadline += dt

    def stop_clock(self, owner):
        with self._clock_lock:
            if self._clock_owner is owner:
                self._clock_stop.set()
                self._clock_thread.join()
                self._clock_owner = self._clock_stop = self._clock_thread = None

    def attach(self, kind, identity, device):
        """Attach a device that answers on every bus of that kind."""
        self._devices[(kind, identity)] = device
        return device

    def attach_bus(self, kind, path, identity, device):
        """Attach a device that answers on one bus only.

        Strict binding is what a world spec needs: every device has an
        identity on exactly one bus, so two buses may use the same address
        without colliding and a structure that reaches for a device it did
        not declare gets a clear "not attached" error.
        """
        key = (kind, path, identity)
        if key in self._devices:
            raise WorldSpecError(f"duplicate simulation bus slot {key}")
        self._devices[key] = device
        return device

    def device(self, kind, identity, path=None):
        """Find an attached device, preferring the bus path when one is given.

        The bus-specific key wins; the shared key stays the fallback for rigs
        assembled with :meth:`attach`.
        """
        if path is not None:
            found = self._devices.get((kind, path, identity))
            if found is not None:
                return found
        return self._devices.get((kind, identity))

    def device_on_bus(self, kind, path):
        """Find the endpoint attached to one bus path (UART has no address)."""
        for key, device in self._devices.items():
            if len(key) == 3 and key[0] == kind and key[1] == path:
                return device
        return None

    def devices(self):
        """List the attached devices as ``(kind, path, identity, type)`` rows."""
        rows = []
        for key, device in self._devices.items():
            if len(key) == 3:
                kind, path, identity = key
            else:
                kind, identity = key
                path = None
            rows.append((kind, path, identity, type(device).__name__))
        return sorted(rows, key=lambda row: (row[0], row[1] or "", row[2]))

    def snapshot(self):
        return self.world.snapshot()


RIG_PROFILES = ("default", "spider")

# Component types a spec may name, and the behaviour behind each name. The
# registry is trusted code in the repository; a spec only picks a name and
# fills in parameters, so a remote world cannot introduce new behaviour.
COMPONENT_REGISTRY = {
    "sim_clock": lambda world, device, spec: SimClock(world),
    "quat_imu": lambda world, device, spec: QuatImuSim(world, spec.seed, **device.params),
    "force_sensor": lambda world, device, spec: ForceSensorSim(world),
    "wrist_torque": lambda world, device, spec: WristTorqueSim(world),
    "rain_sensor": lambda world, device, spec: RainSensorSim(world),
    "motion": lambda world, device, spec: MotionSim(
        world, base=device.params.get("base", device.address),
        max_speed=device.params.get("max_speed", 10.0),
        max_yaw_rate=device.params.get("max_yaw_rate", 360.0)),
    "pose_sensor": lambda world, device, spec: PoseSensor(
        world, base=device.params.get("base", 0x40)),
    "servo_bank": lambda world, device, spec: ServoBank(world),
    "pca9685": lambda world, device, spec: PCA9685Sim(
        world, address=device.address,
        channels={binding.channel: spec.shape.joint_index(binding.joint)
                  for binding in spec.bindings if binding.device == device.id}),
    "bme280": lambda world, device, spec: Bme280Sim(
        world,
        temperature=device.params.get("temperature", 22.5),
        humidity=device.params.get("humidity", 58.0),
        pressure=device.params.get("pressure", 1013.25),
        base=device.params.get("base", 0x00)),
    "bh1750": lambda world, device, spec: Bh1750Sim(
        world, lux=device.params.get("lux", 450.0)),
    "scscl": lambda world, device, spec: SCSCLSim(
        world,
        channels={binding.channel: spec.shape.joint_index(binding.joint)
                  for binding in spec.bindings if binding.device == device.id}),
}


def build_rig_from_spec(spec, *, world=None, structure=None, bus_map=None,
                        simulated_only=False, instance_modules=None, module_resolver=None,
                        structure_base=None):
    """Build a rig from a world spec: the body it simulates and its devices.

    Passing ``structure`` makes the structure the authority for the topology:
    the joints, the channel bindings and the controllers come from it, while
    the spec supplies the space and the physics. ``bus_map`` maps a structure
    bus onto a simulation bus, for example ``{"i2c-1": "sim://spider"}``.

    Every device is bound to the bus the spec names, and the channels the spec
    binds reach the joints it declares. ``instance_modules`` maps an instance ID
    to ``{module relative path: materialised file}`` -- what a remote source
    downloaded for that instance. Passing it makes it the authority: an
    instance it does not name is not started.
    """
    if structure is not None:
        spec = apply_structure(spec, structure, bus_map=bus_map, simulated_only=simulated_only,
                               structure_base=structure_base)
    if spec.shape is None:
        raise WorldSpecError("world spec carries no body shape")
    if structure is None:
        validate_topology(spec)
    if world is None:
        physics = spec.shape.physics
        world = SimWorld(dt=spec.dt, shape=spec.shape, props=spec.props, view=spec.view,
                         instances=spec.instances, weather=spec.weather, scale=spec.scale,
                         max_objects=spec.limits.get("max_objects", 64),
                         max_rate=physics.max_rate, gravity=physics.gravity,
                         friction=physics.friction, **spec.state)
    else:
        if world.shape.physics.backend != spec.shape.physics.backend:
            raise WorldSpecError("injected world has incompatible physics backend")
        for joint_id in (binding.joint for binding in spec.bindings):
            try:
                compatible = (world.shape.joint_index(joint_id) == spec.shape.joint_index(joint_id))
            except KeyError:
                compatible = False
            if not compatible:
                raise WorldSpecError(f"injected world has incompatible joint {joint_id!r}")
    rig = SimRig(world, camera=spec.camera, module_resolver=module_resolver)
    rig.primary, rig.event_model, rig.event_rules = spec.primary, spec.model_path, spec.events
    rig.manual_clock = any(device.type == "sim_clock" for device in spec.devices)
    # A shared bus may address independent mobile actors without starting
    # child robots. SimWorld.step already advances every actor in lockstep.
    actors = {device.params["instance"] for device in spec.devices if "instance" in device.params}
    endpoints = {}
    for item in spec.instances:
        if item.id in actors:
            source = item.source_spec
            shape = source.shape if source else BodyShape(joints=(), legs=(), physics=spec.shape.physics)
            if spec.shape.physics.backend == "mujoco":
                endpoint = _BodyRegisters(shape, world._lock, -math.radians(item.yaw_deg))
                world._engine.bind_mobile(item.id, endpoint)
                endpoints[item.id] = endpoint
                continue
            x, y, z = item.position
            world.instance_worlds[item.id] = SimWorld(
                dt=world.dt, shape=shape, view=source.view if source else ViewSpec(), x=x, y=y, z=z,
                yaw=-math.radians(item.yaw_deg), gravity=shape.physics.gravity, friction=shape.physics.friction)
            endpoints[item.id] = world.instance_worlds[item.id]
    for device in spec.devices:
        factory = COMPONENT_REGISTRY.get(device.type)
        if factory is None:
            raise WorldSpecError(f"unknown simulation component type: {device.type!r}")
        actor = endpoints[device.params["instance"]] if "instance" in device.params else world
        rig.attach_bus(device.bus, device.path, device.address, factory(actor, device, spec))
    structures = {}
    for item in spec.instances:
        if item.structure is None:
            continue
        modules = None
        if instance_modules is not None:
            modules = instance_modules.get(item.id)
            if modules is None:
                raise WorldSpecError(f"instance {item.id!r}: the operator did not authorise this structure")
        try:
            if item.structure not in structures:
                structures[item.structure] = read_file(item.structure, cap=64 * 1024)
            text = structures[item.structure]
            child_state = dict(item.source_spec.state)
            child_state.update({
                "x": item.position[0],
                "y": float(item.source_spec.state.get("y", 0.0)) + float(item.position[1]),
                "z": item.position[2],
                "yaw": -math.radians(item.yaw_deg),
            })
            local_spec = replace(item.source_spec, dt=world.dt, weather=world.weather,
                                 state=child_state)
            child = build_rig_from_spec(local_spec, structure=text,
                                        structure_base=item.structure.parent)
        except (OSError, SecurityError, ValueError) as exc:
            raise WorldSpecError(f"instance {item.id!r}: {exc}") from exc
        rig.instances[item.id] = (item.structure, text, child, modules)
    world.instance_worlds.update({ident: child.world
                                  for ident, (_path, _text, child, _modules) in rig.instances.items()})
    return rig


def build_rig(profile="default", *, world=None, spec=None, structure=None):
    """Build a simulation rig: the single place where devices are attached.

    ``profile`` selects a built-in device set:

    - ``default`` -- a read-only pose sensor on ``sim://imu`` at 0x40 plus a
      generic servo bank on ``sim://servo`` at 0x20;
    - ``spider`` -- the same two devices plus a PCA9685 on ``sim://spider``
      at 0x40.

    Passing ``spec`` builds from a world spec instead of a built-in profile;
    both go through the same assembly path, so a loaded world and a built-in
    one behave identically.

    Passing ``structure`` makes the structure the authority for the joints'
    mechanical facts, exactly as it already is for a spec-built rig: the
    offset each servo was calibrated with and whether it is wired backwards
    live in the structure, not in the profile. Without it a built-in rig would
    carry its own copy of the calibration and drift from the robot.

    Every device is bound to one bus, so a structure that reaches for a
    device it did not declare gets a clear "not attached" error instead of
    silently talking to the wrong chip. That is also what lets the CLI and
    the GUI share one rig instead of two worlds whose 0x40 meant different
    things.

    A world spec (``docs/sim-world-spec.md``) will replace these profiles with
    loaded data; until then the profiles are the contract, and every caller
    builds its rig here instead of attaching devices by hand.
    """
    if spec is not None:
        return build_rig_from_spec(spec, world=world, structure=structure)
    if profile not in RIG_PROFILES:
        raise ValueError(f"unknown simulation profile: {profile!r}")
    chosen = _spider_spec() if profile == "spider" else _default_spec()
    return build_rig_from_spec(chosen, world=world, structure=structure)


def build_robot_rig(structure):
    """Choose built-in geometry by topology, not by the last preview."""
    from .world_spec import is_sim_path, parse_structure_topology

    topology = parse_structure_topology(structure)
    simulated = {name for name, bus, _ in topology.controllers
                 if is_sim_path(topology.bus_path(bus))}
    simulated_scscl = {row[0] for row in topology.scscl_servos
                       if is_sim_path(topology.bus_path(row[1]))}
    simulated_sensors = any(is_sim_path(topology.bus_path(bus))
                            for _, _, bus, _ in topology.sensors)
    if not simulated and not simulated_sensors and not simulated_scscl:
        return build_rig("spider")
    names = {name for name, _, _, _, controller, _ in topology.servos
             if controller in simulated} | simulated_scscl
    spider = _spider_spec()
    if names == {joint.id for joint in spider.shape.joints} and not simulated_scscl:
        # Built-in channel/address defaults apply only without a structure.
        spec = replace(spider, bindings=(),
                       devices=tuple(d for d in spider.devices if d.type != "pca9685"))
    else:
        spec = WorldSpec(name="sim-robot", shape=BodyShape((), (), PhysicsSpec()),
                         devices=_default_spec().devices)
    return build_rig_from_spec(spec, structure=structure, simulated_only=True)


def default_rig():
    """Compatibility alias for ``build_rig("default")``."""
    return build_rig("default")


def default_spider_rig():
    """Compatibility alias for ``build_rig("spider")``."""
    return build_rig("spider")


def spider_joint_args(joints):
    """Map 14 flat joint/servo values to ``set_spider`` arguments.

    Legacy protocol: the 3D scene used to place its legs in the order
    right-back, right-front, left-back, left-front, so the per-leg triples are
    reordered to match ``robot_scene.qml``. A scene built from the world's own
    ``scene.legs`` needs no reordering, so this remains only as the fallback for
    a scene that predates it.
    Returns ``None`` when fewer than 14 values are available.
    """
    values = [float(value) for value in (joints or ())]
    if len(values) < 14:
        return None
    return (
        [values[0], values[9], values[3], values[6]],
        [values[1], values[10], values[4], values[7]],
        [values[2], values[11], values[5], values[8]],
        values[12],
        values[13],
    )


# The named palette a world spec may pick from. A spec names a colour; the
# value lives here so a remote world cannot inject arbitrary styling.
PALETTE = {
    "red": (255, 120, 120),
    "green": (140, 230, 150),
    "sky": (90, 200, 255),
    "amber": (255, 190, 90),
    "cyan": (110, 220, 230),
    "slate": (148, 163, 184),
    "white": (240, 244, 248),
    "black": (10, 14, 20),
    "blue_600": (37, 99, 235),
    "cyan_400": (34, 211, 238),
    "slate_400": (148, 163, 184),
    "slate_500": (100, 116, 139),
    "slate_700": (51, 65, 85),
    "slate_800": (30, 41, 59),
    "slate_950": (10, 14, 20),
}


def palette_rgb(name, fallback=(148, 163, 184)):
    """Resolve a palette name to an RGB triple for an image renderer."""
    if isinstance(name, str) and len(name) == 7 and name.startswith("#"):
        try:
            return tuple(int(name[i:i + 2], 16) for i in (1, 3, 5))
        except ValueError:
            pass
    return PALETTE.get(name, fallback)


def _floor_atlas(path):
    """Bound the software camera texture footprint independently of world size."""
    from PIL import Image
    with Image.open(path, formats=["PNG", "JPEG"]) as source:
        tile = source.convert("RGB").resize((128, 128), Image.Resampling.LANCZOS)
    atlas = Image.new("RGB", (2048, 2048))
    for z in range(0, atlas.height, tile.height):
        for x in range(0, atlas.width, tile.width):
            atlas.paste(tile, (x, z))
    return atlas, tile.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))


def _project_floor(image, world, top, camera, focal, yaw, pitch, flash):
    """Inverse-project rays onto Y=0; unresolved distant tiles use their mean colour."""
    from PIL import Image
    w, h = image.size
    if top >= h:
        return
    atlas, mean = world._floor_atlas
    size = world.view.parts["floor"].get("tile_size", 1.0)
    x, y, z = camera
    c, s = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    # Use a local origin just above the horizon, so the homography denominator
    # can be normalised even for a level camera. Anchor the pattern in world space.
    y0 = top - h / 2
    d = y0 * cp - focal * sp
    if abs(d) < 1e-8:
        d = 1e-8
    f = focal * cp + y0 * sp
    k = 128 * y / size
    u = atlas.width / 2 + 128 * ((x / size) % 1)
    v = atlas.height / 2 + 128 * ((z / size) % 1)
    coeff = (k * c / d, (u * cp + k * s * sp) / d, u + k * (s * f - c * w / 2) / d,
             -k * s / d, (v * cp + k * c * sp) / d, v + k * (c * f + s * w / 2) / d,
             0, cp / d)
    patch = atlas.transform((w, h - top), Image.Transform.PERSPECTIVE, coeff,
                            resample=Image.Resampling.BILINEAR, fillcolor=mean)
    light = world.view.light_intensity
    if light != 1 or flash:
        patch = patch.point([min(255, round(value * (light + gain * flash)))
                             for gain in (1.3, 1.5, 1.8) for value in range(256)])
    image.paste(patch, (0, top))


def _camera_weather(image, weather, t):
    """Screen-space precipitation for either camera; no simulation side effects."""
    if not weather:
        return image
    from PIL import ImageDraw
    w, h = image.size
    if weather["rain_mm_h"]:
        draw = ImageDraw.Draw(image, "RGBA")
        density = math.sqrt(weather["rain_mm_h"] / 50)
        count = min(3500, max(1, round(240 * density * w * h / (640 * 480))))
        for i in range(1, count + 1):
            speed = 0.7 + (i * 0.754877666 % 1)
            x = (i * 0.618033989 - t * speed * 0.09) % 1 * w
            y = (i * 0.414213562 + t * speed) % 1 * h
            length = max(2, h * speed * 0.025)
            draw.line((x, y, x - length * 0.12, y + length), (61, 111, 156, 110),
                      width=max(1, round(h / 720)))
    return image


def render_camera(world, width=640, height=480, *, device="sim://camera", camera=None):
    """Render one deterministic first-person PNG from the gimbal camera.

    The virtual camera sits on the body at gimbal-mount height and looks along
    ``body yaw + (gimbal yaw - 90)`` with pitch ``(gimbal pitch - 90)``. The
    scene is a metre-scale floor: perspective grid plus the props the world
    declares, so a world spec decides what the camera sees. No Qt, no hardware.
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:  # pragma: no cover - Pillow is a base dependency
        raise RuntimeError("sim camera needs Pillow") from exc
    # HAL enforces the per-axis and pixel ceilings before calling this renderer.
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("camera width/height must be integers") from None
    if not (1 <= w <= 8192 and 1 <= h <= 8192 and w * h <= 16 * 1024 * 1024):
        raise ValueError("camera dimensions exceed renderer limits")
    settings = camera or CameraSpec()
    # Sample joint readback and the solver configuration in the same tick, and
    # never hold the clock lock through GL setup, rendering or PNG encoding.
    # Only the scalars a frame needs are copied: building the full snapshot here
    # would run the object and scene descriptions under the lock, which is CPU
    # time the simulation clock would have to wait for.
    with world._lock:
        state = world._calm_state_locked()
        weather, t = world._weather_locked(), world.t
        engine = world._engine
        if engine is not None:
            from copy import copy
            model, qpos = copy(engine.model), engine.data.qpos.copy()
            instance_joints = world.instance_joints()
            instance_world_poses = world._instance_world_poses_locked()
    pose = state.get("pose") or {}
    def gimbal_angle(joint_id, role, fallback):
        for joint in reversed(world.shape.joints):
            if (joint.id == joint_id if joint_id is not None else joint.role == role):
                if joint.index < len(state["joints"]):
                    return float(state["joints"][joint.index])
                break
        return fallback

    pan = math.radians(gimbal_angle(settings.yaw_joint, "gimbal_yaw", settings.yaw_neutral)
                       - settings.yaw_neutral)
    yaw = float(pose.get("yaw", 0.0)) + pan
    pitch = max(-settings.pitch_limit, min(
        settings.pitch_limit,
        math.radians(gimbal_angle(settings.pitch_joint, "gimbal_pitch", settings.pitch_neutral)
                     - settings.pitch_neutral) * settings.pitch_scale + settings.pitch_offset))
    flash = weather["flash"] if weather else 0.0
    if engine is not None:
        from .mujoco_camera import capture
        image = capture(engine.mj, model, qpos, world, settings, pan, pitch, w, h, palette_rgb,
                        instance_joints, state["joints"], flash=flash, t=t,
                        instance_world_poses=instance_world_poses)
        buffer = io.BytesIO()
        _camera_weather(Image.fromarray(image), weather, t).save(buffer, format="PNG")
        return buffer.getvalue()
    cam_x = float(pose.get("x", 0.0))
    cam_y = float(pose.get("y", 0.12)) + settings.eye_height
    cam_z = float(pose.get("z", 0.0))
    focal = settings.focal_scale * min(w, h)
    cx, cy = w / 2.0, h / 2.0
    cos_y, sin_y = math.cos(yaw), math.sin(yaw)
    cos_p, sin_p = math.cos(pitch), math.sin(pitch)
    near = settings.near

    def to_camera(px, py, pz):
        dx, dy, dz = px - cam_x, py - cam_y, pz - cam_z
        right = dx * cos_y - dz * sin_y
        forward = dx * sin_y + dz * cos_y
        up = dy * cos_p - forward * sin_p
        depth = forward * cos_p + dy * sin_p
        return right, up, depth

    def project(point):
        if point[2] <= near:
            return None
        return (cx + focal * point[0] / point[2], cy - focal * point[1] / point[2])

    def segment(start, end, color, width=1):
        first, second = to_camera(*start), to_camera(*end)
        if first[2] <= near and second[2] <= near:
            return
        if first[2] <= near:
            blend = (near - first[2]) / (second[2] - first[2])
            first = tuple(first[i] + (second[i] - first[i]) * blend for i in range(3))
        elif second[2] <= near:
            blend = (near - second[2]) / (first[2] - second[2])
            second = tuple(second[i] + (first[i] - second[i]) * blend for i in range(3))
        a, b = project(first), project(second)
        if a and b:
            draw.line([a, b], fill=color, width=width)

    horizon = cy + focal * math.tan(pitch)
    view = world.view or ViewSpec()
    image = Image.new("RGB", (w, h), palette_rgb(view.background_color, (237, 240, 243)))
    draw = ImageDraw.Draw(image)
    top = max(0, min(h, int(horizon)))
    if world._floor_atlas is not None:
        _project_floor(image, world, max(0, math.ceil(horizon)), (cam_x, cam_y, cam_z), focal, yaw, pitch, flash)
    else:
        # Preserve headroom for the flash on otherwise pure white tiles.
        white = (220 if world.weather.thunder_mean_s else 255) * view.light_intensity
        surface = tuple(min(255, round(white + gain * flash)) for gain in (195, 220, 255))
        draw.rectangle([0, top, w, h], fill=surface)
        grid = (10, 10, 10)
        extent = settings.grid_extent
        for offset in range(-extent, extent + 1):
            segment((offset, 0, -extent), (offset, 0, extent), grid, 1)
            segment((-extent, 0, offset), (extent, 0, offset), grid, 1)
        if 0 <= horizon <= h:
            draw.line([(0, horizon), (w, horizon)], fill=(205, 210, 214), width=1)

    # Props come from the world, so the operator decides what the camera sees.
    for prop in world.props:
        if prop.height is None:
            continue
        color = palette_rgb(prop.color)
        if flash:
            color = tuple(min(255, round(v * (1 + gain * flash)))
                          for v, gain in zip(color, (0.6, 0.75, 1)))
        prop_x, _, prop_z = prop.position
        base = project(to_camera(prop_x, 0.0, prop_z))
        tip = project(to_camera(prop_x, prop.height, prop_z))
        if base and tip:
            draw.line([base, tip], fill=color, width=max(2, w // 200))
            radius = max(2, w // 240)
            draw.ellipse([tip[0] - radius, tip[1] - radius, tip[0] + radius, tip[1] + radius],
                         fill=color)

    buffer = io.BytesIO()
    _camera_weather(image, weather, t).save(buffer, format="PNG")
    return buffer.getvalue()
