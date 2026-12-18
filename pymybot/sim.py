"""Deterministic in-process simulation world + HAL device adapters (P3).

This is the *source of truth* behind a ``sim://`` bus. HAL routes I2C/SPI/... to
the adapters here, so drivers stay unchanged; sensor registers are derived from
``SimWorld`` state rather than fixed synthetic constants. No Qt, no hardware.
"""
from __future__ import annotations

import io
import math
import random
import threading
import time
from dataclasses import dataclass, field, replace

from .security import SecurityError, read_file
from .world_spec import (ACTOR_DISPLAY_ROLES, MONSTER_TARGET_ROLES, AttackSpec, AuraSpec,
                         BindingSpec, BodyShape, CameraSpec, DeviceSpec, JointSpec, LegSpec,
                         MonsterSpec, PhysicsSpec, PropSpec, StatsSpec, ViewSpec, WeatherSpec,
                         WorldSpec, WorldSpecError, apply_structure, default_display_name,
                         validate_topology)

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
STANCE_TOLERANCE = 0.003   # kept for legacy spec parity; has no physical effect
# Procedural 3D leg mounting (matches robot_scene.qml): the hip pivot hangs
# below the leg root and each claw jaw is a box 26 mm long and 7 mm wide.
LEG_HIP_OFFSET = 0.012
LEG_CLAW_LENGTH = 0.026
LEG_CLAW_HALF_WIDTH = 0.0035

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


# Visual-only auxiliary joints driven by the simulator for presentation. They
# never touch body motion, tilt, contact or any other physical quantity.
_VISUAL_AUX_NAMES = ("waist_roll", "waist_pitch", "attack_yaw", "attack_pitch",
                     "attack_stance", "attack_side", "left_hip_roll", "right_hip_roll")
_VISUAL_ATTACK_KEYS = (
    # seconds, attack_pitch (deg), attack_yaw (deg), attack_stance (deg),
    # attack_side (deg of 0.001 m slide), visual waist_pitch lean (deg)
    # A broad readable strike: pull the shoulders/spear back and lean the
    # torso away, then twist through and drive the arm/spear holder forward
    # (attack_side slides +Z along the chest) with a deep waist lunge. The
    # torso twist stays neutral; sleeves ride the arm pivots now, and the
    # spear stays clear of every body shape throughout the timeline.
    (0.00, 0.0, 0.0, 0.0, 0.0, 0.0),
    (0.14, -14.0, 12.0, 0.0, 0.0, -22.0),
    (0.22, -14.0, 12.0, 0.0, 0.0, -22.0),
    (0.34, 2.0, -18.0, 0.0, 40.0, 24.0),
    (0.42, 8.0, -24.0, 0.0, 80.0, 42.0),
    (0.54, 8.0, -24.0, 0.0, 80.0, 48.0),
    (0.74, 0.0, -16.0, 0.0, 20.0, 10.0),
    (0.88, 0.0, 0.0, 0.0, 0.0, 0.0),
)


def _visual_attack_pose(t):
    keys = _VISUAL_ATTACK_KEYS
    if t <= keys[0][0] or t >= keys[-1][0]:
        return 0.0, 0.0, 0.0, 0.0, 0.0
    for start, end in zip(keys, keys[1:]):
        if start[0] <= t <= end[0]:
            u = (t - start[0]) / (end[0] - start[0])
            u = u * u * (3.0 - 2.0 * u)
            return (start[2] + (end[2] - start[2]) * u,
                    start[1] + (end[1] - start[1]) * u,
                    start[3] + (end[3] - start[3]) * u,
                    start[4] + (end[4] - start[4]) * u,
                    start[5] + (end[5] - start[5]) * u)
    return 0.0, 0.0, 0.0, 0.0, 0.0


# Archer draw: windup -> full draw -> short hold -> release snap -> recoil ->
# recovery. Columns: lean, gesture (chest yaw), bow arm, draw arm, draw elbow,
# string pull, crouch (0..1 leg bend). The timeline is presentation-only.
_ARCHER_ATTACK_DURATION_S = 0.85
_ARCHER_ATTACK_KEYS = (
    (0.00, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    (0.16, -4.0, -11.0, -7.0, 16.0, 24.0, 18.0, 0.55),
    (0.36, -5.5, -14.0, -8.0, 59.0, 105.0, 80.0, 1.0),
    (0.50, -5.5, -14.0, -8.0, 59.0, 105.0, 80.0, 1.0),
    (0.56, 0.5, -10.0, -5.0, 66.0, 112.0, 0.0, 0.70),
    (0.68, 7.0, -4.0, -3.0, 48.0, 76.0, 0.0, 0.25),
    (0.85, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
)


def _archer_attack_pose(t):
    keys = _ARCHER_ATTACK_KEYS
    if t <= keys[0][0] or t >= keys[-1][0]:
        return (0.0,) * 7
    for start, end in zip(keys, keys[1:]):
        if start[0] <= t <= end[0]:
            u = (t - start[0]) / (end[0] - start[0])
            u = u * u * (3.0 - 2.0 * u)
            return tuple(start[i] + (end[i] - start[i]) * u for i in range(1, 8))
    return (0.0,) * 7


# Seconds into the strike timeline when the forward lunge lands its hit.
_STRIKE_HIT_TIME = 0.42
# A joint retargeted within this window is treated as script keyframe
# animation (smooth follow with a 4x transient rate budget); a single target
# write keeps the classic max_rate linear slew.
_KEYFRAME_WINDOW_S = 0.5
# One scheduled thunder event produces 0..3 consecutive flashes. Every gap
# (between events and between flashes of the same event) is sampled from the
# configured average thunder interval.
_LIGHTNING_MAX_COUNT = 3
# Presentation lunge timeline for a monster's bite; combat damage still lands
# on the tick the attack starts.
_MONSTER_ATTACK_DURATION_S = 0.45


def _strike_phase(elapsed):
    if elapsed < 0.22:
        return "windup"
    if elapsed < 0.54:
        return "thrust"
    if elapsed < 0.74:
        return "recover"
    return "return"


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


def articulated_part_transforms(nodes, joints, t=0.0):
    """Resolve visual articulated nodes with the 3D view's Euler convention.

    Returns ``(part, position, rotation)`` for every primitive node, with
    positions in metres and rotation as a 3x3 matrix. Optional NumPy helper
    used by tests and tools; the Qt view computes the same transforms in QML.
    """
    import numpy as np
    from .world_spec import visual_rotation

    def yaw_matrix(angle):
        c, s = math.cos(angle), math.sin(angle)
        return np.array([[c, 0., s], [0., 1., 0.], [-s, 0., c]])

    poses = {None: (np.zeros(3), np.eye(3))}
    for part in nodes:
        origin, parent = poses[part["parent"]]
        pitch, yaw, roll = map(math.radians, visual_rotation(part, t))
        cx, sx = math.cos(pitch), math.sin(pitch)
        cz, sz = math.cos(roll), math.sin(roll)
        rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
        rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
        origin = origin + parent @ part["position"]
        rotation = parent @ yaw_matrix(yaw) @ rx @ rz
        index = part["jointIndex"]
        if index is not None:
            delta_units = joints[index] - part["zero"]
            slide = part.get("slide")
            if slide:
                origin = origin + parent @ (np.asarray(slide, dtype=float) * delta_units)
            axis = part["axis"]
            if axis != "none":
                delta = (math.radians(delta_units)
                         * (-1 if axis.startswith("-") else 1) * part.get("jointScale", 1.0))
                c, s = math.cos(delta), math.sin(delta)
                rotation = rotation @ {"x": ((1, 0, 0), (0, c, -s), (0, s, c)),
                                       "y": ((c, 0, s), (0, 1, 0), (-s, 0, c)),
                                       "z": ((c, -s, 0), (s, c, 0), (0, 0, 1))}[axis[-1]]
        poses[part["id"]] = origin, rotation
        if part.get("primitive"):
            yield part, origin, rotation


@dataclass
class _MonsterAgent:
    """One live monster steering source attached to a child or primary world."""

    ident: str
    world: "SimWorld"
    motion: "MotionSim"
    spec: MonsterSpec
    target: str = ""
    owns_hold: bool = False
    attack_cooldown: float = 0.0
    attack_elapsed: float | None = None
    gait_phase: float = 0.0
    move_blend: float = 0.0
    gait_driven: bool = False


@dataclass
class _NpcAgent:
    """One autonomous NPC companion with a simulator-only motion source."""

    ident: str
    world: "SimWorld"
    motion: "MotionSim"
    target: str = ""
    attack_elapsed: float | None = None
    attack_cooldown: float = 0.0
    owns_hold: bool = False
    gait_phase: float = 0.0
    move_blend: float = 0.0


@dataclass
class _SceneCollider:
    """A horizontal circular collider for a scene actor or static prop."""

    ident: str
    radius: float
    world: "SimWorld | None" = None
    x: float = 0.0
    z: float = 0.0
    movable: bool = False
    # Relative collision mass; defaults to radius squared so the old
    # area-based push split is preserved unless a model/instance overrides it.
    mass: float = 1.0


@dataclass
class _ActorState:
    """Runtime nameplate/stat state for a primary, child or static actor."""

    ident: str
    name: str
    role: str
    stats: StatsSpec
    attack: AttackSpec = field(default_factory=AttackSpec)
    world: "SimWorld | None" = None
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    height: float = 0.0
    primary: bool = False
    hp: float = -1.0

    def __post_init__(self):
        if self.hp < 0.0:
            self.hp = float(self.stats.max_hp)


@dataclass
class _AuraActor:
    """One timed aura source attached to a primary, child or static instance."""

    ident: str
    spec: AuraSpec
    world: "SimWorld | None" = None
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    half_height: float = 0.1
    primary: bool = False


def _footprint_radius(view=None, parts=None):
    """Horizontal footprint radius in metres from visual primitive bounds.

    Part positions are metres while primitive scale is in 0.1 m units. This is
    deliberately a conservative circle around the model origin; callers can
    override it with ``collision_radius`` when a character needs a different
    gameplay footprint (for example long weapons or tails).
    """
    radius = 0.0
    entries = []
    if view is not None:
        entries.extend(part for name, part in (view.parts or {}).items() if name != "floor")
        entries.extend((view.articulated_parts or {}).values())
    if parts:
        entries.extend(part for name, part in parts.items() if name != "floor")
    for part in entries:
        if not isinstance(part, dict) or not part.get("primitive"):
            continue
        position = part.get("position") or (0.0, 0.0, 0.0)
        scale = part.get("scale") or (1.0, 1.0, 1.0)
        try:
            x, z = abs(float(position[0])), abs(float(position[2]))
            sx, sz = abs(float(scale[0])), abs(float(scale[2]))
        except (IndexError, TypeError, ValueError):
            continue
        reach = math.hypot(x + sx * 0.05, z + sz * 0.05)
        if reach > radius:
            radius = reach
    return radius


def _instance_collision_radius(item):
    if item.collision_radius is not None:
        return float(item.collision_radius)
    source = item.source_spec
    base = (_footprint_radius(view=source.view) if source is not None
            else _footprint_radius(parts=item.parts))
    return base * float(item.scale or 1.0)


# The 3D floor defaults mirror scene3d._push_floor: 21 grid lines spaced
# 0.2 m apart, centred on the world origin, so an unspecified floor is 4 m wide.
_FLOOR_DEFAULT_LINES = 21
_FLOOR_DEFAULT_STEP = 0.2


def _floor_half_extent(view):
    """Half-width in metres of the square ground the view draws around the origin.

    ``[view.floor].extent`` is the explicit total span. When a world only sets
    the grid (or only a texture, as scene entries do) the span is the rendered
    grid: ``(grid_lines - 1) * grid_step`` with the 3D view's defaults.
    """
    floor = {}
    if view is not None and isinstance(getattr(view, "parts", None), dict):
        floor = view.parts.get("floor") or {}
    if not isinstance(floor, dict):
        floor = {}
    extent = floor.get("extent")
    if extent is not None:
        try:
            value = float(extent)
        except (TypeError, ValueError):
            value = 0.0
        if math.isfinite(value) and value > 0.0:
            return value / 2.0
    try:
        lines = int(floor.get("grid_lines", _FLOOR_DEFAULT_LINES))
    except (TypeError, ValueError):
        lines = _FLOOR_DEFAULT_LINES
    try:
        step = float(floor.get("grid_step", _FLOOR_DEFAULT_STEP))
    except (TypeError, ValueError):
        step = _FLOOR_DEFAULT_STEP
    if not math.isfinite(step) or step <= 0.0:
        step = _FLOOR_DEFAULT_STEP
    span = max(1, lines - 1) * step
    if not math.isfinite(span) or span <= 0.0:
        span = (max(1, _FLOOR_DEFAULT_LINES - 1) * _FLOOR_DEFAULT_STEP)
    return span / 2.0


def _view_height(view=None, parts=None):
    """Approximate visible model height in metres from primitive bounds.

    A model whose parts form a deep parent chain (humanoid torso -> head) can
    state its visible height explicitly through ``[view] height = ...`` in
    model-local metres; otherwise the flat local bounds are used.
    """
    if view is not None and getattr(view, "height", None) is not None:
        return float(view.height)
    height = 0.0
    entries = []
    if view is not None:
        entries.extend(part for name, part in (view.parts or {}).items() if name != "floor")
        entries.extend((view.articulated_parts or {}).values())
    if parts:
        entries.extend(part for name, part in parts.items() if name != "floor")
    for part in entries:
        if not isinstance(part, dict) or not part.get("primitive"):
            continue
        position = part.get("position") or (0.0, 0.0, 0.0)
        scale = part.get("scale") or (1.0, 1.0, 1.0)
        try:
            y = abs(float(position[1])) + abs(float(scale[1])) * 0.05
        except (IndexError, TypeError, ValueError):
            continue
        if y > height:
            height = y
    return height


def _aura_rgb(color):
    if isinstance(color, str) and color.startswith("#") and len(color) == 7:
        return tuple(int(color[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    red, green, blue = palette_rgb(color)
    return (red / 255.0, green / 255.0, blue / 255.0)


@dataclass
class SimWorld:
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
    primary_id: str = ""
    primary_role: str = "prop"
    instance_worlds: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    _monster_agents: list = field(default_factory=list, init=False, repr=False, compare=False)
    _npc_agents: list = field(default_factory=list, init=False, repr=False, compare=False)
    _last_attackers: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    _colliders: list = field(default_factory=list, init=False, repr=False, compare=False)
    _aura_actors: list = field(default_factory=list, init=False, repr=False, compare=False)
    _aura_next_triggers: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    _actor_states: list = field(default_factory=list, init=False, repr=False, compare=False)
    # (vx, vz, yaw_rate) commanded by a sim-only MotionSim. The hold stays
    # active until the script writes zero to the same axis, or (for linear
    # motion) until the fixed step distance has been travelled.
    _motion_hold: tuple | None = field(default=None, init=False, repr=False, compare=False)
    # Remaining linear distance for a fixed-distance MotionSim step. ``None``
    # means the linear hold is continuous (step_distance == 0 or a direct
    # command_velocity call).
    _motion_distance_left: float | None = field(default=None, init=False, repr=False, compare=False)
    # Per-joint max_rate overrides (joint index -> deg/s); absent indexes use
    # the world-wide self.max_rate.
    _joint_rate_overrides: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    # Driver threads write targets while the scene clock steps and snapshots.
    _lock: object = field(default_factory=threading.RLock, repr=False, compare=False)
    # A dead actor's world is frozen: no motion, joint animation or writes.
    _dead: bool = field(default=False, init=False, repr=False, compare=False)
    # Visual-only auxiliary animation state (never affects body motion).
    _visual_attack_crouch: bool = field(default=False, init=False, repr=False, compare=False)
    _visual_attack_elapsed: float | None = field(default=None, init=False, repr=False, compare=False)
    _strike_hit_done: bool = field(default=False, init=False, repr=False, compare=False)
    # Keyframe joint-follow state. Plain single-target moves keep the exact
    # ``max_rate`` slew; scripts that retarget a joint faster than
    # _KEYFRAME_WINDOW_S switch that joint to a critically damped follow with a
    # transient speed budget so sparse animation tables stay fluid.
    _joint_clock: float = field(default=0.0, init=False, repr=False, compare=False)
    _joint_seen: list = field(default_factory=list, init=False, repr=False, compare=False)
    _joint_changed_at: list = field(default_factory=list, init=False, repr=False, compare=False)
    _joint_velocities: list = field(default_factory=list, init=False, repr=False, compare=False)
    _joint_smooth: list = field(default_factory=list, init=False, repr=False, compare=False)
    # Square ground bounds centred on the origin, derived from the world's
    # rendered floor. ``_floor_radius`` keeps the collider footprint inside the
    # floor when the world advances or collision separation pushes it.
    _floor_half: float = field(default=2.0, init=False, repr=False, compare=False)
    _floor_radius: float = field(default=0.0, init=False, repr=False, compare=False)
    _scene_cache: dict | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        self._floor_half = _floor_half_extent(self.view)
        self._floor_radius = _footprint_radius(view=self.view)
        self._init_weather()
        if self.shape is None:
            self.shape = SPIDER_SHAPE
        if self.shape.physics.backend != "kinematic":
            raise WorldSpecError("unknown physics backend")
        self._joint_rate_overrides = {joint.index: joint.max_rate
                                      for joint in self.shape.joints
                                      if joint.max_rate is not None}
        self._visual_joints = {joint.id: joint for joint in self.shape.joints
                               if joint.id in _VISUAL_AUX_NAMES}
        self._lateral_roll_indices = frozenset(joint.index for name, joint in self._visual_joints.items()
                                              if name in ("left_hip_roll", "right_hip_roll"))
        if self.joints is None:
            ordered = sorted(self.shape.joints, key=lambda joint: joint.index)
            if [joint.index for joint in ordered] != list(range(len(ordered))):
                raise WorldSpecError("joint indexes must uniquely cover 0..len(joints)-1")
            self.joints = [_driven(j.neutral, j) for j in ordered]
        if self.targets is None:
            self.targets = list(self.joints)
        size = max(len(self.joints), len(self.targets))
        self._joint_seen = [(self.targets[index] if index < len(self.targets)
                             else self.joints[index] if index < len(self.joints) else 0.0)
                            for index in range(size)]
        self._joint_changed_at = [None] * size
        self._joint_velocities = [0.0] * size
        self._joint_smooth = [False] * size
        self._floor_atlas = None
        floor = self.view.parts.get("floor", {}) if self.view else {}
        if floor.get("texture"):
            self._floor_atlas = _floor_atlas(floor["texture"])

    def _init_weather(self):
        self._strikes = 0
        self._last_strike = -math.inf
        self._next_strike = math.inf
        # Individual flash times still waiting inside the current event's
        # consecutive sequence.
        self._pending_strikes = []
        if self.weather.thunder_mean_s:
            self._storm = random.Random(self.weather.seed)
            self._next_strike = self.t + self._strike_interval()

    def _strike_interval(self):
        return self.weather.thunder_mean_s * self._storm.uniform(0.5, 1.5)

    def _advance_weather(self):
        """Apply every thunder event and pending flash up to the current time.

        Each event draws 0..3 consecutive flashes from the deterministic storm
        RNG. Consecutive flashes are spaced by the same random average-interval
        rule as whole events, and the next event is scheduled one such interval
        after the last flash of the current sequence.
        """
        while True:
            pending = self._pending_strikes[0] if self._pending_strikes else math.inf
            if pending <= self.t and pending <= self._next_strike:
                strike_time = self._pending_strikes.pop(0)
                self._strikes += 1
                self._last_strike = strike_time
            elif self._next_strike <= self.t:
                event_time = self._next_strike
                count = self._storm.randint(0, _LIGHTNING_MAX_COUNT)
                when = event_time
                for index in range(count):
                    self._pending_strikes.append(when)
                    if index + 1 < count:
                        when += self._strike_interval()
                self._next_strike = when + self._strike_interval()
            else:
                break

    def _weather_locked(self):
        if not (self.weather.rain_mm_h or self.weather.thunder_mean_s):
            return None
        age = self.t - self._last_strike
        return {"rain_mm_h": self.weather.rain_mm_h, "strike": self._strikes,
                "flash": round(max(0.0, 1.0 - age / 0.8), 4)}

    def _joint_angle_rad(self, joint, values):
        """Angle in ``values`` as radians relative to the joint's declared zero."""
        value = (values[joint.index] if joint.index < len(values)
                 else joint.neutral)
        raw = 180.0 - value if joint.mirror else value
        return math.radians(raw - (joint.offset + joint.neutral))

    def _joint_target_rad(self, joint):
        """Commanded angle as radians relative to the joint's declared zero."""
        return self._joint_angle_rad(joint, self.targets)

    def _update_visual_aux(self, span):
        """Drive visual-only auxiliary joints; never changes body physics.

        These joints exist for the layered 3D character (waist sway, spear
        gesture). Their values are a pure function of the action targets and
        the simulation clock, so the same action always produces the same
        picture without any solver or physical side effect.
        """
        joints = self._visual_joints
        if not joints:
            return
        legs = self.shape.legs
        left_knee = right_knee = None
        if len(legs) >= 2:
            try:
                # Sway follows the interpolated joints, not the discrete
                # targets, so the upper body stays in step with the legs.
                left_hip = self._joint_angle_rad(self.shape.joint_by_id(legs[0].joints[0]),
                                                 self.joints)
                left_knee = self._joint_target_rad(self.shape.joint_by_id(legs[0].joints[1]))
                right_hip = self._joint_angle_rad(self.shape.joint_by_id(legs[1].joints[0]),
                                                  self.joints)
                right_knee = self._joint_target_rad(self.shape.joint_by_id(legs[1].joints[1]))
            except KeyError:
                left_knee = right_knee = None
        if left_knee is not None:
            sway = max(-0.5, min(0.5, 0.20 * (left_hip - right_hip)))
            if "waist_roll" in joints:
                self.joints[joints["waist_roll"].index] = math.degrees(sway)
            crouch = min(left_knee, right_knee) > 0.08
            # Only bodies that actually carry the hero's spear-strike aux
            # joints run that timeline; other legged characters (archer,
            # queen, warrior) bend their legs for their own gestures.
            strike_model = "attack_yaw" in joints or "attack_pitch" in joints
            if strike_model:
                if crouch and not self._visual_attack_crouch:
                    self._visual_attack_elapsed = 0.0
                    self._strike_hit_done = False
                elif self._visual_attack_elapsed is not None:
                    if not crouch:
                        self._visual_attack_elapsed = None
                    else:
                        self._visual_attack_elapsed += span
                        if (not self._strike_hit_done
                                and self._visual_attack_elapsed >= _STRIKE_HIT_TIME):
                            self._strike_hit_done = True
                            self._resolve_strike_hits()
                        if self._visual_attack_elapsed >= _VISUAL_ATTACK_KEYS[-1][0]:
                            self._visual_attack_elapsed = None
            else:
                self._visual_attack_elapsed = None
                self._visual_attack_crouch = False
                self._strike_hit_done = False
            self._visual_attack_crouch = crouch if strike_model else False
            if self._visual_attack_elapsed is None:
                yaw = pitch = stance = side = lean = 0.0
            else:
                yaw, pitch, stance, side, lean = _visual_attack_pose(
                    self._visual_attack_elapsed)
            if "left_hip_roll" in joints and "right_hip_roll" in joints:
                # The hero faces local +Z, so local +X is screen left from behind.
                # Use actual joint lift so roll stays in phase with interpolated knees.
                vx, vz, _ = self._motion_hold or (0.0, 0.0, 0.0)
                lateral = vx * math.cos(self.yaw) + vz * math.sin(self.yaw)
                strength = 0.0 if crouch else max(-1.0, min(1.0, lateral / 0.3))
                for i, name in enumerate(("left_hip_roll", "right_hip_roll")):
                    knee = self.shape.joint_by_id(legs[i].joints[1])
                    lift = max(0.0, min(1.0, self._joint_angle_rad(knee, self.joints) / 0.55))
                    # Swing toward travel, with a wider reach on the leading leg.
                    leading = (strength > 0) == (i == 0)
                    goal = strength * lift * (14.0 if leading else 9.0)
                    index = joints[name].index
                    self.joints[index] += (goal - self.joints[index]) * -math.expm1(-20 * span)
            values = {"attack_yaw": yaw, "attack_pitch": pitch,
                      "attack_stance": stance, "attack_side": side,
                      "waist_pitch": lean}
            for name, value in values.items():
                joint = joints.get(name)
                if joint is not None:
                    self.joints[joint.index] = float(value)

    def joint_max_rate(self, index):
        """Angular speed limit (deg/s) for a joint: its own override or the world default."""
        return self._joint_rate_overrides.get(int(index), self.max_rate)

    def _clamp_floor_point(self, x, z, radius=0.0):
        """Keep a circle's centre inside the square floor, footprint included."""
        half = float(self._floor_half)
        if not math.isfinite(half) or half <= 0.0:
            return 0.0, 0.0
        margin = float(radius or 0.0)
        if not math.isfinite(margin) or margin < 0.0:
            margin = 0.0
        limit = max(0.0, half - margin)
        x = float(x)
        z = float(z)
        if not math.isfinite(x):
            x = 0.0
        if not math.isfinite(z):
            z = 0.0
        return min(limit, max(-limit, x)), min(limit, max(-limit, z))

    def _advance_joints(self, span):
        target_count = max(len(self.joints), len(self.targets))
        while len(self._joint_seen) < target_count:
            index = len(self._joint_seen)
            self._joint_seen.append(self.targets[index] if index < len(self.targets) else 0.0)
            self._joint_changed_at.append(None)
            self._joint_velocities.append(0.0)
            self._joint_smooth.append(False)
        self._joint_clock += span
        for index, current in enumerate(self.joints):
            if index in self._lateral_roll_indices:
                continue
            target = self.targets[index] if index < len(self.targets) else current
            if target != self._joint_seen[index]:
                previous = self._joint_changed_at[index]
                if previous is not None and self._joint_clock - previous <= _KEYFRAME_WINDOW_S:
                    self._joint_smooth[index] = True
                self._joint_changed_at[index] = self._joint_clock
                self._joint_seen[index] = target
            rate = self.joint_max_rate(index)
            if rate <= 0:
                self._joint_velocities[index] = 0.0
                continue
            if self._joint_smooth[index]:
                omega = min(80.0, max(20.0, rate * 0.5))
                cap = rate * 4.0
                velocity = self._joint_velocities[index]
                acceleration = omega * omega * (target - current) - 2.0 * omega * velocity
                velocity = max(-cap, min(cap, velocity + acceleration * span))
                value = current + velocity * span
                if abs(target - value) <= 0.05 and abs(velocity) <= 2.0:
                    value = target
                    velocity = 0.0
                    self._joint_smooth[index] = False
                self.joints[index] = value
                self._joint_velocities[index] = velocity
            else:
                limit = rate * span
                delta = max(-limit, min(limit, target - current))
                self.joints[index] = current + delta
                self._joint_velocities[index] = delta / span if span > 0 else 0.0

    def step(self, dt=None):
        """Advance one presentation-only world.

        Joints move toward their targets at ``max_rate`` (per-joint override,
        else the world default) and drive only the snapshot / 3D view. No
        action produces body motion, tilt, fall or contact response: the body
        translates and turns solely from a simulator-only ``motion`` device
        velocity hold, and its height changes only through that device's
        height register. Fixed substeps keep time integration deterministic.
        """
        dt = self.dt if dt is None else float(dt)
        if not math.isfinite(dt):
            raise ValueError("simulation step must be finite")
        dt = max(0.0, dt)
        with self._lock:
            self._step_monsters(dt)
            self._step_npcs(dt)
            self._step_locked(dt)
            for world in self.instance_worlds.values():
                with world._lock:
                    # Every structured actor shares the tick but keeps its own
                    # devices and clock offset; it never advances the parent
                    # clock.
                    world._step_locked(dt, clock=False)
                    world.t = self.t
                    world._last_strike, world._strikes = self._last_strike, self._strikes
            self._resolve_collisions()
        return dt

    def configure_npcs(self, agents=()):
        """Install autonomous NPC companions after their child worlds exist."""
        with self._lock:
            self._npc_agents = list(agents)

    def configure_monsters(self, agents=(), *, primary_id="", primary_role="prop"):
        """Install the scene's monster controllers and target-role metadata.

        Called once by the rig builder after child worlds and their motion
        devices exist. A primary actor is player-controlled by default; their
        role still lets monsters target it.
        """
        with self._lock:
            self.primary_id = str(primary_id or "")
            self.primary_role = str(primary_role or "prop")
            self._monster_agents = list(agents)

    def configure_colliders(self, colliders=()):
        """Install the scene's horizontal circle colliders (built once by the rig builder)."""
        with self._lock:
            self._colliders = list(colliders)

    def configure_auras(self, actors=()):
        """Install the scene's timed aura emitters (built once by the rig builder)."""
        with self._lock:
            self._aura_actors = list(actors)
            self._aura_next_triggers = {
                actor.ident: float(actor.spec.delay)
                for actor in self._aura_actors
                if actor.spec.intensity > 0.0
                and (actor.spec.heal > 0.0 or actor.spec.damage > 0.0)
            }

    def configure_actors(self, actors=()):
        """Install the scene's visible actors (nameplates, HP and attack)."""
        with self._lock:
            self._actor_states = list(actors)

    def set_actor_hp(self, ident, hp):
        """Set an actor's current HP (clamped to [0, max_hp]) for later combat."""
        value = float(hp)
        if not math.isfinite(value):
            raise ValueError("actor HP must be finite")
        with self._lock:
            for actor in self._actor_states:
                if actor.ident == ident:
                    actor.hp = max(0.0, min(float(actor.stats.max_hp), value))
                    self._sync_actor_vitality(actor)
                    return actor.hp
        raise KeyError(ident)

    def _sync_actor_vitality(self, actor):
        """Freeze or revive the actor's world when its HP reaches zero."""
        if actor is None or actor.world is None:
            return
        actor.world._set_dead(actor.hp <= 0.0)

    def _set_dead(self, dead):
        with self._lock:
            self._dead = bool(dead)
            if self._dead:
                self.vx = self.vz = self.vy = self.yaw_rate = 0.0
                self._motion_hold = None
                self._motion_distance_left = None
                self._visual_attack_elapsed = None
                self._visual_attack_crouch = False
                self._strike_hit_done = False
                for index in range(len(self._joint_velocities)):
                    self._joint_velocities[index] = 0.0
                # Freeze the visual pose exactly where death caught it: no
                # interpolation toward an older target after the actor dies.
                for index, joint in enumerate(self.joints):
                    if index < len(self.targets):
                        self.targets[index] = joint

    def _actor_state(self, ident):
        for actor in self._actor_states:
            if actor.ident == ident:
                return actor
        return None

    def _actor_world_pose(self, actor):
        if actor.world is not None:
            world = actor.world
            with world._lock:
                x, z = world.x, world.z
                y = (world.y - world.shape.physics.stand_height
                     if world.shape.legs else world.y)
                return x, y, z, world.yaw
        return actor.x, actor.y, actor.z, 0.0

    def _resolve_strike_hits(self):
        """Hit up to attack.targets enemies inside the attacker's front cone."""
        attacker = next((actor for actor in self._actor_states if actor.primary), None)
        if attacker is None or attacker.hp <= 0.0:
            return []
        if attacker.role == "monster":
            enemy_roles = ("human", "npc")
        elif attacker.role in ("human", "npc"):
            enemy_roles = ("monster",)
        else:
            return []
        ax, _ay, az, yaw = self._actor_world_pose(attacker)
        fx, fz = -math.sin(yaw), math.cos(yaw)
        spec = attacker.attack
        damage = float(spec.damage if spec.damage is not None else attacker.stats.attack)
        candidates = []
        for target in self._actor_states:
            if target is attacker or target.role not in enemy_roles or target.hp <= 0.0:
                continue
            tx, _ty, tz, _tyaw = self._actor_world_pose(target)
            dx, dz = tx - ax, tz - az
            distance = math.hypot(dx, dz)
            if distance > spec.range:
                continue
            if spec.arc < 360.0 and distance > 1e-9:
                dot = (dx * fx + dz * fz) / distance
                if dot + 1e-9 < math.cos(math.radians(spec.arc) * 0.5):
                    continue
            candidates.append((distance, target))
        candidates.sort(key=lambda item: item[0])
        hit = []
        for distance, target in candidates[:spec.targets]:
            if not self._attack_hits(attacker, target, distance):
                continue
            self._last_attackers[target.ident] = attacker.ident
            target.hp = max(0.0, float(target.hp) - max(0.0, damage))
            if target.hp <= 0.0:
                self._sync_actor_vitality(target)
            self._last_attackers[target.ident] = attacker.ident
            hit.append(target.ident)
        return hit

    def _npc_targets_locked(self, npc_id):
        """Return an attacked monster first, otherwise the nearest live monster."""
        candidates = []
        for actor in self._actor_states:
            if actor.ident == npc_id or actor.role != "monster" or actor.hp <= 0.0:
                continue
            x, _y, z, _yaw = self._actor_world_pose(actor)
            candidates.append((actor.ident, x, z))
        if not candidates:
            return None
        attacked = [item for item in candidates if self._last_attackers.get(npc_id) == item[0]]
        pool = attacked or candidates
        nx, _ny, nz, _ = self._actor_world_pose(self._actor_state(npc_id))
        return min(pool, key=lambda item: (item[1] - nx) ** 2 + (item[2] - nz) ** 2)

    def _step_npc_gesture(self, agent, dt):
        """Animate an NPC's visual gesture/pose layer."""
        shape = agent.world.shape
        joints = {item.id: item for item in shape.joints}
        if "archer_gesture" in joints:
            self._animate_archer(agent, joints, dt)
            return
        gesture = joints.get("queen_gesture")
        if gesture is None:
            return
        arm_joints = ("left_shoulder", "right_shoulder", "left_elbow", "right_elbow")
        actor = self._actor_state(agent.ident)
        if actor is None or actor.hp <= 0.0:
            agent.attack_elapsed = None
            for name in ("queen_gesture", *arm_joints):
                joint = joints.get(name)
                if joint is not None:
                    agent.world.joints[joint.index] = 0.0
                    agent.world.targets[joint.index] = 0.0
            return
        if agent.attack_elapsed is None:
            for name in ("queen_gesture", *arm_joints):
                joint = joints.get(name)
                if joint is not None:
                    agent.world.joints[joint.index] = 0.0
                    agent.world.targets[joint.index] = 0.0
            return
        agent.attack_elapsed += max(0.0, dt)
        t = agent.attack_elapsed
        if t < 0.18:
            amount = t / 0.18
            gesture_value = 42.0 * amount
            arm_value = -24.0 * amount
            elbow_value = 8.0 * amount
        elif t < 0.34:
            amount = (t - 0.18) / 0.16
            gesture_value = 42.0 - 94.0 * amount
            arm_value = -24.0 + 88.0 * amount
            elbow_value = 8.0 - 42.0 * amount
        elif t < 0.72:
            amount = 1.0 - (t - 0.34) / 0.38
            gesture_value = -52.0 * amount
            arm_value = 64.0 * amount
            elbow_value = -34.0 * amount
        else:
            gesture_value = arm_value = elbow_value = 0.0
            agent.attack_elapsed = None
        agent.world.joints[gesture.index] = gesture_value
        agent.world.targets[gesture.index] = gesture_value
        for name, sign in (("left_shoulder", 1.0), ("right_shoulder", -1.0)):
            joint = joints.get(name)
            if joint is not None:
                agent.world.joints[joint.index] = sign * arm_value
                agent.world.targets[joint.index] = sign * arm_value
        for name, sign in (("left_elbow", -1.0), ("right_elbow", 1.0)):
            joint = joints.get(name)
            if joint is not None:
                agent.world.joints[joint.index] = sign * elbow_value
                agent.world.targets[joint.index] = sign * elbow_value

    def _animate_monster_gait(self, agent, dt, speed=0.0, turn_rate=0.0):
        """Drive a legged monster's walk cycle directly in the presentation layer.

        Keeping the gait in ``SimWorld`` avoids one background MT script worker
        (and its Lua driver traffic) per monster instance; the visual result is
        the same four-leg walking cycle while the AI-owned motion hold moves
        the body.
        """
        world = agent.world
        legs = world.shape.legs
        if not legs:
            return
        joints = {joint.id: joint for joint in world.shape.joints}
        span = max(0.0, float(dt))
        moving = speed > 0.02 or turn_rate > 1.0
        goal = 1.0 if moving else 0.0
        with world._lock:
            if span > 0.0:
                agent.move_blend += (goal - agent.move_blend) * (1.0 - math.exp(-10.0 * span))
            if moving and span > 0.0:
                agent.gait_phase += span * (
                    6.5 + 4.0 * min(speed / 0.4, 1.5) + 0.03 * min(turn_rate, 120.0))
            blend = max(0.0, min(1.0, agent.move_blend))
            if blend <= 1e-4 and not moving:
                if not agent.gait_driven:
                    return
                agent.gait_driven = False
                targets = {}
                for leg in legs:
                    for joint_id in leg.joints:
                        joint = joints.get(joint_id)
                        if joint is not None:
                            targets[joint.index] = _driven(joint.neutral, joint)
                for index, value in targets.items():
                    if abs(world.targets[index] - value) > 1e-6:
                        world.targets[index] = value
                return
            agent.gait_driven = True
            phase_step = math.tau / len(legs)
            for leg_index, leg in enumerate(legs):
                phi = agent.gait_phase + leg_index * phase_step
                swing = math.sin(phi)
                lift = max(0.0, math.cos(phi))
                hip = joints.get(leg.joints[0])
                thigh = joints.get(leg.joints[1])
                claw = joints.get(leg.joints[2])
                if hip is not None:
                    world.targets[hip.index] = _driven(
                        hip.neutral + blend * (-18.0 + 14.0 * swing), hip)
                if thigh is not None:
                    world.targets[thigh.index] = _driven(
                        thigh.neutral + blend * (8.0 + 22.0 * lift), thigh)
                if claw is not None:
                    world.targets[claw.index] = _driven(
                        claw.neutral + blend * 4.0 * lift, claw)

    def _animate_archer(self, agent, joints, dt):
        """Drive an archer's shared visual pose as pure presentation.

        Idle breathing and weight shifts keep the stance alive; the walk cycle
        follows the NPC motion hold; the shot plays a windup, full draw, short
        hold, string release snap and recovery. Legs use ``targets`` so the
        normal ``max_rate`` follows them smoothly; the internal bow/body joints
        are written directly to stay crisp against ``_advance_joints``.
        """
        world = agent.world
        actor = self._actor_state(agent.ident)
        aux_names = ("archer_lean", "archer_gesture", "archer_bow_arm",
                     "archer_draw_arm", "archer_draw_elbow", "archer_string")
        if actor is None or actor.hp <= 0.0:
            agent.attack_elapsed = None
            agent.move_blend = 0.0
            with world._lock:
                for name in aux_names:
                    joint = joints.get(name)
                    if joint is not None:
                        world.joints[joint.index] = 0.0
                        world.targets[joint.index] = 0.0
                for leg in world.shape.legs:
                    for joint_id in leg.joints:
                        joint = joints.get(joint_id)
                        if joint is not None:
                            world.targets[joint.index] = _driven(joint.neutral, joint)
            return
        if agent.attack_elapsed is not None:
            agent.attack_elapsed += max(0.0, dt)
            if agent.attack_elapsed >= _ARCHER_ATTACK_DURATION_S:
                agent.attack_elapsed = None
        span = max(0.0, float(dt))
        with world._lock:
            speed = math.hypot(world.vx, world.vz)
            turn = abs(world.yaw_rate)
            moving = speed > 0.02 or turn > 0.06
            goal = 1.0 if moving else 0.0
            if span > 0.0:
                agent.move_blend += (goal - agent.move_blend) * (1.0 - math.exp(-9.0 * span))
            if moving and span > 0.0:
                agent.gait_phase += span * (5.5 + 3.5 * min(speed, 1.8) + 1.5 * min(turn, 2.0))
        now = self.t
        phase = (sum((i + 1) * ord(ch) for i, ch in enumerate(agent.ident)) % 628) / 100.0
        breath = math.sin(now * 1.7 + phase)
        sway = math.sin(now * 0.9 + phase * 1.3)
        idle_lean = 2.0 + 1.3 * breath
        idle_gesture = 4.5 * sway
        idle_bow = 3.0 * math.sin(now * 1.25 + phase + 0.6)
        idle_draw = 1.6 * math.sin(now * 1.05 + phase * 0.7)
        idle_elbow = 2.2 * math.sin(now * 0.95 + phase * 1.1)
        if agent.attack_elapsed is None:
            attack = (0.0,) * 7
        else:
            attack = _archer_attack_pose(agent.attack_elapsed)
        a_lean, a_gesture, a_bow, a_draw, a_elbow, a_string, crouch = attack
        values = {
            "archer_lean": idle_lean + a_lean,
            "archer_gesture": idle_gesture + a_gesture,
            "archer_bow_arm": idle_bow + a_bow,
            "archer_draw_arm": idle_draw + a_draw,
            "archer_draw_elbow": idle_elbow + a_elbow,
            "archer_string": a_string,
        }
        blend = max(0.0, min(1.0, agent.move_blend))
        speed_norm = min(1.0, speed / 0.65)
        turn_norm = min(1.0, turn / 1.5)
        stride = blend * (16.0 * speed_norm + 9.0 * turn_norm)
        lift = blend * (11.0 * speed_norm + 6.0 * turn_norm)
        gait = math.sin(agent.gait_phase)
        weight = 2.5 * math.sin(now * 0.75 + phase)
        with world._lock:
            for name, value in values.items():
                joint = joints.get(name)
                if joint is not None:
                    world.targets[joint.index] = float(value)
                    world.joints[joint.index] = float(value)
            for side, sign in (("left", 1.0), ("right", -1.0)):
                hip = joints.get(f"{side}_hip")
                knee = joints.get(f"{side}_knee")
                foot = joints.get(f"{side}_foot")
                hip_delta = sign * stride * gait + sign * weight + 4.0 * crouch
                knee_lift = lift * max(0.0, sign * gait) + 7.0 * crouch
                if hip is not None:
                    world.targets[hip.index] = _driven(hip.neutral + hip_delta, hip)
                if knee is not None:
                    world.targets[knee.index] = _driven(knee.neutral + knee_lift, knee)
                if foot is not None:
                    world.targets[foot.index] = _driven(
                        foot.neutral - 0.45 * hip_delta - 4.0 * crouch, foot)

    def _npc_attack(self, agent, target_id):
        attacker = self._actor_state(agent.ident)
        target = self._actor_state(target_id)
        if attacker is None or target is None or target.hp <= 0.0:
            return
        ax, _ay, az, _yaw = self._actor_world_pose(attacker)
        tx, _ty, tz, _ = self._actor_world_pose(target)
        distance = math.hypot(tx - ax, tz - az)
        if distance > attacker.attack.range:
            return
        agent.attack_elapsed = 0.0
        if not self._attack_hits(attacker, target, distance):
            self._last_attackers[target.ident] = attacker.ident
            return
        target.hp = max(0.0, target.hp - float(attacker.attack.damage
                                               if attacker.attack.damage is not None
                                               else attacker.stats.attack))
        if target.hp <= 0.0:
            self._sync_actor_vitality(target)
        self._last_attackers[target.ident] = attacker.ident

    def _actor_entries_locked(self):
        if not self._actor_states:
            return []
        result = []
        for actor in self._actor_states:
            if actor.world is not None:
                world = actor.world
                with world._lock:
                    x, z = world.x, world.z
                    y = (world.y - world.shape.physics.stand_height
                         if world.shape.legs else world.y)
            else:
                x, y, z = actor.x, actor.y, actor.z
            max_hp = float(actor.stats.max_hp)
            hp = max(0.0, min(max_hp, float(actor.hp)))
            result.append({
                "id": actor.ident,
                "name": actor.name,
                "role": actor.role,
                "primary": bool(actor.primary),
                "position": [round(x, 4), round(y, 4), round(z, 4)],
                "height": round(max(0.0, float(actor.height)), 4),
                "max_hp": round(max_hp, 4),
                "hp": round(hp, 4),
                "attack": round(float(actor.stats.attack), 4),
                "alive": hp > 0.0,
            })
        return result

    def _aura_position(self, actor):
        if actor.world is not None:
            world = actor.world
            with world._lock:
                x, z = world.x, world.z
                root_y = world.y - (world.shape.physics.stand_height
                                    if world.shape.legs else 0.0)
                y = root_y + actor.half_height
            return x, y, z
        return actor.x, actor.y, actor.z

    def _active_auras(self):
        if not self._aura_actors:
            return []
        now = self.t
        result = []
        for actor in self._aura_actors:
            spec = actor.spec
            if spec.intensity <= 0.0:
                continue
            source = self._actor_state(actor.ident)
            if source is not None and source.hp <= 0.0:
                continue
            delay, duration = spec.delay, spec.duration
            if spec.interval > 0.0:
                if now < delay:
                    continue
                phase = (now - delay) % spec.interval
                if phase >= duration:
                    continue
                progress = max(0.0, min(1.0, phase / duration))
            else:
                if now < delay or now >= delay + duration:
                    continue
                progress = max(0.0, min(1.0, (now - delay) / duration))
            x, y, z = self._aura_position(actor)
            color = spec.color
            if color.startswith("#"):
                color_hex = color.lower()
            else:
                red8, green8, blue8 = palette_rgb(color)
                color_hex = f"#{red8:02x}{green8:02x}{blue8:02x}"
            red, green, blue = _aura_rgb(color)
            result.append({
                "id": actor.ident,
                "x": round(x, 4), "y": round(y, 4), "z": round(z, 4),
                "radius": round(spec.radius, 4),
                "color": color_hex,
                "r": round(red, 4), "g": round(green, 4), "b": round(blue, 4),
                "intensity": round(spec.intensity, 4),
                "progress": round(progress, 4),
                "primary": bool(actor.primary),
            })
        return result

    def _apply_aura_skill(self, actor):
        """Apply one aura pulse: heal allies and damage enemies inside radius."""
        spec = actor.spec
        source = self._actor_state(actor.ident)
        if source is None or source.hp <= 0.0:
            return
        if source.role in ("human", "npc"):
            allies, enemies = ("human", "npc"), ("monster",)
        elif source.role == "monster":
            allies, enemies = ("monster",), ("human", "npc")
        else:
            return
        cx, _cy, cz = self._aura_position(actor)
        for target in list(self._actor_states):
            if target.hp <= 0.0:
                continue
            tx, _ty, tz, _tyaw = self._actor_world_pose(target)
            if math.hypot(tx - cx, tz - cz) > spec.radius:
                continue
            if spec.heal > 0.0 and target.role in allies:
                target.hp = min(float(target.stats.max_hp),
                                float(target.hp) + float(spec.heal))
            if spec.damage > 0.0 and target.role in enemies:
                target.hp = max(0.0, float(target.hp) - float(spec.damage))
                if target.hp <= 0.0:
                    self._sync_actor_vitality(target)
                self._last_attackers[target.ident] = source.ident

    def _advance_aura_skills(self):
        if not self._aura_next_triggers:
            return
        for actor in self._aura_actors:
            ident = actor.ident
            if ident not in self._aura_next_triggers:
                continue
            spec = actor.spec
            next_time = self._aura_next_triggers[ident]
            while next_time is not None and next_time <= self.t + 1e-9:
                if spec.intensity > 0.0:
                    self._apply_aura_skill(actor)
                if spec.interval > 0.0:
                    next_time += spec.interval
                else:
                    next_time = None
            self._aura_next_triggers[ident] = next_time

    def _resolve_collisions(self):
        """Keep actors and static scene props from overlapping on the XZ plane.

        All movement stays presentation-only: collisions simply separate
        overlapping circles after each world tick. Movable bodies (primary and
        structured instances with a motion device) participate symmetrically,
        static bodies only push movers out. Height and vertical motion are not
        modelled; floor markers and other flat props are ignored unless they
        declare a collision radius.
        """
        if not self._colliders:
            return
        bodies = []
        for collider in self._colliders:
            radius = float(collider.radius)
            if radius <= 0.0:
                continue
            if collider.world is not None:
                with collider.world._lock:
                    x, z = collider.world.x, collider.world.z
            else:
                x, z = float(collider.x), float(collider.z)
            # Corpses keep their collider's pushability: a dead actor's own
            # world stays frozen (no motion/actions), but other bodies can
            # still shove the body aside.
            movable = bool(collider.movable)
            mass = float(collider.mass)
            if not math.isfinite(mass) or mass <= 0.0:
                mass = radius * radius
            bodies.append([collider, x, z, radius, movable, mass])
        # Iterate until contacts settle: a body displaced in one pair must be
        # able to pass that push on to whatever it then touches, so static
        # placement order cannot stop a chain of pushed objects.
        # Boundary clamps can absorb one body's share of a separation, so
        # leave enough passes for the other body to take up the slack.
        max_iterations = min(128, max(64, len(bodies) * 4))
        for _ in range(max_iterations):
            moved = False
            for index, first in enumerate(bodies):
                for second in bodies[index + 1:]:
                    dx, dz = second[1] - first[1], second[2] - first[2]
                    min_distance = first[3] + second[3]
                    distance_sq = dx * dx + dz * dz
                    if distance_sq >= min_distance * min_distance:
                        continue
                    if distance_sq <= 1e-18:
                        nx, nz, distance = 1.0, 0.0, 0.0
                    else:
                        distance = math.sqrt(distance_sq)
                        nx, nz = dx / distance, dz / distance
                    overlap = min_distance - distance
                    if overlap <= 1e-9:
                        continue
                    first_movable, second_movable = first[4], second[4]
                    if not first_movable and not second_movable:
                        continue
                    if first_movable and second_movable:
                        wa = 1.0 / first[5]
                        wb = 1.0 / second[5]
                        total = wa + wb
                        push_first = overlap * wa / total
                        push_second = overlap * wb / total
                    elif first_movable:
                        push_first, push_second = overlap, 0.0
                    else:
                        push_first, push_second = 0.0, overlap
                    before_first = (first[1], first[2])
                    before_second = (second[1], second[2])
                    first[1] -= nx * push_first
                    first[2] -= nz * push_first
                    second[1] += nx * push_second
                    second[2] += nz * push_second
                    if first_movable:
                        first[1], first[2] = self._clamp_floor_point(
                            first[1], first[2], first[3])
                    if second_movable:
                        second[1], second[2] = self._clamp_floor_point(
                            second[1], second[2], second[3])
                    moved = (moved or (first[1], first[2]) != before_first
                             or (second[1], second[2]) != before_second)
            if not moved:
                break
        for collider, x, z, radius, movable, _mass in bodies:
            world = collider.world
            if world is None or not movable:
                continue
            x, z = self._clamp_floor_point(x, z, radius)
            with world._lock:
                if world.x != x or world.z != z:
                    world.x, world.z = x, z

    def _monster_targets_locked(self):
        targets = []
        state = self._actor_state(self.primary_id)
        if (self.primary_id and self.primary_role in MONSTER_TARGET_ROLES
                and (state is None or state.hp > 0.0)):
            targets.append((self.primary_id, self.x, self.z))
        for item in self.instances:
            if item.role not in MONSTER_TARGET_ROLES:
                continue
            state = self._actor_state(item.id)
            if state is not None and state.hp <= 0.0:
                continue
            world = self.instance_worlds.get(item.id)
            if world is None:
                targets.append((item.id, float(item.position[0]), float(item.position[2])))
                continue
            with world._lock:
                targets.append((item.id, world.x, world.z))
        return targets

    def _monster_attack(self, agent, target_id):
        attacker = self._actor_state(agent.ident)
        target = self._actor_state(target_id)
        if attacker is None or target is None or target.hp <= 0.0:
            return False
        ax, _ay, az, _yaw = self._actor_world_pose(attacker)
        tx, _ty, tz, _ = self._actor_world_pose(target)
        distance = math.hypot(tx - ax, tz - az)
        if distance > attacker.attack.range:
            return False
        if not self._attack_hits(attacker, target, distance):
            self._last_attackers[target.ident] = attacker.ident
            return True
        damage = attacker.attack.damage if attacker.attack.damage is not None else attacker.stats.attack
        target.hp = max(0.0, float(target.hp) - max(0.0, float(damage)))
        if target.hp <= 0.0:
            self._sync_actor_vitality(target)
        self._last_attackers[target.ident] = attacker.ident
        return True

    @staticmethod
    def _attack_hits(attacker, target, distance):
        """Resolve a deterministic accuracy roll for repeatable simulations."""
        spec = attacker.attack
        probability = float(spec.accuracy)
        if probability > spec.min_accuracy:
            fraction = max(0.0, min(1.0, distance / float(spec.range)))
            probability = float(spec.accuracy) + fraction * (
                float(spec.min_accuracy) - float(spec.accuracy))
        if probability >= 1.0:
            return True
        if probability <= 0.0:
            return False
        seed = (f"{attacker.ident}:{target.ident}:{attacker.world.t:.6f}:"
                f"{distance:.6f}:{spec.accuracy:.4f}:{spec.min_accuracy:.4f}")
        return random.Random(seed).random() < probability

    def _monster_attack_entries_locked(self):
        if not self._monster_agents:
            return []
        result = []
        duration = _MONSTER_ATTACK_DURATION_S
        for agent in self._monster_agents:
            if agent.attack_elapsed is None:
                continue
            state = self._actor_state(agent.ident)
            if state is not None and state.hp <= 0.0:
                continue
            progress = max(0.0, min(1.0, agent.attack_elapsed / duration))
            result.append({"id": agent.ident, "progress": round(progress, 4)})
        return result

    def _step_monsters(self, dt):
        if not self._monster_agents:
            return
        targets = self._monster_targets_locked()
        for agent in self._monster_agents:
            world, motion = agent.world, agent.motion
            if world is None or motion is None:
                continue
            agent_state = self._actor_state(agent.ident)
            if agent_state is not None and agent_state.hp <= 0.0:
                agent.target = ""
                agent.attack_elapsed = None
                if agent.owns_hold:
                    motion.hold()
                    agent.owns_hold = False
                continue
            if agent.attack_elapsed is not None:
                agent.attack_elapsed += dt
                if agent.attack_elapsed >= _MONSTER_ATTACK_DURATION_S:
                    agent.attack_elapsed = None
            agent.attack_cooldown = max(0.0, agent.attack_cooldown - dt)
            if not targets:
                agent.target = ""
                if agent.owns_hold:
                    motion.hold()
                    agent.owns_hold = False
                self._animate_monster_gait(agent, dt, 0.0, 0.0)
                continue
            # Grudge: a monster remembers whoever last damaged it and keeps
            # chasing that attacker while they are alive and still a valid
            # human/NPC target, even if someone else is nearer.
            grudge = self._last_attackers.get(agent.ident)
            chosen = next((item for item in targets if item[0] == grudge), None)
            if chosen is None:
                with world._lock:
                    mx, mz = world.x, world.z
                chosen = min(targets, key=lambda target: (
                    (target[1] - mx) ** 2 + (target[2] - mz) ** 2))
            target_id, tx, tz = chosen
            agent.target = target_id
            with world._lock:
                mx, mz = world.x, world.z
                dx, dz = tx - mx, tz - mz
                distance = math.hypot(dx, dz)
                forward = math.radians(motion.heading_offset) + world.yaw
                if abs(dx) + abs(dz) > 1e-12:
                    desired = math.atan2(dz, dx)
                else:
                    desired = forward
                error = math.remainder(desired - forward, math.tau)
                turn_limit = min(float(agent.spec.turn_rate), float(motion.max_yaw_rate))
                turn = max(-turn_limit, min(turn_limit, math.degrees(error) * 4.0))
                if abs(error) <= math.radians(0.5):
                    turn = 0.0
                speed = 0.0
                if distance > float(agent.spec.stop_distance):
                    speed = min(float(agent.spec.speed), float(motion.max_speed))
                if (agent_state is not None
                        and distance <= float(agent_state.attack.range)
                        and abs(error) <= math.radians(12.0)):
                    if agent.attack_cooldown <= 0.0:
                        if self._monster_attack(agent, target_id):
                            agent.attack_cooldown = 1.0
                            agent.attack_elapsed = 0.0
                if speed <= 0.0 and turn == 0.0:
                    motion.hold()
                    self._animate_monster_gait(agent, dt, 0.0, 0.0)
                else:
                    logical_turn = -turn if motion.yaw_invert else turn
                    motion.hold(forward=speed, yaw_rate=logical_turn)
                    self._animate_monster_gait(agent, dt, speed, abs(turn))
                agent.owns_hold = True

    def _step_npcs(self, dt):
        """Let NPC companions pursue and strike live monsters."""
        for agent in self._npc_agents:
            actor = self._actor_state(agent.ident)
            if actor is None or actor.hp <= 0.0:
                agent.attack_elapsed = None
                agent.target = ""
                self._step_npc_gesture(agent, 0.0)
                if agent.owns_hold:
                    agent.motion.hold()
                    agent.owns_hold = False
                continue
            target = self._npc_targets_locked(agent.ident)
            if target is None:
                agent.attack_elapsed = None
                self._step_npc_gesture(agent, dt)
                if agent.owns_hold:
                    agent.motion.hold()
                    agent.owns_hold = False
                agent.target = ""
                continue
            target_id, tx, tz = target
            agent.target = target_id
            with agent.world._lock:
                x, z = agent.world.x, agent.world.z
                forward = math.radians(agent.motion.heading_offset) + agent.world.yaw
                dx, dz = tx - x, tz - z
                distance = math.hypot(dx, dz)
                desired = math.atan2(dz, dx) if distance > 1e-12 else forward
                error = math.remainder(desired - forward, math.tau)
                turn = max(-float(agent.motion.max_yaw_rate),
                           min(float(agent.motion.max_yaw_rate), math.degrees(error) * 4.0))
                if abs(error) <= math.radians(1.0):
                    turn = 0.0
                if distance <= float(actor.attack.range):
                    self._step_npc_gesture(agent, dt)
                    agent.motion.hold(yaw_rate=-turn if agent.motion.yaw_invert else turn)
                    agent.owns_hold = True
                    agent.attack_cooldown = max(0.0, agent.attack_cooldown - dt)
                    if agent.attack_cooldown <= 0.0 and abs(error) <= math.radians(12.0):
                        self._npc_attack(agent, target_id)
                        agent.attack_cooldown = 1.0
                else:
                    agent.attack_elapsed = None
                    speed = min(0.65, float(agent.motion.max_speed))
                    agent.motion.hold(forward=speed,
                                      yaw_rate=-turn if agent.motion.yaw_invert else turn)
                    agent.owns_hold = True
                    self._step_npc_gesture(agent, dt)

    def _step_locked(self, dt, *, clock=True):
        remaining = dt
        while remaining > 1e-9:
            span = min(remaining, 1.0 / self.shape.physics.substep_hz)
            self._advance(span)
            remaining -= span
        if clock:
            self.t += dt
            self._advance_weather()
            self._advance_aura_skills()

    def _advance(self, span):
        self._advance_joints(span)
        self._update_visual_aux(span)
        # Body motion comes only from a simulator-only MotionSim velocity
        # hold. Actions never move, tilt or accelerate the body.
        if self._dead:
            self.vx = self.vz = self.vy = self.yaw_rate = 0.0
            self._motion_hold = None
            self._motion_distance_left = None
            return
        if self._motion_hold is None:
            self.vx = self.vz = self.yaw_rate = 0.0
            self._motion_distance_left = None
            self.vy = 0.0
            return
        vx, vz, yaw_rate = self._motion_hold
        self.vx, self.vz, self.yaw_rate = vx, vz, yaw_rate
        if self._motion_distance_left is not None and (vx or vz):
            travel = math.hypot(vx, vz) * span
            if travel >= self._motion_distance_left - 1e-12:
                ratio = (self._motion_distance_left / travel) if travel > 1e-15 else 0.0
                self.x += vx * span * ratio
                self.z += vz * span * ratio
                self.x, self.z = self._clamp_floor_point(
                    self.x, self.z, self._floor_radius)
                self.yaw += yaw_rate * span
                self._motion_distance_left = None
                if abs(yaw_rate) > 1e-12:
                    self._motion_hold = (0.0, 0.0, yaw_rate)
                    self.vx = self.vz = 0.0
                else:
                    self._motion_hold = None
                    self.vx = self.vz = self.yaw_rate = 0.0
                self.vy = 0.0
                return
            self._motion_distance_left -= travel
        self.x += vx * span
        self.z += vz * span
        self.x, self.z = self._clamp_floor_point(
            self.x, self.z, self._floor_radius)
        self.yaw += yaw_rate * span
        self.vy = 0.0

    def _foot(self, leg):
        """Horizontal foot position in the body frame (metres, +z backwards)."""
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

    def command_velocity(self, *, forward=None, right=None, yaw_rate=None, step_distance=None):
        """Set a body-frame velocity hold.

        ``forward`` is +X in the body frame (m/s), ``right`` is +Z (the
        model's lateral axis, m/s), and ``yaw_rate`` is radians per second --
        the same unit as ``SimWorld.yaw``. Omitting an axis leaves it
        unchanged. The hold is re-applied on every world tick.

        ``step_distance`` limits a newly written linear command to a fixed
        travel distance in metres: once the body has travelled that far, the
        linear part of the hold is cleared automatically (an active yaw hold
        remains). ``None`` or ``0`` keeps the linear hold continuous.
        """
        with self._lock:
            if self._dead:
                self.vx = self.vz = self.yaw_rate = 0.0
                self._motion_hold = None
                self._motion_distance_left = None
                return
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
            linear_written = forward is not None or right is not None
            # Body-frame components pass through cos/sin when a hold exists, so
            # a zero command can carry a tiny float residue; treat it as zero so
            # clearing all three axes actually releases the hold.
            if (abs(local_forward) < 1e-12 and abs(local_right) < 1e-12
                    and abs(local_yaw) < 1e-12):
                self.vx = self.vz = 0.0
                self.yaw_rate = 0.0
                self._motion_hold = None
                self._motion_distance_left = None
            else:
                self.vx = local_forward * cos_y - local_right * sin_y
                self.vz = local_forward * sin_y + local_right * cos_y
                self.yaw_rate = local_yaw
                self._motion_hold = (self.vx, self.vz, self.yaw_rate)
                if linear_written:
                    moving = math.hypot(self.vx, self.vz) > 1e-12
                    if moving and step_distance is not None and step_distance > 0:
                        self._motion_distance_left = float(step_distance)
                    else:
                        self._motion_distance_left = None

    def face_camera(self, camera_yaw_deg):
        """Face the body away from the 3D view camera so it stays behind.

        The QML camera orbits the robot at ``cameraYawDeg``; at 0 it sits on +Z
        looking toward the origin. Matching the body's forward vector to the
        camera view direction keeps the camera behind the character, so
        ``world_yaw = pi - orbit_yaw``. Any active body-frame linear hold
        rotates with the body so walking or fixed steps keep their logical
        direction; an active yaw-rate hold is cleared so the new facing is not
        immediately spun away by the next tick.
        """
        target = math.remainder(math.pi - math.radians(float(camera_yaw_deg)), math.tau)
        with self._lock:
            if self._dead:
                return
            delta = target - self.yaw
            self.yaw = target
            if self._motion_hold is not None:
                vx, vz, _yaw_rate = self._motion_hold
                cos_d, sin_d = math.cos(delta), math.sin(delta)
                rotated_x = vx * cos_d - vz * sin_d
                rotated_z = vx * sin_d + vz * cos_d
                if abs(rotated_x) < 1e-12 and abs(rotated_z) < 1e-12:
                    self.vx = self.vz = self.yaw_rate = 0.0
                    self._motion_hold = None
                    self._motion_distance_left = None
                else:
                    self.vx, self.vz, self.yaw_rate = rotated_x, rotated_z, 0.0
                    self._motion_hold = (rotated_x, rotated_z, 0.0)

    def set_joint(self, index, degrees):
        index = int(index)
        if index < 0:
            raise IndexError("joint index must be >= 0")
        with self._lock:
            if self._dead:
                return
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

        The scene description is static after the rig is assembled, so build it
        once; snapshots taken at 30 Hz would otherwise rebuild the full instance
        tree on every tick even when ``serve`` strips it from compact frames.
        """
        if self._scene_cache is not None:
            return self._scene_cache
        view = self.view or ViewSpec()
        physics = self.shape.physics
        scale = self.scale
        stand_mm = physics.stand_height * 1000.0
        hip_drop = LEG_HIP_OFFSET * scale * 1000.0
        claw_length = LEG_CLAW_LENGTH * scale * 1000.0
        half_width = LEG_CLAW_HALF_WIDTH * scale * 1000.0
        tilt = physics.splay
        legs = []
        for index, leg in enumerate(self.shape.legs):
            hip = self.shape.joint_by_id(leg.joints[0])
            thigh = self.shape.joint_by_id(leg.joints[1])
            claw = self.shape.joint_by_id(leg.joints[2])
            # Fit the shin so the neutral claw box corners rest on Y=0. The
            # scene sends ``y`` as the leg root (stand height); the QML leg
            # pivot hangs LEG_HIP_OFFSET below it and the jaws split the claw
            # servo angle in half. Without this the rendered limb borrows the
            # physics ``limb`` length (68 mm), which is shorter than the body
            # height (120 mm) and leaves the whole spider hovering above the
            # floor.
            opening = claw.neutral / 2.0
            claw_reach = max(
                math.cos(math.radians(tilt + angle)) * claw_length
                + abs(math.sin(math.radians(tilt + angle))) * half_width
                for angle in (-opening, opening)
            )
            shin = max(8.0 * scale,
                       (stand_mm - hip_drop - claw_reach)
                       / max(0.1, math.cos(math.radians(tilt))))
            legs.append({
                "id": leg.id,
                # +x is right, +z is back: the scene mirrors x so the robot
                # faces the viewer the way the camera sees it.
                "x": round(leg.hip_x * 1000.0, 1),
                "z": round(leg.hip_z * 1000.0, 1),
                "y": round(stand_mm, 1),
                "yaw": round(leg.yaw, 1),
                # Link lengths, so the rendered limb reaches as far as the
                # simulated one. Without these the view draws its own idea of a
                # leg and the feet land somewhere the physics never puts them.
                "armLength": round(physics.hip_arm * 1000.0, 1),
                "limbLength": round(physics.limb * 1000.0, 1),
                "dropLength": round(shin + claw_length, 1),
                "splay": float(tilt),
                "clawLength": round(claw_length, 1),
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
                if item.aura is not None and item.aura.intensity > 0.0:
                    # Only these instances need per-part emissive materials;
                    # the view shares one material among all other parts.
                    entry["emissive"] = True
                if world is not None and world.view.articulated_parts:
                    entry["articulatedParts"] = world.articulated_parts()
                elif item.source_spec and item.source_spec.view.articulated_parts:
                    entry["restParts"] = [{**part, "id": name, "jointIndex": None}
                                          for name, part in item.source_spec.view.articulated_parts.items()]
                scene["instances"].append(entry)
        if any(node.get("sway") for group in (scene, *scene.get("instances", ()))
               for node in (group.get("articulatedParts") or group.get("restParts") or ())):
            scene["timeAnimated"] = True
        self._scene_cache = scene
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

    def _strike_state(self):
        """Presentation-only strike timeline exposed while the hero attacks."""
        elapsed = self._visual_attack_elapsed
        if elapsed is None:
            return None
        duration = _VISUAL_ATTACK_KEYS[-1][0]
        progress = max(0.0, min(1.0, elapsed / duration))
        return {"progress": round(progress, 4), "phase": _strike_phase(elapsed)}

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
            **({"auras": auras} if (auras := self._active_auras()) else {}),
            **({"actors": actors} if (actors := self._actor_entries_locked()) else {}),
            **({"monster_attacks": attacks}
               if (attacks := self._monster_attack_entries_locked()) else {}),
            **({"strike": strike} if (strike := self._strike_state()) else {}),
            **({"instance_joints": self.instance_joints(),
                "instance_world_poses": self._instance_world_poses()}
               if self.instance_worlds else {}),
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

    A write to a speed register arms a hold for the next tick of the world.
    The world integrates only this hold, so actions never produce body
    motion. Each nonzero linear write activates one fixed-distance step:
    ``step_distance`` metres (default 0.1, 0 disables the limit) are
    travelled and the linear hold then clears itself; speed only controls
    how fast that small step completes. The yaw-rate hold stays active until
    zero is written. A zero value clears that axis. Writes are clamped to
    the device's ``max_speed`` / ``max_yaw_rate``.

    ``heading_offset`` (degrees, default 0) rotates the logical forward/right
    axes onto the simulator's +X/+Z motion frame, and ``yaw_invert`` (default
    false) negates yaw-rate commands so a +Z-forward model (the hero) moves and
    turns in its visual facing direction. Register reads report values in the
    same logical frame. No real hardware has this register map; it only exists
    on ``sim://`` buses.
    """

    SCALE = 100.0

    def __init__(self, world, *, base=0x00, max_speed=10.0, max_yaw_rate=360.0,
                 step_distance=0.1, heading_offset=0.0, yaw_invert=False):
        self.world = world
        self.base = int(base)
        self.max_speed = float(max_speed)
        self.max_yaw_rate = float(max_yaw_rate)
        self.step_distance = float(step_distance)
        self.heading_offset = float(heading_offset)
        self.yaw_invert = bool(yaw_invert)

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

    def _logical_velocity(self):
        """Current world velocity expressed in this model's logical axes."""
        world = self.world
        cos_y, sin_y = math.cos(world.yaw), math.sin(world.yaw)
        frame_forward = world.vx * cos_y + world.vz * sin_y
        frame_right = -world.vx * sin_y + world.vz * cos_y
        angle = math.radians(self.heading_offset)
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        return (frame_forward * cos_a + frame_right * sin_a,
                -frame_forward * sin_a + frame_right * cos_a)

    def _frame_command(self, forward, right):
        """Rotate logical forward/right onto the simulator's +X/+Z frame."""
        angle = math.radians(self.heading_offset)
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        return (forward * cos_a - right * sin_a,
                forward * sin_a + right * cos_a)

    def hold(self, *, forward=0.0, right=0.0, yaw_rate=0.0):
        """Apply a continuous logical body-frame hold from the system event layer.

        Shares the register interface's clamps, ``heading_offset`` frame and
        ``yaw_invert`` convention, but sets all three axes together and never
        applies the fixed ``step_distance``: the caller (GUI event binding)
        keeps the hold until it calls ``hold(0, 0, 0)`` on release. Passing
        all-zero axes clears the hold.
        """
        values = (forward, right, yaw_rate)
        if any(not math.isfinite(float(value)) for value in values):
            raise ValueError("motion hold must be finite")
        logical_forward = max(-self.max_speed, min(self.max_speed, float(forward)))
        logical_right = max(-self.max_speed, min(self.max_speed, float(right)))
        logical_yaw = max(-self.max_yaw_rate, min(self.max_yaw_rate, float(yaw_rate)))
        if self.yaw_invert:
            logical_yaw = -logical_yaw
        frame_forward, frame_right = self._frame_command(logical_forward, logical_right)
        self.world.command_velocity(forward=frame_forward, right=frame_right,
                                    yaw_rate=math.radians(logical_yaw))

    def _registers(self):
        world = self.world
        forward, right = self._logical_velocity()
        forward = max(-self.max_speed, min(self.max_speed, forward))
        right = max(-self.max_speed, min(self.max_speed, right))
        yaw_rate = math.degrees(world.yaw_rate) * (-1.0 if self.yaw_invert else 1.0)
        clearance = world.y - world.shape.physics.ground_height
        values = (forward, right, yaw_rate, clearance)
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
        if self.world._dead:
            return True
        # The write frame is a register pointer followed by big-endian pairs.
        # Registers are addressed relative to the device base, so a driver can
        # use the same base..base+8 window it reads.
        register = (data[0] & 0xFF) - self.base
        limit = self.step_distance if self.step_distance > 0 else None
        if register in (1, 3):
            value = max(-self.max_speed, min(self.max_speed, self._decode(data[1], data[2])))
            forward, right = self._logical_velocity()
            if register == 1:
                forward = value
            else:
                right = value
            frame_forward, frame_right = self._frame_command(forward, right)
            self.world.command_velocity(forward=frame_forward, right=frame_right,
                                        step_distance=limit)
        elif register == 5:
            # Clamp the raw signed value before scaling: a large command wraps in
            # the 16-bit register (e.g. 1000 deg/s * 100 -> negative), so clamp
            # the scaled register value to the device's limit first.
            raw_deg = self._decode(data[1], data[2])
            value = max(-self.max_yaw_rate, min(self.max_yaw_rate, raw_deg))
            if self.yaw_invert:
                value = -value
            self.world.command_velocity(yaw_rate=math.radians(value))
        elif register == 7:
            target = max(0.0, self._decode(data[1], data[2]))
            world = self.world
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

    def start_clock(self, owner):
        """Run fixed physics ticks for exactly one execution owner."""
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

    def motion(self):
        """The simulator-only motion source attached to this rig, if any."""
        for device in self._devices.values():
            if isinstance(device, MotionSim):
                return device
        return None

    def snapshot(self):
        return self.world.snapshot()


RIG_PROFILES = ("default", "spider")

# Component types a spec may name, and the behaviour behind each name. The
# registry is trusted code in the repository; a spec only picks a name and
# fills in parameters, so a remote world cannot introduce new behaviour.
COMPONENT_REGISTRY = {
    "rain_sensor": lambda world, device, spec: RainSensorSim(world),
    "motion": lambda world, device, spec: MotionSim(
        world, base=device.params.get("base", device.address),
        max_speed=device.params.get("max_speed", 10.0),
        max_yaw_rate=device.params.get("max_yaw_rate", 360.0),
        step_distance=device.params.get("step_distance", 0.1),
        heading_offset=device.params.get("heading_offset", 0.0),
        yaw_invert=device.params.get("yaw_invert", False)),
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
    world._floor_half = _floor_half_extent(spec.view)
    world._floor_radius = _footprint_radius(view=spec.view)
    rig = SimRig(world, camera=spec.camera, module_resolver=module_resolver)
    rig.primary, rig.event_model, rig.event_rules = spec.primary, spec.model_path, spec.events
    for device in spec.devices:
        factory = COMPONENT_REGISTRY.get(device.type)
        if factory is None:
            raise WorldSpecError(f"unknown simulation component type: {device.type!r}")
        rig.attach_bus(device.bus, device.path, device.address,
                       factory(world, device, spec))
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
            position_y = float(item.position[1])
            if item.source_spec.shape.legs:
                # A structured legged actor's visual root is drawn at
                # pose.y - stand_height (its parts are authored from local
                # Y=0). Scenes historically place the spider with either 0 or
                # its standing height in position.y; the old physics settled
                # the body onto its support, but this branch is
                # presentation-only. Treat position.y as the initial body
                # height, never below stand_height, so both conventions rest
                # on the floor instead of hovering by one body height.
                stand = float(item.source_spec.shape.physics.stand_height)
                child_state["y"] = max(stand, position_y)
            else:
                child_state["y"] = float(item.source_spec.state.get("y", 0.0)) + position_y
            child_state.update({
                "x": item.position[0],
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
    # Structured instances move in the scene's floor bounds, not their own
    # model view's default floor.
    for item in spec.instances:
        entry = rig.instances.get(item.id)
        if entry is None:
            continue
        child_world = entry[2].world
        child_world._floor_half = world._floor_half
        radius = _instance_collision_radius(item)
        if radius > 0.0:
            child_world._floor_radius = radius
        else:
            child_world._floor_radius = (
                _footprint_radius(view=child_world.view) * float(item.scale or 1.0))
    agents = []
    npc_agents = []
    if spec.primary and spec.role == "npc":
        motion = rig.motion()
        if motion is not None:
            npc_agents.append(_NpcAgent(spec.primary, world, motion))
    if spec.primary and spec.role == "monster":
        motion = rig.motion()
        if motion is None:
            raise WorldSpecError(f"primary {spec.primary!r}: role 'monster' requires a motion device")
        agents.append(_MonsterAgent(spec.primary, world, motion, spec.monster))
    for item in spec.instances:
        if item.role != "monster":
            continue
        entry = rig.instances.get(item.id)
        if entry is None:
            continue  # A passive visual monster has no structure to drive.
        child = entry[2]
        motion = child.motion()
        if motion is None:
            raise WorldSpecError(f"instance {item.id!r}: role 'monster' requires a motion device")
        agents.append(_MonsterAgent(item.id, child.world, motion, item.monster))
    for item in spec.instances:
        if item.role != "npc":
            continue
        entry = rig.instances.get(item.id)
        if entry is None:
            continue
        child = entry[2]
        motion = child.motion()
        if motion is not None:
            npc_agents.append(_NpcAgent(item.id, child.world, motion))
    world.configure_npcs(npc_agents)
    colliders = []
    if spec.primary:
        radius = (float(spec.collision_radius) if spec.collision_radius is not None
                  else _footprint_radius(view=spec.view))
        if radius > 0.0:
            mass = (float(spec.collision_mass) if spec.collision_mass is not None
                    else radius * radius)
            colliders.append(_SceneCollider(spec.primary, radius, world=world,
                                            movable=rig.motion() is not None or spec.pushable,
                                            mass=mass))
            world._floor_radius = radius
    for item in spec.instances:
        radius = _instance_collision_radius(item)
        if radius <= 0.0:
            continue
        entry = rig.instances.get(item.id)
        mass = (float(item.collision_mass) if item.collision_mass is not None
                else radius * radius)
        if entry is not None:
            child = entry[2]
            colliders.append(_SceneCollider(item.id, radius, world=child.world,
                                            movable=child.motion() is not None or item.pushable,
                                            mass=mass))
        else:
            colliders.append(_SceneCollider(item.id, radius,
                                            x=float(item.position[0]), z=float(item.position[2]),
                                            movable=False, mass=mass))
    for prop in spec.props:
        radius = prop.collision_radius
        if radius is None:
            radius = 0.15 if prop.height is not None and prop.kind == "camera_pillar" else 0.0
        if radius > 0.0:
            colliders.append(_SceneCollider(f"prop:{prop.id}", float(radius),
                                            x=float(prop.position[0]), z=float(prop.position[2]),
                                            movable=False, mass=float(radius) * float(radius)))
    world.configure_colliders(colliders)
    aura_actors = []
    if spec.aura is not None:
        height = _view_height(view=spec.view) or float(spec.shape.physics.stand_height)
        aura_actors.append(_AuraActor(spec.primary or "primary", spec.aura, world=world,
                                      half_height=max(0.02, height * 0.5), primary=True))
    for item in spec.instances:
        if item.aura is None:
            continue
        entry = rig.instances.get(item.id)
        if entry is not None:
            child = entry[2]
            world_view = child.world.view or (item.source_spec.view if item.source_spec else None)
            height = _view_height(view=world_view)
            aura_actors.append(_AuraActor(item.id, item.aura, world=child.world,
                                          half_height=max(0.02, height * float(item.scale or 1.0) * 0.5)))
        else:
            height = (_view_height(view=item.source_spec.view)
                      if item.source_spec is not None else _view_height(parts=item.parts))
            height = max(0.02, height * float(item.scale or 1.0))
            aura_actors.append(_AuraActor(item.id, item.aura,
                                          x=float(item.position[0]),
                                          y=float(item.position[1]) + height * 0.5,
                                          z=float(item.position[2])))
    world.configure_auras(aura_actors)
    actor_states = []
    if spec.role in ACTOR_DISPLAY_ROLES:
        height = _view_height(view=spec.view) or float(spec.shape.physics.stand_height)
        actor_states.append(_ActorState(
            spec.primary or "primary", spec.display_name or default_display_name(spec.name),
            spec.role, spec.stats, attack=spec.attack, world=world,
            height=max(0.1, height), primary=True))
    for item in spec.instances:
        if item.role not in ACTOR_DISPLAY_ROLES:
            continue
        entry = rig.instances.get(item.id)
        if entry is not None:
            child = entry[2]
            world_view = child.world.view or (item.source_spec.view
                                              if item.source_spec is not None else None)
            height = _view_height(view=world_view)
            actor_states.append(_ActorState(
                item.id, item.display_name, item.role, item.stats, attack=item.attack,
                world=child.world, height=max(0.1, height * float(item.scale or 1.0))))
        else:
            height = (_view_height(view=item.source_spec.view)
                      if item.source_spec is not None else _view_height(parts=item.parts))
            actor_states.append(_ActorState(
                item.id, item.display_name, item.role, item.stats, attack=item.attack,
                x=float(item.position[0]), y=float(item.position[1]),
                z=float(item.position[2]),
                height=max(0.1, height * float(item.scale or 1.0))))
    world.configure_actors(actor_states)
    world.configure_monsters(agents, primary_id=spec.primary or "", primary_role=spec.role)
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


def lightning_paths(strike):
    """Normalized sky strokes shared by both views; never advance the storm RNG."""
    rng = random.Random(strike)
    x = rng.choice((0.28, 0.72)) + rng.uniform(-0.07, 0.07)

    def fork(a, b, depth):
        if not depth:
            return [a]
        span = math.dist(a, b)
        mid = [(a[0] + b[0]) / 2 + span * rng.uniform(-0.18, 0.18),
               (a[1] + b[1]) / 2 + span * rng.uniform(-0.09, 0.09)]
        return fork(a, mid, depth - 1) + fork(mid, b, depth - 1)

    tip = [x + rng.uniform(-0.09, 0.09), 0.54]
    trunk = fork([x, -0.01], tip, 6) + [tip]
    paths = [trunk]
    for i in (5, 11, 17, 22, 29, 36, 43):
        start = trunk[i]
        end = [start[0] + rng.choice((-1, 1)) * rng.uniform(0.04, 0.13),
               start[1] + rng.uniform(0.05, 0.16)]
        paths.append(fork(start, end, 4) + [end])
    return paths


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
    if flash and top:
        # Draw before the floor and actors, never over the foreground.
        sky = ImageDraw.Draw(image, "RGBA")
        paths = [[(x * w, y * h) for x, y in path] for path in lightning_paths(weather["strike"])]
        for thickness, color in ((24, (66, 107, 255, 40)), (10, (61, 105, 245, 95)),
                                 (5, (86, 157, 255, 200)), (2, (250, 255, 255, 255))):
            for i, path in enumerate(paths):
                size = thickness * h / 800 * (0.45 if i else 1)
                sky.line(path, fill=(*color[:3], round(color[3] * flash)),
                         width=max(1, round(size)), joint="curve")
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