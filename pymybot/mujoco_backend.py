"""Optional headless MuJoCo backends for Y-up robots and a Z-up wrist.

Only generated numeric MJCF is compiled. No external model files or renderer.
Lengths come from the world spec; chassis dimensions match the spider demo's
Qt box. Masses, radii and servo gains are simulation fixtures, not measurements.
"""
import math
from xml.etree import ElementTree as ET

from .world_spec import WorldSpecError


def _vec(*values):
    return " ".join(map(str, values))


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


def _model(world):
    p = world.shape.physics
    root = ET.Element("mujoco")
    ET.SubElement(root, "compiler", angle="radian", eulerseq="ZXY")
    ET.SubElement(root, "option", gravity=_vec(0, -world.gravity, 0), integrator="implicitfast")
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
    if pixels:
        _visual_meshes(world, assets, body, pixels)
    return ET.tostring(root, encoding="unicode"), list(axes.values()), instances, files


def _mujoco():
    try:
        import mujoco
    except (ImportError, OSError) as exc:
        raise WorldSpecError("MuJoCo unavailable; install pymybot[mujoco]") from exc
    return mujoco


class CartesianWristBackend:
    """QSBG polishing plant. Translation is servoed, ZYX wrist joints are torque driven."""

    def __init__(self, world):
        self.mj = _mujoco()
        self.hz = world.shape.physics.substep_hz
        self.gravity_offset = 0.45 * world.gravity / 2300
        self.claws = {}
        xml = f"""
        <mujoco model="cartesian_wrist">
          <compiler angle="radian" eulerseq="ZYX"/>
          <option timestep="{1/self.hz}" gravity="0 0 {-world.gravity}" integrator="implicitfast"
                  cone="elliptic" solver="Newton" iterations="60" tolerance="1e-10"/>
          <default>
            <geom condim="3" friction="{world.friction} 0.005 0.0001" margin="0.0002"
                  solref="0.030 1" solimp="0.85 0.95 0.001"/>
          </default>
          <worldbody>
            <geom name="surface" type="plane" size="0.25 0.25 0.01"/>
            <body name="tool">
              <joint name="x" type="slide" axis="1 0 0"/>
              <joint name="y" type="slide" axis="0 1 0"/>
              <joint name="z" type="slide" axis="0 0 1"/>
              <joint name="yaw" type="hinge" axis="0 0 1" armature="0.009"/>
              <joint name="pitch" type="hinge" axis="0 1 0" armature="0.007"/>
              <joint name="roll" type="hinge" axis="1 0 0" armature="0.007"/>
              <geom name="pad" type="ellipsoid" size="0.024 0.024 0.004" mass="0.45"/>
            </body>
          </worldbody>
          <actuator>
            <position joint="x" kp="3000" kv="67"/>
            <position joint="y" kp="3000" kv="67"/>
            <position joint="z" kp="2300" kv="55"/>
            <motor joint="yaw"/>
            <motor joint="pitch"/>
            <motor joint="roll"/>
          </actuator>
        </mujoco>"""
        self.model = self.mj.MjModel.from_xml_string(xml)
        self.data = self.mj.MjData(self.model)
        self.data.qpos[:] = world.x, world.y, world.z, world.yaw, world.pitch, world.roll
        self.contact_pair = {self.model.geom(name).id for name in ("surface", "pad")}
        self.command((world.x, world.y, world.z), (0, 0, 0))
        self._sample(world)

    def command(self, position, torque):
        self.data.ctrl[:3] = position
        self.data.ctrl[2] += self.gravity_offset
        self.data.ctrl[3:] = torque

    def _sample(self, world):
        data = self.data
        self.mj.mj_forward(self.model, data)
        self.load = 0.0
        wrench = data.qfrc_applied.copy()
        for index, contact in enumerate(data.contact):
            if set(contact.geom) == self.contact_pair:
                self.mj.mj_contactForce(self.model, data, index, wrench)
                self.load += float(wrench[0])
        world.contact = self.load > 0
        world.x, world.y, world.z, world.yaw, world.pitch, world.roll = map(float, data.qpos)
        world.vx, world.vy, world.vz, world.yaw_rate = map(float, data.qvel[:4])
        self.q = data.body("tool").xquat.tolist()
        self.rate = data.qvel[3:].tolist()

    def step(self, world, dt):
        if dt:
            count = max(1, math.ceil(self.hz * dt))
            self.model.opt.timestep = dt / count
            self.mj.mj_step(self.model, self.data, nstep=count)
            if any(entry.number for entry in self.data.warning):
                raise RuntimeError("MuJoCo wrist solver warning")
            self._sample(world)


class MujocoBackend:
    def __init__(self, world):
        mj = _mujoco()
        self.mj = mj
        try:
            xml, self.axes, instances, files = _model(world)
            self.model = mj.MjModel.from_xml_string(xml, files)
            self.data = mj.MjData(self.model)
        except (ValueError, OSError) as exc:
            raise WorldSpecError(f"mujoco model: {exc}") from exc
        self.instances = {key: self.model.body(name).id for key, name in instances.items()}
        self.mobile = {}
        self.instance_names = {body: name for name, body in self.instances.items()}
        self.primary_geoms = {i for i, body in enumerate(self.model.geom_bodyid)
                              if body and body not in self.instances.values()}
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

    def bind_mobile(self, name, endpoint):
        body = self.instances[name]
        if self.model.body_dofnum[body] != 6:
            raise WorldSpecError(f"{name}: motion requires a free joint")
        self.mobile[body] = endpoint
        self._publish_mobile(body, endpoint)

    def _publish_mobile(self, body, endpoint):
        endpoint.x, endpoint.y, endpoint.z = map(float, self.data.xpos[body])
        matrix = self.data.xmat[body]
        yaw = math.atan2(-matrix[2], matrix[8])
        endpoint.yaw += math.remainder(yaw - endpoint.yaw, math.tau)
        offset = self.model.body_dofadr[body]
        velocity = self.data.qvel[offset:offset + 6]
        endpoint.vx, endpoint.vz = float(velocity[0]), float(velocity[2])
        endpoint.yaw_rate = -float(matrix[3:6] @ velocity[3:6])

    def _hold_motion(self, hold, body=1):
        # Only the horizontal velocity and world yaw rate are prescribed.
        # Preserve the solver's vertical, roll and pitch velocities. The
        # angular part of a free joint is expressed in body coordinates.
        d = self.data
        offset = self.model.body_dofadr[body]
        velocity = d.qvel[offset:offset + 6]
        velocity[0], velocity[2] = hold[:2]
        up = d.xmat[body, 3:6]
        velocity[3:6] -= (hold[2] + up @ velocity[3:6]) * up

    def step(self, world, dt):
        if not dt:
            return
        count = max(1, math.ceil(dt * self.hz))
        span = dt / count
        self.model.opt.timestep = span
        d = self.data
        rates = [math.radians(world.joint_max_rate(joint.index) * span)
                 for joint in self.axes]
        holds = [(body, actor._motion_hold) for body, actor in self.mobile.items()
                 if actor._motion_hold is not None]
        if self.free and world._motion_hold is not None:
            holds.append((1, world._motion_hold))
        for body, hold in holds:
            self._hold_motion(hold, body)
        for _ in range(count):
            for k, joint in enumerate(self.axes):
                value = world.targets[joint.index]
                raw = 180 - value if joint.mirror else value
                target = math.radians(raw - self.zeros[k])
                low, high = self.model.actuator_ctrlrange[k]
                delta = min(high, max(low, target)) - d.ctrl[k]
                rate = rates[k]
                d.ctrl[k] += max(-rate, min(rate, delta))
            self.mj.mj_step(self.model, d)
            if holds:
                # Contact impulses act during integration. Restore the hold
                # at every boundary, including the one observed by sensors.
                self.mj.mj_kinematics(self.model, d)
                for body, hold in holds:
                    self._hold_motion(hold, body)
        # mj_step leaves derived transforms and contacts at the pre-integration pose.
        self.mj.mj_forward(self.model, d)
        self._publish(world)
        for i, value in enumerate(world.joints):
            if i not in self.dynamic_indices:
                limit = world.joint_max_rate(i) * dt
                world.joints[i] += max(-limit, min(limit, world.targets[i] - value))

    def _publish(self, world):
        d = self.data
        for body, endpoint in self.mobile.items():
            self._publish_mobile(body, endpoint)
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
        for k, joint in enumerate(self.axes):
            raw = math.degrees(d.actuator_length[k]) + self.zeros[k]
            world.joints[joint.index] = 180 - raw if joint.mirror else raw

    def foot(self, index):
        d = self.data
        local = d.xmat[1].reshape(3, 3).T @ (d.site_xpos[index] - d.xpos[1])
        return float(local[0]), float(local[2])
