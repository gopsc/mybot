"""Optional headless MuJoCo backend for the existing leg geometry.

Only generated numeric MJCF is compiled. No external model files or renderer.
Lengths come from the world spec; chassis dimensions match the spider demo's
Qt box. Masses, radii and servo gains are simulation fixtures, not measurements.
"""
import math
from xml.etree import ElementTree as ET

from .world_spec import WorldSpecError


def _vec(*values):
    return " ".join(map(str, values))


# Structured instances own a separate child SimWorld, so the parent solver
# cannot see their bodies. A hidden kinematic proxy (one mocap body per link)
# mirrors their leg geometry into the parent model so the primary robot and
# rigid objects can collide with them. The proxy bit is distinct from the
# floor/robot/rigid bits and its affinity excludes itself and the floor.
_PROXY_BIT = 8


def _quat_axis(axis, angle):
    half = angle / 2.0
    s, c = math.sin(half), math.cos(half)
    return (c, axis[0] * s, axis[1] * s, axis[2] * s)


def _quat_mul(left, right):
    lw, lx, ly, lz = left
    rw, rx, ry, rz = right
    return (lw * rw - lx * rx - ly * ry - lz * rz,
            lw * rx + rw * lx + ly * rz - lz * ry,
            lw * ry + rw * ly + lz * rx - lx * rz,
            lw * rz + rw * lz + lx * ry - ly * rx)


def _quat_rotate(q, vector):
    w, x, y, z = q
    vx, vy, vz = vector
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (vx + w * tx + y * tz - z * ty,
            vy + w * ty + z * tx - x * tz,
            vz + w * tz + x * ty - y * tx)


def _pose_quat(yaw, pitch, roll):
    """Body rotation using the same ZXY/Y-up convention as the primary model."""
    qy = _quat_axis((0.0, 1.0, 0.0), -yaw)
    qx = _quat_axis((1.0, 0.0, 0.0), pitch)
    qz = _quat_axis((0.0, 0.0, 1.0), roll)
    return _quat_mul(_quat_mul(qy, qx), qz)


def _hinge_angle(value, joint):
    raw = 180.0 - value if joint.mirror else value
    return math.radians(raw - joint.offset - joint.neutral)


def _proxy_transforms(shape, joints, pose, scale):
    """World transforms for a legged structured child's chassis and leg links."""
    x, y, z, yaw, roll, pitch = pose
    p = shape.physics
    s = float(scale)
    body_pos = (x, y, z)
    q_body = _pose_quat(yaw, pitch, roll)
    result = [(body_pos, q_body)]
    splay = math.radians(p.splay)
    hip_arm = p.hip_arm * s
    drop = (p.stand_height - p.limb * math.cos(splay) - p.thigh_radius) * s
    for leg in shape.legs:
        hip_joint = shape.joint_by_id(leg.joints[0])
        thigh_joint = shape.joint_by_id(leg.joints[1])
        hip_value = joints[hip_joint.index] if hip_joint.index < len(joints) else _driven_value(hip_joint)
        thigh_value = joints[thigh_joint.index] if thigh_joint.index < len(joints) else _driven_value(thigh_joint)
        beta = math.radians(leg.yaw)
        xdir, zdir = math.cos(beta), -math.sin(beta)
        local = _quat_rotate(q_body, (leg.hip_x * s, 0.0, leg.hip_z * s))
        hip_pos = (body_pos[0] + local[0], body_pos[1] + local[1], body_pos[2] + local[2])
        axis = -1.0 if hip_joint.mirror else 1.0
        q_hip = _quat_mul(q_body, _quat_axis((0.0, axis, 0.0), _hinge_angle(hip_value, hip_joint)))
        end_local = (hip_arm * xdir, -drop, hip_arm * zdir)
        end_world = _quat_rotate(q_hip, end_local)
        thigh_pos = (hip_pos[0] + end_world[0], hip_pos[1] + end_world[1], hip_pos[2] + end_world[2])
        q_thigh = _quat_mul(q_hip, _quat_axis((-zdir, 0.0, xdir), _hinge_angle(thigh_value, thigh_joint)))
        result.extend(((hip_pos, q_hip), (thigh_pos, q_thigh)))
    return result


def _driven_value(joint):
    from .sim import _driven
    return _driven(joint.neutral, joint)


def _add_structured_proxies(world, bodies):
    """Add mocap collision proxies for structured legged instances."""
    metas = []
    for i, item in enumerate(world.instances):
        source = item.source_spec
        if item.structure is None or item.rigid_body is not None or source is None:
            continue
        shape = source.shape
        if not shape.legs or shape.physics.biped is not None:
            continue
        p = shape.physics
        s = float(item.scale)
        state = source.state or {}
        from .sim import _driven
        joints = [0.0] * (max((j.index for j in shape.joints), default=-1) + 1)
        for joint in shape.joints:
            joints[joint.index] = _driven(joint.neutral, joint)
        pose = (float(item.position[0]),
                float(state.get("y", 0.0)) + float(item.position[1]),
                float(item.position[2]),
                -math.radians(item.yaw_deg),
                float(state.get("roll", 0.0)),
                float(state.get("pitch", 0.0)))
        names = [f"proxy_{i}_chassis"]
        for n in range(len(shape.legs)):
            names.extend((f"proxy_{i}_hip{n}", f"proxy_{i}_thigh{n}"))
        transforms = _proxy_transforms(shape, joints, pose, s)
        splay = math.radians(p.splay)
        for k, (name, (pos, quat)) in enumerate(zip(names, transforms)):
            node = ET.SubElement(bodies, "body", name=name, mocap="true",
                                 pos=_vec(*pos), quat=_vec(*quat))
            common = {"name": name, "contype": str(_PROXY_BIT), "conaffinity": "6",
                      "group": "3", "solref": "0.008 1",
                      "friction": _vec(world.friction, 0.005, 0.0001)}
            if k == 0:
                ET.SubElement(node, "geom", type="box",
                              size=_vec(*(v / 2 * s for v in p.chassis_size)), **common)
                continue
            leg_index = (k - 1) // 2
            leg = shape.legs[leg_index]
            beta = math.radians(leg.yaw)
            xdir, zdir = math.cos(beta), -math.sin(beta)
            if (k - 1) % 2 == 0:
                drop = (p.stand_height - p.limb * math.cos(splay) - p.thigh_radius) * s
                end = _vec(p.hip_arm * s * xdir, -drop, p.hip_arm * s * zdir)
                ET.SubElement(node, "geom", type="capsule", size=str(p.hip_radius * s),
                              fromto="0 0 0 " + end, **common)
            else:
                reach = p.limb * s * math.sin(splay)
                tip = _vec(reach * xdir, -p.limb * s * math.cos(splay), reach * zdir)
                ET.SubElement(node, "geom", type="capsule", size=str(p.thigh_radius * s),
                              fromto="0 0 0 " + tip, **common)
        metas.append({"instance": item.id, "names": names,
                      "shape": shape, "scale": s})
    return metas


def _collider(body, spec, *, scale=1.0):
    shape, size = spec["shape"], [v * scale for v in spec["size"]]
    attrs = {}
    if shape == "box":
        size = [x / 2 for x in size]
    elif shape == "cylinder":
        size = [size[0], size[1] / 2]
        attrs["zaxis"] = "0 1 0"
    rolling = spec.get("rolling_friction", 0) * scale
    if rolling > 0:
        attrs["condim"] = "6"  # activate rolling and torsional contact constraints
    ET.SubElement(body, "geom", type=shape, pos=_vec(*(v * scale for v in spec["center"])), size=_vec(*size),
                  mass=str(spec["mass"]), contype="4", conaffinity="7", group="3",
                  friction=_vec(spec["friction"], 0.005, max(rolling, 0.0001)), **attrs)


def _add_claw(thigh, number, tip, beta, joint, cfg, actuators, tendons, equality):
    """Opposite hinge axes, equal excursions; tendon length = total opening (rad)."""
    mount = ET.SubElement(thigh, "body", pos=tip, axisangle=_vec(0, 1, 0, beta))
    length, r, offset = cfg["length"], cfg["radius"], cfg["outset"]
    ET.SubElement(mount, "geom", name=f"palm{number}", type="capsule", size=str(r),
                  fromto=_vec(0, 0, 0, offset, 0, 0), mass=str(cfg["mass"]),
                  contype="2", conaffinity="1", solref="0.008 1")
    lo, hi = joint.limits or (0, 180)
    lo, hi = math.radians(max(0, lo - joint.offset)), math.radians(min(180, hi - joint.offset))
    if hi <= lo:
        raise WorldSpecError(f"invalid claw range for {joint.id}")
    name = f"axis{joint.index}"
    tendon = ET.SubElement(tendons, "fixed", name=name)
    for side, sign in (("left", -1), ("right", 1)):
        label = f"{side}{number}"
        finger = ET.SubElement(mount, "body", pos=_vec(offset, 0, sign * r))
        ET.SubElement(finger, "joint", name=label, type="hinge", axis=_vec(0, -sign, 0),
                      limited="true", range=_vec(lo / 2, hi / 2), armature="0.0001", damping="0.001")
        ET.SubElement(finger, "geom", name=label, type="capsule", size=str(r),
                      fromto=_vec(0, 0, 0, length, 0, 0), mass=str(cfg["mass"]),
                      contype="2", conaffinity="1", priority="1", solref="0.006 1",
                      friction=_vec(cfg["friction"], 0.001, 0.0001), condim="4")
        ET.SubElement(tendon, "joint", joint=label, coef="1")
    ET.SubElement(equality, "joint", joint1=f"left{number}", joint2=f"right{number}",
                  polycoef="0 1 0 0 0", solref="0.006 1")
    ET.SubElement(actuators, "position", tendon=name, kp=str(cfg["kp"]), kv=str(cfg["kv"]),
                  ctrllimited="true", ctrlrange=_vec(lo, hi), forcelimited="true",
                  forcerange=_vec(-cfg["max_torque"], cfg["max_torque"]))


def texture_material(path):
    from hashlib import sha256

    return "part_" + sha256(path.encode()).hexdigest()


def _texture_paths(world):
    def paths(view):
        if view is not None:
            yield from view.textures.values()
            for part in (*view.parts.values(), *view.articulated_parts.values()):
                if part.get("texture"):
                    yield part["texture"]

    all_paths = set(paths(world.view))
    for item in world.instances:
        all_paths.update(paths(item.source_spec.view if item.source_spec else None))
        all_paths.update(part["texture"] for part in item.parts.values() if part.get("texture"))
    return sorted(all_paths)


def part_mesh_name(part, scale):
    from hashlib import sha256

    key = (part.get("primitive", "cube"), tuple(part.get("scale", (1, 1, 1))), scale,
           part["texture"], part.get("tile_size", 0.1), part.get("texture_mode", "repeat"))
    return "uv_" + sha256(repr(key).encode()).hexdigest()


def robot_surface(view, name):
    part = view.parts.get(name, {})
    if name in view.textures:
        part = {**part, "texture": view.textures[name], "texture_mode": "repeat", "tile_size": 0.1,
                **view.texture_options.get(name, {})}
    return part


def _visual_meshes(world, assets, body, pixels):
    """Declare display lists only. No extra body, contact or inertia in MJCF."""
    from .surface import surface_mesh, tile_extent

    seen = set()

    def register(name, part, kind, dims):
        if name in seen or min(dims) <= 0:
            return
        seen.add(name)
        tile = tile_extent(part, pixels[part["texture"]])
        verts, faces = surface_mesh(kind, dims, tile)
        positions, normals, uv = zip(*verts)

        def flatten(rows):
            return " ".join(str(x) for row in rows for x in row)

        ET.SubElement(assets, "mesh", name=name, vertex=flatten(positions), normal=flatten(normals),
                      texcoord=flatten(uv), face=flatten(faces))

    def add(part, scale=1):
        if not part.get("texture"):
            return
        kind = part.get("primitive", "cube")
        dims = tuple(v * 0.1 * scale for v in part.get("scale", (1, 1, 1)))
        if kind == "gimbal_2dof":
            kind, dims = "cube", (0.032, 0.018, 0.022)
        register(part_mesh_name(part, scale), part, kind if kind in ("cylinder", "sphere") else "cube", dims)

    for item in world.instances:
        for part in item.parts.values():
            add(part, item.scale)
        if item.source_spec:
            for part in item.source_spec.view.articulated_parts.values():
                add(part, item.scale)
    view = world.view
    if not view:
        return
    for part in view.articulated_parts.values():
        add(part)
    for name in (set(view.parts) | set(view.textures)) - {"floor"}:
        if "." in name:
            continue
        part = robot_surface(view, name)
        if name == "body" and world.shape.legs:
            if part.get("texture"):
                register("uv_chassis", part, "cube", world.shape.physics.chassis_size)
        else:
            add(part)
    for index, leg in enumerate(world.shape.legs):
        for role in ("hip", "thigh", "palm", "left", "right"):
            part = robot_surface(view, f"{leg.id}.{role}")
            if not part.get("texture"):
                continue
            name = f"{role}{index}"
            geom = body.find(f".//geom[@name='{name}']")
            if geom is not None:
                ends = list(map(float, geom.get("fromto").split()))
                diameter = 2 * float(geom.get("size"))
                register("uv_" + name, part, "capsule", (diameter, math.dist(ends[:3], ends[3:]), diameter))


def _biped_primary(world, base, actuators):
    """Add the articulated biped below the free base body.

    The visual model is separate data in ``[view.articulated_parts]``; these
    geoms are the collision/inertial fixture and stay in the hidden group 3.
    Lengths are already scaled by the world instance; masses, servo gains and
    torques are unit-scale fixture values scaled here so the same SCSCL
    command sequence has the same normalized dynamics at every instance scale.
    """
    from .world_spec import WorldSpecError

    shape = world.shape
    p = shape.physics
    cfg = p.biped
    S = world.scale
    if len(shape.legs) != 2:
        raise WorldSpecError("mujoco biped requires exactly two legs")
    stand = p.stand_height
    thigh, shin = cfg["thigh"], cfg["shin"]
    ankle_h = cfg["ankle_height"]
    hip_height = cfg["hip_height"]
    hip_local_y = hip_height - stand
    foot_w, foot_len = cfg["foot_width"], cfg["foot_length"]
    foot_h, fz = cfg["foot_height"], cfg["foot_forward"]
    hip_x = abs(shape.legs[0].hip_x)
    if hip_x <= 0 or thigh <= 0 or shin <= 0 or ankle_h <= 0:
        raise WorldSpecError("mujoco biped requires positive hip/thigh/shin geometry")
    mm = S ** 3
    g = S ** 4
    gd = S ** 4.5
    ga = S ** 5
    kp_l = cfg["kp"] * g
    kv_l = cfg["kv"] * gd
    tq_l = cfg["torque"] * g
    kp_w = kp_l * 0.7
    tq_w = tq_l * 0.6
    m_base = cfg["pelvis_mass"] * mm
    m_torso = cfg["torso_mass"] * mm
    m_head = cfg["head_mass"] * mm
    m_spear = cfg["spear_mass"] * mm
    m_thigh = cfg["thigh_mass"] * mm
    m_shin = cfg["shin_mass"] * mm
    m_foot = cfg["foot_mass"] * mm
    m_yaw = (0.02 / 0.35) * m_thigh
    m_hipball = (0.04 / 0.35) * m_thigh
    m_ankleball = (0.03 / 0.22) * m_shin
    m_spine = 0.04 * mm
    r_thigh = 0.045 * S
    r_shin = 0.037 * S
    sr = f"{0.001 * math.sqrt(S):.6f} 1"
    si = "0.9 0.95 0.001"
    fric = max(float(world.friction), 4.0)
    torsion = cfg["foot_torsion"]
    coll = {"contype": "2", "conaffinity": "1", "group": "3",
            "solref": sr, "solimp": si}

    def add_geom(node, **attrs):
        return ET.SubElement(node, "geom", **{**coll, **attrs})

    add_geom(base, name="pelvis", type="box", pos=f"0 {0.03 * S:.6f} 0",
             size=f"{0.12 * S:.6f} {0.09 * S:.6f} {0.08 * S:.6f}",
             mass=f"{m_base:.8g}")
    torso = ET.SubElement(base, "body", name="torso", pos=f"0 {0.10 * S:.6f} 0")
    ET.SubElement(torso, "joint", name="waist_pitch", type="hinge", axis="1 0 0",
                  range="-0.6 0.6", damping=f"{0.12 * gd:.8g}", armature=f"{0.01 * ga:.8g}")
    add_geom(torso, name="spine", type="sphere", pos="0 0 0",
             size=f"{0.04 * S:.6f}", mass=f"{m_spine:.8g}")
    torso_roll = ET.SubElement(torso, "body", name="torso_roll", pos="0 0 0")
    ET.SubElement(torso_roll, "joint", name="waist_roll", type="hinge", axis="0 0 1",
                  range="-0.6 0.6", damping=f"{0.12 * gd:.8g}", armature=f"{0.01 * ga:.8g}")
    add_geom(torso_roll, name="torso_geom", type="box",
             pos=f"0 {0.14 * S:.6f} 0",
             size=f"{0.15 * S:.6f} {0.13 * S:.6f} {0.09 * S:.6f}",
             mass=f"{m_torso:.8g}")
    add_geom(torso_roll, name="head_geom", type="sphere",
             pos=f"0 {0.34 * S:.6f} 0", size=f"{0.10 * S:.6f}",
             mass=f"{m_head:.8g}")
    add_geom(torso_roll, name="spear_geom", type="box",
             pos=f"{0.17 * S:.6f} {0.18 * S:.6f} {0.05 * S:.6f}",
             size=f"{0.02 * S:.6f} {0.5 * S:.6f} {0.02 * S:.6f}",
             mass=f"{m_spear:.8g}", contype="0", conaffinity="0")

    def leg(name, sx):
        yaw = ET.SubElement(base, "body", name=f"{name}_hip_yaw",
                            pos=f"{sx * hip_x:.6f} {hip_local_y:.6f} 0")
        ET.SubElement(yaw, "joint", name=f"{name}_hip_yaw", type="hinge", axis="0 1 0",
                      range="-0.6 0.6", damping=f"{0.08 * gd:.8g}",
                      armature=f"{0.004 * ga:.8g}")
        add_geom(yaw, name=f"{name}_yawball", type="sphere", pos="0 0 0",
                 size=f"{r_thigh * 0.5:.6f}", mass=f"{m_yaw:.8g}")
        roll = ET.SubElement(yaw, "body", name=f"{name}_hip_roll", pos="0 0 0")
        ET.SubElement(roll, "joint", name=f"{name}_hip_roll", type="hinge", axis="0 0 1",
                      range="-0.5 0.5", damping=f"{0.08 * gd:.8g}",
                      armature=f"{0.004 * ga:.8g}")
        add_geom(roll, name=f"{name}_hipball", type="sphere", pos="0 0 0",
                 size=f"{r_thigh * 0.8:.6f}", mass=f"{m_hipball:.8g}")
        hip = ET.SubElement(roll, "body", name=f"{name}_hip", pos="0 0 0")
        ET.SubElement(hip, "joint", name=f"{name}_hip", type="hinge", axis="1 0 0",
                      range="-1.3 1.0", damping=f"{0.08 * gd:.8g}",
                      armature=f"{0.004 * ga:.8g}")
        add_geom(hip, name=f"{name}_thigh", type="capsule",
                 fromto=f"0 0 0 0 {-thigh:.6f} 0", size=f"{r_thigh:.6f}",
                 mass=f"{m_thigh:.8g}")
        knee = ET.SubElement(hip, "body", name=f"{name}_knee", pos=f"0 {-thigh:.6f} 0")
        ET.SubElement(knee, "joint", name=f"{name}_knee", type="hinge", axis="1 0 0",
                      range="-0.1 2.2", damping=f"{0.08 * gd:.8g}",
                      armature=f"{0.004 * ga:.8g}")
        add_geom(knee, name=f"{name}_shin", type="capsule",
                 fromto=f"0 0 0 0 {-shin:.6f} 0", size=f"{r_shin:.6f}",
                 mass=f"{m_shin:.8g}")
        ankle = ET.SubElement(knee, "body", name=f"{name}_ankle", pos=f"0 {-shin:.6f} 0")
        ET.SubElement(ankle, "joint", name=f"{name}_ankle", type="hinge", axis="1 0 0",
                      range="-0.8 0.8", damping=f"{0.05 * gd:.8g}",
                      armature=f"{0.003 * ga:.8g}")
        add_geom(ankle, name=f"{name}_ankle_ball", type="sphere", pos="0 0 0",
                 size=f"{r_shin * 0.8:.6f}", mass=f"{m_ankleball:.8g}")
        ankle_roll = ET.SubElement(ankle, "body", name=f"{name}_ankle_roll", pos="0 0 0")
        ET.SubElement(ankle_roll, "joint", name=f"{name}_ankle_roll", type="hinge",
                      axis="0 0 1", range="-0.6 0.6", damping=f"{0.03 * gd:.8g}",
                      armature=f"{0.001 * ga:.8g}")
        add_geom(ankle_roll, name=f"{name}_foot", type="box",
                 pos=f"0 {-(ankle_h - foot_h / 2):.6f} {fz:.6f}",
                 size=f"{foot_w / 2:.6f} {foot_h / 2:.6f} {foot_len / 2:.6f}",
                 mass=f"{m_foot:.8g}", condim="4",
                 friction=_vec(fric, torsion, 0.1))
        ET.SubElement(ankle_roll, "site", name=f"foot_{name}", pos="0 0 0", size="0.005")

    leg("L", 1.0)
    leg("R", -1.0)

    def pos_act(name, joint, kp, kv, torque):
        ET.SubElement(actuators, "position", name=name, joint=joint,
                      kp=f"{kp:.8g}", kv=f"{kv:.8g}",
                      forcelimited="true", forcerange=_vec(-torque, torque))

    pos_act("a_waist_pitch", "waist_pitch", kp_w, kv_l, tq_w)
    pos_act("a_waist_roll", "waist_roll", kp_w, kv_l, tq_w)
    for name in ("L", "R"):
        pos_act(f"a_{name}_hip_yaw", f"{name}_hip_yaw", kp_l * 0.5, kv_l, tq_l * 0.4)
        pos_act(f"a_{name}_hip_roll", f"{name}_hip_roll", kp_l, kv_l, tq_l)
        pos_act(f"a_{name}_hip", f"{name}_hip", kp_l, kv_l, tq_l)
        pos_act(f"a_{name}_knee", f"{name}_knee", kp_l, kv_l, tq_l)
        pos_act(f"a_{name}_ankle", f"{name}_ankle", kp_l * 0.8, kv_l, tq_l * 0.7)
        pos_act(f"a_{name}_ankle_roll", f"{name}_ankle_roll", kp_l * 0.6, kv_l, tq_l * 0.5)


def _model(world):
    p = world.shape.physics
    root = ET.Element("mujoco")
    ET.SubElement(root, "compiler", angle="radian", eulerseq="ZXY")
    option_attrs = {"gravity": _vec(0, -world.gravity, 0), "integrator": "implicitfast"}
    if p.biped is not None:
        option_attrs["iterations"] = "80"
    ET.SubElement(root, "option", **option_attrs)
    assets = ET.SubElement(root, "asset")
    sky = "0.93 0.94 0.95"
    if world.view and world.view.background_color:
        from .sim import palette_rgb
        sky = _vec(*(c / 255 for c in palette_rgb(world.view.background_color)))
    ET.SubElement(assets, "texture", type="skybox", builtin="flat", width="64", height="64",
                  rgb1=sky, rgb2=sky)
    floor = world.view.parts.get("floor", {}) if world.view else {}
    tile = ET.SubElement(assets, "material", name="tile", rgba="1 1 1 1", specular="0")
    if floor.get("texture"):
        repeat = 1 / floor.get("tile_size", 1.0)
        tile.attrib.update(texture=texture_material(floor["texture"]), texuniform="true",
                           texrepeat=_vec(repeat, repeat))
    files, pixels = {}, {}
    for path in _texture_paths(world):
        name = texture_material(path)
        # Normalise validated PNG/JPEG input to RGB PNG for MuJoCo.
        from io import BytesIO
        from PIL import Image

        with Image.open(path, formats=["PNG", "JPEG"]) as image:
            pixels[path] = image.size
            buffer = BytesIO()
            image.convert("RGB").save(buffer, format="PNG")
        filename = name + ".png"
        files[filename] = buffer.getvalue()
        ET.SubElement(assets, "texture", name=name, type="2d", file=filename)
        ET.SubElement(assets, "material", name=name, texture=name, rgba="1 1 1 1")
    bodies = ET.SubElement(root, "worldbody")
    # Always declare the key light; the offscreen camera activates it on its
    # own model copy so every world gets contact shadows even without thunder.
    ET.SubElement(bodies, "light", name="sun", directional="true", pos="-3 9 4",
                  dir="0.287 -0.866 -0.410", castshadow="false",
                  diffuse="0 0 0", ambient="0 0 0", specular="0 0 0")
    if world.weather.thunder_mean_s:
        ET.SubElement(bodies, "light", name="lightning", directional="true", pos="-3 9 4",
                      dir="0.287 -0.866 -0.410", castshadow="false",
                      diffuse="0 0 0", ambient="0 0 0", specular="0 0 0")
    # Collision bits: floor 1, articulated robot 2, passive rigid bodies 4.
    if p.biped is not None:
        cfg = p.biped
        biped_sr = f"{0.001 * math.sqrt(world.scale):.6f} 1"
        ET.SubElement(bodies, "geom", type="plane", material="tile", size="0 0 0.1",
                      zaxis="0 1 0", contype="1", conaffinity="0", solref=biped_sr,
                      solimp="0.9 0.95 0.001",
                      friction=_vec(max(float(world.friction), 4.0),
                                    cfg["foot_torsion"], 0.1))
        base = ET.SubElement(bodies, "body", name="base", pos=_vec(world.x, world.y, world.z),
                             euler=_vec(world.roll, world.pitch, -world.yaw))
        ET.SubElement(base, "freejoint")
        actuators = ET.SubElement(root, "actuator")
        _biped_primary(world, base, actuators)
        instances = {}
        for i, item in enumerate(world.instances):
            spec = item.rigid_body
            if spec is None:
                continue
            name = f"instance{i}"
            node = ET.SubElement(bodies, "body", name=name, pos=_vec(*item.position),
                                 axisangle=_vec(0, 1, 0, math.radians(item.yaw_deg)))
            if spec["motion"] == "dynamic":
                ET.SubElement(node, "freejoint")
            _collider(node, spec, scale=item.scale)
            instances[item.id] = name
        proxies = _add_structured_proxies(world, bodies)
        if pixels:
            _visual_meshes(world, assets, base, pixels)
        axes_list = [world.shape.joint_by_id(joint_id)
                     for leg in world.shape.legs for joint_id in leg.joints]
        return ET.tostring(root, encoding="unicode"), axes_list, instances, files, proxies
    ET.SubElement(bodies, "geom", type="plane", material="tile", size="0 0 0.1", zaxis="0 1 0",
                  contype="1", conaffinity="0", solref="0.008 1",
                  friction=_vec(world.friction, 0.005, 0.0001))
    body = ET.SubElement(bodies, "body", name="base", pos=_vec(world.x, world.y, world.z),
                         euler=_vec(world.roll, world.pitch, -world.yaw))
    if not p.rigid_body or p.rigid_body["motion"] == "dynamic":
        ET.SubElement(body, "freejoint")
    collision = {"contype": "2", "conaffinity": "1", "solref": "0.008 1",
                 "friction": _vec(world.friction, 0.005, 0.0001)}
    if p.rigid_body:
        _collider(body, p.rigid_body)
    else:
        ET.SubElement(body, "geom", type="box", size=_vec(*(v / 2 for v in p.chassis_size)),
                      mass=str(p.chassis_mass), **collision)
    actuators = ET.SubElement(root, "actuator")
    axes = {}
    claw = p.claw
    claw_sections = ((ET.SubElement(root, "tendon"), ET.SubElement(root, "equality"))
                     if claw else None)
    splay = math.radians(p.splay)
    radius = p.thigh_radius
    drop = p.stand_height - p.limb * math.cos(splay) - radius
    if world.shape.legs and (min(p.limb, p.hip_arm) <= 0 or drop < 0 or p.stand_height <= p.chassis_size[1] / 2):
        raise WorldSpecError("mujoco: invalid leg lengths or stand_height for spider geometry")

    def hinge(node, joint_id, axis):
        joint = world.shape.joint_by_id(joint_id)
        if joint.index in axes:
            raise WorldSpecError("mujoco: shared leg joints are unsupported")
        axes[joint.index] = joint
        name = f"axis{joint.index}"
        lower, upper = joint.limits or (0.0, 180.0)
        limits = [math.radians(v - joint.offset - joint.neutral) for v in (lower, upper)]
        ET.SubElement(node, "joint", name=name, type="hinge", axis=axis, limited="true",
                      range=_vec(*limits), armature="0.002", damping="0.025")
        ET.SubElement(actuators, "position", joint=name, kp=str(p.servo_kp), kv=str(p.servo_kv),
                      ctrllimited="true", ctrlrange=_vec(*limits), forcelimited="true",
                      forcerange=_vec(-p.max_torque, p.max_torque))

    for number, leg in enumerate(world.shape.legs):
        beta = math.radians(leg.yaw)
        x, z = math.cos(beta), -math.sin(beta)
        hip = ET.SubElement(body, "body", pos=_vec(leg.hip_x, 0, leg.hip_z))
        # Match the scene's physical servo delta around the vertical shaft.
        # The solver receives logical angles (driver reversal already undone),
        # so reversed mounts need the opposite axis, not a second target flip.
        hip_joint = world.shape.joint_by_id(leg.joints[0])
        hinge(hip, leg.joints[0], "0 -1 0" if hip_joint.mirror else "0 1 0")
        end = _vec(p.hip_arm * x, -drop, p.hip_arm * z)
        ET.SubElement(hip, "geom", name=f"hip{number}", type="capsule", size=str(p.hip_radius), fromto="0 0 0 " + end,
                      mass=str(p.hip_mass), **collision)
        thigh = ET.SubElement(hip, "body", pos=end)
        hinge(thigh, leg.joints[1], _vec(-z, 0, x))
        reach = p.limb * math.sin(splay)
        tip = _vec(reach * x, -p.limb * math.cos(splay), reach * z)
        ET.SubElement(thigh, "geom", name=f"thigh{number}", type="capsule", size=str(radius), fromto="0 0 0 " + tip,
                      mass=str(p.thigh_mass), **collision)
        ET.SubElement(thigh, "site", name=f"foot{number}", pos=tip, size="0.001")
        if claw_sections is not None:
            joint = world.shape.joint_by_id(leg.joints[2])
            if joint.index in axes or joint.role != "claw":
                raise WorldSpecError("mujoco: a physical claw requires a unique claw joint per leg")
            axes[joint.index] = joint
            _add_claw(thigh, number, tip, beta, joint, claw, actuators, *claw_sections)
    # Append after the primary tree so its joint addresses remain unchanged.
    instances = {}
    for i, item in enumerate(world.instances):
        spec = item.rigid_body
        if spec is None:
            continue  # visual-only models have no inferred collision geometry
        name = f"instance{i}"
        node = ET.SubElement(bodies, "body", name=name, pos=_vec(*item.position),
                             axisangle=_vec(0, 1, 0, math.radians(item.yaw_deg)))
        if spec["motion"] == "dynamic":
            ET.SubElement(node, "freejoint")
        _collider(node, spec, scale=item.scale)
        instances[item.id] = name
    proxies = _add_structured_proxies(world, bodies)
    if pixels:
        _visual_meshes(world, assets, body, pixels)
    return ET.tostring(root, encoding="unicode"), list(axes.values()), instances, files, proxies


class MujocoBackend:
    def __init__(self, world):
        try:
            import mujoco as mj
        except (ImportError, OSError) as exc:
            raise WorldSpecError("MuJoCo unavailable; install pymybot[mujoco]") from exc
        self.mj = mj
        try:
            xml, self.axes, instances, files, proxies = _model(world)
            self.model = mj.MjModel.from_xml_string(xml, files)
            self.data = mj.MjData(self.model)
        except (ValueError, OSError) as exc:
            raise WorldSpecError(f"mujoco model: {exc}") from exc
        self.instances = {key: self.model.body(name).id for key, name in instances.items()}
        self.instance_names = {body: name for name, body in self.instances.items()}
        self.proxy_links = {}
        self.proxy_specs = {}
        proxy_bodies = set()
        for meta in proxies:
            links = []
            for name in meta["names"]:
                body = int(self.model.body(name).id)
                proxy_bodies.add(body)
                links.append(int(self.model.body_mocapid[body]))
            self.proxy_links[meta["instance"]] = links
            self.proxy_specs[meta["instance"]] = (meta["shape"], meta["scale"])
        self.proxy_bodies = proxy_bodies
        instance_bodies = set(int(body) for body in self.instances.values())
        self.primary_geoms = {i for i, body in enumerate(self.model.geom_bodyid)
                              if body and int(body) not in instance_bodies
                              and int(body) not in proxy_bodies}
        self.biped = world.shape.physics.biped is not None
        if self.biped:
            self._init_biped(world)
            return
        roles = ("hip", "thigh")
        if world.shape.physics.claw:
            roles += ("palm", "left", "right")
        self.links = [(leg.id, role, self.model.geom(f"{role}{i}").id)
                      for i, leg in enumerate(world.shape.legs) for role in roles]
        self.free = bool(self.model.body_jntnum[1])
        d = self.data
        if self.free:
            d.qvel[:3] = world.vx, world.vy, world.vz
        # One servo channel can drive two physical joints. Never assume qpos
        # order follows the actuator or SQL declaration order.
        claws = {world.shape.joint_index(leg.joints[2]): i for i, leg in enumerate(world.shape.legs)
                 if world.shape.physics.claw}
        self.claws = {world.shape.legs[claws[j.index]].id: (k, claws[j.index])
                      for k, j in enumerate(self.axes) if j.index in claws}
        self.zeros = []
        for k, joint in enumerate(self.axes):
            value = world.joints[joint.index]
            raw = 180 - value if joint.mirror else value
            zero = joint.offset + (0 if joint.index in claws else joint.neutral)
            self.zeros.append(zero)
            low, high = self.model.actuator_ctrlrange[k]
            d.ctrl[k] = min(high, max(low, math.radians(raw - zero)))
            if joint.index in claws:
                for side in ("left", "right"):
                    d.joint(f"{side}{claws[joint.index]}").qpos[0] = d.ctrl[k] / 2
            else:
                d.joint(f"axis{joint.index}").qpos[0] = d.ctrl[k]
        self.dynamic_indices = {joint.index for joint in self.axes}
        self.hz = max(500.0, world.shape.physics.substep_hz)
        mj.mj_forward(self.model, d)
        if self.free:
            d.qvel[3:6] = -world.yaw_rate * d.xmat[1, 3:6]
        self._publish(world)

    def _init_biped(self, world):
        m, d = self.model, self.data
        p = world.shape.physics
        cfg = p.biped
        scale = float(world.scale or 1.0)
        self.claws = {}
        self.free = True
        d.qvel[:3] = world.vx, world.vy, world.vz
        self.hz = max(500.0, p.substep_hz,
                      1000.0 / math.sqrt(max(scale, 1e-6)))
        # Physical joint name per simulated leg servo.  L/R are authored around
        # the two legs in spec order; the structure/world binding maps them to
        # the SCSCL channels through the shape's joint ids.
        self.biped_legs = {}
        self.biped_specs = {}
        self.biped_actuators = {}
        self.links = []
        legs = world.shape.legs
        if len(legs) != 2:
            raise WorldSpecError("mujoco biped requires exactly two legs")
        for side, leg in (("L", legs[0]), ("R", legs[1])):
            self.biped_legs[side] = leg
            for role, joint_id in zip(("hip", "knee", "ankle"), leg.joints):
                spec = world.shape.joint_by_id(joint_id)
                name = f"{side}_{role}"
                self.biped_specs[name] = spec
                act_name = f"a_{name}"
                try:
                    act = m.actuator(act_name).id
                    adr = int(m.jnt_qposadr[m.joint(name).id])
                except Exception as exc:  # pragma: no cover - invalid generated model
                    raise WorldSpecError(f"mujoco biped joint {name!r} missing") from exc
                kp = float(m.actuator_gainprm[act, 0])
                kv = -float(m.actuator_biasprm[act, 2])
                self.biped_actuators[name] = {
                    "act": act, "qpos": adr, "zero": spec.offset + spec.neutral,
                    "mirror": spec.mirror, "ratio": (kv / kp) if kp > 1e-12 else 0.0,
                }
            self.links.extend([
                (leg.id, "thigh", m.geom(f"{side}_thigh").id),
                (leg.id, "shin", m.geom(f"{side}_shin").id),
            ])
        self.biped_internal = {}
        for joint_id, phys in (("waist_roll", "waist_roll"), ("waist_pitch", "waist_pitch")):
            try:
                spec = world.shape.joint_by_id(joint_id)
            except KeyError:
                spec = None
            try:
                act = m.actuator(f"a_{phys}").id
                adr = int(m.jnt_qposadr[m.joint(phys).id])
            except Exception as exc:  # pragma: no cover
                raise WorldSpecError(f"mujoco biped waist joint {phys!r} missing") from exc
            self.biped_internal[joint_id] = {
                "spec": spec, "act": act, "qpos": adr,
                "zero": (spec.offset + spec.neutral) if spec is not None else 0.0,
                "mirror": spec.mirror if spec is not None else False,
            }
        for side in ("L", "R"):
            for part in ("hip_yaw", "hip_roll", "ankle_roll"):
                name = f"{side}_{part}"
                act = m.actuator(f"a_{name}").id
                kp = float(m.actuator_gainprm[act, 0])
                kv = -float(m.actuator_biasprm[act, 2])
                self.biped_actuators[name] = {
                    "act": act, "qpos": int(m.jnt_qposadr[m.joint(name).id]),
                    "zero": 0.0, "mirror": False,
                    "kp": kp, "kv": kv,
                    "ratio": (kv / kp) if kp > 1e-12 else 0.0,
                }
        self.zeros = []
        # Reference targets: SCSCL values are degrees; convert to physical
        # joint deltas in radians, exactly as the original spider backend does.
        self.biped_ref = {}
        self.biped_ref_vel = {}
        self.biped_ramp = {}
        self.biped_last_raw = {}
        for name, spec in self.biped_specs.items():
            value = world.targets[spec.index] if spec.index < len(world.targets) else spec.neutral
            raw = 180.0 - value if spec.mirror else value
            target = math.radians(raw - (spec.offset + spec.neutral))
            self.biped_ref[name] = target
            self.biped_ref_vel[name] = 0.0
            self.biped_last_raw[name] = target
            info = self.biped_actuators[name]
            d.qpos[info["qpos"]] = target
            d.ctrl[info["act"]] = target
        for name, info in self.biped_actuators.items():
            if name not in self.biped_specs:
                d.ctrl[info["act"]] = 0.0
        d.ctrl[self.biped_internal["waist_roll"]["act"]] = 0.0
        d.ctrl[self.biped_internal["waist_pitch"]["act"]] = 0.0
        self.biped_cfg = cfg
        self.biped_row_period = float(cfg["row_period"])
        self.dynamic_indices = {spec.index for spec in self.biped_specs.values()}
        self.dynamic_indices.update(
            info["spec"].index for info in self.biped_internal.values() if info["spec"] is not None)
        self.biped_time = 0.0
        self.biped_last_change = None
        self.biped_had_change = False
        mj = self.mj
        mj.mj_forward(m, d)
        if self.free:
            d.qvel[3:6] = -world.yaw_rate * d.xmat[1, 3:6]
            mj.mj_forward(m, d)
        r = d.xmat[1].reshape(3, 3)
        self.biped_yaw0 = math.atan2(float(r[0, 2]), float(r[2, 2]))
        self.biped_prev_yaw = self.biped_yaw0
        self.biped_yaw_int = 0.0
        self.biped_origin = d.xpos[1].copy()
        self.biped_prev_lateral = 0.0
        # Turning state: steering rotates the pelvis over planted feet through
        # the internal hip-yaw joints; the following knee lifts re-place each
        # unloaded foot, so the final heading keeps its feet aligned.
        self.biped_yaw_target = self.biped_yaw0
        self.biped_turn_steering = False
        self.biped_turn_realign = False
        self.biped_turn_comp = False
        self.biped_turn_air = {"L": False, "R": False}
        self.biped_turn_done = {"L": False, "R": False}
        self.biped_turn_hold = {"L": 0.0, "R": 0.0}
        self.biped_turn_base = self.biped_yaw0
        self.biped_turn_int = 0.0
        self.biped_foot_geoms = {side: m.geom(f"{side}_foot").id for side in ("L", "R")}
        # Spear-attack gesture: the script's bilateral knee crouch triggers a
        # short visual strike through the internal attack joints and a small
        # physical waist-pitch lean. Both remain neutral until that cue.
        self.biped_attack_joints = {}
        for joint_id in ("attack_yaw", "attack_pitch", "attack_stance", "attack_side"):
            try:
                spec = world.shape.joint_by_id(joint_id)
            except KeyError:
                spec = None
            if spec is None:
                continue
            self.biped_attack_joints[joint_id] = spec
            self.dynamic_indices.add(spec.index)
            while len(world.joints) <= spec.index:
                world.joints.append(spec.neutral)
            while len(world.targets) <= spec.index:
                world.targets.append(spec.neutral)
            world.joints[spec.index] = spec.neutral
        self.biped_attack_values = {
            "attack_yaw": 0.0, "attack_pitch": 0.0,
            "attack_stance": 0.0, "attack_side": 0.0,
        }
        self.biped_attack_crouch = False
        self.biped_attack_elapsed = None
        self.biped_waist_pitch_target = 0.0
        self._publish(world)

    def robot_geometry(self):
        """World-space collision geometry, not the joints' local pivot frames.

        MJCF fromto points local +Z toward the first (proximal) endpoint.
        The distal cap centre is therefore at -half_length on the same axis.
        """
        d, model = self.data, self.model
        links = []
        quat = d.xquat[1].copy()
        for leg, role, geom in self.links:
            self.mj.mju_mat2Quat(quat, d.geom_xmat[geom])
            radius, half = model.geom_size[geom, :2]
            links.append({"leg": leg, "role": role, "position": d.geom_xpos[geom].tolist(),
                          "quat": quat.tolist(), "radius": float(radius), "halfLength": float(half)})
        box = model.body_geomadr[1]
        return {"position": d.geom_xpos[box].tolist(), "quat": d.xquat[1].tolist(),
                "size": (2 * model.geom_size[box]).tolist(), "links": links,
                "physicalClaws": bool(self.claws)}

    def claw_state(self):
        """Report measured aperture and contact, not a claim of a successful grasp."""
        d = self.data
        touching = {}
        for contact in d.contact:
            if contact.efc_address < 0:
                continue
            a, b = contact.geom
            for geom, peer in ((a, b), (b, a)):
                names = touching.setdefault(geom, set())
                name = self.instance_names.get(self.model.geom_bodyid[peer])
                if name is not None:
                    names.add(name)
        result = {}
        for leg, (k, i) in self.claws.items():
            left, right = (self.model.geom(f"{side}{i}").id for side in ("left", "right"))
            radius, half = self.model.geom_size[left, :2]
            tips = [d.geom_xpos[g] - half * d.geom_xmat[g][2::3] for g in (left, right)]
            result[leg] = {"opening_deg": math.degrees(d.actuator_length[k]),
                           "gap_m": max(0.0, float(math.dist(*tips) - 2 * radius)),
                           "torque_nm": float(d.actuator_force[k]),
                           "left_contact": left in touching, "right_contact": right in touching,
                           "shared_instances": sorted(touching.get(left, set()) & touching.get(right, set()))}
        return result

    def instance_poses(self):
        return {key: {"position": self.data.xpos[i].tolist(), "quat": self.data.xquat[i].tolist()}
                for key, i in self.instances.items()}

    def _update_proxies(self, world):
        """Keep structured-instance collision mirrors aligned with child worlds."""
        if not self.proxy_links:
            return
        for ident, links in self.proxy_links.items():
            child = world.instance_worlds.get(ident)
            if child is None:
                continue
            shape, scale = self.proxy_specs[ident]
            pose = (child.x, child.y, child.z, child.yaw, child.roll, child.pitch)
            transforms = _proxy_transforms(shape, child.joints, pose, scale)
            if len(transforms) != len(links):
                continue
            for mocapid, (pos, quat) in zip(links, transforms):
                self.data.mocap_pos[mocapid] = list(pos)
                self.data.mocap_quat[mocapid] = list(quat)

    def _step_biped(self, world, dt):
        p = world.shape.physics
        cfg = p.biped
        scale = float(world.scale or 1.0)
        target_span = 0.001 * math.sqrt(max(scale, 1e-6))
        count = max(1, math.ceil(dt / target_span))
        span = dt / count
        m, d = self.model, self.data
        self._update_proxies(world)
        m.opt.timestep = span
        names = ("L_hip", "L_knee", "L_ankle", "R_hip", "R_knee", "R_ankle")
        row_period = self.biped_row_period
        g = scale ** 4
        for _ in range(count):
            raw_ref = {}
            any_change = False
            for name in names:
                spec = self.biped_specs[name]
                value = (world.targets[spec.index] if spec.index < len(world.targets)
                         else spec.neutral)
                raw = 180.0 - value if spec.mirror else value
                target = math.radians(raw - (spec.offset + spec.neutral))
                raw_ref[name] = target
                if abs(target - self.biped_last_raw[name]) > 1e-12:
                    quiet = (self.biped_time - self.biped_last_change
                             if self.biped_last_change is not None else None)
                    if self.biped_had_change and quiet is not None and 0.02 <= quiet <= 0.25:
                        duration = quiet
                    else:
                        duration = row_period
                    self.biped_ramp[name] = (
                        self.biped_ref[name], target, self.biped_time, max(duration, span))
                    self.biped_last_raw[name] = target
                    any_change = True
            if any_change:
                self.biped_last_change = self.biped_time
                self.biped_had_change = True
            for name in names:
                ramp = self.biped_ramp.get(name)
                if ramp is None:
                    continue
                start_value, end_value, start_time, duration = ramp
                u = (self.biped_time - start_time) / duration
                if u >= 1.0:
                    self.biped_ref[name] = end_value
                    self.biped_ref_vel[name] = 0.0
                    del self.biped_ramp[name]
                else:
                    u = max(0.0, u)
                    self.biped_ref[name] = start_value + (end_value - start_value) * u
                    self.biped_ref_vel[name] = (end_value - start_value) / duration
            # Spear attack: both knees bending together (the attack script's
            # lunge/crouch) starts a short visual strike timeline. Walking and
            # turning alternate knee lifts, so their minimum knee stays near 0.
            crouch = min(raw_ref["L_knee"], raw_ref["R_knee"]) > 0.08
            if crouch and not self.biped_attack_crouch:
                self.biped_attack_elapsed = 0.0
            elif self.biped_attack_elapsed is not None:
                if not crouch:
                    self.biped_attack_elapsed = None
                else:
                    self.biped_attack_elapsed += span
                    if self.biped_attack_elapsed >= self._BIPED_ATTACK_KEYS[-1][0]:
                        self.biped_attack_elapsed = None
            self.biped_attack_crouch = crouch
            if self.biped_attack_elapsed is None:
                attack_yaw, attack_pitch, attack_stance, attack_side, waist_lean = (
                    0.0, 0.0, 0.0, 0.0, 0.0)
            else:
                attack_yaw, attack_pitch, attack_stance, attack_side, waist_lean = (
                    self._biped_attack_pose(self.biped_attack_elapsed))
            self.biped_attack_values["attack_yaw"] = attack_yaw
            self.biped_attack_values["attack_pitch"] = attack_pitch
            self.biped_attack_values["attack_stance"] = attack_stance
            self.biped_attack_values["attack_side"] = attack_side
            self.biped_waist_pitch_target = waist_lean
            # Turning command: a turn script holds a common-mode hip offset
            # (both hips the same way, ankles compensating) above the deadband.
            # The command is a small yaw request: while it is present the
            # physical legs stay neutral (compensated below) and the internal
            # hip-yaw joints rotate the body. Walking's alternating stride has
            # common-mode hip below the deadband, so it never steers.
            raw_common = 0.5 * (raw_ref["L_hip"] + raw_ref["R_hip"])
            ref_common = 0.5 * (self.biped_ref["L_hip"] + self.biped_ref["R_hip"])
            steer_deadband = float(cfg["turn_deadband"])
            steering = abs(raw_common) > steer_deadband
            phys_ref = dict(self.biped_ref)
            phys_vel = dict(self.biped_ref_vel)
            if steering or self.biped_turn_comp:
                phys_ref["L_hip"] -= ref_common
                phys_ref["R_hip"] -= ref_common
                phys_ref["L_ankle"] += ref_common
                phys_ref["R_ankle"] += ref_common
                ref_vel_common = 0.5 * (
                    self.biped_ref_vel["L_hip"] + self.biped_ref_vel["R_hip"])
                phys_vel["L_hip"] -= ref_vel_common
                phys_vel["R_hip"] -= ref_vel_common
                phys_vel["L_ankle"] += ref_vel_common
                phys_vel["R_ankle"] += ref_vel_common
            kl = self.biped_ref["L_knee"]
            kr = self.biped_ref["R_knee"]
            if steering:
                if not self.biped_turn_steering:
                    self.biped_turn_base = self.biped_yaw_target
                excess = raw_common - math.copysign(steer_deadband, raw_common)
                # Positive raw bias turns the world yaw positive (left); the
                # internal yaw convention is the negation of world.yaw.
                self.biped_yaw_target = (
                    self.biped_turn_base - float(cfg["turn_gain"]) * excess)
                self.biped_turn_comp = True
                self.biped_turn_steering = True
                self.biped_turn_realign = False
                self.biped_turn_air = {"L": False, "R": False}
                self.biped_turn_done = {"L": False, "R": False}
            else:
                if self.biped_turn_steering:
                    self.biped_turn_steering = False
                    self.biped_turn_realign = True
                    self.biped_turn_air = {"L": False, "R": False}
                    self.biped_turn_done = {"L": False, "R": False}
                    for side in ("L", "R"):
                        self.biped_turn_hold[side] = float(
                            d.qpos[self.biped_actuators[f"{side}_hip_yaw"]["qpos"]])
                if (self.biped_turn_comp and abs(ref_common) < 1e-4
                        and not any(self.biped_ramp.get(n) for n in
                                    ("L_hip", "R_hip", "L_ankle", "R_ankle"))):
                    self.biped_turn_comp = False
            sway = float(cfg["waist_sway"]) * (phys_ref["L_hip"] - phys_ref["R_hip"])
            sway = max(-0.5, min(0.5, sway))
            r = d.xmat[1].reshape(3, 3)
            yaw = math.atan2(float(r[0, 2]), float(r[2, 2]))
            yaw_rate = (yaw - self.biped_prev_yaw) / span
            self.biped_prev_yaw = yaw
            hy_l = hy_r = 0.0
            if steering:
                yaw_err = math.remainder(yaw - self.biped_yaw_target, math.tau)
                hip_yaw = (float(cfg["turn_kp"]) * yaw_err
                           + float(cfg["turn_kd"]) * yaw_rate)
                hip_yaw = max(-0.4, min(0.4, hip_yaw))
                hy_l = hy_r = hip_yaw
            elif self.biped_turn_realign:
                # Feet re-placement: an unloaded swing foot unwinds its
                # internal hip-yaw angle with a small, torque-limited pull
                # while the planted leg holds the heading, so the body does
                # not spin back as the feet catch up.
                yaw_err = math.remainder(yaw - self.biped_yaw_target, math.tau)
                unwind_k = 12.0 * g
                unwind_d = 1.0 * g
                unwind_torque = float(cfg["turn_torque"]) * g
                stance_gain = float(cfg["turn_stance_gain"])
                for side, knee in (("L", kl), ("R", kr)):
                    info = self.biped_actuators[f"{side}_hip_yaw"]
                    if self.biped_turn_done[side]:
                        ctrl = 0.0
                    else:
                        q = float(d.qpos[info["qpos"]])
                        dof = int(m.jnt_dofadr[m.joint(f"{side}_hip_yaw").id])
                        qv = float(d.qvel[dof])
                        if knee > 0.20 and not self._biped_foot_touching(side):
                            self.biped_turn_air[side] = True
                        if self.biped_turn_air[side]:
                            force = max(-unwind_torque, min(
                                unwind_torque, -unwind_k * q - unwind_d * qv))
                            ctrl = q + (force + info["kv"] * qv) / info["kp"]
                            if knee <= 0.05 and abs(q) < 0.05:
                                self.biped_turn_done[side] = True
                        else:
                            ctrl = self.biped_turn_hold[side] + stance_gain * yaw_err
                    if side == "L":
                        hy_l = ctrl
                    else:
                        hy_r = ctrl
                if (self.biped_turn_done["L"] and self.biped_turn_done["R"]
                        and kl <= 0.20 and kr <= 0.20):
                    self.biped_turn_realign = False
                    # Latch the heading the feet actually reached so normal
                    # control holds it without twisting the legs.
                    self.biped_yaw_target = yaw
                    self.biped_yaw_int = 0.0
            else:
                yaw_err = math.remainder(yaw - self.biped_yaw_target, math.tau)
                self.biped_yaw_int = max(-2.0, min(2.0, self.biped_yaw_int + yaw_err * span))
                hip_yaw = (float(cfg["yaw_kp"]) * yaw_err
                           + float(cfg["yaw_kd"]) * yaw_rate
                           + float(cfg["yaw_ki"]) * self.biped_yaw_int)
                hip_yaw = max(-0.4, min(0.4, hip_yaw))
                hy_l = hy_r = hip_yaw
            # Lateral position hold: both legs abduct/adduct together and
            # the ankles counter-rotate so the soles stay flat.
            lat_kp = float(cfg.get("lateral_kp", 0.0))
            lat_kd = float(cfg.get("lateral_kd", 0.0))
            lat_target = 0.0
            if lat_kp or lat_kd:
                disp = d.xpos[1] - self.biped_origin
                c0, s0 = math.cos(self.biped_yaw0), math.sin(self.biped_yaw0)
                lateral = float(disp[0] * c0 - disp[2] * s0)
                lat_vel = (lateral - self.biped_prev_lateral) / span
                self.biped_prev_lateral = lateral
                leg_len = 0.78 * max(scale, 1e-6)
                lat_target = lat_kp * lateral / leg_len + lat_kd * lat_vel / leg_len
                lat_target = max(-0.25, min(0.25, lat_target))
            for name in names:
                info = self.biped_actuators[name]
                d.ctrl[info["act"]] = phys_ref[name] + info["ratio"] * phys_vel[name]
            for side, hy in (("L", hy_l), ("R", hy_r)):
                d.ctrl[self.biped_actuators[f"{side}_hip_roll"]["act"]] = lat_target
                d.ctrl[self.biped_actuators[f"{side}_ankle_roll"]["act"]] = -lat_target
                d.ctrl[self.biped_actuators[f"{side}_hip_yaw"]["act"]] = hy
            d.ctrl[self.biped_internal["waist_roll"]["act"]] = sway
            d.ctrl[self.biped_internal["waist_pitch"]["act"]] = self.biped_waist_pitch_target
            self.mj.mj_step(m, d)
            self.biped_time += span
        self.mj.mj_forward(m, d)
        self._publish(world)

    def _biped_foot_touching(self, side):
        """True while the named foot collider participates in any contact."""
        fid = self.biped_foot_geoms[side]
        for index in range(self.data.ncon):
            contact = self.data.contact[index]
            if contact.geom1 == fid or contact.geom2 == fid:
                return True
        return False

    _BIPED_ATTACK_KEYS = (
        # seconds, attack_pitch (deg, + tips the spear forward), attack_yaw
        # (deg, slight diagonal), attack_stance (deg, torso blades sideways),
        # attack_side (deg of 0.001 m lateral carrier slide), physical
        # waist_pitch lean (rad)
        (0.00, 0.0, 0.0, 0.0, 0.0, 0.0),
        (0.16, -20.0, 6.0, 70.0, 100.0, -0.06),
        (0.22, -22.0, 8.0, 70.0, 100.0, -0.07),
        (0.42, 84.0, -10.0, 70.0, 100.0, 0.20),
        (0.54, 88.0, -12.0, 70.0, 100.0, 0.22),
        (0.74, 0.0, 0.0, 70.0, 100.0, 0.0),
        (0.88, 0.0, 0.0, 0.0, 0.0, 0.0),
    )

    @classmethod
    def _biped_attack_pose(cls, t):
        keys = cls._BIPED_ATTACK_KEYS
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

    def step(self, world, dt):
        if not dt:
            return
        if self.biped:
            self._step_biped(world, dt)
            return
        count = max(1, math.ceil(dt * self.hz))
        span = dt / count
        self._update_proxies(world)
        self.model.opt.timestep = span
        d = self.data
        rates = [math.radians(world.joint_max_rate(joint.index) * span)
                 for joint in self.axes]
        hold = world._motion_hold if self.free else None
        for _ in range(count):
            if hold is not None:
                # A MotionSim velocity is a set-point: overwrite the free-shell
                # velocity each substep so friction cannot absorb it. MuJoCo
                # qvel[3:6] is rad/s about +Y; yaw_rate is rad/s too.
                d.qvel[:3] = hold[0], world.vy, hold[1]
                d.qvel[3:6] = -hold[2] * d.xmat[1, 3:6]
            for k, joint in enumerate(self.axes):
                value = world.targets[joint.index]
                raw = 180 - value if joint.mirror else value
                target = math.radians(raw - self.zeros[k])
                low, high = self.model.actuator_ctrlrange[k]
                delta = min(high, max(low, target)) - d.ctrl[k]
                rate = rates[k]
                d.ctrl[k] += max(-rate, min(rate, delta))
            self.mj.mj_step(self.model, d)
        # mj_step leaves derived transforms and contacts at the pre-integration pose.
        self.mj.mj_forward(self.model, d)
        self._publish(world)
        for i, value in enumerate(world.joints):
            if i not in self.dynamic_indices:
                limit = world.joint_max_rate(i) * dt
                world.joints[i] += max(-limit, min(limit, world.targets[i] - value))

    def _publish(self, world):
        d = self.data
        world.x, world.y, world.z = map(float, d.xpos[1])
        if self.free:
            world.vx, world.vy, world.vz = map(float, d.qvel[:3])
        r = d.xmat[1].reshape(3, 3)
        world.pitch = math.atan2(-r[1, 2], math.hypot(r[1, 0], r[1, 1]))
        world.roll = math.atan2(r[1, 0], r[1, 1])
        yaw = math.atan2(-r[0, 2], r[2, 2])
        world.yaw += math.remainder(yaw - world.yaw, math.tau)
        world.yaw_rate = -float(r[1] @ d.qvel[3:6]) if self.free else 0.0
        world.contact = any(c.geom1 in self.primary_geoms or c.geom2 in self.primary_geoms
                            for c in d.contact)
        if self.biped:
            for name, spec in self.biped_specs.items():
                info = self.biped_actuators[name]
                raw = math.degrees(float(d.qpos[info["qpos"]])) + info["zero"]
                world.joints[spec.index] = 180.0 - raw if spec.mirror else raw
            for info in self.biped_internal.values():
                spec = info["spec"]
                if spec is None:
                    continue
                raw = math.degrees(float(d.qpos[info["qpos"]])) + info["zero"]
                world.joints[spec.index] = 180.0 - raw if info["mirror"] else raw
            for name, value in self.biped_attack_values.items():
                spec = self.biped_attack_joints.get(name)
                if spec is not None:
                    world.joints[spec.index] = float(value)
            return
        for k, joint in enumerate(self.axes):
            raw = math.degrees(d.actuator_length[k]) + self.zeros[k]
            world.joints[joint.index] = 180 - raw if joint.mirror else raw

    def foot(self, index):
        d = self.data
        if self.biped:
            side = "L" if index == 0 else "R"
            gid = self.model.site(f"foot_{side}").id
            local = d.xmat[1].reshape(3, 3).T @ (d.site_xpos[gid] - d.xpos[1])
            return float(local[0]), float(local[2])
        local = d.xmat[1].reshape(3, 3).T @ (d.site_xpos[index] - d.xpos[1])
        return float(local[0]), float(local[2])
