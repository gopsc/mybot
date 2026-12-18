"""Middle-pane 3D robot scene (QtQuick3D).

A four-legged spider robot standing on the floor, with a pan/tilt servo gimbal.
P2 exposes ``set_joints`` (four leg angles) and ``set_gimbal`` (yaw/pitch) so a
state feed can drive the scene. The gimbal only follows the state feed: it never
moves on its own, so a still robot means a still camera. The scene never
executes robot logic — the GUI stays a front-end over the ``serve`` child.

When QML/QtQuick3D rendering is unavailable (headless/offscreen, no GPU, or
``MYBOT_GUI_3D=0``) it degrades to a placeholder so the window and tests work.
"""
from __future__ import annotations

import math
import os
import struct
from pathlib import Path

from PySide6.QtCore import Property, QMetaObject, QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QVector3D
from PySide6.QtWidgets import QLabel, QStackedLayout, QVBoxLayout, QWidget

from .jointmap import LEG_COUNT, scene_legs

_QML = Path(__file__).parent / "assets" / "robot_scene.qml"


def _env_off(name: str) -> bool:
    return os.environ.get(name, "1").strip().lower() in {"0", "false", "no", "off"}


# The order a scene's parts are drawn in. A dict has no order, and drawing in a
# stable one keeps a re-render identical to the last, which is what the scene
# digest tests compare.
_PART_ORDER = ("floor", "body", "pot", "pot_rim", "soil", "leaf_a", "leaf_b",
               "leaf_c", "sensor_pod", "sensor_bme", "sensor_bh1750", "gimbal")

# The parts a legged scene draws with its own nodes, because they have to
# follow the gimbal and the body tilt. They must not also come through the
# part table, or the body is drawn twice and the second copy is what looked
# like a robot that had grown.
_BODY_PARTS = {"body", "sensor_pod", "gimbal"}


def _texture_url(path):
    return QUrl.fromLocalFile(path).toString() if path and Path(path).is_absolute() else ""


def _surface(part):
    path = _texture_url(part.get("texture"))
    if not path:
        return {"texture": ""}
    return {"texture": path, "tileWidth": 0 if part.get("texture_mode") == "stretch"
            else part.get("tile_size", 0.1)}


class _SurfaceFactory(QObject):
    """Share immutable geometry for equal sizes, never rebuild it on pose updates."""

    def __init__(self, parent):
        super().__init__(parent)
        self.meshes = {}
        self.pixels = {}

    @Slot(str, str, QVector3D, float, result=QObject)
    def mesh(self, url, kind, size, width):
        import struct
        from PySide6.QtGui import QImageReader
        from PySide6.QtQuick3D import QQuick3DGeometry as Geometry
        from ..surface import surface_mesh, tile_extent

        dimensions = tuple(abs(v) * 0.1 for v in size.toTuple())
        if not url or min(dimensions) <= 0:
            return None
        if url not in self.pixels:
            image = QImageReader(QUrl(url).toLocalFile()).size()
            self.pixels[url] = (image.width(), image.height()) if image.isValid() else (1, 1)
        tile = tile_extent({"tile_size": width}, self.pixels[url]) if width else None
        key = kind, dimensions, tile
        if key not in self.meshes:
            vertices, faces = surface_mesh(kind, dimensions, tile)
            # Keep the built-in 100 mm primitive bounds: QML already applies scale.
            mesh = Geometry()
            QObject.setParent(mesh, self)
            mesh.setStride(32)
            mesh.setPrimitiveType(Geometry.PrimitiveType.Triangles)
            attr = Geometry.Attribute
            for semantic, offset in ((attr.Semantic.PositionSemantic, 0), (attr.Semantic.NormalSemantic, 12),
                                     (attr.Semantic.TexCoordSemantic, 24)):
                mesh.addAttribute(semantic, offset, attr.ComponentType.F32Type)
            mesh.addAttribute(attr.Semantic.IndexSemantic, 0, attr.ComponentType.U32Type)
            data = bytearray()
            for point, normal, uv in vertices:
                p = [100 * a / b for a, b in zip(point, dimensions)]
                n = QVector3D(*(a * b for a, b in zip(normal, dimensions))).normalized()
                data.extend(struct.pack("=8f", *p, *n.toTuple(), *uv))
            mesh.setVertexData(bytes(data))
            mesh.setIndexData(b"".join(struct.pack("=3I", *face) for face in faces))
            mesh.setBounds(QVector3D(-50, -50, -50), QVector3D(50, 50, 50))
            self.meshes[key] = mesh
        return self.meshes[key]


class _InstanceTransform(QObject):
    """One instance's part transforms, notifying QML only when its pose moves."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._parts = {}
        self._revision = 0

    @Property("quint64", notify=changed)
    def revision(self):
        return self._revision

    @Slot(str, result="QVariantMap")
    def part(self, part_id):
        return self._parts.get(part_id)

    def update(self, parts):
        if parts == self._parts:
            return False
        self._parts = parts
        self._revision += 1
        self.changed.emit()
        return True


class _InstanceTransformStore(QObject):
    """Per-instance channels so one moving instance never invalidates the rest."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = {}

    @Slot(str, result=QObject)
    def instance(self, ident):
        return self._items.get(ident)

    def ensure(self, ident):
        item = self._items.get(ident)
        if item is None:
            item = _InstanceTransform(self)
            self._items[ident] = item
        return item

    def update(self, ident, parts):
        return self.ensure(ident).update(parts)


def _scene_parts(parts, *, has_legs=False, skip_floor=True):
    """Turn the scene's part table into the list the view draws.

    A triple is split into its three numbers here rather than being handed to
    QML as a list: what crosses into QML is a plain dict of scalars, which
    every renderer reads without knowing how vectors are wrapped.

    A world with legs draws its body from the view's own nodes, because those
    follow the gimbal and the body tilt. Drawing the part table as well would
    put a second body in the same place, so the parts a legged body owns are
    left out and only the extras -- props, a floor marker -- come through.
    """
    if not isinstance(parts, dict):
        return []
    skip = {"floor"} if skip_floor else set()  # world floor is drawn by the grid
    if has_legs:
        skip |= _BODY_PARTS
    known = [name for name in _PART_ORDER if name in parts and name not in skip]
    rest = sorted(name for name in parts
                  if name not in _PART_ORDER and name not in skip)
    out = []
    for name in known + rest:
        part = parts[name]
        position = tuple(part.get("position") or (0.0, 0.0, 0.0))
        scale = tuple(part.get("scale") or (1.0, 1.0, 1.0))
        px, py, pz = (list(position) + [0.0, 0.0, 0.0])[:3]
        sx, sy, sz = (list(scale) + [1.0, 1.0, 1.0])[:3]
        out.append({
            "id": name,
            "primitive": part.get("primitive") or "cube",
            "color": part.get("color") or "",
            **_surface(part),
            "px": float(px), "py": float(py), "pz": float(pz),
            "sx": float(sx), "sy": float(sy), "sz": float(sz),
        })
    return out


_PART_AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}
_IDENTITY3 = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def _mat_mul(a, b):
    return (a[0] * b[0] + a[1] * b[3] + a[2] * b[6],
            a[0] * b[1] + a[1] * b[4] + a[2] * b[7],
            a[0] * b[2] + a[1] * b[5] + a[2] * b[8],
            a[3] * b[0] + a[4] * b[3] + a[5] * b[6],
            a[3] * b[1] + a[4] * b[4] + a[5] * b[7],
            a[3] * b[2] + a[4] * b[5] + a[5] * b[8],
            a[6] * b[0] + a[7] * b[3] + a[8] * b[6],
            a[6] * b[1] + a[7] * b[4] + a[8] * b[7],
            a[6] * b[2] + a[7] * b[5] + a[8] * b[8])


def _euler_matrix(pitch, yaw, roll):
    """Row-major matrix for Qt's QQuaternion.fromEulerAngles(pitch, yaw, roll)."""
    p, y, r = math.radians(pitch), math.radians(yaw), math.radians(roll)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    cr, sr = math.cos(r), math.sin(r)
    m00, m01 = cr, -sr
    m10, m11, m12 = cp * sr, cp * cr, -sp
    m20, m21, m22 = sp * sr, sp * cr, cp
    return (cy * m00 + sy * m20, cy * m01 + sy * m21, sy * m22,
            m10, m11, m12,
            -sy * m00 + cy * m20, -sy * m01 + cy * m21, cy * m22)


def _axis_matrix(axis, degrees):
    r = math.radians(degrees)
    c, s = math.cos(r), math.sin(r)
    if axis == "x":
        return (1.0, 0.0, 0.0, 0.0, c, -s, 0.0, s, c)
    if axis == "y":
        return (c, 0.0, s, 0.0, 1.0, 0.0, -s, 0.0, c)
    return (c, -s, 0.0, s, c, 0.0, 0.0, 0.0, 1.0)


def _quat_from_matrix(m):
    """Return ``[w, x, y, z]`` matching the rotation matrix ``m``."""
    m00, m01, m02, m10, m11, m12, m20, m21, m22 = m
    trace = m00 + m11 + m22
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        w, x, y, z = 0.25 * s, (m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w, x, y, z = (m21 - m12) / s, 0.25 * s, (m01 + m10) / s, (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w, x, y, z = (m02 - m20) / s, (m01 + m10) / s, 0.25 * s, (m12 + m21) / s
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w, x, y, z = (m10 - m01) / s, (m02 + m20) / s, (m12 + m21) / s, 0.25 * s
    if w < 0.0:
        w, x, y, z = -w, -x, -y, -z
    return [w, x, y, z]

# The camera pivot eases toward the controlled robot instead of jumping to
# every pose sample. sim.state arrives about every 33 ms, so a quarter of the
# remaining gap per frame settles in roughly 0.4 s without a visible step.
# The body itself keeps the exact pose: only the camera lags, never the robot.
_FOLLOW_ALPHA = 0.25
# A jump this large is a teleport/world swap, not walking; align at once so the
# view does not slide across the scene from the previous world.
_FOLLOW_SNAP_MM = 2000.0
# Stop shaving sub-millimetre tails; rounding here keeps the pushed value stable.
_FOLLOW_EPS_MM = 0.5
# Cache key for instances whose part transforms depend on the simulation clock.
_TIME_ANIMATED = object()
# Parts smaller than this (metres across) skip the shadow pass and shadow
# sampling. On a crowded scene, eyes, ornaments and tiny joint pieces are most
# of the draw calls yet contribute nothing visible to the shadow map.
_PART_SHADOW_MIN_M = 0.04

# One QtQuick3D instance table entry: three affine rows (m00,m01,m02,tx;
# m10,m11,m12,ty; m20,m21,m22,tz), an RGBA tint (white keeps the shared
# material's own colour) and four custom floats the standard shader ignores.
_INSTANCE_ENTRY = struct.Struct("<20f")
_WHITE_TINT = (1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0)

_INSTANCING_CLASS = None


def _instancing_class():
    """Lazily import QQuick3DInstancing so headless installs stay importable."""
    global _INSTANCING_CLASS
    if _INSTANCING_CLASS is None:
        try:
            from PySide6.QtQuick3D import QQuick3DInstancing
        except ImportError:  # pragma: no cover - QtQuick3D is a GUI dependency
            return None

        class _InstanceBatch(QQuick3DInstancing):
            """One batch's instance buffer; rewritten only when its parts move."""

            def __init__(self, parent=None):
                super().__init__(parent)
                self._buffer = b""
                self._count = 0

            def getInstanceBuffer(self):
                return (self._buffer, self._count)

            def set_buffer(self, data, count):
                if data == self._buffer and count == self._count:
                    return False
                self._buffer = data
                self._count = count
                self.markDirty()
                return True

        _INSTANCING_CLASS = _InstanceBatch
    return _INSTANCING_CLASS


def _quat_rotation(q):
    """3x3 rotation rows from a [w, x, y, z] quaternion, column-vector form."""
    w, x, y, z = (float(v) for v in q)
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return ((1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)),
            (2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)),
            (2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)))


def _affine_from_trs(pos, quat, scale):
    """Row-major affine 3x4 ``(m00,m01,m02,tx, ...)`` from position/quat/scale."""
    (r0, r1, r2) = _quat_rotation(quat)
    sx, sy, sz = (float(v) for v in scale)
    tx, ty, tz = (float(v) for v in pos)
    return (r0[0] * sx, r0[1] * sy, r0[2] * sz, tx,
            r1[0] * sx, r1[1] * sy, r1[2] * sz, ty,
            r2[0] * sx, r2[1] * sy, r2[2] * sz, tz)


def _affine_mul(a, b):
    """Compose two affine 3x4 matrices: ``a`` applied after ``b`` in world."""
    a0, a1, a2, a3, a4, a5, a6, a7, a8, a9, a10, a11 = a
    b0, b1, b2, b3, b4, b5, b6, b7, b8, b9, b10, b11 = b
    return (a0 * b0 + a1 * b4 + a2 * b8, a0 * b1 + a1 * b5 + a2 * b9,
            a0 * b2 + a1 * b6 + a2 * b10, a0 * b3 + a1 * b7 + a2 * b11 + a3,
            a4 * b0 + a5 * b4 + a6 * b8, a4 * b1 + a5 * b5 + a6 * b9,
            a4 * b2 + a5 * b6 + a6 * b10, a4 * b3 + a5 * b7 + a6 * b11 + a7,
            a8 * b0 + a9 * b4 + a10 * b8, a8 * b1 + a9 * b5 + a10 * b9,
            a8 * b2 + a9 * b6 + a10 * b10, a8 * b3 + a9 * b7 + a10 * b11 + a11)


def _instance_root_affine(px, py, pz, yaw_deg, scale, pose, attack):
    """World affine for one instance root, including its attack lunge rig."""
    if isinstance(pose, dict) and pose.get("position") is not None:
        position = pose["position"]
        quat = pose.get("quat") or (1.0, 0.0, 0.0, 0.0)
    else:
        position = (px, py, pz)
        half = math.radians(float(yaw_deg)) / 2.0
        quat = (math.cos(half), 0.0, math.sin(half), 0.0)
    s = float(scale)
    root = _affine_from_trs((float(position[0]) * 1000.0,
                             float(position[1]) * 1000.0,
                             float(position[2]) * 1000.0), quat, (s, s, s))
    if attack:
        pitch = math.radians(float(attack.get("pitch", 0.0))) / 2.0
        lunge = float(attack.get("lunge", 0.0))
        lift = float(attack.get("lift", 0.0))
        root = _affine_mul(root, _affine_from_trs(
            (0.0, lift, -lunge), (math.cos(pitch), math.sin(pitch), 0.0, 0.0),
            (1.0, 1.0, 1.0)))
    return root


class _ArticulatedPlan:
    """Compiled rigid-parent solver; compile once, evaluate every frame.

    The previous evaluator allocated a QVector3D and QQuaternion per node per
    frame. With dozens of animated instances that dominated GUI CPU, so nodes
    are compiled to plain tuples and evaluated with inline 3x3 matrix math.
    """

    def __init__(self, parts):
        self.parent = []
        self.position = []
        self.rotation = []
        self.base = []
        self.sway = []
        self.joint_index = []
        self.zero = []
        self.axis = []
        self.sign = []
        self.scale = []
        self.slide = []
        self.primitive = []
        index = {}
        for part in parts:
            self.parent.append(index.get(part.get("parent"), -1))
            self.position.append(tuple(float(v) * 1000.0 for v in part["position"]))
            rotation = tuple(float(v) for v in part["rotation"])
            self.rotation.append(rotation)
            sway = part.get("sway")
            self.sway.append(sway)
            self.base.append(None if sway else _euler_matrix(*rotation))
            self.joint_index.append(part.get("jointIndex"))
            self.zero.append(float(part.get("zero", 0.0)))
            axis = part.get("axis", "x")
            self.axis.append(axis[-1] if axis != "none" else None)
            self.sign.append(-1.0 if axis.startswith("-") else 1.0)
            self.scale.append(float(part.get("jointScale", 1.0)))
            slide = part.get("slide")
            self.slide.append(tuple(float(v) * 1000.0 for v in slide) if slide else None)
            self.primitive.append(part["id"] if part.get("primitive") else None)
            index[part["id"]] = len(self.parent) - 1

    def run(self, state, *, offset=(0.0, 0.0, 0.0)):
        pose = state.get("pose") or {}
        if pose:
            root_pos = (1000.0 * pose.get("x", 0.0) + offset[0],
                        1000.0 * pose.get("y", 0.0) + offset[1],
                        1000.0 * pose.get("z", 0.0) + offset[2])
            root_rot = _euler_matrix(math.degrees(pose.get("pitch", 0.0)),
                                     -math.degrees(pose.get("yaw", 0.0)),
                                     math.degrees(pose.get("roll", 0.0)))
        else:
            root_pos = offset
            root_rot = _IDENTITY3
        joints = state.get("joints") or ()
        joint_count = len(joints)
        t = state.get("t", 0.0)
        count = len(self.parent)
        positions = [None] * count
        rotations = [None] * count
        result = {}
        for i in range(count):
            parent = self.parent[i]
            if parent >= 0:
                parent_pos = positions[parent]
                parent_rot = rotations[parent]
            else:
                parent_pos = root_pos
                parent_rot = root_rot
            lx, ly, lz = self.position[i]
            delta = 0.0
            has_joint = False
            index = self.joint_index[i]
            if index is not None and 0 <= index < joint_count:
                delta = joints[index] - self.zero[i]
                has_joint = True
                slide = self.slide[i]
                if slide is not None:
                    lx += slide[0] * delta
                    ly += slide[1] * delta
                    lz += slide[2] * delta
            sway = self.sway[i]
            if sway is not None:
                phase = math.tau * t / sway["period"] - math.radians(sway["lag"])
                amp = sway["amplitude"]
                base_rotation = self.rotation[i]
                rest = _euler_matrix(
                    base_rotation[0] + amp[0] * math.sin(phase),
                    base_rotation[1] + amp[1] * math.sin(phase),
                    base_rotation[2] + amp[2] * math.sin(phase))
            else:
                rest = self.base[i]
            axis = self.axis[i]
            if has_joint and axis is not None:
                angle = delta * self.sign[i] * self.scale[i]
                if angle:
                    rest = _mat_mul(rest, _axis_matrix(axis, angle))
            wx = parent_pos[0] + parent_rot[0] * lx + parent_rot[1] * ly + parent_rot[2] * lz
            wy = parent_pos[1] + parent_rot[3] * lx + parent_rot[4] * ly + parent_rot[5] * lz
            wz = parent_pos[2] + parent_rot[6] * lx + parent_rot[7] * ly + parent_rot[8] * lz
            world_rot = _mat_mul(parent_rot, rest)
            positions[i] = (wx, wy, wz)
            rotations[i] = world_rot
            primitive = self.primitive[i]
            if primitive is not None:
                result[primitive] = {"position": [wx, wy, wz],
                                     "quat": _quat_from_matrix(world_rot)}
        return result


def _articulated_transforms(parts, state, *, offset=(0.0, 0.0, 0.0)):
    """Evaluate rigid parent transforms; visual scales never scale children."""
    return _ArticulatedPlan(parts).run(state, offset=offset)


def _scene_instances(instances):
    out = []
    for item in instances or ():
        parts = _scene_parts(item["parts"], skip_floor=False)
        nodes = item.get("articulatedParts") or item.get("restParts") or ()
        poses = _articulated_transforms(nodes, {})
        # Generated quadruped chains use the same mount/pivot layout with or
        # without a live bus. Bake a folded pose once, never write servo goals.
        pivots = {n["id"] for n in nodes if n["id"].startswith("rest:")
                  and n["id"].endswith(".pivot") and (n.get("parent") or "").endswith(".mount")}
        folded = {}
        if len(pivots) == 4:
            curled = []
            for node in nodes:
                if node["id"] in pivots or (node.get("parent") or "").endswith(".palm"):
                    angle = -62 if node["id"] in pivots else 0
                    node = {**node, "rotation": (0, 0, angle)}
                curled.append(node)
            folded = _articulated_transforms(curled, {})
        for part in nodes:
            if not part["primitive"]:
                continue
            pose = poses[part["id"]]
            x, y, z = (axis / 1000.0 for axis in pose["position"])
            sx, sy, sz = part["scale"]
            parts.append({"id": part["id"], "primitive": part["primitive"], "color": part["color"],
                          "px": x, "py": y, "pz": z, "sx": sx, "sy": sy, "sz": sz,
                          "quat": pose["quat"],
                          **_surface(part)})
            if folded:
                parts[-1]["folded"] = folded[part["id"]]
                parts[-1]["ownerIndex"] = len(out)
        for visual in parts:
            visual["instanceScale"] = item.get("scale", 1.0)
            visual["instanceId"] = item["id"]
            visual["emissive"] = bool(item.get("emissive"))
            extent_m = max(abs(float(visual.get(axis, 1.0) or 1.0))
                           for axis in ("sx", "sy", "sz")) * abs(float(item.get("scale", 1.0))) * 0.1
            visual["castsShadow"] = extent_m >= _PART_SHADOW_MIN_M
        x, y, z = map(float, item["position"])
        out.append({"id": item["id"], "px": x, "py": y, "pz": z,
                    "yaw": float(item["yawDeg"]), "scale": item.get("scale", 1.0), "parts": parts})
    return out


def _scene_props(props):
    """Flatten the prop list for QML, the same way parts are.

    A prop carries a position and either a height (a pillar) or a flat disc (a
    floor marker), so it becomes a size here rather than in QML: a pillar is a
    slim cylinder as tall as the world says, a marker is a thin disc.
    """
    out = []
    for prop in props or []:
        if not isinstance(prop, dict):
            continue
        position = tuple(prop.get("position") or (0.0, 0.0, 0.0))
        px, py, pz = (list(position) + [0.0, 0.0, 0.0])[:3]
        height = prop.get("height")
        if height is None:
            sx = sy = sz = 0.5
            sy = 0.02
        else:
            sx = sz = 0.4
            sy = float(height)
        out.append({
            "id": prop.get("id") or "",
            "kind": prop.get("kind") or "",
            "color": prop.get("color") or "",
            # The snapshot already states props in scene millimetres, unlike a
            # part, which is in metres; the view scales positions by a thousand,
            # so hand it metres here and let one conversion rule cover both.
            "px": float(px) / 1000.0,
            "py": (float(py) + (float(height or 0.0) / 2.0)) / 1000.0,
            "pz": float(pz) / 1000.0,
            "sx": float(sx), "sy": float(sy) / 1000.0, "sz": float(sz),
        })
    return out


def _smooth01(value):
    value = max(0.0, min(1.0, float(value)))
    return value * value * (3.0 - 2.0 * value)


def _monster_attack_pose(progress):
    """Local model-space lunge (mm), hop (mm) and pitch (deg) for a monster bite.

    Models face -Z, so a positive ``lunge`` moves forward when QML offsets the
    rig along local -Z. Positive pitch lifts the front during the wind-up and
    negative pitch drives it down through the strike.
    """
    p = max(0.0, min(1.0, float(progress)))
    if p <= 0.0:
        return {"lunge": 0.0, "lift": 0.0, "pitch": 0.0}
    if p < 0.25:
        s = _smooth01(p / 0.25)
        return {"lunge": -28.0 * s, "lift": 7.0 * s, "pitch": 10.0 * s}
    if p < 0.50:
        s = _smooth01((p - 0.25) / 0.25)
        return {"lunge": -28.0 + 122.0 * s, "lift": 7.0 + 11.0 * s,
                "pitch": 10.0 - 28.0 * s}
    if p < 0.62:
        return {"lunge": 94.0, "lift": 18.0, "pitch": -18.0}
    s = _smooth01((p - 0.62) / 0.38)
    return {"lunge": 94.0 * (1.0 - s), "lift": 18.0 * (1.0 - s),
            "pitch": -18.0 * (1.0 - s)}


def _strike_lunge_distance(progress):
    """Forward lunge (metres at scale 1) for a 0..1 strike timeline."""
    p = max(0.0, min(1.0, float(progress)))
    if p <= 0.0:
        return 0.0
    if p < 0.22:
        return -0.10 * _smooth01(p / 0.22)
    if p < 0.25:
        return -0.10
    if p < 0.44:
        return -0.10 + 0.62 * _smooth01((p - 0.25) / 0.19)
    if p < 0.60:
        return 0.52
    if p < 0.84:
        return 0.52 * (1.0 - _smooth01((p - 0.60) / 0.24))
    return 0.0


def _strike_lunge_offset(pose, strike, scale):
    """World millimetre offset for a presentation-only hero lunge."""
    if not isinstance(strike, dict) or not isinstance(pose, dict):
        return (0.0, 0.0, 0.0)
    try:
        progress = float(strike.get("progress", 0.0))
        yaw = float(pose.get("yaw", 0.0))
        scale = float(scale)
    except (TypeError, ValueError):
        return (0.0, 0.0, 0.0)
    distance = _strike_lunge_distance(progress)
    if distance == 0.0 or scale <= 0.0:
        return (0.0, 0.0, 0.0)
    travel = distance * 1000.0 * scale
    # Model +Z is forward; scene yaw rotation uses -yaw around Y.
    return (-math.sin(yaw) * travel, 0.0, math.cos(yaw) * travel)


def _scene_nameplates(actors, *, primary_offset_m=(0.0, 0.0)):
    """Flatten visible actors for the QML overhead nameplate/health-bar layer.

    Coordinates stay in world metres (plus the model's visual height); QML
    projects the anchor above the head through ``View3D.mapFrom3DScene``.
    """
    out = []
    for actor in actors or ():
        if not isinstance(actor, dict):
            continue
        position = actor.get("position") or (0.0, 0.0, 0.0)
        try:
            x, y, z = (list(position) + [0.0, 0.0, 0.0])[:3]
            primary = bool(actor.get("primary"))
            dx, dz = primary_offset_m if primary else (0.0, 0.0)
            out.append({
                "id": str(actor.get("id") or ""),
                "name": str(actor.get("name") or ""),
                "role": str(actor.get("role") or "prop"),
                "primary": primary,
                "x": float(x) + float(dx), "y": float(y), "z": float(z) + float(dz),
                "height": float(actor.get("height") or 0.0),
                "hp": float(actor.get("hp") or 0.0),
                "maxHp": float(actor.get("max_hp") or 0.0),
                "attack": float(actor.get("attack") or 0.0),
                "alive": bool(actor.get("alive", True)),
            })
        except (TypeError, ValueError):
            continue
    return out


def _triple(values):
    """Read a world-spec vector as three floats, padding missing axes with None."""
    items = list(values or ())[:3]
    out = [float(item) if item is not None else None for item in items]
    return out + [None, None, None][:3 - len(out)]


def _use_3d() -> bool:
    """Whether to attempt a real QtQuick3D view in this environment."""
    if _env_off("MYBOT_GUI_3D"):
        return False
    platform = os.environ.get("QT_QPA_PLATFORM", "").split(":", 1)[0].strip().lower()
    # The offscreen/minimal backends have no usable GPU scene graph for Quick3D.
    return platform not in {"offscreen", "minimal"}


def _rain_wav(rate):
    """Loopable mono rain: short resonant impacts over a diffuse noise bed."""
    import io
    import random
    import sys
    import wave
    from array import array

    rng = random.Random(912)
    hz = 16000
    size = 5 * hz
    intensity = math.sqrt(rate / 500)
    bed = 0.12 * intensity
    samples = [rng.uniform(-bed, bed) for _ in range(size)]
    # Wrap tails across the loop boundary instead of fading to silence.
    for _ in range(round(5 * (2 + 240 * intensity))):
        start = rng.randrange(size)
        pitch = rng.uniform(800, 4200)
        coeff = 2 * math.cos(math.tau * pitch / hz)
        a, b = 0.0, math.sin(math.tau * pitch / hz)
        amp = rng.uniform(0.03, 0.24)
        for j in range(320):
            samples[(start + j) % size] += amp * (b + rng.uniform(-0.55, 0.55))
            a, b = b, coeff * b - a
            amp *= 0.982
    pcm = array("h", (int(max(-1, min(1, s)) * 32767) for s in samples))
    if sys.byteorder != "little":
        pcm.byteswap()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setparams((1, 2, hz, 0, "NONE", "not compressed"))
        out.writeframes(pcm.tobytes())
    return buffer.getvalue()


def _thunder_pcm():
    """A short filtered noise burst and rolling low-frequency tail, mono 24 kHz."""
    import random
    from array import array
    rng = random.Random(37)
    pcm = array("h")
    low = 0.0
    for i in range(40800):
        t = i / 24000
        noise = rng.uniform(-1, 1)
        low += 0.055 * (noise - low)
        roll = (0.68 + 0.32 * math.cos(17 * t)) * math.exp(-2.1 * t)
        sample = low * roll + 0.12 * noise * math.exp(-22 * t)
        pcm.append(int(28000 * min(1, i / 160, (40800 - i) / 900) * sample))
    return pcm.tobytes()


class RobotScene3D(QWidget):
    """A QtQuick3D canvas with a joint/gimbal API and a text fallback."""

    def __init__(self, parent=None):
        super().__init__(parent)
        # Match the scene's clear colour, so the moment before a world arrives
        # is a calm empty panel rather than a white flash.
        self.setAutoFillBackground(True)
        palette = self.palette()
        palette.setColor(self.backgroundRole(), QColor("#edf0f3"))
        self.setPalette(palette)
        stack = QStackedLayout(self)
        stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        surface = QWidget()
        layout = QVBoxLayout(surface)
        layout.setContentsMargins(0, 0, 0, 0)
        stack.addWidget(surface)
        overlay = QWidget()
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        overlay_layout = QVBoxLayout(overlay)
        self.activity = QLabel()
        self.activity.setTextFormat(Qt.TextFormat.PlainText)
        self.activity.setWordWrap(True)
        self.activity.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.activity.setStyleSheet("padding: 8px 14px; border-radius: 6px; "
                                    "background: #1e293b; color: #f8fafc;")
        overlay_layout.addWidget(self.activity)
        overlay_layout.addStretch(1)
        stack.addWidget(overlay)
        stack.setCurrentWidget(overlay)
        self.activity.hide()
        self._activity_timer = QTimer(self, singleShot=True)
        self._activity_timer.timeout.connect(self.activity.hide)
        self.canvas = None
        self.reason = None
        self._described = False
        self._scene_key = None
        self._strike = 0
        self._audio = None
        self._rain_rate = 0.0
        self._rain_sound = None
        self._weather_enabled = True
        self._weather_shown = False
        self._allow_show = False
        # Eased camera pivot, in scene millimetres. None means "not aligned
        # yet": the first pose sample snaps instead of easing from the origin.
        self._follow_x = None
        self._follow_z = None
        self._stand_height = 0.12
        self._pose_height = None
        self._scene_scale = 1.0
        self._set_root = None
        self._set_cache = {}
        self._instance_transform_store = None
        self._instance_transforms = {}
        self._instance_transform_keys = {}
        self._instance_plans = {}
        self._primary_plan = None
        # GPU instance batches for live non-emissive instances.
        self._inst_part_defs = {}
        self._inst_local = {}
        self._inst_local_rev = {}
        self._inst_world = {}
        self._inst_frame = {}
        self._inst_batch_indices = {}
        self._inst_batches = []
        self._inst_batch_objects = []
        self._inst_scales = {}
        self._inst_base = {}
        self._inst_spider_rig = {}
        self._instanced_ids = {}
        self._inst_live = set()
        self._inst_dirty_all = False
        if _use_3d():
            try:
                from PySide6.QtQuickWidgets import QQuickWidget
                view = QQuickWidget(self)
                view.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
                view.setSource(QUrl.fromLocalFile(str(_QML)))
                if view.status() == QQuickWidget.Status.Error:
                    message = "; ".join(err.toString() for err in view.errors()) or "QML load error"
                    raise RuntimeError(message)
                self.canvas = view
                # Blank until a world arrives: the QML starts with no legs, no
                # parts and a default camera, and showing that would draw an
                # empty grid at the wrong scale before the real world lands.
                # A widget added to a layout is shown by the next polish pass,
                # so the flag alone would not hold.
                view.setVisible(False)
                layout.addWidget(view, 1)
                return
            except Exception as exc:  # pragma: no cover - host GPU/Qt dependent
                self.reason = str(exc)
        text = "3D 机器人场景不可用"
        if self.reason:
            text += f"（{self.reason}）"
        elif not _use_3d():
            text += "（headless/已禁用）"
        label = QLabel(text)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        layout.addWidget(label, 1)

    def show_activity(self, message, *, duration_ms=0):
        """Show a non-interactive banner; zero duration keeps it until replaced."""
        self._activity_timer.stop()
        self.activity.setText(message)
        self.activity.setVisible(bool(message))
        if message and duration_ms:
            self._activity_timer.start(duration_ms)

    # -- state feed API ----------------------------------------------------
    @staticmethod
    def _same_value(previous, value):
        if previous is value:
            return True
        try:
            return bool(previous == value)
        except Exception:
            return False

    def _set(self, name, value):
        if self.canvas is None:
            return False
        root = self.canvas.rootObject()
        if root is None:
            return False
        if root is not self._set_root:
            self._set_root = root
            self._set_cache = {}
        cache = self._set_cache
        # Unchanged snapshots must not touch QML: every write re-evaluates
        # bindings, and at 30 Hz over a whole scene that is the frame cost.
        if (not isinstance(value, QObject) and name in cache
                and self._same_value(cache[name], value)):
            return True
        root.setProperty(name, value)
        cache[name] = value
        return True

    def camera_direction(self):
        """Current view orbit as ``(yaw, pitch)`` in degrees, or None.

        Both values are the QML orbit angles, which is the same frame
        ``set_gimbal`` drives: a head PTU script can take them unchanged, with
        no sign flip on one axis and not the other. The QML mirrors the live
        ``orbit.eulerRotation`` because OrbitCameraController writes that
        property directly and breaks a declarative binding.
        """
        if self.canvas is None:
            return None
        root = self.canvas.rootObject()
        if root is None:
            return None
        try:
            yaw = float(root.property("cameraYawDeg"))
            pitch = float(root.property("cameraPitchDeg"))
        except (TypeError, ValueError, RuntimeError):
            return None
        return (yaw, pitch)

    def set_joints(self, angles):
        """Drive the four leg rotations from real robot state."""
        values = [float(value) for value in list(angles)[:LEG_COUNT]]
        if len(values) < LEG_COUNT:
            values += [0.0] * (LEG_COUNT - len(values))
        return self._set("legAngles", values)

    def set_gimbal(self, yaw, pitch):
        """Drive the servo gimbal yaw/pitch (degrees)."""
        return self._set("gimbalYaw", float(yaw)) and self._set("gimbalPitch", float(pitch))

    @staticmethod
    def _four(values):
        out = [float(value) for value in list(values)[:4]]
        return out + [0.0] * (4 - len(out))

    def _reset_view(self):
        """Put the camera back where the current world says it stands."""
        root = self.canvas.rootObject() if self.canvas is not None else None
        if root is None:
            return
        try:
            QMetaObject.invokeMethod(root, "resetView")
        except (RuntimeError, AttributeError):
            pass

    def _push_floor(self, parts):
        """Give the grid the spacing the world asked for.

        The view draws one floor grid for every world. A planter 14 cm tall and
        a quadruped two metres long cannot share a spacing, so the world's floor
        part states it and this passes it on; the defaults are the quadruped's.
        """
        floor = parts.get("floor") or {}
        step = floor.get("grid_step")
        lines = floor.get("grid_lines")
        ok = self._set("floorTexture", _texture_url(floor.get("texture")))
        ok = self._set("tileSize", floor.get("tile_size", 1.0)) and ok
        ok = self._set("gridStep", float(step) * 1000.0 if step is not None else 200.0) and ok
        ok = self._set("gridLines", int(lines) if lines is not None else 21) and ok
        return ok

    def _push_body_geometry(self, parts, primaryScale=1.0):
        """Place the body, sensor pod and gimbal where the world says.

        A legged world draws its body from the view's own nodes, because those
        follow the gimbal and the body tilt, so these parts never travel through
        the part table. Their positions and scales still come from the world's
        ``[view.body]``/``[view.sensor_pod]``/``[view.gimbal]`` tables; the
        view's defaults only apply when a world declares none.
        """
        ok = True
        body = parts.get("body") or {}
        position = _triple(body.get("position"))
        scale = _triple(body.get("scale"))
        if position[1] is not None:
            ok = self._set("bodyPartY", position[1] * 1000.0) and ok
        for axis, name in enumerate(("bodyPartScaleX", "bodyPartScaleY", "bodyPartScaleZ")):
            if scale[axis] is not None:
                ok = self._set(name, scale[axis]) and ok
        pod = parts.get("sensor_pod") or {}
        position = _triple(pod.get("position"))
        scale = _triple(pod.get("scale"))
        if position[1] is not None:
            ok = self._set("podY", position[1] * 1000.0) and ok
        if position[2] is not None:
            ok = self._set("podZ", position[2] * 1000.0) and ok
        for axis, name in enumerate(("podScaleX", "podScaleY", "podScaleZ")):
            if scale[axis] is not None:
                ok = self._set(name, scale[axis]) and ok
        gimbal = parts.get("gimbal") or {}
        position = _triple(gimbal.get("position"))
        if position[1] is not None:
            ok = self._set("gimbalY", position[1] * 1000.0) and ok
            # The pedestal sits a little below the yaw drum; keep the gap the
            # built-in view uses so a moved gimbal still has its mount.
            ok = self._set("gimbalBaseY",
                           position[1] * 1000.0 - 5.0 * primaryScale) and ok
        if position[2] is not None:
            ok = self._set("gimbalZ", position[2] * 1000.0) and ok
        return ok

    def set_spider(self, hip, thigh, claw, yaw=None, pitch=None):
        """Drive 4 legs x (hip, thigh, claw) = 12 DOF plus the gimbal.

        The third leg servo opens/closes the claw at the foot; it does not bend
        a knee.
        """
        ok = self._set("legHip", self._four(hip))
        ok = self._set("legThigh", self._four(thigh)) and ok
        ok = self._set("legClaw", self._four(claw)) and ok
        if yaw is not None:
            ok = self._set("gimbalYaw", float(yaw) - 90.0) and ok
        if pitch is not None:
            ok = self._set("gimbalPitch", float(pitch) - 90.0) and ok
        return ok

    def _play_thunder(self):
        if self._audio is False:
            return
        try:
            if self._audio is None:
                from PySide6.QtCore import QBuffer, QIODevice
                from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
                fmt = QAudioFormat()
                fmt.setChannelCount(1)
                fmt.setSampleRate(24000)
                fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
                device = QMediaDevices.defaultAudioOutput()
                if device.isNull():
                    self._audio = False
                    return
                buf = QBuffer(self)
                buf.setData(_thunder_pcm())
                buf.open(QIODevice.OpenModeFlag.ReadOnly)
                self._audio = QAudioSink(device, fmt, self), buf
            sink, buf = self._audio
            sink.reset()
            buf.seek(0)
            sink.start(buf)
        except (ImportError, RuntimeError, OSError):
            self._audio = False  # No multimedia backend: still render the storm.

    def _start_rain(self, rate):
        from PySide6.QtCore import QDir, QTemporaryFile
        from PySide6.QtMultimedia import QMediaDevices, QSoundEffect
        if QMediaDevices.defaultAudioOutput().isNull():
            return None
        effect = QSoundEffect(self)
        # QSoundEffect loads asynchronously. Keep the WAV alive until disposal.
        source = QTemporaryFile(QDir.tempPath() + "/pymybot-rain-XXXXXX.wav", effect)
        data = _rain_wav(rate)
        if not source.open() or source.write(data) != len(data) or not source.flush():
            effect.deleteLater()
            return None
        source.close()
        effect.setLoopCount(QSoundEffect.Loop.Infinite.value)
        effect.setVolume(0.10 + 0.55 * (rate / 500) ** 0.35)
        effect.setSource(QUrl.fromLocalFile(source.fileName()))
        effect.play()
        return effect

    def _set_rain(self, rate):
        if rate == self._rain_rate:
            return
        self._rain_rate = rate
        if self._rain_sound is not None:
            self._rain_sound.stop()
            self._rain_sound.deleteLater()
            self._rain_sound = None
        if rate > 0:
            try:
                self._rain_sound = self._start_rain(rate)
            except (ImportError, RuntimeError, OSError):
                pass  # Optional audio must not interrupt the simulation.

    def stop_weather_audio(self):
        self._set_rain(0)
        if self._audio:
            self._audio[0].reset()

    def _clear_weather(self):
        """Silence and hide rain, lightning and thunder for the current frame."""
        self.stop_weather_audio()
        self._set("rainRate", 0)
        self._set("weatherTime", 0)
        self._set("lightning", 0)
        self._weather_shown = False

    def set_weather_enabled(self, enabled):
        """Allow or suppress the world's weather effects.

        The scene may still be updated while the simulator backend is starting,
        loading dnfs resources or activating a structure, but its weather must
        not play during those phases. Suppressing clears both audio and the QML
        rain/lightning properties; enabling lets the next snapshot resume them.
        """
        enabled = bool(enabled)
        if enabled == self._weather_enabled:
            return
        self._weather_enabled = enabled
        if not enabled:
            self._clear_weather()

    def _set_weather(self, state, changed):
        weather = state.get("weather") or {}
        strike = weather.get("strike", 0)
        if not self._weather_enabled:
            # Remember strikes that happen while muted so enabling later does
            # not replay thunder for an event the operator never heard.
            self._strike = strike
            if self._weather_shown or self._rain_rate or self._rain_sound is not None:
                self._clear_weather()
            return
        if changed:
            self.stop_weather_audio()
        self._set_rain(weather.get("rain_mm_h", 0))
        if weather.get("flash") and (changed or strike != self._strike or not self._weather_shown):
            from ..sim import lightning_paths
            self._set("lightningPaths", lightning_paths(strike))
        if strike > self._strike and not changed:
            self._play_thunder()
        self._strike = strike
        if weather or changed:
            self._set("rainRate", weather.get("rain_mm_h", 0))
            self._set("weatherTime", state.get("t", 0))
            self._set("lightning", weather.get("flash", 0))
            self._weather_shown = bool(weather)

    def set_scene(self, state):
        """Push a whole world snapshot: legs, props and per-leg angles.

        The scene draws what the world declares, so this both describes the
        body (which legs, where they mount, their neutral angles) and feeds
        the current angles. Returns False when the snapshot carries no scene,
        which tells the caller to fall back to the legacy four-leg protocol.

        The snapshot dictionary is the whole contract: the view needs nothing
        from the simulation beyond it, which is what lets a recorded one be
        replayed or a hand-written one be drawn.
        """
        scene = (state or {}).get("scene")
        if not isinstance(scene, dict):
            # An omitted scene is the legacy protocol; an explicit empty scene clears the view.
            return False
        legs = scene.get("legs") or []
        values = scene_legs(state)
        key = (state.get("scene_revision"), scene)
        self._set_weather(state, key != self._scene_key)
        ok = True
        if key != self._scene_key:
            ok = self._describe_scene(scene, legs)
            if ok:
                self._scene_key = key
            # A new world is a fresh anchor: snap the pivot there instead of
            # gliding across a scene the user has already left behind.
            ok = self._snap_follow(state) and ok
        # Dynamic transforms are not scene descriptions: keep the orbit and nodes alive.
        poses = dict(state.get("instance_world_poses") or {})
        ok = self._set("instancePoses", poses) and ok
        parts = scene.get("articulatedParts") or ()
        primary_state = state
        if parts and legs and legs[0].get("y") is not None:
            # Articulated parts are authored from the model's ground (feet at
            # local Y=0), while the physics pose carries the standing height.
            # Draw them around pose.y - stand_height so the feet meet the floor.
            pose = dict(state.get("pose") or {})
            pose["y"] = float(pose.get("y", 0.0)) - float(legs[0]["y"]) / 1000.0
            primary_state = {**state, "pose": pose}
        strike = state.get("strike")
        strike = strike if isinstance(strike, dict) else {}
        try:
            strike_progress = float(strike.get("progress", 0.0))
        except (TypeError, ValueError):
            strike_progress = 0.0
        lunge_mm = _strike_lunge_offset(primary_state.get("pose") or {}, strike,
                                        scene.get("scale", 1.0))
        plan = self._primary_plan if parts else None
        ok = self._set(
            "articulatedTransforms",
            plan.run(primary_state, offset=lunge_mm) if plan is not None else {}) and ok
        primary_pose = primary_state.get("pose") or {}
        for axis, name in (("x", "primaryPivotX"), ("y", "primaryPivotY"), ("z", "primaryPivotZ")):
            try:
                value = float(primary_pose.get(axis, 0.0)) * 1000.0
            except (TypeError, ValueError):
                value = 0.0
            ok = self._set(name, value) and ok
        angles = state.get("instance_joints") or {}
        store = self._instance_transform_store
        if store is not None:
            for item in scene.get("instances", ()):
                nodes = item.get("articulatedParts") or item.get("restParts") or ()
                animated = any(node.get("sway") for node in nodes)
                if not (item.get("articulatedParts") or animated):
                    continue
                ident = item["id"]
                joints = angles.get(ident)
                key = _TIME_ANIMATED if animated else (
                    tuple(joints) if isinstance(joints, (list, tuple)) else None)
                # A static rig whose joints did not move needs neither a
                # recompute nor a QML write; only the moving instance notifies.
                if (not animated and ident in self._instance_transforms
                        and self._instance_transform_keys.get(ident) == key):
                    continue
                plan = self._instance_plans.get(ident)
                if plan is None:
                    plan = _ArticulatedPlan(nodes)
                    self._instance_plans[ident] = plan
                parts = plan.run({"joints": joints, "t": state.get("t", 0.0)})
                self._instance_transform_keys[ident] = key
                self._instance_transforms[ident] = parts
                store.update(ident, parts)
                self._update_instance_local(ident, parts)
        auras = list(state.get("auras") or [])
        ok = self._set("auras", auras) and ok
        primary_aura = next((aura.get("id", "") for aura in auras
                             if isinstance(aura, dict) and aura.get("primary")), "")
        ok = self._set("primaryAuraId", primary_aura) and ok
        ok = self._set("nameplates", _scene_nameplates(
            state.get("actors"), primary_offset_m=(lunge_mm[0] / 1000.0,
                                                   lunge_mm[2] / 1000.0))) and ok
        monster_attacks = {}
        for entry in state.get("monster_attacks") or ():
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            try:
                progress = float(entry.get("progress", 0.0))
            except (TypeError, ValueError):
                continue
            monster_attacks[str(entry["id"])] = _monster_attack_pose(progress)
        ok = self._set("monsterAttacks", monster_attacks) and ok
        ok = self._update_instance_batches(state, monster_attacks) and ok
        ok = self._set("strikeActive", bool(strike)) and ok
        ok = self._set("strikeProgress", strike_progress if strike else 0.0) and ok
        ok = self._set("strikePhase", str(strike.get("phase", "")) if strike else "") and ok
        return self._apply_scene_pose(state, values, ok)

    def _describe_scene(self, scene, legs):
        ok = self._set("sceneLegs", legs)
        self._scene_scale = float(scene.get("scale", 1.0))
        ok = self._set("primaryScale", self._scene_scale) and ok
        if legs and legs[0].get("y") is not None:
            self._stand_height = float(legs[0]["y"]) / 1000.0
            if self._pose_height is not None:
                ok = self._set("bodyLift",
                               (self._pose_height - self._stand_height) * 1000.0) and ok
        ok = self._set("lightIntensity", scene.get("lightIntensity", 1.0)) and ok
        ok = self._set("backgroundColor", scene.get("backgroundColor", "#edf0f3")) and ok
        old = getattr(self, "_surface_factory", None)
        self._surface_factory = _SurfaceFactory(self)
        ok = self._set("surfaceFactory", self._surface_factory) and ok
        if old is not None:
            old.deleteLater()
        textures = {name: _surface(part) for name, part in (scene.get("parts") or {}).items()
                    if name != "floor" and part.get("texture")}
        for name, path in (scene.get("textures") or {}).items():
            options = (scene.get("textureOptions") or {}).get(name, {})
            textures[name] = _surface({**options, "texture": path})
        ok = self._set("robotTextures", textures) and ok
        parts = scene.get("articulatedParts") or ()
        self._primary_plan = _ArticulatedPlan(parts) if parts else None
        self._instance_plans = {}
        models = [{"id": part["id"], "primitive": part["primitive"], "color": part["color"],
                   "scale": list(part["scale"]), **_surface(part),
                   "castsShadow": max((abs(float(value)) for value in part["scale"]),
                                      default=0.0) * 0.1 >= _PART_SHADOW_MIN_M}
                  for part in parts if part["primitive"]]
        ok = self._set("articulatedModels", models) and ok
        ok = self._set("articulatedPrimary", bool(parts)) and ok
        ok = self._set("sceneProps", _scene_props(scene.get("props"))) and ok
        ok = self._set("sceneParts",
                           _scene_parts(scene.get("parts"), has_legs=bool(legs))) and ok
        old_store = self._instance_transform_store
        store = _InstanceTransformStore(self)
        for item in scene.get("instances") or ():
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                store.ensure(item["id"])
        self._instance_transform_store = store
        self._instance_transforms = {}
        self._instance_transform_keys = {}
        ok = self._set("instanceTransformStore", store) and ok
        if old_store is not None:
            old_store.deleteLater()
        instances = _scene_instances(scene.get("instances"))
        # Install the instanced-id map and batches before sceneInstances so
        # the instance shells are born knowing not to build per-part nodes.
        ok = self._build_instance_batches(instances) and ok
        ok = self._set("sceneInstances", instances) and ok
        if scene.get("cameraDistance") is not None:
            ok = self._set("cameraDistance",
                           float(scene["cameraDistance"]) * 1000.0) and ok
        if scene.get("cameraHeight") is not None:
            ok = self._set("cameraHeight",
                           float(scene["cameraHeight"]) * 1000.0) and ok
        if scene.get("cameraPitch") is not None:
            ok = self._set("cameraPitch", float(scene["cameraPitch"])) and ok
        ok = self._push_floor(scene.get("parts") or {}) and ok
        ok = self._push_body_geometry(scene.get("parts") or {}, self._scene_scale) and ok
        # Re-frame after a swap: the orbit controller keeps the angle the user
        # last dragged to, which belongs to the previous world's scale.
        self._reset_view()
        return self._set("sceneOrder", scene.get("order") or []) and ok

    def _build_instance_batches(self, instances):
        """Group live-able non-emissive instance parts into GPU instance tables.

        Each batch shares one geometry + material + shadow flag, so a crowd of
        identical rigs (sixteen spiders) draws in a handful of calls instead of
        hundreds of Model nodes. Emissive actors keep their per-part nodes and
        materials; dead rigs drop out of the batches so the view's own per-part
        nodes can play their fall/fold animation.
        """
        for obj in self._inst_batch_objects:
            obj.deleteLater()
        self._inst_batch_objects = []
        self._inst_part_defs = {}
        self._inst_local = {}
        self._inst_local_rev = {}
        self._inst_world = {}
        self._inst_frame = {}
        self._inst_batch_indices = {}
        self._inst_batches = []
        self._inst_scales = {}
        self._inst_base = {}
        self._inst_spider_rig = {}
        self._inst_live = set()
        self._instanced_ids = {}
        batches = []
        by_key = {}
        part_defs = {}
        batch_indices = {}
        scales = {}
        base = {}
        spider_rig = {}
        cls = _instancing_class()
        if cls is not None:
            for item in instances:
                ident = item["id"]
                parts = item.get("parts") or ()
                # An aura actor's parts keep per-part emissive materials.
                if any(part.get("emissive") for part in parts):
                    continue
                inst_scale = float(item.get("scale", 1.0))
                defs = []
                for part in parts:
                    if not part.get("primitive"):
                        continue
                    sx = float(part.get("sx", 1.0))
                    sy = float(part.get("sy", 1.0))
                    sz = float(part.get("sz", 1.0))
                    shape = part["primitive"]
                    color = str(part.get("color") or "")
                    texture = part.get("texture") or ""
                    tile_width = float(part.get("tileWidth") or 0.0)
                    cast = bool(part.get("castsShadow", True))
                    if texture:
                        # Tiling (UV repeats) is baked into the shared geometry
                        # from the instance-scaled dimensions.
                        size = (round(sx * inst_scale, 6), round(sy * inst_scale, 6),
                                round(sz * inst_scale, 6))
                        key = ("tex", shape, color, texture, round(tile_width, 6), size, cast)
                    else:
                        key = ("prim", shape, color, "", 0.0, None, cast)
                    batch = by_key.get(key)
                    if batch is None:
                        batch = {
                            "key": key, "index": len(batches),
                            "primitive": shape, "color": color, "texture": texture,
                            "tileWidth": tile_width,
                            "sx": sx * inst_scale, "sy": sy * inst_scale,
                            "sz": sz * inst_scale,
                            "castsShadow": cast, "entries": [], "instancing": None,
                        }
                        by_key[key] = batch
                        batches.append(batch)
                    batch["entries"].append((ident, part["id"]))
                    indices = batch_indices.setdefault(ident, [])
                    if batch["index"] not in indices:
                        indices.append(batch["index"])
                    node_driven = "quat" in part
                    quat = part.get("quat")
                    local = _affine_from_trs(
                        (float(part["px"]) * 1000.0, float(part["py"]) * 1000.0,
                         float(part["pz"]) * 1000.0),
                        quat if quat else (1.0, 0.0, 0.0, 0.0), (sx, sy, sz))
                    defs.append({"id": part["id"], "node": node_driven,
                                 "local": local, "sx": sx, "sy": sy, "sz": sz})
                if defs:
                    part_defs[ident] = defs
                    scales[ident] = inst_scale
                    base[ident] = (float(item.get("px", 0.0)), float(item.get("py", 0.0)),
                                   float(item.get("pz", 0.0)), float(item.get("yaw", 0.0)))
                    spider_rig[ident] = any(part.get("folded") for part in parts)
        meta = []
        for batch in batches:
            # QQuick3DInstancing takes a QQuick3DObject parent or none; keep
            # the Python reference so the buffer object outlives the call.
            obj = cls()
            batch["instancing"] = obj
            self._inst_batch_objects.append(obj)
            meta.append({
                "id": str(batch["index"]), "primitive": batch["primitive"],
                "color": batch["color"], "texture": batch["texture"],
                "tileWidth": batch["tileWidth"], "sx": batch["sx"],
                "sy": batch["sy"], "sz": batch["sz"],
                "castsShadow": batch["castsShadow"], "instancing": obj,
            })
        self._inst_batches = batches
        self._inst_part_defs = part_defs
        self._inst_local = {ident: {part["id"]: part["local"] for part in defs}
                            for ident, defs in part_defs.items()}
        self._inst_local_rev = {ident: 0 for ident in part_defs}
        self._inst_batch_indices = batch_indices
        self._inst_scales = scales
        self._inst_base = base
        self._inst_spider_rig = spider_rig
        # Optimistically treat every batched rig as live until the first
        # update sees the actors; that keeps the instance shells from building
        # QML part nodes for one frame and then tearing them down again.
        self._inst_live = set(part_defs)
        self._instanced_ids = {ident: True for ident in part_defs}
        self._inst_dirty_all = True
        ok = self._set("instancedIds", self._instanced_ids)
        return self._set("instanceBatches", meta) and ok

    def _update_instance_local(self, ident, transforms):
        """Refresh one rig's per-part locals after its joints or sway changed."""
        defs = self._inst_part_defs.get(ident)
        if not defs:
            return
        local = self._inst_local.setdefault(ident, {})
        for part in defs:
            if not part["node"]:
                continue
            pose = transforms.get(part["id"])
            if not pose:
                continue
            quat = pose.get("quat")
            local[part["id"]] = _affine_from_trs(
                pose["position"], quat if quat else (1.0, 0.0, 0.0, 0.0),
                (part["sx"], part["sy"], part["sz"]))
        self._inst_local_rev[ident] = self._inst_local_rev.get(ident, 0) + 1

    def _update_instance_batches(self, state, monster_attacks):
        """Rewrite only the instance buffers whose instances actually moved."""
        if not self._inst_part_defs:
            if self._instanced_ids:
                self._instanced_ids = {}
                return self._set("instancedIds", {})
            return True
        dead = set()
        for actor in state.get("actors") or ():
            if isinstance(actor, dict) and actor.get("alive") is False:
                dead.add(str(actor.get("id") or ""))
        live = {ident for ident in self._inst_part_defs if ident not in dead}
        ok = True
        dirty = set()
        if self._inst_dirty_all:
            self._inst_dirty_all = False
            dirty.update(range(len(self._inst_batches)))
        if live != self._inst_live:
            for ident in live ^ self._inst_live:
                dirty.update(self._inst_batch_indices.get(ident, ()))
            self._inst_live = live
            self._instanced_ids = {ident: True for ident in live}
            ok = self._set("instancedIds", self._instanced_ids) and ok
        poses = state.get("instance_world_poses") or {}
        frame_cache = self._inst_frame
        for ident in live:
            px, py, pz, yaw = self._inst_base[ident]
            pose = poses.get(ident)
            attack = (monster_attacks.get(ident)
                      if self._inst_spider_rig.get(ident) else None)
            root = _instance_root_affine(px, py, pz, yaw, self._inst_scales[ident],
                                         pose, attack)
            frame_key = (root, self._inst_local_rev.get(ident, 0))
            if frame_cache.get(ident) == frame_key:
                continue
            frame_cache[ident] = frame_key
            local = self._inst_local.get(ident) or {}
            world = {}
            for part in self._inst_part_defs[ident]:
                local_affine = local.get(part["id"])
                if local_affine is not None:
                    world[part["id"]] = _affine_mul(root, local_affine)
            self._inst_world[ident] = world
            dirty.update(self._inst_batch_indices.get(ident, ()))
        for index in sorted(dirty):
            ok = self._rebuild_instance_batch(self._inst_batches[index]) and ok
        return ok

    def _rebuild_instance_batch(self, batch):
        live = self._inst_live
        world = self._inst_world
        pack = _INSTANCE_ENTRY.pack
        chunks = []
        count = 0
        for ident, part_id in batch["entries"]:
            if ident not in live:
                continue
            matrices = world.get(ident)
            if matrices is None:
                continue
            matrix = matrices.get(part_id)
            if matrix is None:
                continue
            chunks.append(pack(matrix[0], matrix[1], matrix[2], matrix[3],
                               matrix[4], matrix[5], matrix[6], matrix[7],
                               matrix[8], matrix[9], matrix[10], matrix[11],
                               *_WHITE_TINT))
            count += 1
        batch["instancing"].set_buffer(b"".join(chunks), count)
        return True

    def _apply_scene_pose(self, state, values, ok):
        # The gimbal rides the same state feed as the legs: a snapshot that
        # describes a world still has to move the camera head, otherwise the
        # 3-D gimbal stays at its neutral angle while the servos do move.
        gimbal = (state or {}).get("gimbal") or {}
        if isinstance(gimbal, dict):
            if gimbal.get("yaw") is not None:
                ok = self._set("gimbalYaw", float(gimbal["yaw"]) - 90.0) and ok
            if gimbal.get("pitch") is not None:
                ok = self._set("gimbalPitch", float(gimbal["pitch"]) - 90.0) and ok
        ok = self._set("legHip", [leg["hip"] for leg in values]) and ok
        ok = self._set("legThigh", [leg["thigh"] for leg in values]) and ok
        ok = self._set("legClaw", [leg["claw"] for leg in values]) and ok
        ok = self._set("legThighMirror", [leg["thighMirror"] for leg in values]) and ok
        ok = self._set("legX", [leg["x"] for leg in values]) and ok
        ok = self._set("legZ", [leg["z"] for leg in values]) and ok
        ok = self._set("legYaw", [leg["yaw"] for leg in values]) and ok
        ok = self._set("legAngles", [leg["hip"] for leg in values]) and ok
        # A world is fully described, so the view may show it -- but only once
        # the window says which world it is waiting for. The built-in profile
        # is described too, and drawing it first would be the flash this whole
        # exercise is about.
        # A static world may only send one frame. Remember it even when the
        # preview reply has not yet opened the visibility gate.
        if ok:
            self._reveal()
        return ok

    def allow_show(self, allowed):
        """Say whether the view may appear before its world has been chosen.

        The window hides the view until the robot's own world has been loaded,
        then calls this to let it appear. Nothing is drawn in between, so a
        slow source shows an empty panel instead of the wrong device.
        """
        self._allow_show = bool(allowed)
        if self._allow_show and self._described:
            self._reveal()

    def _reveal(self):
        """Show the canvas once a world has actually been described."""
        self._described = True
        if not self._allow_show:
            return
        if self.canvas is not None and self.canvas.isHidden():
            self.canvas.show()
            self.canvas.update()

    def showEvent(self, event):
        super().showEvent(event)
        # The layout shows the canvas again on the first polish; keep it hidden
        # until the view is both described and allowed to appear.
        if self.canvas is not None and not (self._described and self._allow_show):
            self.canvas.setVisible(False)

    def _ease_follow(self, x, z, *, snap=False):
        """Glide the camera pivot toward the body, one step per pose sample.

        ``x``/``z`` are world metres; the pivot works in scene millimetres.
        A large jump means a world swap or teleport, so align immediately
        rather than sliding the camera across the old scene. The body itself
        is never eased -- only this camera-side pivot trails the pose.
        """
        ok = True
        for attr, prop, value in (("_follow_x", "cameraFollowX", x),
                                  ("_follow_z", "cameraFollowZ", z)):
            if value is None:
                continue
            target = float(value) * 1000.0
            current = getattr(self, attr)
            if (snap or current is None or abs(target - current) > _FOLLOW_SNAP_MM
                    or abs(target - current) <= _FOLLOW_EPS_MM):
                eased = target
            else:
                eased = current + _FOLLOW_ALPHA * (target - current)
            setattr(self, attr, eased)
            ok = self._set(prop, eased) and ok
        return ok

    def _snap_follow(self, state):
        """Align the pivot at once when the described world changes."""
        pose = (state or {}).get("pose")
        if not isinstance(pose, dict):
            return True
        return self._ease_follow(pose.get("x"), pose.get("z"), snap=True)

    def set_pose(self, roll=0.0, pitch=0.0, height=None, x=None, z=None, yaw=None):
        """Tilt/lift/travel/heading of the body from the physics pose (radians, metres)."""
        ok = self._set("bodyRoll", math.degrees(float(roll)))
        ok = self._set("bodyPitch", math.degrees(float(pitch))) and ok
        if height is not None:
            self._pose_height = float(height)
            ok = self._set("bodyLift", (self._pose_height - self._stand_height) * 1000.0) and ok
        if x is not None:
            ok = self._set("bodyX", float(x) * 1000.0) and ok
        if z is not None:
            ok = self._set("bodyZ", float(z) * 1000.0) and ok
        if yaw is not None:
            # Qt turns +Y clockwise seen from above; the world's +yaw is the
            # other way round, so the heading is mirrored here.
            ok = self._set("bodyYaw", -math.degrees(float(yaw))) and ok
        # The camera trails the body; the body itself keeps the exact pose.
        ok = self._ease_follow(x, z) and ok
        return ok
