"""Declarative simulation world specs: data model, parsing and strict checks.

A world spec describes everything the ``sim://`` backend simulates: the
joints, the legs, the physics parameters, the HAL devices and the scene props.
It is data, never code -- the component *behaviour* stays in
``pymybot.sim`` as a registry, while this module only decides what a spec may
say and whether it says it consistently.

The parser is deliberately strict: an unknown key, a dangling reference, an
out-of-range number or a duplicated id is an error, not a warning. A spec
that half-loads would put the operator's robot in a world it did not ask for.

See ``docs/sim-world-spec.md`` for the schema and the migration plan.
"""
from __future__ import annotations

import math
import re
import tomllib
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path

from .bindings import BindingError, BindingRule, parse_binding_rules

SPEC_VERSION = 1

# Component types the simulator implements. The behaviour lives in
# ``pymybot.sim``; this list is the vocabulary a spec may use. ``motion`` is
# simulator-only: it exists solely behind a ``sim://`` bus so no real hardware
# is ever asked for a velocity register.
COMPONENT_TYPES = ("pose_sensor", "servo_bank", "pca9685", "bme280", "bh1750", "rain_sensor",
                   "motion", "scscl")

# Structure tables that name a sensor a world can simulate, and the component
# each one maps to. Reading them is what keeps a simulation faithful to the
# hardware: change a bus or an address in the structure and the world follows.
_STRUCTURE_SENSORS = (("BME280", "bme280"), ("BH1750", "bh1750"), ("RainSensor", "rain_sensor"))

# Scene prop kinds a spec may declare.
PROP_KINDS = ("camera_pillar", "floor_marker")

# Actor roles used by scene AI: monsters seek the nearest human or NPC.
ACTOR_ROLES = ("prop", "human", "npc", "monster")
MONSTER_TARGET_ROLES = ("human", "npc")
# Roles that carry a visible nameplate/health bar in the 3D scene.
ACTOR_DISPLAY_ROLES = ("human", "npc", "monster")
# Chinese display-name fallback for shipped character models whose TOML (for
# example an older dnfs cache) does not declare ``display_name`` yet.
BUILTIN_DISPLAY_NAMES = {
    "wayfarer-hero": "游侠",
    "fuxi": "伏羲",
    "sim-spider": "机关蛛",
}


def default_display_name(name):
    """Display name used when a model omits ``display_name``."""
    return BUILTIN_DISPLAY_NAMES.get(name, name)

# Joint roles the kinematics understand.
JOINT_ROLES = ("hip", "thigh", "claw", "gimbal_yaw", "gimbal_pitch", "aux")

# Physics models. Each names how a body's support is computed, so a world says
# which reading of its legs the simulation should use. Both measure the same
# leg kinematics; they differ in what a "support point" means.
#
# - ``quadruped_kinematic``  a leg's foot height decides the body's rest
#   height, and a raised leg cannot carry weight (a walking gait).
# - ``static_support``       every leg that reaches the ground shares the load,
#   and the rest height is the highest support the legs can offer (a body
#   standing on all of them, as a wheeled or statically supported robot does).
PHYSICS_MODELS = ("quadruped_kinematic", "static_support")

# Named colours. A spec may not carry a literal RGB value: the palette is
# code, the choice of colour is data.
COLOR_NAMES = (
    "red", "green", "sky", "amber", "cyan", "slate", "white", "black",
    "blue_600", "cyan_400", "slate_400", "slate_500", "slate_700",
    "slate_800", "slate_950",
)

MAX_SPEC_BYTES = 64 * 1024
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SIM_PATH_PATTERN = re.compile(r"^sim-[A-Za-z0-9_./-]+$")


class WorldSpecError(ValueError):
    """A world spec is malformed, inconsistent or uses something unknown."""


def _require_table(value, where):
    if not isinstance(value, dict):
        raise WorldSpecError(f"{where} must be a table")
    return value


def _require_list(value, where):
    if not isinstance(value, list):
        raise WorldSpecError(f"{where} must be a list")
    return value


def _reject_unknown(table, allowed, where):
    unknown = sorted(set(table) - set(allowed))
    if unknown:
        raise WorldSpecError(f"{where} has unknown key(s): {', '.join(unknown)}")


def _number(value, where, *, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorldSpecError(f"{where} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise WorldSpecError(f"{where} must be finite")
    if minimum is not None and number < minimum:
        raise WorldSpecError(f"{where} must be >= {minimum}")
    if maximum is not None and number > maximum:
        raise WorldSpecError(f"{where} must be <= {maximum}")
    return number


def _integer(value, where, *, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorldSpecError(f"{where} must be an integer")
    if minimum is not None and value < minimum:
        raise WorldSpecError(f"{where} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise WorldSpecError(f"{where} must be <= {maximum}")
    return value


def _boolean(value, where):
    if not isinstance(value, bool):
        raise WorldSpecError(f"{where} must be true or false")
    return value


def _name(value, where):
    if not isinstance(value, str) or not _NAME_PATTERN.match(value):
        raise WorldSpecError(f"{where} must be a simple identifier")
    return value


def _enum(value, allowed, where):
    if value not in allowed:
        raise WorldSpecError(f"{where} must be one of: {', '.join(allowed)}")
    return value


def _vector(value, where, *, length=None):
    items = _require_list(value, where)
    if length is not None and len(items) != length:
        raise WorldSpecError(f"{where} must have {length} numbers")
    return tuple(_number(item, f"{where}[{index}]") for index, item in enumerate(items))


@dataclass(frozen=True)
class JointSpec:
    """One actuated joint of the simulated body."""

    id: str
    index: int
    neutral: float
    role: str
    mirror: bool = False
    leg: str | None = None
    limits: tuple[float, float] | None = None
    # Mechanical zero the driver adds before limiting and reversing. A resting
    # pose has to go through it too, or standing still and taking an action
    # would be measured in two different units.
    offset: float = 0.0
    # Optional per-joint angular rate limit (deg/s). ``None`` inherits
    # ``[physics].max_rate``; an explicit value lets one joint turn faster or
    # slower than the body's default.
    max_rate: float | None = None
    # A visual-only auxiliary joint (waist, gesture) that no structure servo
    # drives. The structure merge keeps it in the body without requiring a
    # matching actuator row; the simulator drives it for presentation only.
    internal: bool = False


@dataclass(frozen=True)
class LegSpec:
    """One leg: where it mounts and which joints it carries."""

    id: str
    yaw: float
    hip_x: float
    hip_z: float
    joints: tuple[str, str, str]


@dataclass(frozen=True)
class PhysicsSpec:
    """Geometry and timing parameters for the presentation-only simulator.

    The body is kinematic: joint actions drive visuals only and never move or
    tilt the chassis. Body motion comes solely from simulator-only drivers
    (the ``motion`` device registers). Legacy kinetic fields (``gravity``,
    ``friction``, support rules) remain accepted for data compatibility but
    have no physical effect.
    """

    model: str = "quadruped_kinematic"
    gravity: float = 9.81
    friction: float = 2.5
    substep_hz: float = 120.0
    max_rate: float = 180.0
    stance_tolerance: float = 0.003
    hip_arm: float = 0.080
    limb: float = 0.068
    body_drop: float = 0.10
    splay: float = 10.0
    stand_height: float = 0.12
    ground_height: float = 0.02
    support_groups: dict = field(default_factory=dict)
    backend: str = "kinematic"
    hip_radius: float = 0.009
    thigh_radius: float = 0.008


@dataclass(frozen=True)
class BodyShape:
    """The joints and legs of a body, plus the physics that move them."""

    joints: tuple[JointSpec, ...]
    legs: tuple[LegSpec, ...]
    physics: PhysicsSpec

    def joint_index(self, joint_id):
        for joint in self.joints:
            if joint.id == joint_id:
                return joint.index
        raise KeyError(joint_id)

    def joint_by_id(self, joint_id):
        for joint in self.joints:
            if joint.id == joint_id:
                return joint
        raise KeyError(joint_id)

    def leg_index(self, leg_id):
        for index, leg in enumerate(self.legs):
            if leg.id == leg_id:
                return index
        raise KeyError(leg_id)

    @property
    def neutrals(self):
        """The joint angles the body rests at, in joint-index order."""
        values = [0.0] * len(self.joints)
        for joint in self.joints:
            values[joint.index] = joint.neutral
        return values


@dataclass(frozen=True)
class DeviceSpec:
    """A HAL device the simulated world exposes on one bus."""

    id: str
    type: str
    bus: str
    path: str
    address: int
    params: dict = field(default_factory=dict)


@dataclass(frozen=True)
class BindingSpec:
    """A device channel wired to a joint of the body."""

    device: str
    channel: int
    joint: str


@dataclass(frozen=True)
class PropSpec:
    """A static scene item the camera and the 3D view both draw."""

    id: str
    kind: str
    position: tuple[float, float, float]
    height: float | None = None
    color: str | None = None
    collision_radius: float | None = None


@dataclass(frozen=True)
class CameraSpec:
    """The simulated first-person camera."""

    id: str = "sim_camera"
    yaw_joint: str | None = None
    pitch_joint: str | None = None
    width: int = 640
    height: int = 480
    eye_height: float = 0.10
    focal_scale: float = 0.9
    near: float = 0.08
    grid_extent: int = 12
    yaw_neutral: float = 90.0
    pitch_neutral: float = 90.0
    pitch_scale: float = 0.85
    pitch_offset: float = -0.10
    pitch_limit: float = 1.35


@dataclass(frozen=True)
class ViewSpec:
    """Presentation data for the 3D scene; the delegates stay in the client."""

    order: tuple[str, ...] = ()
    clear_color: str = "slate_950"
    # Where the camera stands, in metres from the body and metres above the
    # floor. A robot two metres long and a planter on a desk need different
    # framing, so the world states it instead of every viewer guessing.
    camera_distance: float = 1.1
    camera_height: float = 0.15
    camera_pitch: float = -24.0
    light_intensity: float = 1.0
    # Optional explicit visible height in model-local metres for nameplates and
    # auras; useful when articulated parts are nested under hierarchy pivots.
    height: float | None = None
    parts: dict = field(default_factory=dict)
    articulated_parts: dict = field(default_factory=dict)
    textures: dict = field(default_factory=dict)
    background_color: str | None = None
    texture_options: dict = field(default_factory=dict)


@dataclass(frozen=True)
class MonsterSpec:
    """Autonomous pursuit tuning for an actor with ``role = "monster"``."""

    speed: float = 0.4
    turn_rate: float = 90.0
    stop_distance: float = 0.45


@dataclass(frozen=True)
class AuraSpec:
    """Timed aura/halo emitted by an actor.

    ``interval > 0`` repeats the trigger every ``interval`` seconds starting at
    ``delay``. Each trigger heals living ``human``/``npc`` allies inside
    ``radius`` by ``heal`` and damages living ``monster`` enemies by ``damage``
    (factions swap when the caster is a monster). ``interval == 0`` keeps the
    legacy one-shot visual aura and still applies heal/damage once at ``delay``.
    """

    delay: float = 10.0
    duration: float = 4.0
    radius: float = 0.8
    color: str = "amber"
    intensity: float = 2.0
    interval: float = 0.0
    heal: float = 0.0
    damage: float = 0.0


@dataclass(frozen=True)
class StatsSpec:
    """Static gameplay attributes declared by a model or an instance."""

    max_hp: float = 100.0
    attack: float = 0.0


# Chinese/legacy dnfs caches of the shipped characters may predate [stats];
# give them the same defaults as the local demo models.
BUILTIN_STATS = {
    "wayfarer-hero": StatsSpec(max_hp=120.0, attack=18.0),
    "fuxi": StatsSpec(max_hp=150.0, attack=14.0),
    "sim-spider": StatsSpec(max_hp=80.0, attack=8.0),
}


def default_stats(name):
    return BUILTIN_STATS.get(name, StatsSpec())


@dataclass(frozen=True)
class AttackSpec:
    """Combat parameters for a front-cone attack."""

    range: float = 1.2
    arc: float = 90.0
    targets: int = 1
    damage: float | None = None
    accuracy: float = 1.0
    min_accuracy: float = 1.0


@dataclass(frozen=True)
class ModelInstance:
    id: str
    position: tuple[float, float, float]
    yaw_deg: float
    parts: dict
    source_spec: WorldSpec | None = None
    scale: float = 1.0
    structure: Path | None = None  # Explicit local opt-in to a separate Robot.
    role: str = "prop"
    monster: MonsterSpec = field(default_factory=MonsterSpec)
    collision_radius: float | None = None
    pushable: bool = False
    collision_mass: float | None = None
    aura: AuraSpec | None = None
    display_name: str = ""
    stats: StatsSpec = field(default_factory=StatsSpec)
    attack: AttackSpec = field(default_factory=AttackSpec)


@dataclass(frozen=True)
class WeatherSpec:
    rain_mm_h: float = 0.0
    thunder_mean_s: float = 0.0
    seed: int = 0


def _parse_weather(raw):
    table = _require_table(raw, "world.weather")
    _reject_unknown(table, ("rain_mm_h", "thunder_mean_s", "seed"), "world.weather")
    rain = _number(table.get("rain_mm_h", 0), "weather.rain_mm_h", minimum=0, maximum=500)
    mean = _number(table.get("thunder_mean_s", 0), "weather.thunder_mean_s", minimum=0, maximum=86400)
    if 0 < mean < 2:
        raise WorldSpecError("weather.thunder_mean_s must be zero or at least 2 seconds")
    seed = _integer(table.get("seed", 0), "weather.seed", minimum=0, maximum=2**31 - 1)
    return WeatherSpec(rain, mean, seed)


def _parse_role(value, where, *, default=None):
    if value is None:
        return default
    return _enum(value, ACTOR_ROLES, where)


def _parse_monster(raw, where, *, base=None):
    table = _require_table(raw, where)
    _reject_unknown(table, ("speed", "turn_rate", "stop_distance"), where)
    base = MonsterSpec() if base is None else base
    changes = {}
    if "speed" in table:
        changes["speed"] = _number(table["speed"], f"{where}.speed",
                                   minimum=0.01, maximum=100.0)
    if "turn_rate" in table:
        changes["turn_rate"] = _number(table["turn_rate"], f"{where}.turn_rate",
                                       minimum=0.01, maximum=3600.0)
    if "stop_distance" in table:
        changes["stop_distance"] = _number(table["stop_distance"], f"{where}.stop_distance",
                                           minimum=0.0, maximum=100.0)
    return replace(base, **changes)


_STATS_KEYS = ("max_hp", "attack")
_DISPLAY_NAME_MAX = 32


def _parse_display_name(value, where):
    if not isinstance(value, str):
        raise WorldSpecError(f"{where} must be text")
    text = value.strip()
    if not 1 <= len(text) <= _DISPLAY_NAME_MAX:
        raise WorldSpecError(f"{where} must be 1..{_DISPLAY_NAME_MAX} characters")
    if any(ord(ch) < 32 or unicodedata.category(ch).startswith("C") for ch in text):
        raise WorldSpecError(f"{where} must not contain control characters")
    return text


def _parse_stats(raw, where, *, base=None):
    table = _require_table(raw, where)
    _reject_unknown(table, _STATS_KEYS, where)
    base = StatsSpec() if base is None else base
    changes = {}
    if "max_hp" in table:
        hp = _number(table["max_hp"], f"{where}.max_hp", maximum=1_000_000.0)
        if hp <= 0.0:
            raise WorldSpecError(f"{where}.max_hp must be > 0")
        changes["max_hp"] = hp
    if "attack" in table:
        changes["attack"] = _number(table["attack"], f"{where}.attack",
                                    minimum=0.0, maximum=1_000_000.0)
    return replace(base, **changes)


def _parse_attack(raw, where, *, base=None):
    table = _require_table(raw, where)
    _reject_unknown(table, ("range", "arc", "targets", "damage", "accuracy",
                            "min_accuracy"), where)
    base = AttackSpec() if base is None else base
    changes = {}
    if "range" in table:
        changes["range"] = _number(table["range"], f"{where}.range",
                                   minimum=0.01, maximum=100.0)
    if "arc" in table:
        changes["arc"] = _number(table["arc"], f"{where}.arc",
                                 minimum=1.0, maximum=360.0)
    if "targets" in table:
        changes["targets"] = _integer(table["targets"], f"{where}.targets",
                                      minimum=1, maximum=16)
    if "damage" in table:
        changes["damage"] = _number(table["damage"], f"{where}.damage",
                                    minimum=0.0, maximum=1_000_000.0)
    for key in ("accuracy", "min_accuracy"):
        if key in table:
            changes[key] = _number(table[key], f"{where}.{key}",
                                   minimum=0.0, maximum=1.0)
    if "accuracy" in changes and "min_accuracy" not in changes:
        changes["min_accuracy"] = changes["accuracy"]
    if "min_accuracy" in changes and "accuracy" not in changes:
        if changes["min_accuracy"] > base.accuracy:
            raise WorldSpecError(f"{where}.min_accuracy must be <= accuracy")
    result = replace(base, **changes)
    if result.min_accuracy > result.accuracy:
        raise WorldSpecError(f"{where}.min_accuracy must be <= accuracy")
    return result


def _parse_aura(raw, where, *, base=None):
    table = _require_table(raw, where)
    _reject_unknown(table, ("delay", "duration", "radius", "color", "intensity",
                            "interval", "heal", "damage"), where)
    base = AuraSpec() if base is None else base
    changes = {}
    if "delay" in table:
        changes["delay"] = _number(table["delay"], f"{where}.delay", minimum=0.0, maximum=86400.0)
    if "duration" in table:
        changes["duration"] = _number(table["duration"], f"{where}.duration",
                                      minimum=0.1, maximum=86400.0)
    if "radius" in table:
        changes["radius"] = _number(table["radius"], f"{where}.radius", minimum=0.05, maximum=100.0)
    if "intensity" in table:
        changes["intensity"] = _number(table["intensity"], f"{where}.intensity",
                                       minimum=0.0, maximum=20.0)
    if "interval" in table:
        interval = _number(table["interval"], f"{where}.interval",
                           minimum=0.0, maximum=86400.0)
        if 0.0 < interval < 0.1:
            raise WorldSpecError(f"{where}.interval must be zero or at least 0.1 seconds")
        changes["interval"] = interval
    if "heal" in table:
        changes["heal"] = _number(table["heal"], f"{where}.heal",
                                  minimum=0.0, maximum=1_000_000.0)
    if "damage" in table:
        changes["damage"] = _number(table["damage"], f"{where}.damage",
                                    minimum=0.0, maximum=1_000_000.0)
    if "color" in table:
        color = table["color"]
        if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            changes["color"] = color.lower()
        else:
            changes["color"] = _enum(color, COLOR_NAMES, f"{where}.color")
    return replace(base, **changes)


@dataclass(frozen=True)
class WorldSpec:
    """A parsed world: the body it simulates and the devices it exposes."""

    name: str
    seed: int = 0
    description: str = ""
    dt: float = 1.0 / 60.0
    limits: dict = field(default_factory=dict)
    state: dict = field(default_factory=dict)
    shape: BodyShape = None
    devices: tuple[DeviceSpec, ...] = ()
    bindings: tuple[BindingSpec, ...] = ()
    props: tuple[PropSpec, ...] = ()
    camera: CameraSpec | None = None
    view: ViewSpec = field(default_factory=ViewSpec)
    instances: tuple[ModelInstance, ...] = ()
    primary: str | None = None
    events: tuple[BindingRule, ...] = ()
    model_path: str | None = None
    weather: WeatherSpec = field(default_factory=WeatherSpec)
    scale: float = 1.0
    role: str = "prop"
    monster: MonsterSpec = field(default_factory=MonsterSpec)
    collision_radius: float | None = None
    pushable: bool = False
    collision_mass: float | None = None
    aura: AuraSpec | None = None
    display_name: str = ""
    stats: StatsSpec = field(default_factory=StatsSpec)
    attack: AttackSpec = field(default_factory=AttackSpec)


# ---------------------------------------------------------------- parsing

_TOP_LEVEL_KEYS = ("spec_version", "name", "seed", "description", "dt",
                   "limits", "state", "physics", "joints", "legs", "devices",
                   "bindings", "props", "camera", "view", "instances", "primary", "events", "weather",
                   "role", "monster", "collision_radius", "pushable", "collision_mass",
                   "aura", "display_name", "stats", "attack")
_SCENE_KEYS = ("spec_version", "name", "description", "primary", "instances", "dt",
               "physics", "view", "props", "weather")
_ENV_KEYS = ("backend", "gravity", "friction", "substep_hz")
_BODY_SCALARS = ("hip_radius", "thigh_radius")
_MAX_INSTANCES = 64
_MAX_MODEL_PARTS = 64
_MODEL_PRIMITIVES = ("cube", "cylinder", "sphere")
# Primitives the active robot renderer draws but the passive scene renderer
# cannot: they are omitted when a spec_version model is used as an instance.
_ACTIVE_ONLY_PRIMITIVES = ("gimbal_2dof",)
_MODEL_PATH_SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}")
# A model reference may not point into the controller's own asset trees:
# ``world.toml`` would make a world reference itself, and ``robots``,
# ``modules`` and ``scripts`` hold structures, drivers and action scripts
# rather than models. Scene models live beside the world or in a directory of
# their own, so a reference into those trees is a mistake worth rejecting
# before anything is read.
_RESERVED_MODEL_HEADS = frozenset({"world.toml", "robots", "modules", "scripts"})
_WINDOWS_DEVICE_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)),
                         *(f"lpt{i}" for i in range(10))}
_LIMIT_KEYS = ("max_objects", "max_joints", "max_props")
_STATE_KEYS = ("x", "y", "z", "yaw", "roll", "pitch")
_PHYSICS_KEYS = ("backend", "model", "gravity", "friction", "substep_hz", "max_rate",
                 "stance_tolerance", "hip_arm", "limb", "body_drop", "splay",
                 "stand_height", "ground_height", "support_groups")
_JOINT_KEYS = ("id", "index", "neutral", "role", "mirror", "leg", "limits", "offset",
               "max_rate", "internal")
_LEG_KEYS = ("id", "yaw", "hip_x", "hip_z", "joints")
_DEVICE_KEYS = ("id", "type", "bus", "path", "address", "frame", "base",
                "temperature", "humidity", "pressure", "lux", "max_speed", "max_yaw_rate",
                "step_distance", "heading_offset", "yaw_invert")
_BINDING_KEYS = ("device", "channel", "joint")
_PROP_KEYS = ("id", "kind", "position", "height", "color", "collision_radius")
_CAMERA_KEYS = ("id", "yaw_joint", "pitch_joint", "width", "height",
                "eye_height", "focal_scale", "near", "grid_extent",
                "yaw_neutral", "pitch_neutral", "pitch_scale", "pitch_offset",
                "pitch_limit")
# A view names the pieces to draw. The robot's pieces and a planter's pieces are
# not the same list, so this is the union of what the scenes in the tree use;
# the renderer draws any name it is given, since a part is geometry and the
# name only orders them.
# Names that describe the camera rather than a piece to draw.
_VIEW_SCALARS = ("order", "clear_color", "camera_distance", "camera_height",
                 "camera_pitch", "light_intensity", "height")
_VIEW_PART_NAMES = ("body", "sensor_pod", "gimbal", "floor", "pot", "pot_rim",
                    "soil", "leaf_a", "leaf_b", "leaf_c", "sensor_bme",
                    "sensor_bh1750")
_VIEW_KEYS = _VIEW_SCALARS + _VIEW_PART_NAMES + ("articulated_parts", "textures", "background_color")
_VIEW_PART_KEYS = ("primitive", "position", "scale", "color", "texture", "tile_size", "texture_mode")
_FLOOR_SURFACE = ("texture", "tile_size")
_VIEW_FLOOR_KEYS = ("primitive", "extent", "grid_lines", "grid_step") + _FLOOR_SURFACE


def _dimensions(raw, where, length):
    values = _vector(raw, where, length=length)
    if any(not 1e-5 <= value <= 100 for value in values):
        raise WorldSpecError(f"{where} dimensions must be in [0.00001, 100] metres")
    return values


def _parse_physics(raw, where):
    table = _require_table(raw, where)
    _reject_unknown(table, _PHYSICS_KEYS + _BODY_SCALARS, where)
    physics = PhysicsSpec()
    if "model" in table:
        physics = PhysicsSpec(model=_enum(table["model"], PHYSICS_MODELS, f"{where}.model"))
    backend = table.get("backend", "kinematic")
    if backend != "kinematic":
        raise WorldSpecError(
            f"{where}.backend must be 'kinematic'; physics backends were removed from this branch")
    values = {"gravity": 9.81, "friction": 2.5, "substep_hz": 120.0,
              "max_rate": 180.0, "stance_tolerance": 0.003, "hip_arm": 0.080,
              "limb": 0.068, "body_drop": 0.10, "splay": 10.0,
              "stand_height": 0.12, "ground_height": 0.02}
    bounds = {"gravity": (0.0, 100.0), "friction": (0.0, 100.0),
              "substep_hz": (1.0, 1000.0), "max_rate": (0.0, 100000.0),
              "stance_tolerance": (0.0, 1.0), "hip_arm": (0.0, 10.0),
              "limb": (0.0, 10.0), "body_drop": (0.0, 10.0),
              "splay": (-360.0, 360.0), "stand_height": (0.0, 10.0),
              "ground_height": (0.0, 10.0)}
    for key, value in values.items():
        if key in table:
            minimum, maximum = bounds[key]
            values[key] = _number(table[key], f"{where}.{key}", minimum=minimum, maximum=maximum)
    for key in _BODY_SCALARS:
        if key in table:
            maximum = 10 if key.endswith("radius") else 10000
            values[key] = _number(table[key], f"{where}.{key}", minimum=1e-6, maximum=maximum)
    groups = {}
    raw_groups = table.get("support_groups", {})
    if raw_groups:
        groups_table = _require_table(raw_groups, f"{where}.support_groups")
        _reject_unknown(groups_table, ("left", "right", "front", "back"),
                         f"{where}.support_groups")
        for name, members in groups_table.items():
            items = _require_list(members, f"{where}.support_groups.{name}")
            groups[name] = tuple(_name(item, f"{where}.support_groups.{name}[]") for item in items)
    return PhysicsSpec(backend=backend, model=physics.model, support_groups=groups, **values)


def _parse_joints(raw, limits, where):
    # An empty list is allowed: a spec may describe only the space, leaving the
    # joints, bindings and controllers to the structure it is built with. The
    # rig refuses to build from a spec that ends up with no body at all.
    entries = _require_list(raw, where)
    if len(entries) > limits.get("max_joints", 16):
        raise WorldSpecError(f"{where} declares {len(entries)} joints, over the limit")
    joints = []
    seen_ids = set()
    seen_indexes = set()
    for position, entry in enumerate(entries):
        item = _require_table(entry, f"{where}[{position}]")
        _reject_unknown(item, _JOINT_KEYS, f"{where}[{position}]")
        for key in ("id", "index", "neutral", "role"):
            if key not in item:
                raise WorldSpecError(f"{where}[{position}] requires {key!r}")
        joint_id = _name(item["id"], f"{where}[{position}].id")
        if joint_id in seen_ids:
            raise WorldSpecError(f"{where}[{position}].id duplicates {joint_id!r}")
        seen_ids.add(joint_id)
        index = _integer(item["index"], f"{where}[{position}].index", minimum=0)
        if index in seen_indexes:
            raise WorldSpecError(f"{where}[{position}].index duplicates {index}")
        seen_indexes.add(index)
        neutral = _number(item["neutral"], f"{where}[{position}].neutral", minimum=-360.0, maximum=360.0)
        role = _enum(item["role"], JOINT_ROLES, f"{where}[{position}].role")
        mirror = _boolean(item.get("mirror", False), f"{where}[{position}].mirror")
        leg = item.get("leg")
        if leg is not None:
            leg = _name(leg, f"{where}[{position}].leg")
        limits_pair = item.get("limits")
        if limits_pair is not None:
            values = _vector(limits_pair, f"{where}[{position}].limits", length=2)
            if values[0] > values[1]:
                raise WorldSpecError(f"{where}[{position}].limits must be ordered low, high")
            limits_pair = values
        rate = item.get("max_rate")
        if rate is not None:
            rate = _number(rate, f"{where}[{position}].max_rate",
                           minimum=0.0, maximum=100000.0)
        joints.append(JointSpec(id=joint_id, index=index, neutral=neutral, role=role,
                                mirror=mirror, leg=leg, limits=limits_pair,
                                offset=_number(item.get("offset", 0.0),
                                               f"{where}[{position}].offset"),
                                max_rate=rate,
                                internal=_boolean(item.get("internal", False),
                                                  f"{where}[{position}].internal")))
    if sorted(seen_indexes) != list(range(len(joints))):
        raise WorldSpecError(f"{where} indexes must be unique and cover 0..{len(joints) - 1}")
    return tuple(joints)


def _parse_legs(raw, joints, where):
    entries = _require_list(raw, where)
    legs = []
    seen = set()
    known = {joint.id: joint for joint in joints}
    for position, entry in enumerate(entries):
        item = _require_table(entry, f"{where}[{position}]")
        _reject_unknown(item, _LEG_KEYS, f"{where}[{position}]")
        for key in ("id", "yaw", "hip_x", "hip_z", "joints"):
            if key not in item:
                raise WorldSpecError(f"{where}[{position}] requires {key!r}")
        leg_id = _name(item["id"], f"{where}[{position}].id")
        if leg_id in seen:
            raise WorldSpecError(f"{where}[{position}].id duplicates {leg_id!r}")
        seen.add(leg_id)
        yaw = _number(item["yaw"], f"{where}[{position}].yaw", minimum=-360.0, maximum=360.0)
        hip_x = _number(item["hip_x"], f"{where}[{position}].hip_x", minimum=-10.0, maximum=10.0)
        hip_z = _number(item["hip_z"], f"{where}[{position}].hip_z", minimum=-10.0, maximum=10.0)
        members = _require_list(item["joints"], f"{where}[{position}].joints")
        if len(members) != 3:
            raise WorldSpecError(f"{where}[{position}].joints must name hip, thigh and claw")
        names = []
        for slot, member in enumerate(members):
            joint_id = _name(member, f"{where}[{position}].joints[{slot}]")
            joint = known.get(joint_id)
            if joint is None:
                raise WorldSpecError(f"{where}[{position}].joints[{slot}] references unknown joint {joint_id!r}")
            if joint.leg is not None and joint.leg != leg_id:
                raise WorldSpecError(f"{where}[{position}].joints[{slot}] belongs to leg {joint.leg!r}")
            names.append(joint_id)
        legs.append(LegSpec(id=leg_id, yaw=yaw, hip_x=hip_x, hip_z=hip_z, joints=tuple(names)))
    return tuple(legs)


def _parse_devices(raw, where):
    entries = _require_list(raw, where)
    devices = []
    seen_ids = set()
    seen_slots = set()
    for position, entry in enumerate(entries):
        item = _require_table(entry, f"{where}[{position}]")
        _reject_unknown(item, _DEVICE_KEYS, f"{where}[{position}]")
        required = ("id", "type", "bus", "path")
        if item.get("type") != "scscl":
            required = required + ("address",)
        for key in required:
            if key not in item:
                raise WorldSpecError(f"{where}[{position}] requires {key!r}")
        device_id = _name(item["id"], f"{where}[{position}].id")
        if device_id in seen_ids:
            raise WorldSpecError(f"{where}[{position}].id duplicates {device_id!r}")
        seen_ids.add(device_id)
        device_type = _enum(item["type"], COMPONENT_TYPES, f"{where}[{position}].type")
        bus = _enum(item["bus"], ("i2c", "spi", "uart"), f"{where}[{position}].bus")
        if device_type == "scscl" and bus != "uart":
            raise WorldSpecError(f"{where}[{position}]: scscl devices must use bus 'uart'")
        if device_type != "scscl" and bus == "uart":
            raise WorldSpecError(f"{where}[{position}]: bus 'uart' is only supported for scscl devices")
        path = item["path"]
        if not is_sim_path(path):
            raise WorldSpecError(f"{where}[{position}].path must be a sim:// bus")
        address = item.get("address", 0)
        if isinstance(address, str):
            try:
                address = int(address, 16)
            except ValueError:
                raise WorldSpecError(f"{where}[{position}].address must be a hex string") from None
        address = _integer(address, f"{where}[{position}].address", minimum=0,
                            maximum=0xFF if device_type == "scscl" else 0x7F)
        slot = (bus, path, address)
        if slot in seen_slots:
            raise WorldSpecError(f"{where}[{position}] duplicates bus slot {slot}")
        seen_slots.add(slot)
        params = {}
        if device_type == "pca9685":
            params["frame"] = _enum(item.get("frame", "pca9685_v1"), ("pca9685_v1",),
                                    f"{where}[{position}].frame")
        elif device_type == "pose_sensor":
            base = item.get("base", address)
            if isinstance(base, str):
                try:
                    base = int(base, 16)
                except ValueError:
                    raise WorldSpecError(f"{where}[{position}].base must be a hex string") from None
            params["base"] = _integer(base, f"{where}[{position}].base", minimum=0, maximum=0x7F)
        elif device_type == "bme280":
            # The climate the sensor reports. Fixed values, because a reading
            # that changes every call cannot be asserted on and makes a control
            # loop impossible to reason about.
            params["temperature"] = _number(
                item.get("temperature", 22.5), f"{where}[{position}].temperature",
                minimum=-40.0, maximum=85.0)
            params["humidity"] = _number(
                item.get("humidity", 58.0), f"{where}[{position}].humidity",
                minimum=0.0, maximum=100.0)
            params["pressure"] = _number(
                item.get("pressure", 1013.25), f"{where}[{position}].pressure",
                minimum=300.0, maximum=1100.0)
        elif device_type == "bh1750":
            params["lux"] = _number(
                item.get("lux", 450.0), f"{where}[{position}].lux",
                minimum=0.0, maximum=54612.0)
        elif device_type == "motion":
            # A simulator-only velocity source for the simulated body. It lives
            # on a sim:// bus by construction (checked above), so a world can
            # never ask real hardware for this register map. Register 0 is its
            # base; the fields sit at fixed offsets from it.
            base = item.get("base", address)
            if isinstance(base, str):
                try:
                    base = int(base, 16)
                except ValueError:
                    raise WorldSpecError(f"{where}[{position}].base must be a hex string") from None
            params["base"] = _integer(base, f"{where}[{position}].base", minimum=0, maximum=0x7F)
            params["max_speed"] = _number(
                item.get("max_speed", 10.0), f"{where}[{position}].max_speed",
                minimum=0.0, maximum=1000.0)
            params["max_yaw_rate"] = _number(
                item.get("max_yaw_rate", 360.0), f"{where}[{position}].max_yaw_rate",
                minimum=0.0, maximum=100000.0)
            # Each linear command moves this fixed distance (metres), then
            # stops automatically. Zero disables the limit (continuous hold).
            params["step_distance"] = _number(
                item.get("step_distance", 0.1), f"{where}[{position}].step_distance",
                minimum=0.0, maximum=100.0)
            # Optional model frame alignment: rotate logical forward/right
            # axes onto the simulator's +X/+Z frame, and optionally invert
            # yaw-rate commands when the visual yaw turns the other way.
            params["heading_offset"] = _number(
                item.get("heading_offset", 0.0), f"{where}[{position}].heading_offset",
                minimum=-360.0, maximum=360.0)
            params["yaw_invert"] = _boolean(
                item.get("yaw_invert", False), f"{where}[{position}].yaw_invert")
        devices.append(DeviceSpec(id=device_id, type=device_type, bus=bus, path=path,
                                   address=address, params=params))
    return tuple(devices)


def _parse_bindings(raw, devices, joints, where):
    entries = _require_list(raw, where)
    kinds = {device.id: device.type for device in devices}
    known_devices = set(kinds)
    known_joints = {joint.id for joint in joints}
    bindings = []
    seen = set()
    for position, entry in enumerate(entries):
        item = _require_table(entry, f"{where}[{position}]")
        _reject_unknown(item, _BINDING_KEYS, f"{where}[{position}]")
        for key in ("device", "channel", "joint"):
            if key not in item:
                raise WorldSpecError(f"{where}[{position}] requires {key!r}")
        device = _name(item["device"], f"{where}[{position}].device")
        if device not in known_devices:
            raise WorldSpecError(f"{where}[{position}].device references unknown device {device!r}")
        joint = _name(item["joint"], f"{where}[{position}].joint")
        if joint not in known_joints:
            raise WorldSpecError(f"{where}[{position}].joint references unknown joint {joint!r}")
        if kinds[device] == "scscl":
            channel = _integer(item["channel"], f"{where}[{position}].channel", minimum=1, maximum=253)
        else:
            channel = _integer(item["channel"], f"{where}[{position}].channel", minimum=0, maximum=15)
        slot = (device, channel)
        if slot in seen:
            raise WorldSpecError(f"{where}[{position}] duplicates channel {channel} on {device!r}")
        seen.add(slot)
        bindings.append(BindingSpec(device=device, channel=channel, joint=joint))
    return tuple(bindings)


def _parse_props(raw, limits, where):
    entries = _require_list(raw, where)
    if len(entries) > limits.get("max_props", 64):
        raise WorldSpecError(f"{where} declares {len(entries)} props, over the limit")
    props = []
    seen = set()
    for position, entry in enumerate(entries):
        item = _require_table(entry, f"{where}[{position}]")
        _reject_unknown(item, _PROP_KEYS, f"{where}[{position}]")
        for key in ("id", "kind", "position"):
            if key not in item:
                raise WorldSpecError(f"{where}[{position}] requires {key!r}")
        prop_id = _name(item["id"], f"{where}[{position}].id")
        if prop_id in seen:
            raise WorldSpecError(f"{where}[{position}].id duplicates {prop_id!r}")
        seen.add(prop_id)
        kind = _enum(item["kind"], PROP_KINDS, f"{where}[{position}].kind")
        position_value = _vector(item["position"], f"{where}[{position}].position", length=3)
        height = item.get("height")
        if height is not None:
            height = _number(height, f"{where}[{position}].height", minimum=0.0, maximum=100.0)
        color = item.get("color")
        if color is not None:
            color = _enum(color, COLOR_NAMES, f"{where}[{position}].color")
        radius = item.get("collision_radius")
        if radius is not None:
            radius = _number(radius, f"{where}[{position}].collision_radius",
                             minimum=0.0, maximum=100.0)
        props.append(PropSpec(id=prop_id, kind=kind, position=position_value,
                               height=height, color=color, collision_radius=radius))
    return tuple(props)


def _parse_camera(raw, joints, where):
    if raw is None:
        return None
    table = _require_table(raw, where)
    _reject_unknown(table, _CAMERA_KEYS, where)
    known = {joint.id for joint in joints}
    for key in ("yaw_joint", "pitch_joint"):
        value = table.get(key)
        if value is not None:
            value = _name(value, f"{where}.{key}")
            if value not in known:
                raise WorldSpecError(f"{where}.{key} references unknown joint {value!r}")
            table[key] = value
    width = _integer(table.get("width", 640), f"{where}.width", minimum=64, maximum=4096)
    height = _integer(table.get("height", 480), f"{where}.height", minimum=64, maximum=4096)
    numbers = {"eye_height": 0.10, "focal_scale": 0.9, "near": 0.08,
               "yaw_neutral": 90.0, "pitch_neutral": 90.0, "pitch_scale": 0.85,
               "pitch_offset": -0.10}
    values = {}
    for key, default in numbers.items():
        values[key] = _number(table.get(key, default), f"{where}.{key}")
    pitch_limit = _number(table.get("pitch_limit", 1.35), f"{where}.pitch_limit",
                           minimum=0.0, maximum=3.2)
    grid_extent = _integer(table.get("grid_extent", 12), f"{where}.grid_extent",
                            minimum=1, maximum=512)
    return CameraSpec(id=_name(table.get("id", "sim_camera"), f"{where}.id"),
                      yaw_joint=table.get("yaw_joint"), pitch_joint=table.get("pitch_joint"),
                      width=width, height=height, grid_extent=grid_extent,
                      pitch_limit=pitch_limit, **values)


def visual_rotation(part, t):
    """Sample local Euler angles at simulation time without mutating the scene."""
    rotation = part["rotation"]
    sway = part.get("sway")
    if not sway:
        return rotation
    phase = math.tau * t / sway["period"] - math.radians(sway["lag"])
    return tuple(a + b * math.sin(phase) for a, b in zip(rotation, sway["amplitude"]))


def _parse_articulated_parts(raw, joints, where):
    """Read a bounded, parent-first tree of body-local visual nodes."""
    table = _require_table(raw, where)
    if len(table) > 128:
        raise WorldSpecError(f"{where} allows at most 128 nodes")
    joint_ids = {joint.id for joint in joints}
    parts = {}
    for name, value in table.items():
        label = f"{where}.{name}"
        _name(name, label)
        part = _require_table(value, label)
        _reject_unknown(part, (*_VIEW_PART_KEYS, "parent", "rotation", "joint", "axis", "slide", "sway", "joint_scale"), label)
        motion = {}
        if "sway" in part:
            key = f"{label}.sway"
            sway = _require_table(part["sway"], key)
            _reject_unknown(sway, ("amplitude", "period", "lag"), key)
            motion["sway"] = {
                "amplitude": _vector(sway.get("amplitude"), f"{key}.amplitude", length=3),
                "period": _number(sway.get("period"), f"{key}.period", minimum=0.01),
                "lag": _number(sway.get("lag", 0), f"{key}.lag"),
            }
        parent = part.get("parent")
        if parent is not None and _name(parent, f"{label}.parent") not in parts:
            raise WorldSpecError(f"{label}.parent must name an earlier node")
        joint = part.get("joint")
        if joint is not None and _name(joint, f"{label}.joint") not in joint_ids:
            raise WorldSpecError(f"{label}.joint references unknown joint {joint!r}")
        if "axis" in part and joint is None:
            raise WorldSpecError(f"{label}.axis requires a joint")
        slide = None
        if "slide" in part:
            if joint is None:
                raise WorldSpecError(f"{label}.slide requires a joint")
            slide = _vector(part["slide"], f"{label}.slide", length=3)
        axis = _enum(part.get("axis", "none" if slide is not None else "x"),
                     ("x", "y", "z", "-x", "-y", "-z", "none"), f"{label}.axis")
        if axis == "none" and slide is None:
            raise WorldSpecError(f"{label}.axis 'none' requires slide")
        primitive = part.get("primitive")
        if primitive is not None:
            primitive = _enum(primitive, _MODEL_PRIMITIVES, f"{label}.primitive")
        elif "scale" in part or "color" in part or "texture" in part:
            raise WorldSpecError(f"{label}.scale/color/texture require a primitive")
        color = part.get("color", "slate")
        if not (isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
            color = _enum(color, COLOR_NAMES, f"{label}.color")
        joint_scale = _number(part.get("joint_scale", 1.0), f"{label}.joint_scale",
                              minimum=-100.0, maximum=100.0)
        node = {
            **motion,
            "parent": parent, "joint": joint, "primitive": primitive,
            "axis": axis,
            "position": _vector(part.get("position", [0, 0, 0]), f"{label}.position", length=3),
            "rotation": _vector(part.get("rotation", [0, 0, 0]), f"{label}.rotation", length=3),
            "scale": _dimensions(part.get("scale", [1, 1, 1]), f"{label}.scale", 3),
            "color": color,
            **_texture(part, label),
        }
        # Optional visual translation driven by the node's joint value:
        # local metres per joint unit (degrees), added before the rest rotation.
        if slide is not None:
            node["slide"] = slide
        if joint_scale != 1.0:
            node["jointScale"] = joint_scale
        parts[name] = node
    return parts


def _parse_view(raw, legs, joints, where):
    if raw is None:
        return ViewSpec()
    table = _require_table(raw, where)
    _reject_unknown(table, _VIEW_KEYS, where)
    known = {leg.id for leg in legs}
    order = table.get("order", [])
    items = _require_list(order, f"{where}.order")
    for position, leg_id in enumerate(items):
        leg_id = _name(leg_id, f"{where}.order[{position}]")
        if leg_id not in known:
            raise WorldSpecError(f"{where}.order[{position}] references unknown leg {leg_id!r}")
    clear_color = _enum(table.get("clear_color", "slate_950"), COLOR_NAMES, f"{where}.clear_color")
    background = table.get("background_color")
    if background is not None and not (isinstance(background, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", background)):
        _enum(background, COLOR_NAMES, f"{where}.background_color")
    camera_distance = _number(table.get("camera_distance", 1.1),
                              f"{where}.camera_distance", minimum=0.05, maximum=100.0)
    camera_height = _number(table.get("camera_height", 0.15),
                            f"{where}.camera_height", minimum=-1.0, maximum=100.0)
    camera_pitch = _number(table.get("camera_pitch", -24.0),
                           f"{where}.camera_pitch", minimum=-90.0, maximum=90.0)
    height = table.get("height")
    if height is not None:
        height = _number(height, f"{where}.height", minimum=0.01, maximum=100.0)
    parts = {}
    for key in _VIEW_PART_NAMES:
        if key not in table:
            continue
        part = _require_table(table[key], f"{where}.{key}")
        allowed = _VIEW_FLOOR_KEYS if key == "floor" else _VIEW_PART_KEYS
        _reject_unknown(part, allowed, f"{where}.{key}")
        entry = {}
        if "primitive" in part:
            entry["primitive"] = _name(part["primitive"], f"{where}.{key}.primitive")
        if "position" in part:
            entry["position"] = _vector(part["position"], f"{where}.{key}.position", length=3)
        if "scale" in part:
            entry["scale"] = _vector(part["scale"], f"{where}.{key}.scale", length=3)
        if "color" in part:
            entry["color"] = _enum(part["color"], COLOR_NAMES, f"{where}.{key}.color")
        for numeric in ("extent", "grid_step"):
            if numeric in part:
                entry[numeric] = _number(part[numeric], f"{where}.{key}.{numeric}")
        for integral in ("grid_lines",):
            if integral in part:
                entry[integral] = _integer(part[integral], f"{where}.{key}.{integral}", minimum=0)
        parts[key] = {**entry, **_texture(part, f"{where}.{key}")}
    textures = _require_table(table.get("textures", {}), f"{where}.textures")
    links = tuple(f"{leg.id}.{role}" for leg in legs for role in ("hip", "thigh", "palm", "left", "right"))
    _reject_unknown(textures, (*links, "body", "sensor_pod", "gimbal") if legs else (), f"{where}.textures")
    paths, options = {}, {}
    for name, value in textures.items():
        label = f"{where}.textures.{name}"
        if isinstance(value, dict):
            _reject_unknown(value, ("texture", "texture_mode", "tile_size"), label)
            if "texture" not in value:
                raise WorldSpecError(f"{label} requires texture")
            settings = _texture(value, label)
            paths[name] = settings.pop("texture")
            options[name] = settings
        else:
            paths[name] = _texture_path(value, label)
    return ViewSpec(order=tuple(items), clear_color=clear_color, background_color=background,
                    textures=paths, texture_options=options,
                    camera_distance=camera_distance, camera_height=camera_height,
                    camera_pitch=camera_pitch, parts=parts, height=height,
                    light_intensity=_number(table.get("light_intensity", 1.0), f"{where}.light_intensity",
                                            minimum=0, maximum=4),
                    articulated_parts=_parse_articulated_parts(
                        table.get("articulated_parts", {}), joints, f"{where}.articulated_parts"))


def _toml_document(text, where):
    if isinstance(text, bytes):
        if len(text) > MAX_SPEC_BYTES:
            raise WorldSpecError(f"{where} is larger than {MAX_SPEC_BYTES} bytes")
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorldSpecError(f"{where} is not valid UTF-8: {exc}") from None
    try:
        return tomllib.loads(text.removeprefix("\ufeff"))
    except tomllib.TOMLDecodeError as exc:
        raise WorldSpecError(f"{where} is not valid TOML: {exc}") from None


def _model_path(value, where, suffix=".toml"):
    if isinstance(value, str) and len(value) <= 240 and value.endswith(suffix):
        segments = value.split("/")
        if (segments[0].lower() not in _RESERVED_MODEL_HEADS and
                all(_MODEL_PATH_SEGMENT.fullmatch(part) and not part.endswith(".")
                    and part.split(".", 1)[0].lower() not in _WINDOWS_DEVICE_NAMES
                    for part in segments)):
            return value
    raise WorldSpecError(f"{where} must be a safe relative {suffix[1:].upper()} path")


_TEXTURE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}


def _texture_path(path, where):
    suffix = Path(path).suffix if isinstance(path, str) else ""
    if suffix.lower() not in _TEXTURE_FORMATS:
        raise WorldSpecError(f"{where} must be a safe relative PNG or JPEG path")
    return _model_path(path, where, suffix)


def _texture(part, where):
    for key in ("tile_size", "texture_mode"):
        if key in part and "texture" not in part:
            raise WorldSpecError(f"{where}.{key} requires texture")
    if "texture" not in part:
        return {}
    result = {"texture": _texture_path(part["texture"], f"{where}.texture")}
    if "texture_mode" in part:
        result["texture_mode"] = _enum(part["texture_mode"], ("repeat", "stretch"), f"{where}.texture_mode")
    if "tile_size" in part:
        if result.get("texture_mode") == "stretch":
            raise WorldSpecError(f"{where}.tile_size requires repeat mode")
        result["tile_size"] = _number(part["tile_size"], f"{where}.tile_size", minimum=0.01, maximum=100)
    return result


def _map_view_textures(view, resolve):
    def parts(entries):
        return {name: ({**part, "texture": resolve(part["texture"])}
                       if "texture" in part else part) for name, part in entries.items()}
    return replace(view, parts=parts(view.parts), articulated_parts=parts(view.articulated_parts),
                   textures={name: resolve(path) for name, path in view.textures.items()})


def _parse_model(text, where, *, active=False):
    document = _toml_document(text, where)
    source_spec = None
    if "weather" in document:
        raise WorldSpecError(f"{where}: weather belongs to the world, not an instance model")
    if "spec_version" in document:
        if document.get("instances") or "primary" in document:
            raise WorldSpecError(f"{where} cannot contain nested instances or a primary reference")
        try:
            source_spec = _build_spec(document, None)
            if source_spec.view.background_color or "texture" in source_spec.view.parts.get("floor", {}):
                raise WorldSpecError("floor texture and background_color belong to the world, not a model")
            validate_topology(source_spec)
        except WorldSpecError as exc:
            raise WorldSpecError(f"{where}: {exc}") from None
        if active:
            # The regular robot renderer handles articulated geometry (e.g. gimbal_2dof).
            return {}, source_spec
        parts = {name: part for name, part in source_spec.view.parts.items()
                 if name != "floor" and part.get("primitive") not in _ACTIVE_ONLY_PRIMITIVES}
        if not parts and any(part["primitive"] for part in source_spec.view.articulated_parts.values()):
            # Passive articulated models show their rest pose only. Neither their
            # joint readings nor their device topology are shared with the rig.
            return {}, source_spec
    else:
        if active:
            raise WorldSpecError(f"{where}: primary instance requires a complete robot spec")
        _reject_unknown(document, ("model_version", "parts"), where)
        version = _integer(document.get("model_version"), f"{where}.model_version")
        if version != 1:
            raise WorldSpecError(f"{where}.model_version {version} is not supported")
        parts = _require_table(document.get("parts"), f"{where}.parts")
    if not 1 <= len(parts) <= _MAX_MODEL_PARTS:
        raise WorldSpecError(f"{where}.parts requires 1 to {_MAX_MODEL_PARTS} parts")
    result = {}
    for name, raw in parts.items():
        label = f"{where}.parts.{name}"
        _name(name, label)
        part = _require_table(raw, label)
        _reject_unknown(part, _VIEW_PART_KEYS, label)
        if source_spec is None:
            scale = _vector(part.get("scale", [1, 1, 1]), f"{label}.scale", length=3)
            position = _vector(part.get("position", [0, 0, 0]), f"{label}.position", length=3)
        else:
            # _parse_view has already validated and normalised these to tuples.
            scale = part.get("scale", (1, 1, 1))
            position = part.get("position", (0, 0, 0))
        if any(not 0 < axis <= 1000 for axis in scale):
            raise WorldSpecError(f"{label}.scale axes must be > 0 and <= 1000")
        result[name] = {
            "primitive": _enum(part.get("primitive"), _MODEL_PRIMITIVES, f"{label}.primitive"),
            "position": position,
            "scale": scale,
            "color": _enum(part.get("color", "slate"), COLOR_NAMES, f"{label}.color"),
            **_texture(part, label),
        }
    return result, source_spec


def _passive_robot_view(spec, parts):
    """Expand dedicated robot visuals into local nodes shared by the 3D view.

    This copy adds no physics or collision geometry. A structured instance
    drives the named joints; an unstructured one keeps the same neutral pose.
    Positions and sizes below are metres, before instance scaling.
    """
    view, shape = spec.view, spec.shape
    if view.articulated_parts:
        # The model already authors its rigid body nodes (hero, Fuxi, Queen,
        # any hand-built puppet). Synthesising procedural robot legs from
        # ``shape.legs`` on top would stack a second, spider-shaped body onto
        # a humanoid that merely reuses the two-leg physics schema.
        return view
    mount = view.parts.get("gimbal", {})
    if not shape.legs and not mount:
        return view
    nodes = dict(view.articulated_parts)

    def surface(key):
        if key not in view.textures:
            return {}
        return {"texture": view.textures[key], **view.texture_options.get(key, {})}

    def add(name, position, size=None, color="#334155", *, parent=None, rotation=(0, 0, 0),
            kind="cube", texture=None, joint=None, axis="x", joint_scale=1.0):
        # ':' cannot occur in a user-defined part id.
        ident = "rest:" + name
        nodes[ident] = {"parent": parent, "position": position, "rotation": rotation,
                        "joint": joint, "axis": axis, "primitive": kind if size else None,
                        "scale": tuple(v * 10 for v in size) if size else (1, 1, 1),
                        "color": color, **surface(texture)}
        if joint_scale != 1.0:
            nodes[ident]["jointScale"] = joint_scale
        return ident

    p = shape.physics
    for leg in shape.legs:
        key = leg.id + "."
        hip = shape.joint_by_id(leg.joints[0])
        thigh = shape.joint_by_id(leg.joints[1])
        claw = shape.joint_by_id(leg.joints[2])
        # The servo driver already reverses a backwards-mounted servo
        # (max < 0) before its angle reaches the joint array, so the readback
        # carries the mount direction. Negating the hip axis here would cancel
        # that reversal and swing the mirrored legs (lb/rf in the spider) the
        # wrong way. The claw's two fingers split one servo in half.
        hip_axis = "y"
        knee_axis = "-z" if thigh.mirror else "z"
        opening = claw.neutral / 2
        length = 0.026
        # The outward splay is about local Z after yaw. Fit the open toes to Y=0.
        height = p.stand_height - 0.018
        reach = max(math.cos(math.radians(p.splay + angle)) * length
                    + abs(math.sin(math.radians(p.splay + angle))) * 0.0035
                    for angle in (-opening, opening))
        shin = max(0.008, (height - reach) / max(0.1, math.cos(math.radians(p.splay))))
        root = add(key + "mount", (leg.hip_x, height, leg.hip_z), rotation=(0, leg.yaw, 0),
                   joint=hip.id, axis=hip_axis)
        add(key + "servo", (0, 0.014, 0), (0.03, 0.036, 0.02), "#1f2937", parent=root)
        if p.hip_arm > 0:
            add(key + "hip", (p.hip_arm / 2, 0, 0), (p.hip_arm, 2*p.hip_radius, 2*p.hip_radius),
                "#475569", parent=root, texture=key + "hip")
        knee = add(key + "pivot", (p.hip_arm, 0, 0), parent=root, rotation=(0, 0, p.splay),
                   joint=thigh.id, axis=knee_axis)
        add(key + "thigh", (0, -shin / 2, 0), (2*p.thigh_radius, shin, 2*p.thigh_radius),
            "#9aa7b4", parent=knee, kind="cylinder", texture=key + "thigh")
        palm = add(key + "palm", (0, -shin, 0), (0.016, 0.01, 0.016), parent=knee,
                   kind="cylinder", texture=key + "palm")
        for side, angle, direction in (("left", opening, "z"), ("right", -opening, "-z")):
            finger = add(key + side + ".pivot", (0, 0, 0), parent=palm, rotation=(0, 0, angle),
                         joint=claw.id, axis=direction, joint_scale=0.5)
            add(key + side, (0, -length / 2, 0), (0.007, length, 0.01), "#94a3b8",
                parent=finger, texture=key + side)

    if mount:
        # Older robot models name the gimbal as a plain cube placeholder (the
        # remote spider spec does). The dedicated two-axis assembly is what
        # the active renderer draws, so expand it here and drop the raw part.
        parts.pop("gimbal", None)
        joints = {j.role: j for j in shape.joints}
        yaw_joint, pitch_joint = joints.get("gimbal_yaw"), joints.get("gimbal_pitch")
        yaw_rest = yaw_joint.neutral - 90 if yaw_joint else 0
        pitch_rest = pitch_joint.neutral - 90 if pitch_joint else 0
        base = add("gimbal.base", mount.get("position", (0, 0.214, -0.055)),
                   (0.028, 0.022, 0.028), parent=None, kind="cylinder",
                   rotation=(0, yaw_rest, 0),
                   joint=yaw_joint.id if yaw_joint else None, axis="y")
        add("gimbal.plate", (0, 0.008, 0), (0.042, 0.005, 0.022), parent=base)
        for side, x in (("left", -0.018), ("right", 0.018)):
            add("gimbal." + side, (x, 0.026, 0), (0.008, 0.036, 0.008), parent=base)
        head = add("gimbal", (0, 0.032, 0), (0.028, 0.024, 0.03), "#1e293b", parent=base,
                   rotation=(pitch_rest, 0, 0), texture="gimbal",
                   joint=pitch_joint.id if pitch_joint else None, axis="x")
        add("gimbal.lens", (0, 0, -0.017), (0.015, 0.008, 0.015), "#38bdf8",
            parent=head, kind="cylinder", rotation=(90, 0, 0))
    for name in parts:
        parts[name].update(surface(name))
    return replace(view, articulated_parts=nodes)


def _parse_instances(raw, resolver, *, primary=None, structure_resolver=None, texture_resolver=None):
    where = "world spec.instances"
    items = _require_list(raw, where)
    if len(items) > _MAX_INSTANCES:
        raise WorldSpecError(f"{where} allows at most {_MAX_INSTANCES} instances")
    placements = []
    ids = set()
    for index, raw_instance in enumerate(items):
        label = f"{where}[{index}]"
        instance = _require_table(raw_instance, label)
        _reject_unknown(instance, ("id", "model", "position", "yaw_deg", "scale", "structure",
                                   "role", "monster", "collision_radius", "pushable",
                                   "collision_mass", "aura", "display_name", "stats", "attack"),
                        label)
        ident = _name(instance.get("id"), f"{label}.id")
        if ident in ids:
            raise WorldSpecError(f"{where} has duplicate id {ident!r}")
        ids.add(ident)
        model = _model_path(instance.get("model"), f"{label}.model")
        position = _vector(instance.get("position"), f"{label}.position", length=3)
        yaw = _number(instance.get("yaw_deg", 0), f"{label}.yaw_deg", minimum=-360, maximum=360)
        scale = _number(instance.get("scale", 1.0), f"{label}.scale", minimum=0.01, maximum=100)
        role = _parse_role(instance.get("role"), f"{label}.role") if "role" in instance else None
        monster_raw = (instance.get("monster")
                       if "monster" in instance else None)
        collision_radius = (
            _number(instance["collision_radius"], f"{label}.collision_radius",
                    minimum=0.0, maximum=100.0)
            if "collision_radius" in instance else None)
        pushable_raw = (instance.get("pushable") if "pushable" in instance else None)
        if pushable_raw is not None:
            pushable_raw = _boolean(pushable_raw, f"{label}.pushable")
        collision_mass_raw = (
            _number(instance["collision_mass"], f"{label}.collision_mass",
                    minimum=1e-6, maximum=1e6)
            if "collision_mass" in instance else None)
        aura_raw = instance.get("aura") if "aura" in instance else None
        display_name_raw = (_parse_display_name(instance["display_name"], f"{label}.display_name")
                            if "display_name" in instance else None)
        stats_raw = instance.get("stats") if "stats" in instance else None
        attack_raw = instance.get("attack") if "attack" in instance else None
        structure = None
        if "structure" in instance:
            if ident == primary:
                raise WorldSpecError(f"{label}.structure: supply the primary robot structure at the entry point")
            structure = _model_path(instance["structure"], f"{label}.structure", ".sql")
            if structure_resolver is None:
                raise WorldSpecError(f"{label}.structure requires a local filesystem world")
        placements.append((ident, model, position, yaw, scale, structure, role, monster_raw,
                           collision_radius, pushable_raw, collision_mass_raw, aura_raw,
                           display_name_raw, stats_raw, attack_raw, label))
    if primary is not None and primary not in ids:
        raise WorldSpecError(f"world spec.primary references unknown instance {primary!r}")
    if placements and resolver is None:
        raise WorldSpecError(f"{where} requires a model resolver")
    models = {}
    paths = {placement[1] for placement in placements}
    folded_paths = {path.lower() for path in paths}
    if len(folded_paths) != len(paths):
        raise WorldSpecError(f"{where} has conflicting model paths differing only in case")
    for path in folded_paths:
        segments = path.split("/")
        if any("/".join(segments[:i]) in folded_paths for i in range(1, len(segments))):
            raise WorldSpecError(f"{where} has conflicting model paths")
    result = []
    raw_models = {}
    for (ident, model, position, yaw, scale, structure, raw_role, monster_raw,
         raw_radius, pushable_raw, collision_mass_raw, aura_raw, display_name_raw,
         stats_raw, attack_raw, label) in placements:
        active = ident == primary
        key = (model, active)
        if key not in models:
            if model not in raw_models:
                raw_models[model] = resolver(model)
            parts, source_spec = _parse_model(raw_models[model], f"model {model!r}", active=active)
            if texture_resolver is not None:
                def resolve_texture(path):
                    return texture_resolver((Path(model).parent / path).as_posix())

                parts = _map_view_textures(ViewSpec(parts=parts), resolve_texture).parts
                if source_spec is not None:
                    source_spec = replace(source_spec, view=_map_view_textures(source_spec.view, resolve_texture))
            if not active and source_spec is not None:
                source_spec = replace(source_spec, view=_passive_robot_view(source_spec, parts))
            models[key] = (parts, replace(source_spec, model_path=model) if source_spec else None)
        parts, source_spec = models[key]
        role = raw_role if raw_role is not None else (source_spec.role if source_spec else "prop")
        base_monster = source_spec.monster if source_spec is not None else MonsterSpec()
        monster = (_parse_monster(monster_raw, f"{label}.monster", base=base_monster)
                   if monster_raw is not None else base_monster)
        if role == "monster":
            if raw_role == "monster" and structure is None and ident != primary:
                raise WorldSpecError(f"{label}.role: monster requires an instance structure")
            if ((structure is not None or ident == primary)
                    and (source_spec is None
                         or not any(device.type == "motion" for device in source_spec.devices))):
                raise WorldSpecError(f"{label}.role: monster requires a model with a motion device")
        collision_radius = (raw_radius if raw_radius is not None
                            else (source_spec.collision_radius if source_spec is not None else None))
        pushable = (pushable_raw if pushable_raw is not None
                    else (source_spec.pushable if source_spec is not None else False))
        collision_mass = (collision_mass_raw if collision_mass_raw is not None
                          else (source_spec.collision_mass if source_spec is not None else None))
        base_aura = source_spec.aura if source_spec is not None else None
        aura = (_parse_aura(aura_raw, f"{label}.aura", base=base_aura)
                if aura_raw is not None else base_aura)
        base_display = ((source_spec.display_name or default_display_name(source_spec.name))
                        if source_spec is not None else "")
        display_name = (display_name_raw if display_name_raw is not None
                        else (base_display or ident))
        base_stats = source_spec.stats if source_spec is not None else StatsSpec()
        stats = (_parse_stats(stats_raw, f"{label}.stats", base=base_stats)
                 if stats_raw is not None else base_stats)
        base_attack = source_spec.attack if source_spec is not None else AttackSpec()
        attack = (_parse_attack(attack_raw, f"{label}.attack", base=base_attack)
                  if attack_raw is not None else base_attack)
        item = ModelInstance(ident, position, yaw, parts, source_spec, scale, structure,
                             role=role, monster=monster, collision_radius=collision_radius,
                             pushable=pushable, collision_mass=collision_mass,
                             aura=aura, display_name=display_name, stats=stats,
                             attack=attack)
        if structure is not None:
            if source_spec is None:
                raise WorldSpecError(f"instance {ident!r}: structure requires a complete robot spec")
            # A resolver may materialise the structure elsewhere: keep the path it
            # names, which is what _layout and the runtime then read.
            item = replace(item, structure=structure_resolver(structure))
        result.append(item)
    return tuple(result)


def parse_world_spec(text, *, model_resolver=None, structure_resolver=None, texture_resolver=None):
    """Parse a world; only trusted loaders may resolve resource references."""
    document = _toml_document(text, "world spec")
    spec = _build_spec(document, model_resolver, structure_resolver, texture_resolver)
    if texture_resolver is not None and "primary" not in document:
        spec = replace(spec, view=_map_view_textures(spec.view, texture_resolver))
    return spec


def _read_spec_bytes(target, kind):
    try:
        with target.open("rb") as stream:
            raw = stream.read(MAX_SPEC_BYTES + 1)
    except OSError as exc:
        raise WorldSpecError(f"cannot read {kind} {target}: {exc}") from None
    if len(raw) > MAX_SPEC_BYTES:
        raise WorldSpecError(f"{kind} {target} is larger than {MAX_SPEC_BYTES} bytes")
    return raw


def load_world_spec(path, *, allow_structures=True, model_root=None, instance_structures=None):
    """Load a local world and confine all references to its directory.

    ``model_root`` is for a world that was materialised away from the tree its
    relative paths were written against: models stay confined to that root.
    """
    target = Path(path).expanduser()

    def resolve(relative, kind):
        try:
            root = Path(model_root or target.parent).resolve()
            candidate = (root / relative).resolve()
        except (OSError, RuntimeError) as exc:
            raise WorldSpecError(f"cannot resolve {kind} {relative!r}: {exc}") from None
        if not candidate.is_relative_to(root) or not candidate.is_file():
            raise WorldSpecError(f"{kind} {relative!r} is missing or outside the world directory")
        return candidate

    def read_model(relative):
        return _read_spec_bytes(resolve(relative, "model"), "model spec")

    def resolve_local_structure(relative):
        if instance_structures is None and model_root is not None:
            found = sorted((Path(model_root) / "instances").glob(f"*/{Path(relative).name}"))
            if len(found) == 1:
                return resolve(found[0].relative_to(model_root), "structure")
        return resolve(relative, "structure")

    resolver = Path if instance_structures else resolve_local_structure
    textures = {}

    def read_texture(relative):
        if relative not in textures:
            if len(textures) >= 64:
                raise WorldSpecError("world references more than 64 textures")
            image = resolve(relative, "texture")
            try:
                with image.open("rb") as stream:
                    validate_texture(stream.read(MAX_TEXTURE_BYTES + 1), relative)
            except OSError as exc:
                raise WorldSpecError(f"cannot read texture {relative!r}: {exc}") from None
            textures[relative] = str(image)
        return textures[relative]

    spec = parse_world_spec(_read_spec_bytes(target, "world spec"), model_resolver=read_model,
                            structure_resolver=resolver if allow_structures else None,
                            texture_resolver=read_texture)
    if instance_structures:
        # Cache each copy by its instance ID: two actors can share a SQL basename.
        spec = replace(spec, instances=tuple(
            replace(item, structure=resolve(f"instances/{item.id}/{item.structure.name}", "structure"))
            if item.structure is not None else item for item in spec.instances))
    root = Path(model_root or target.parent).resolve()
    models = {}
    instances = []
    for item in spec.instances:
        if item.source_spec is not None:
            relative = item.source_spec.model_path
            if relative not in models:
                models[relative] = replace(item.source_spec, model_path=str(root / relative))
            item = replace(item, source_spec=models[relative])
        instances.append(item)
    return replace(spec, model_path=str(root / spec.model_path if spec.model_path else target.resolve()),
                   instances=tuple(instances))


MAX_TEXTURE_BYTES = 2 * 1024 * 1024


def validate_texture(raw, relative):
    from io import BytesIO

    from PIL import Image

    if len(raw) > MAX_TEXTURE_BYTES:
        raise WorldSpecError(f"texture {relative!r} exceeds 2 MiB")
    try:
        fmt = _TEXTURE_FORMATS.get(Path(relative).suffix.lower())
        if fmt is None:
            raise ValueError("unsupported file extension")
        with Image.open(BytesIO(raw), formats=[fmt]) as image:
            if max(image.size) > 1024:
                raise ValueError("dimensions exceed 1024×1024")
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise WorldSpecError(f"invalid texture {relative!r}: {exc}") from None


_SCALED_PHYSICS_LENGTHS = ("stance_tolerance", "hip_arm", "limb", "body_drop",
                           "stand_height", "ground_height", "hip_radius", "thigh_radius")


def _scale_physics(physics, scale):
    if scale == 1.0:
        return physics
    changes = {name: getattr(physics, name) * scale
               for name in _SCALED_PHYSICS_LENGTHS}
    return replace(physics, **changes)


def _scale_shape(shape, scale):
    if scale == 1.0:
        return shape
    legs = tuple(replace(leg, hip_x=leg.hip_x * scale, hip_z=leg.hip_z * scale)
                 for leg in shape.legs)
    return replace(shape, legs=legs, physics=_scale_physics(shape.physics, scale))


def _scale_view_part(part, scale):
    updated = dict(part)
    if "position" in updated:
        updated["position"] = tuple(value * scale for value in updated["position"])
    if "slide" in updated:
        updated["slide"] = tuple(value * scale for value in updated["slide"])
    if "scale" in updated:
        updated["scale"] = tuple(value * scale for value in updated["scale"])
    return updated


def _scale_view(view, scale):
    if scale == 1.0:
        return view
    parts = {name: part if name == "floor" else _scale_view_part(part, scale)
             for name, part in view.parts.items()}
    articulated = {name: _scale_view_part(part, scale)
                   for name, part in view.articulated_parts.items()}
    return replace(view, parts=parts, articulated_parts=articulated,
                   height=None if view.height is None else view.height * scale)


def _scale_camera(camera, scale):
    if camera is None or scale == 1.0:
        return camera
    return replace(camera, eye_height=camera.eye_height * scale,
                   near=camera.near * scale)


def _build_spec(document, model_resolver, structure_resolver=None, texture_resolver=None):
    _reject_unknown(document, _TOP_LEVEL_KEYS, "world spec")
    if "spec_version" not in document:
        raise WorldSpecError("world spec requires 'spec_version'")
    version = _integer(document["spec_version"], "world spec.spec_version", minimum=1)
    if version != SPEC_VERSION:
        raise WorldSpecError(f"world spec.spec_version {version} is not supported (expected {SPEC_VERSION})")
    if "name" not in document:
        raise WorldSpecError("world spec requires 'name'")
    weather = _parse_weather(document.get("weather", {}))
    name = _name(document["name"], "world spec.name")
    seed = _integer(document.get("seed", 0), "world spec.seed", minimum=0, maximum=2**31 - 1)
    description = document.get("description", "")
    if not isinstance(description, str) or len(description) > 256:
        raise WorldSpecError("world spec.description must be text of at most 256 characters")
    if "primary" in document:
        _reject_unknown(document, _SCENE_KEYS, "scene with primary")
        primary = _name(document["primary"], "world spec.primary")
        instances = _parse_instances(document.get("instances", []), model_resolver, primary=primary,
                                     structure_resolver=structure_resolver, texture_resolver=texture_resolver)
        active = next(instance for instance in instances if instance.id == primary)
        robot = active.source_spec
        scale = active.scale
        x, y, z = active.position
        if robot.shape.legs and y == 0 and robot.shape.physics.ground_height == 0:
            # A legged model authored from its feet (local Y=0) placed at
            # ground level starts at its standing height: its physics pose is
            # the body's height above the floor, not the feet's placement.
            y = robot.shape.physics.stand_height * scale
        # The 3D view displays physics yaw with the opposite sign.
        state = {**robot.state, "x": x, "y": y, "z": z, "yaw": -math.radians(active.yaw_deg)}
        # Environment overrides belong to this scene, never mutate a cached model.
        raw = _require_table(document.get("physics", {}), "scene.physics")
        _reject_unknown(raw, _ENV_KEYS, "scene.physics")
        env = _parse_physics(raw, "scene.physics")
        physics = replace(robot.shape.physics, **{key: getattr(env, key) for key in raw})
        dt = _number(document.get("dt", robot.dt), "scene.dt", minimum=1e-6, maximum=0.1)
        view = _require_table(document.get("view", {}), "scene.view")
        visual_overrides = ("camera_distance", "camera_height", "camera_pitch", "light_intensity",
                            "background_color", "height")
        _reject_unknown(view, (*visual_overrides, "floor"), "scene.view")
        floor = _require_table(view.get("floor", {}), "scene.view.floor")
        _reject_unknown(floor, _FLOOR_SURFACE, "scene.view.floor")
        validated_view = _parse_view(view, (), (), "scene.view")
        model_view = _scale_view(robot.view, scale)
        # Resolve only the scene's own assets: robot parts are already model-relative.
        parts = model_view.parts
        if floor:
            if texture_resolver is not None:
                validated_view = _map_view_textures(validated_view, texture_resolver)
            parts = {**parts, "floor": {**parts.get("floor", {}), **validated_view.parts["floor"]}}
        overrides = {key: getattr(validated_view, key) for key in visual_overrides if key in view}
        shape = _scale_shape(replace(robot.shape, physics=physics), scale)
        # Keep legacy floor markers, but never inherit camera targets from a model.
        props = (_parse_props(document["props"], robot.limits, "scene.props")
                 if "props" in document else tuple(p for p in robot.props if p.kind != "camera_pillar"))
        return replace(robot, name=name, description=description, state=state, dt=dt, props=props,
                       view=replace(model_view, parts=parts, **overrides),
                       shape=shape, camera=_scale_camera(robot.camera, scale),
                       primary=primary, weather=weather, scale=scale,
                       role=active.role, monster=active.monster,
                       collision_radius=active.collision_radius,
                       pushable=active.pushable, collision_mass=active.collision_mass,
                       aura=active.aura,
                       display_name=active.display_name, stats=active.stats,
                       attack=active.attack,
                       instances=tuple(instance for instance in instances if instance.id != primary))
    dt = _number(document.get("dt", 1.0 / 60.0), "world spec.dt", minimum=1e-6, maximum=0.1)

    limits = {}
    raw_limits = document.get("limits", {})
    if raw_limits:
        table = _require_table(raw_limits, "world spec.limits")
        _reject_unknown(table, _LIMIT_KEYS, "world spec.limits")
        for key in _LIMIT_KEYS:
            if key in table:
                limits[key] = _integer(table[key], f"world spec.limits.{key}", minimum=1, maximum=4096)

    state = {}
    raw_state = document.get("state", {})
    if raw_state:
        table = _require_table(raw_state, "world spec.state")
        _reject_unknown(table, _STATE_KEYS, "world spec.state")
        for key in _STATE_KEYS:
            if key in table:
                state[key] = _number(table[key], f"world spec.state.{key}", minimum=-1e6, maximum=1e6)

    physics = _parse_physics(document.get("physics", {}), "world spec.physics")
    if "joints" not in document:
        raise WorldSpecError("world spec requires 'joints'")
    joints = _parse_joints(document["joints"], limits, "world spec.joints")
    legs = _parse_legs(document.get("legs", []), joints, "world spec.legs")
    for group, members in physics.support_groups.items():
        for leg_id in members:
            if leg_id not in {leg.id for leg in legs}:
                raise WorldSpecError(f"world spec.physics.support_groups.{group} references unknown leg {leg_id!r}")
    for joint in joints:
        if joint.leg is not None and joint.leg not in {leg.id for leg in legs}:
            raise WorldSpecError(f"world spec.joints {joint.id!r} references unknown leg {joint.leg!r}")

    devices = _parse_devices(document.get("devices", []), "world spec.devices")
    bindings = _parse_bindings(document.get("bindings", []), devices, joints, "world spec.bindings")
    props = _parse_props(document.get("props", []), limits, "world spec.props")
    camera = _parse_camera(document.get("camera"), joints, "world spec.camera")
    view = _parse_view(document.get("view"), legs, joints, "world spec.view")
    instances = _parse_instances(document.get("instances", []), model_resolver,
                                 structure_resolver=structure_resolver, texture_resolver=texture_resolver)

    try:
        events = parse_binding_rules(document["events"], label="model.events") if "events" in document else ()
    except BindingError as exc:
        raise WorldSpecError(str(exc)) from None
    role = _parse_role(document.get("role"), "world spec.role", default="prop")
    monster = (_parse_monster(document["monster"], "world spec.monster")
               if "monster" in document else MonsterSpec())
    collision_radius = (
        _number(document["collision_radius"], "world spec.collision_radius",
                minimum=0.0, maximum=100.0)
        if "collision_radius" in document else None)
    pushable = (_boolean(document["pushable"], "world spec.pushable")
                if "pushable" in document else False)
    collision_mass = (
        _number(document["collision_mass"], "world spec.collision_mass",
                minimum=1e-6, maximum=1e6)
        if "collision_mass" in document else None)
    aura = _parse_aura(document["aura"], "world spec.aura") if "aura" in document else None
    display_name = (_parse_display_name(document["display_name"], "world spec.display_name")
                    if "display_name" in document else default_display_name(name))
    stats = (_parse_stats(document["stats"], "world spec.stats")
             if "stats" in document else default_stats(name))
    attack = (_parse_attack(document["attack"], "world spec.attack")
              if "attack" in document else AttackSpec())
    shape = BodyShape(joints=joints, legs=legs, physics=physics)
    return WorldSpec(name=name, seed=seed, description=description, dt=dt, limits=limits,
                      state=state, shape=shape, devices=devices, bindings=bindings,
                      props=props, camera=camera, view=view, instances=instances, events=events,
                      weather=weather, role=role, monster=monster,
                      collision_radius=collision_radius, pushable=pushable,
                      collision_mass=collision_mass, aura=aura,
                      display_name=display_name, stats=stats, attack=attack)


# ------------------------------------------------------- structure topology


@dataclass(frozen=True)
class StructureTopology:
    """What a structure SQL declares: the hardware topology of a robot.

    A structure says which devices exist, where the controller sits and which
    PWM channel each actuator uses. It cannot say what the body looks like or
    how it rests -- that is what a world spec adds.
    """

    servos: tuple = ()         # (name, max, min, offset, controller, channel)
    controllers: tuple = ()    # (name, bus_name, address)
    buses: tuple = ()          # (name, path) for I2C and UART buses
    cameras: tuple = ()        # (name, path, width, height)
    # (name, kind, bus_name, address) for sensors the world can simulate --
    # a BME280 or a BH1750. The structure says which exist and where they sit;
    # the world only supplies what they read.
    sensors: tuple = ()
    # (name, bus_name, servo_id, max, min, offset) for SCSCL bus servos on UART.
    scscl_servos: tuple = ()

    @property
    def servo_names(self):
        return (tuple(entry[0] for entry in self.servos)
                + tuple(entry[0] for entry in self.scscl_servos))

    def bus_path(self, name):
        for bus_name, path in self.buses:
            if bus_name == name:
                return path
        return None


def parse_structure_topology(text, *, base_dir=None):
    """Read the hardware topology out of a structure SQL.

    Only the tables that describe devices matter here; anything else in the
    structure (aliases, daemons, sampling tables) is left to the runtime.
    """
    from .sql import load_structure

    tables = load_structure(text, base_dir=base_dir, topology_only=True)

    def rows(name):
        table = tables.get(name)
        if table is None:
            return []
        header = table.header
        return [dict(zip(header, row)) for row in table.data]

    buses = (tuple((row.get("name", ""), row.get("path", "")) for row in rows("I2C"))
             + tuple((row.get("name", ""), row.get("path", "")) for row in rows("UART")))
    controllers = tuple((row.get("name", ""), row.get("I2C", "").lstrip("$"),
                          row.get("address", "")) for row in rows("PCA9685"))
    servos = tuple((row.get("name", ""), row.get("max", ""), row.get("min", ""),
                    row.get("offset", ""), row.get("controller", ""),
                    row.get("channel", "")) for row in rows("Servo"))
    scscl_servos = tuple((row.get("name", ""), row.get("UART", "").lstrip("$"),
                          row.get("id", ""), row.get("max", ""), row.get("min", ""),
                          row.get("offset", "")) for row in rows("SCSCL"))
    cameras = tuple((row.get("name", ""), row.get("path", ""), row.get("width", ""),
                     row.get("height", "")) for row in rows("Camera"))
    sensors = []
    for table_name, kind in _STRUCTURE_SENSORS:
        for row in rows(table_name):
            sensors.append((row.get("name", ""), kind,
                            row.get("I2C", "").lstrip("$"), row.get("address", "")))
    return StructureTopology(servos=servos, controllers=controllers, buses=buses,
                              cameras=cameras, sensors=tuple(sensors),
                              scscl_servos=scscl_servos)


def _structure_address(raw, where):
    try:
        return int(str(raw), 16)
    except (TypeError, ValueError):
        raise WorldSpecError(f"{where} must be a hex address") from None


def _structure_channel(raw, where):
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        raise WorldSpecError(f"{where} must be a channel number") from None


def is_sim_path(path):
    return isinstance(path, str) and (path.startswith("sim://") or
                                      _SIM_PATH_PATTERN.fullmatch(path) is not None)


def apply_structure(spec, structure_text, *, bus_map=None, simulated_only=False,
                    structure_base=None):
    """Merge a structure's topology into a world spec.

    The structure is authoritative for the topology: how many joints there
    are, which device drives which channel, and where the controller sits.
    The spec adds what the structure cannot say -- the neutral pose, the leg
    geometry, the support groups and the scene.

    A physical bus path cannot be simulated, so a structure that names one
    needs an explicit ``bus_map`` entry, for example
    ``{"i2c-1": "sim://spider"}``. There is no implicit fallback: a world
    that silently used a different bus than the structure declared would be a
    world the operator never asked for.
    """
    topology = parse_structure_topology(structure_text, base_dir=structure_base)
    mapping = dict(bus_map or {})
    controllers, servos, sensors = topology.controllers, topology.servos, topology.sensors
    scscl_servos = topology.scscl_servos
    if simulated_only:
        def simulated(bus):
            return is_sim_path(mapping.get(bus, topology.bus_path(bus)))

        controllers = tuple(row for row in controllers if simulated(row[1]))
        names = {row[0] for row in controllers}
        servos = tuple(row for row in servos if row[4] in names)
        sensors = tuple(row for row in sensors if simulated(row[2]))
        scscl_servos = tuple(row for row in scscl_servos if simulated(row[1]))
    spec_joints = {joint.id: joint for joint in (spec.shape.joints if spec.shape else ())}
    spec_bindings = {(b.device, b.channel): b.joint for b in spec.bindings}
    spec_devices = {device.id: device for device in spec.devices}

    actuator_names = [row[0] for row in servos] + [row[0] for row in scscl_servos]
    internal_joints = [joint for joint in spec_joints.values()
                       if joint.internal and joint.id not in actuator_names]
    extra = set(spec_joints) - set(actuator_names) - {joint.id for joint in internal_joints}
    if extra:
        raise WorldSpecError(
            f"world spec declares joints the structure does not have: {', '.join(sorted(extra))}")
    reserved = {joint.index for joint in spec_joints.values()}
    if len(set(actuator_names)) != len(actuator_names):
        raise WorldSpecError("structure contains duplicate servo IDs")
    undeclared_indexes = (index for index in
                          range(len(actuator_names) + len(internal_joints))
                          if index not in reserved)
    joints = []

    def add_joint(name, maximum, offset_text):
        declared = spec_joints.get(name)
        neutral = declared.neutral if declared is not None else 0.0
        role = declared.role if declared is not None else "aux"
        leg = declared.leg if declared is not None else None
        limits = declared.limits if declared is not None else None
        # A negative limit means the actuator is mounted backwards. That is a
        # fact about the build, so the structure owns it -- the spec's copy is
        # only for a world with no structure behind it, and is overruled here
        # the same way the offset is.
        mirror = _negative(maximum)
        # The index is spatial, not topological: the spec owns it, and the
        # structure row order is only the fallback for a joint nobody placed.
        joint_index = declared.index if declared is not None else next(undeclared_indexes)
        # The structure owns the mechanical zero: it is a property of the build.
        offset = _structure_offset(offset_text)
        joints.append(JointSpec(id=name, index=joint_index, neutral=neutral, role=role,
                                mirror=mirror, leg=leg, limits=limits, offset=offset,
                                max_rate=declared.max_rate if declared is not None else None))

    for entry in servos:
        name, maximum, _minimum, offset_text, _controller, _channel = entry
        add_joint(name, maximum, offset_text)
    for name, _bus_name, _servo_id, maximum, _minimum, offset_text in scscl_servos:
        add_joint(name, maximum, offset_text)
    joints.extend(internal_joints)

    # Keep the joint list in index order so it reads like the joint array.
    joints.sort(key=lambda joint: joint.index)

    bindings = []
    for entry in servos:
        name, _maximum, _minimum, _offset, controller, channel = entry
        number = _structure_channel(channel, f"structure Servo {name} channel")
        if spec_bindings and (controller, number) in spec_bindings:
            if spec_bindings[(controller, number)] != name:
                raise WorldSpecError(
                    f"world spec binds channel {number} of {controller!r} to "
                    f"{spec_bindings[(controller, number)]!r}, but the structure drives "
                    f"{name!r} there")
        bindings.append(BindingSpec(device=controller, channel=number, joint=name))

    devices = []
    for name, bus_name, address in controllers:
        path = topology.bus_path(bus_name)
        if path is None:
            raise WorldSpecError(f"structure controller {name!r} references unknown bus {bus_name!r}")
        path = mapping.get(bus_name, path)
        if not is_sim_path(path):
            raise WorldSpecError(
                f"structure bus {bus_name!r} is {path!r}, which a simulation cannot open; "
                f"map it explicitly, for example {{'{bus_name}': 'sim://spider'}}")
        number = _structure_address(address, f"structure controller {name} address")
        declared = spec_devices.get(name)
        if declared is not None and declared.address != number:
            raise WorldSpecError(
                f"world spec puts controller {name!r} at 0x{declared.address:02x}, "
                f"but the structure says 0x{number:02x}")
        params = dict(declared.params) if declared is not None else {}
        params.setdefault("frame", "pca9685_v1")
        devices.append(DeviceSpec(id=name, type="pca9685", bus="i2c", path=path,
                                   address=number, params=params))

    # SCSCL bus servos all hang off one UART bus. The structure names the UART
    # row, the station id of each servo and its step limits; the simulation
    # exposes one SCSCL bus endpoint per UART path.
    scscl_groups = {}
    for entry in scscl_servos:
        scscl_groups.setdefault(entry[1], []).append(entry)
    scscl_devices = {}
    for bus_name, entries in scscl_groups.items():
        raw = topology.bus_path(bus_name)
        if raw is None:
            raise WorldSpecError(f"structure SCSCL references unknown UART bus {bus_name!r}")
        path = mapping.get(bus_name, raw)
        if not is_sim_path(path):
            raise WorldSpecError(
                f"structure UART bus {bus_name!r} is {path!r}, which a simulation cannot open; "
                f"map it explicitly, for example {{'{bus_name}': 'sim://hero'}}")
        declared = next((d for d in spec.devices if d.type == "scscl"
                         and d.path in {path, raw}), None)
        if declared is not None:
            device = declared
        else:
            device_id = f"{bus_name}-scscl"
            if device_id in spec_devices or any(d.id == device_id for d in devices):
                raise WorldSpecError(f"SCSCL device id {device_id!r} collides with another device")
            device = DeviceSpec(id=device_id, type="scscl", bus="uart", path=path,
                                address=0, params={})
        devices.append(device)
        scscl_devices[bus_name] = device.id
    for name, bus_name, servo_id, _maximum, _minimum, _offset in scscl_servos:
        device_id = scscl_devices[bus_name]
        number = _structure_channel(servo_id, f"structure SCSCL {name} id")
        if not 1 <= number <= 253:
            raise WorldSpecError(f"structure SCSCL {name} id must be in 1..253")
        if spec_bindings and (device_id, number) in spec_bindings:
            if spec_bindings[(device_id, number)] != name:
                raise WorldSpecError(
                    f"world spec binds channel {number} of {device_id!r} to "
                    f"{spec_bindings[(device_id, number)]!r}, but the structure drives "
                    f"{name!r} there")
        bindings.append(BindingSpec(device=device_id, channel=number, joint=name))

    # Sensors the structure declares. It says which exist and at what address;
    # the world says how to reach them in simulation. When the spec carries a
    # sensor of the same kind, its bus and its readings are the defaults, so a
    # structure that names bme0 at 0x76 still lands on the sim:// bus the world
    # opened rather than trying to open /dev/i2c-0.
    for name, kind, bus_name, address in sensors:
        declared = spec_devices.get(name)
        if declared is not None and declared.type != kind:
            raise WorldSpecError(f"world spec uses a different type for sensor {name!r}")
        same_kind = declared or next((d for d in spec.devices if d.type == kind), None)
        path = None
        if bus_name:
            raw = topology.bus_path(bus_name)
            if raw is not None:
                path = mapping.get(bus_name, raw)
        if not is_sim_path(path):
            path = same_kind.path if same_kind is not None else "sim://planter"
        number = _structure_address(address, f"structure sensor {name} address")
        params = dict(same_kind.params) if same_kind is not None else {}
        devices.append(DeviceSpec(id=name, type=kind, bus="i2c", path=path,
                                   address=number, params=params))

    # Devices the structure does not declare -- a pose sensor, a generic servo
    # bank -- stay in the spec and keep their own bus.
    structure_names = {entry.id for entry in devices}
    for device in spec.devices:
        if device.id not in structure_names and device.type not in {
                kind for _name, kind, _bus, _addr in sensors}:
            if device.type == "scscl" and scscl_groups:
                # A declared SCSCL device whose path the structure did not name
                # would open a second, unattached bus.
                raise WorldSpecError(
                    f"world spec SCSCL device {device.id!r} on {device.path!r} "
                    "is not used by the structure")
            devices.append(device)

    if spec_bindings:
        derived = {(b.device, b.channel): b.joint for b in bindings}
        for key, joint in spec_bindings.items():
            if derived.get(key) not in (None, joint):
                raise WorldSpecError(
                    f"world spec binds {key[0]!r} channel {key[1]} to {joint!r}, "
                    f"but the structure drives {derived[key]!r} there")

    shape = spec.shape
    if shape is None:
        shape = BodyShape(joints=tuple(joints), legs=(), physics=PhysicsSpec())
    else:
        known = {joint.id for joint in joints}
        legs = tuple(leg for leg in shape.legs
                     if all(joint_id in known for joint_id in leg.joints))
        shape = BodyShape(joints=tuple(joints), legs=legs, physics=shape.physics)
    merged = replace(spec, shape=shape, devices=tuple(devices), bindings=tuple(bindings))
    validate_topology(merged)
    return merged


def validate_topology(spec):
    joints = spec.shape.joints
    joint_ids = {joint.id for joint in joints}
    if len(joints) > spec.limits.get("max_joints", 16):
        raise WorldSpecError("simulation joint count is over the limit")
    if len(joint_ids) != len(joints) or {j.index for j in joints} != set(range(len(joints))):
        raise WorldSpecError("joint IDs and indexes must be unique, with no index gaps")
    devices, slots = {}, {}
    for device in spec.devices:
        if device.id in devices:
            raise WorldSpecError(f"duplicate simulation device ID {device.id!r}")
        slot = (device.bus, device.path, device.address)
        if slot in slots:
            raise WorldSpecError(f"devices {slots[slot]!r} and {device.id!r} share bus slot {slot}")
        slots[slot] = device.id
        devices[device.id] = device
    used = {}
    for binding in spec.bindings:
        device = devices.get(binding.device)
        if device is None or binding.joint not in joint_ids:
            raise WorldSpecError(f"binding references unknown device or joint: {binding}")
        if device.type == "scscl":
            if not 1 <= binding.channel <= 253:
                raise WorldSpecError(f"channel out of range: {binding}")
        elif not 0 <= binding.channel <= 15:
            raise WorldSpecError(f"channel out of range: {binding}")
        key = (binding.device, binding.channel)
        if key in used:
            raise WorldSpecError(f"joints {used[key]!r} and {binding.joint!r} share channel {key}")
        used[key] = binding.joint
    if spec.camera is not None:
        for joint_id in (spec.camera.yaw_joint, spec.camera.pitch_joint):
            if joint_id is not None and joint_id not in joint_ids:
                raise WorldSpecError(f"camera references unknown joint {joint_id!r}")


def _negative(value):
    try:
        return float(value) < 0
    except (TypeError, ValueError):
        return False


def _structure_offset(value):
    """Read a structure's offset column, treating "-" as no offset."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0

