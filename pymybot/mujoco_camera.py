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


def _part_transforms(nodes, joints):
    """Resolve visual nodes with Qt's yaw × pitch × roll convention."""
    poses = {None: (np.zeros(3), np.eye(3))}
    for part in nodes:
        name = part["id"]
        origin, parent = poses[part["parent"]]
        pitch, yaw, roll = map(math.radians, part["rotation"])
        cx, sx = math.cos(pitch), math.sin(pitch)
        cz, sz = math.cos(roll), math.sin(roll)
        rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
        rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
        origin = origin + parent @ part["position"]
        rotation = parent @ _yaw(yaw) @ rx @ rz
        index = part["jointIndex"]
        if index is not None:
            axis = part["axis"]
            delta = math.radians(joints[index] - part["zero"]) * (-1 if axis.startswith("-") else 1)
            c, s = math.cos(delta), math.sin(delta)
            rotation = rotation @ {"x": ((1, 0, 0), (0, c, -s), (0, s, c)),
                                   "y": ((c, 0, s), (0, 1, 0), (-s, 0, c)),
                                   "z": ((c, -s, 0), (s, c, 0), (0, 0, 1))}[axis[-1]]
        poses[name] = origin, rotation
        if part["primitive"]:
            yield part, origin, rotation


def _instance_nodes(item):
    return item.source_spec.view.articulated_parts if item.source_spec else {}


def _visuals(mj, scene, data, world, palette, angles):
    """Add display parts only; they never add mass or collision surfaces."""
    types = mj.mjtGeom

    def add(kind, size, pos, rotation, color):
        rgba = np.array([*palette(color), 255], dtype=np.float32) / 255
        mj.mjv_initGeom(scene.geoms[scene.ngeom], kind, np.asarray(size, dtype=float),
                        np.asarray(pos, dtype=float), rotation.flatten(), rgba)
        scene.ngeom += 1

    for i, item in enumerate(world.instances):
        if item.source_spec and item.source_spec.shape.physics.rigid_body:
            body = data.body(f"instance{i}")
            origin, rot = body.xpos, body.xmat.reshape(3, 3)
        else:
            origin, rot = np.asarray(item.position), _yaw(math.radians(item.yaw_deg))
        def draw_part(part, position, orientation, *, articulated=False):
            pos = origin + rot @ (np.asarray(position) * item.scale)
            rotation = rot @ orientation
            size = np.asarray(part["scale"]) * (0.05 * item.scale)  # Qt primitive full extent = 100 mm
            if part["primitive"] == "cylinder" and (not articulated or math.isclose(size[0], size[2])):
                add(types.mjGEOM_CYLINDER, [size[0], size[1], 0], pos, rotation @ _Y_UP, part["color"])
            else:
                # MuJoCo's cylinder primitive cannot have an elliptical cross section.
                kind = types.mjGEOM_BOX if part["primitive"] == "cube" else types.mjGEOM_ELLIPSOID
                add(kind, size, pos, rotation, part["color"])

        for part in item.parts.values():
            draw_part(part, part["position"], np.eye(3))
        child = world.instance_worlds.get(item.id)
        nodes = child.articulated_parts() if child is not None else (
            {**part, "id": name, "jointIndex": None} for name, part in _instance_nodes(item).items())
        for part, position, orientation in _part_transforms(nodes, angles.get(item.id, ())):
            draw_part(part, position, orientation, articulated=True)
    floor = world.view.parts.get("floor", {}) if world.view else {}
    step = floor.get("grid_step", 0.2)
    lines = floor.get("grid_lines", 21)
    extent = step * (lines - 1) / 2
    if extent > 0 and lines <= 513:
        for i in range(lines):
            at = i * step - extent
            add(types.mjGEOM_BOX, [extent, 0.0002, 0.0008], [0, 0.0003, at], np.eye(3), "black")
            add(types.mjGEOM_BOX, [0.0008, 0.0002, extent], [at, 0.0003, 0], np.eye(3), "black")
    for prop in world.props:
        x, y, z = prop.position
        half = (prop.height or 0.002) / 2
        add(types.mjGEOM_CYLINDER, [0.02 if prop.height else 0.025, half, 0],
            [x, y + half, z], _Y_UP, prop.color)


def capture(mj, model, qpos, world, settings, pan, pitch, width, height, palette, instance_joints):
    if settings.focal_scale <= 0 or settings.near <= 0:
        raise ValueError("MuJoCo camera requires positive focal_scale and near")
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
    model.vis.rgba.fog[:] = [0.93, 0.94, 0.95, 1]
    model.vis.headlight.ambient[:] = 0.65
    model.vis.headlight.diffuse[:] = 0.45
    model.vis.headlight.specular[:] = 0.08
    count = model.ngeom + len(world.props) + 32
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
        _visuals(mj, scene, data, world, palette, instance_joints)
        for cam in scene.camera:
            cam.pos[:], cam.forward[:], cam.up[:] = origin, forward, up
            cam.frustum_near, cam.frustum_far = near, max(near + 1, settings.grid_extent * 3)
            cam.frustum_top, cam.frustum_bottom = top, -top
            cam.frustum_center = cam.frustum_width = 0
        return renderer.render()
