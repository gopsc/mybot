"""Offscreen camera for a single immutable MuJoCo frame, independent of Qt."""
import math
import threading

import numpy as np


# Context creation/destruction must not overlap between HAL camera handles.
_GL = threading.Lock()
_Y_UP = np.array([[1., 0., 0.], [0., 0., 1.], [0., -1., 0.]])


def _yaw(angle):
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, 0., s], [0., 1., 0.], [-s, 0., c]])


def _pose_rotation(pose):
    """Matrix for a structured actor pose with the same Euler axes as Qt."""
    angle = math.radians(pose["yaw"])
    pitch = math.radians(pose["pitch"])
    roll = math.radians(pose["roll"])
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    rx = np.array([[1, 0, 0], [0, cp, -sp], [0, sp, cp]])
    rz = np.array([[cr, -sr, 0], [sr, cr, 0], [0, 0, 1]])
    return _yaw(-angle) @ rx @ rz


def _part_transforms(nodes, joints, t=0.0):
    """Resolve visual nodes with Qt's yaw × pitch × roll convention."""
    from .world_spec import visual_rotation

    poses = {None: (np.zeros(3), np.eye(3))}
    for part in nodes:
        name = part["id"]
        origin, parent = poses[part["parent"]]
        pitch, yaw, roll = map(math.radians, visual_rotation(part, t))
        cx, sx = math.cos(pitch), math.sin(pitch)
        cz, sz = math.cos(roll), math.sin(roll)
        rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
        rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
        origin = origin + parent @ part["position"]
        rotation = parent @ _yaw(yaw) @ rx @ rz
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
        poses[name] = origin, rotation
        if part["primitive"]:
            yield part, origin, rotation


def _instance_nodes(item):
    return item.source_spec.view.articulated_parts if item.source_spec else {}


def _visuals(mj, model, scene, data, world, palette, angles, primary_joints, t=0.0,
             instance_world_poses=None):
    """Add display parts only; they never add mass or collision surfaces."""
    from .mujoco_backend import part_mesh_name, robot_surface, texture_material

    types = mj.mjtGeom

    def material(geom, texture, mesh_name, rotation):
        # Undo the compiler's mesh centring / principal-axis transform. The
        # even display list is the visual mesh; the odd one is its convex hull.
        index = model.mesh(mesh_name).id
        axes = np.empty(9)
        mj.mju_quat2Mat(axes, model.mesh_quat[index])
        geom.pos[:] += rotation @ model.mesh_pos[index]
        geom.mat[:] = rotation @ axes.reshape(3, 3)
        geom.type = types.mjGEOM_MESH
        geom.dataid = 2 * index
        geom.texcoord = 1
        geom.matid = model.material(texture_material(texture)).id
        geom.rgba[:] = 1

    def add(kind, size, pos, rotation, color):
        rgba = np.array([*palette(color), 255], dtype=np.float32) / 255
        mj.mjv_initGeom(scene.geoms[scene.ngeom], kind, np.asarray(size, dtype=float),
                        np.asarray(pos, dtype=float), rotation.flatten(), rgba)
        scene.ngeom += 1
        return scene.geoms[scene.ngeom - 1]

    if world.view is not None and world.shape.legs:
        textures = world.view.textures
        geoms = {}
        chassis = robot_surface(world.view, "body").get("texture")
        if chassis:
            geoms[model.body_geomadr[1]] = (chassis, "uv_chassis")
        for index, leg in enumerate(world.shape.legs):
            for role in ("hip", "thigh", "palm", "left", "right"):
                texture = textures.get(f"{leg.id}.{role}")
                if texture:
                    geom_id = mj.mj_name2id(model, mj.mjtObj.mjOBJ_GEOM, f"{role}{index}")
                    if geom_id >= 0:
                        geoms[geom_id] = (texture, f"uv_{role}{index}")
        for geom in scene.geoms[:scene.ngeom]:
            if geom.objtype == mj.mjtObj.mjOBJ_GEOM and geom.objid in geoms:
                texture, name = geoms[geom.objid]
                rotation = geom.mat.copy() if name == "uv_chassis" else geom.mat @ _Y_UP.T
                material(geom, texture, name, rotation)

    def draw_part(part, position, orientation, origin, rot, scale=1):
        pos = origin + rot @ (np.asarray(position) * scale)
        rotation = rot @ orientation
        size = np.asarray(part["scale"]) * (0.05 * scale)
        if part.get("texture"):
            geom = add(types.mjGEOM_BOX, size, pos, rotation, part["color"])
            material(geom, part["texture"], part_mesh_name(part, scale), rotation)
        elif part["primitive"] == "cylinder" and math.isclose(size[0], size[2]):
            add(types.mjGEOM_CYLINDER, [size[0], size[1], 0], pos, rotation @ _Y_UP, part["color"])
        else:
            kind = types.mjGEOM_BOX if part["primitive"] == "cube" else types.mjGEOM_ELLIPSOID
            add(kind, size, pos, rotation, part["color"])

    for i, item in enumerate(world.instances):
        pose = (instance_world_poses or {}).get(item.id)
        if item.rigid_body is not None:
            body = data.body(f"instance{i}")
            origin, rot = body.xpos, body.xmat.reshape(3, 3)
        elif pose is not None:
            origin, rot = np.asarray(pose["position"]), _pose_rotation(pose)
        else:
            origin, rot = np.asarray(item.position), _yaw(math.radians(item.yaw_deg))
        for part in item.parts.values():
            draw_part(part, part["position"], np.eye(3), origin, rot, item.scale)
        child = world.instance_worlds.get(item.id)
        nodes = child.articulated_parts() if child is not None else (
            {**part, "id": name, "jointIndex": None} for name, part in _instance_nodes(item).items())
        for part, position, orientation in _part_transforms(nodes, angles.get(item.id, ()), t):
            draw_part(part, position, orientation, origin, rot, item.scale)

    if world.view is not None:
        origin, rot = data.xpos[1], data.xmat[1].reshape(3, 3)
        if world.shape.legs and world.view.articulated_parts:
            # Articulated parts are ground-referenced; the solver body sits at
            # standing height.
            origin = origin - np.array([0.0, world.shape.physics.stand_height, 0.0])
        nodes = world.articulated_parts()
        if nodes:
            for part, position, orientation in _part_transforms(nodes, primary_joints, t):
                draw_part(part, position, orientation, origin, rot)
        for name, part in world.view.parts.items():
            if name == "floor" or (world.shape.legs and name == "body"):
                continue
            surface = robot_surface(world.view, name)
            if surface.get("texture"):
                visible = {"primitive": "cube", "scale": (1, 1, 1), "color": "white", **surface}
                draw_part(visible, part.get("position", (0, 0, 0)), np.eye(3), origin, rot)
    floor = world.view.parts.get("floor", {}) if world.view else {}
    step = floor.get("grid_step", 0.2)
    lines = floor.get("grid_lines", 21)
    extent = step * (lines - 1) / 2
    if not floor.get("texture") and extent > 0 and lines <= 513:
        for i in range(lines):
            at = i * step - extent
            add(types.mjGEOM_BOX, [extent, 0.0002, 0.0008], [0, 0.0003, at], np.eye(3), "black")
            add(types.mjGEOM_BOX, [0.0008, 0.0002, extent], [at, 0.0003, 0], np.eye(3), "black")
    for prop in world.props:
        x, y, z = prop.position
        half = (prop.height or 0.002) / 2
        add(types.mjGEOM_CYLINDER, [0.02 if prop.height else 0.025, half, 0],
            [x, y + half, z], _Y_UP, prop.color)


def capture(mj, model, qpos, world, settings, pan, pitch, width, height, palette, instance_joints,
            primary_joints=(), *, flash=0.0, t=0.0, instance_world_poses=None):
    if settings.focal_scale <= 0 or settings.near <= 0:
        raise ValueError("MuJoCo camera requires positive focal_scale and near")
    # Modify only the camera's model copy, never the live solver or skybox.
    intensity = world.view.light_intensity if world.view is not None else 1.0
    # The GL shadow volume uses model extent, which excludes visual-only props.
    # Centre it on the current robot, even after it leaves its initial pose.
    reach = max(3.0, model.stat.extent)
    model.vis.map.shadowclip = reach / model.stat.extent
    model.vis.map.zfar = max(model.vis.map.zfar, 4 * reach / model.stat.extent)
    centre = qpos[:3] if model.body_jntnum[1] else model.body_pos[1]

    def shadow_light(name):
        light = model.light(name)
        model.light_castshadow[light.id] = True
        light.pos[:] = centre - light.dir * (2 * reach)
        return light

    # Daylight key light and shadows exist in every world, including sunny ones.
    sun = shadow_light("sun")
    sun.diffuse[:] = [0.42 * intensity, 0.43 * intensity, 0.45 * intensity]
    sun.ambient[:] = [0.04 * intensity, 0.045 * intensity, 0.055 * intensity]
    sun.specular[:] = [0.10 * intensity, 0.10 * intensity, 0.10 * intensity]
    if flash:
        light = shadow_light("lightning")
        light.diffuse[:] = [1.35 * flash, 1.55 * flash, 1.85 * flash]
        light.ambient[:] = [0.12 * flash, 0.15 * flash, 0.2 * flash]
        light.specular[:] = [0.25 * flash, 0.3 * flash, 0.4 * flash]
    data = mj.MjData(model)
    data.qpos[:] = qpos
    mj.mj_forward(model, data)
    # Match the Qt camera housing: neutral looks down -Z, positive pan rotates about +Y.
    base = data.xmat[1].reshape(3, 3)
    parts = world.view.parts if world.view else {}
    mount = parts.get("gimbal", {}).get("position", (0, 0, 0))
    origin = data.xpos[1] + base @ [mount[0], settings.eye_height, mount[2]]
    axis = base @ _yaw(pan)
    c, s = math.cos(pitch), math.sin(pitch)
    forward, up = axis @ [0, s, -c], axis @ [0, c, s]
    near = settings.near
    top = near * height / (2 * settings.focal_scale * min(width, height))
    model.vis.global_.offwidth, model.vis.global_.offheight = width, height
    model.vis.quality.offsamples = 0
    model.geom_rgba[0] = [1, 1, 1, 1]
    sky = (0.93, 0.94, 0.95)
    if world.view and world.view.background_color:
        sky = tuple(c / 255 for c in palette(world.view.background_color))
    model.vis.rgba.fog[:] = [*sky, 1]
    model.vis.headlight.ambient[:] = min(1.0, 0.42 * intensity)
    model.vis.headlight.diffuse[:] = min(1.0, 0.26 * intensity)
    model.vis.headlight.specular[:] = min(1.0, 0.08 * intensity)
    count = model.ngeom + len(world.props) + 32
    if world.view is not None:
        count += len(world.view.parts) + len(world.view.articulated_parts)
    count += sum(len(item.parts) + len(_instance_nodes(item)) for item in world.instances)
    count += 2 * min(513, parts.get("floor", {}).get("grid_lines", 21))
    option = mj.MjvOption()
    option.geomgroup[3] = 0  # passive colliders are replaced by their visible parts
    option.sitegroup[:] = 0
    renderer_type = getattr(mj, "Renderer", None)
    if renderer_type is None:
        # MuJoCo suppresses ImportError while exporting Renderer. Retain the
        # underlying dependency error instead of reporting a missing attribute.
        from importlib import import_module

        for name in ("mujoco.rendering.classic.renderer", "mujoco.renderer"):
            try:
                renderer_type = import_module(name).Renderer
                break
            except ModuleNotFoundError as exc:
                if not (name == exc.name or name.startswith(f"{exc.name}.")):
                    raise RuntimeError(f"MuJoCo renderer dependency unavailable: {exc}") from exc
            except ImportError as exc:
                raise RuntimeError(f"MuJoCo renderer could not load: {exc}") from exc
        if renderer_type is None:
            raise RuntimeError("MuJoCo offscreen renderer is not installed")
    with _GL, renderer_type(model, height=height, width=width, max_geom=count) as renderer:
        renderer.update_scene(data, scene_option=option)
        scene = renderer.scene
        _visuals(mj, model, scene, data, world, palette, instance_joints, primary_joints, t,
                 instance_world_poses)
        for cam in scene.camera:
            cam.pos[:], cam.forward[:], cam.up[:] = origin, forward, up
            cam.frustum_near, cam.frustum_far = near, max(near + 1, settings.grid_extent * 3)
            cam.frustum_top, cam.frustum_bottom = top, -top
            cam.frustum_center = cam.frustum_width = 0
        return renderer.render()
