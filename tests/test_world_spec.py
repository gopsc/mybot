"""World spec parsing and strict validation.

A spec is data an operator (or a dnfs tree) hands to the simulator, so the
parser is the trust boundary: it must reject anything it does not fully
understand rather than half-load a world.
"""
from pathlib import Path

import pytest

from pymybot.sim import build_rig, build_rig_from_spec, _spider_spec
from pymybot.world_spec import (WorldSpecError, apply_structure,
                                 load_world_spec, parse_structure_topology,
                                 parse_world_spec)

EXAMPLE = Path(__file__).resolve().parents[1] / "docs" / "sim-world-spec.example.toml"

MINIMAL = """\
spec_version = 1
name = "unit"
[[joints]]
id = "a"
index = 0
neutral = 0.0
role = "hip"
"""


def _with(body):
    return MINIMAL + body


def _joints(spec):
    return [(j.id, j.index, j.neutral, j.role, j.mirror, j.leg)
            for j in spec.shape.joints]


def _legs(spec):
    return [(l.id, l.yaw, l.hip_x, l.hip_z, l.joints) for l in spec.shape.legs]


def _devices(spec):
    return [(d.id, d.type, d.bus, d.path, d.address, tuple(sorted(d.params.items())))
            for d in spec.devices]


def _bindings(spec):
    return sorted((b.device, b.channel, b.joint) for b in spec.bindings)


def _props(spec):
    return [(p.id, p.kind, p.position, p.height, p.color) for p in spec.props]


@pytest.mark.parametrize("body", [
    '[[events]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "../escape.mt"\n',
    '[[events]]\nevent = "click"\nscript = "action.mt"\n',
    '[[events]]\nevent = "mouse"\nscript = "action.mt"\n',
    '[[events]]\nevent = "mouse"\nbutton = "side"\nscript = "action.mt"\n',
    '[[events]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "action.mt"\nexec = "no"\n',
    '[[events]]\nevent = "camera_orbit"\nfollow = true\nscript = "action.mt"\n',
])
def test_model_rejects_invalid_event_rules(body):
    with pytest.raises(WorldSpecError, match=r"model\.events"):
        parse_world_spec(_with(body))


def test_model_events_accept_mouse_rule():
    spec = parse_world_spec(_with('[[events]]\nevent = "mouse"\nbutton = "right"\n'
                                  'script = "action.mt"\nmode = "keep"\n'
                                  'final = "stand.mt"\n'))
    rule = spec.events[0]
    assert rule.event == "mouse" and rule.button == "right"
    assert (rule.script, rule.mode, rule.final) == ("action.mt", "keep", "stand.mt")


def test_model_events_accept_camera_follow_rule():
    spec = parse_world_spec(_with('[[events]]\nevent = "camera_orbit"\nfollow = true\n'
                                  'throttle_ms = 40\ndeadzone_deg = 0.5\n'))
    rule = spec.events[0]
    assert rule.event == "camera_orbit" and rule.follow is True
    assert rule.script == "" and rule.throttle_ms == 40 and rule.deadzone_deg == 0.5


def test_scene_cannot_declare_model_events():
    with pytest.raises(WorldSpecError, match=r"scene with primary.*events"):
        parse_world_spec('spec_version = 1\nname = "scene"\nprimary = "a"\n[[events]]\nevent = "key"\n')


def test_rig_uses_declared_state_physics_and_joint_indexes():
    spec = parse_world_spec('''
        spec_version = 1
        name = "custom"
        dt = 0.04
        [state]
        x = 2
        yaw = 1.57
        [physics]
        max_rate = 20
        gravity = 1
        friction = 0.5
        [[joints]]
        id = "second"
        index = 1
        neutral = 30
        role = "aux"
        [[joints]]
        id = "first"
        index = 0
        neutral = 10
        role = "aux"
    ''')
    world = build_rig_from_spec(spec).world
    assert world.snapshot()["joints"] == [10, 30]
    assert world.x == 2 and world.yaw == 1.57
    assert world.shape.physics.gravity == 1 and world.shape.physics.friction == 0.5
    world.vx = 1
    world.set_joint(0, 60)
    before = world.snapshot()["pose"]
    world.step()
    assert world.t == pytest.approx(0.04)
    assert world.joints[0] == pytest.approx(10.8)
    # Legacy kinetic fields are parsed but have no physical effect.
    assert world.vy == 0
    assert world.vx == 0
    assert world.snapshot()["pose"] == before


@pytest.mark.parametrize(("part", "error"), [
    ('parent = "root"', "earlier node"),
    ('joint = "missing"', "unknown joint"),
    ('axis = "z"', "requires a joint"),
])
def test_articulated_part_rejects_invalid_pivot(part, error):
    text = f'spec_version = 1\nname = "puppet"\njoints = []\n[view.articulated_parts.root]\n{part}\n'
    with pytest.raises(WorldSpecError, match=error):
        parse_world_spec(text)


def test_a_minimal_spec_parses():
    spec = parse_world_spec(MINIMAL)
    assert spec.name == "unit"
    assert len(spec.shape.joints) == 1
    assert spec.shape.joints[0].id == "a"
    assert spec.shape.joints[0].max_rate is None
    assert spec.shape.neutrals == [0.0]


def test_articulated_part_joint_scale_is_parsed_and_bounded():
    text = MINIMAL.replace(
        'name = "unit"\n',
        'name = "unit"\n[view.articulated_parts]\n'
        'pivot = { joint = "a", axis = "z", joint_scale = 0.5 }\n')
    part = parse_world_spec(text).view.articulated_parts["pivot"]
    assert part["jointScale"] == pytest.approx(0.5)

    bad = text.replace("joint_scale = 0.5", "joint_scale = 101")
    with pytest.raises(WorldSpecError, match="joint_scale"):
        parse_world_spec(bad)


def test_a_joint_can_override_the_world_rate_limit():
    spec = parse_world_spec(MINIMAL.replace('role = "hip"',
                                             'role = "hip"\nmax_rate = 45.5'))
    assert spec.shape.joints[0].max_rate == 45.5


@pytest.mark.parametrize("value", ["-1", '"fast"', "true", "inf", "100001"])
def test_a_joint_rate_limit_is_strictly_validated(value):
    text = MINIMAL.replace('role = "hip"', f'role = "hip"\nmax_rate = {value}')
    with pytest.raises(WorldSpecError, match="max_rate"):
        parse_world_spec(text)


MODEL = 'model_version = 1\n[parts.pot]\nprimitive = "cylinder"\n'
PLACEMENT = '\n[[instances]]\nid = "pot-a"\nmodel = "models/pot.toml"\nposition = [1, 0, 2]\n'


@pytest.mark.parametrize("path", ["../pot.toml", "models/../pot.toml", "/pot.toml",
                                  "C:/pot.toml", "models//pot.toml", "nul.toml",
                                  "world.toml", "scripts/pot.toml", "https://example.com/pot.toml"])
def test_rejects_invalid_model_paths_without_loading(path):
    with pytest.raises(WorldSpecError, match="relative TOML path"):
        parse_world_spec(_with(PLACEMENT.replace("models/pot.toml", path)),
                         model_resolver=lambda _: pytest.fail("must not resolve"))


def test_model_paths_allow_capitalized_dnfs_directories():
    placement = PLACEMENT.replace("models/pot.toml", "F1/pot.toml")
    spec = parse_world_spec(_with(placement), model_resolver={"F1/pot.toml": MODEL}.__getitem__)
    assert len(spec.instances) == 1
    alias = placement.replace("pot-a", "pot-b").replace("F1/", "f1/")
    with pytest.raises(WorldSpecError, match="differing only in case"):
        parse_world_spec(_with(placement + alias), model_resolver=lambda _: pytest.fail("must not resolve"))


def test_model_configuration_is_strict():
    with pytest.raises(WorldSpecError, match="position"):
        parse_world_spec(_with(PLACEMENT.removesuffix("position = [1, 0, 2]\n")),
                         model_resolver=lambda _: MODEL)
    with pytest.raises(WorldSpecError, match="duplicate id"):
        parse_world_spec(_with(PLACEMENT * 2), model_resolver=lambda _: MODEL)
    with pytest.raises(WorldSpecError, match="unknown key.*devices"):
        parse_world_spec(_with(PLACEMENT), model_resolver=lambda _: "devices = []\n" + MODEL)
    with pytest.raises(WorldSpecError, match="requires a model resolver"):
        parse_world_spec(_with(PLACEMENT))


def test_filesystem_reuses_a_model_at_different_positions(tmp_path):
    entry = tmp_path / "world.toml"
    entry.write_text(_with(PLACEMENT + PLACEMENT.replace("pot-a", "pot-b")
                           .replace("[1, 0, 2]", "[-1, 0, 2]") + "yaw_deg = 90\n"), encoding="utf-8")
    with pytest.raises(WorldSpecError, match="missing|outside"):
        load_world_spec(entry)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "pot.toml").write_text(MODEL, encoding="utf-8")
    first, second = load_world_spec(entry).instances
    assert first.parts is second.parts
    assert first.position == (1, 0, 2) and second.position == (-1, 0, 2)
    assert first.yaw_deg == 0 and second.yaw_deg == 90


def test_explicit_view_height_is_parsed_and_scaled_with_primary():
    model = '''spec_version = 1
name = "puppet"
joints = []
[view]
height = 1.85
[view.articulated_parts.root]
primitive = "sphere"
position = [0, 0, 0]
scale = [1, 1, 1]
color = "#222222"
'''
    assert parse_world_spec(model).view.height == pytest.approx(1.85)
    scene = ('spec_version = 1\nname = "scene"\nprimary = "puppet"\n'
             '[[instances]]\nid = "puppet"\nmodel = "puppet.toml"\n'
             'position = [0, 0, 0]\nscale = 0.25\n')
    parsed = parse_world_spec(scene, model_resolver=lambda _: model)
    assert parsed.view.height == pytest.approx(1.85 * 0.25)


def test_passive_articulated_model_does_not_gain_procedural_robot_legs():
    """A hand-authored articulated body (e.g. a humanoid NPC) reusing the
    two-leg physics schema must render only its own nodes.  Previously the
    passive view synthesised extra robot legs from ``[[legs]]``/``physics``
    and stacked a giant second body on top of the model."""
    model = '''spec_version = 1
name = "passive-humanoid"
[[joints]]
id = "left_hip"
index = 0
neutral = 90.0
role = "hip"
leg = "left"
[[joints]]
id = "left_knee"
index = 1
neutral = 90.0
role = "thigh"
leg = "left"
[[joints]]
id = "left_foot"
index = 2
neutral = 90.0
role = "claw"
leg = "left"
[[legs]]
id = "left"
yaw = -90.0
hip_x = 0.105
hip_z = -0.82
joints = ["left_hip", "left_knee", "left_foot"]
[physics]
model = "quadruped_kinematic"
splay = 90.0
stand_height = 0.88
[view.articulated_parts]
left_hip_pivot = { joint = "left_hip", axis = "x", position = [0.105, 0.9, 0] }
left_trouser = { parent = "left_hip_pivot", primitive = "sphere", position = [0, -0.35, 0], scale = [1.48, 6.84, 1.53], color = "#292b2c" }
'''
    text = _with(PLACEMENT.replace("pot-a", "humanoid-a")
                 .replace("models/pot.toml", "models/humanoid.toml"))
    spec = parse_world_spec(text, model_resolver={"models/humanoid.toml": model}.__getitem__)
    view = spec.instances[0].source_spec.view
    assert set(view.articulated_parts) == {"left_hip_pivot", "left_trouser"}
    assert not any(name.startswith("rest:") for name in view.articulated_parts)


def test_passive_model_omits_active_only_view_primitives():
    """A robot spec used as a scene instance drops gimbal_2dof, which only the
    active robot renderer draws, instead of failing primitive validation."""
    model = ('spec_version = 1\nname = "spider"\njoints = []\n'
             '[view.body]\nprimitive = "cube"\nposition = [0, 0.15, 0]\nscale = [1.6, 0.6, 2.0]\n'
             '[view.gimbal]\nprimitive = "gimbal_2dof"\nposition = [0, 0.214, -0.055]\n')
    text = _with(PLACEMENT.replace("pot-a", "spider-a").replace("models/pot.toml", "models/spider.toml"))
    spec = parse_world_spec(text, model_resolver={"models/spider.toml": model}.__getitem__)
    parts = spec.instances[0].parts
    assert parts["body"]["primitive"] == "cube"
    assert "gimbal" not in parts


def test_referenced_world_rejects_invalid_hardware_and_nested_instances():
    invalid = MINIMAL + '\n[[devices]]\nid = "probe"\ntype = "invalid"\n'
    with pytest.raises(WorldSpecError, match=r"devices\[0\] requires 'bus'"):
        parse_world_spec(_with(PLACEMENT), model_resolver=lambda _: invalid)
    with pytest.raises(WorldSpecError, match="nested instances"):
        parse_world_spec(_with(PLACEMENT), model_resolver=lambda _: _with(PLACEMENT))


def test_scene_primary_owns_joints_physics_and_spawn():
    scene = ('spec_version = 1\nname = "scene"\nprimary = "pot-a"\n' + PLACEMENT
             + "yaw_deg = 90\n")
    source = MINIMAL + '\n[physics]\ngravity = 2\n[state]\nx = 99\ny = 99\nroll = 0.1\n'
    result = parse_world_spec(scene, model_resolver=lambda _: source)
    assert result.name == "scene"
    assert result.shape.joint_by_id("a").index == 0
    assert result.shape.physics.gravity == 2
    assert result.state == pytest.approx({"x": 1, "y": 0, "z": 2, "yaw": -1.5707963268, "roll": 0.1})
    assert result.instances == ()
    with pytest.raises(WorldSpecError, match="unknown instance"):
        parse_world_spec(scene.replace('primary = "pot-a"', 'primary = "missing"'),
                         model_resolver=lambda _: pytest.fail("must not resolve"))
    with pytest.raises(WorldSpecError, match="unknown key.*joints"):
        parse_world_spec('primary = "pot-a"\n' + _with(PLACEMENT))
    with pytest.raises(WorldSpecError, match="complete robot spec"):
        parse_world_spec(scene, model_resolver=lambda _: MODEL)


def test_scene_primary_scale_scales_geometry_physics_and_camera():
    demo = Path(__file__).resolve().parents[1] / "demos"
    scene = '''spec_version = 1
name = "scaled-primary"
primary = "spider"
[[instances]]
id = "spider"
model = "sim_spider/spider_world.toml"
position = [1.0, 0.12, -2.0]
yaw_deg = 30
scale = 0.5
'''
    spec = parse_world_spec(
        scene, model_resolver=lambda path: (demo / path).read_bytes())
    assert spec.scale == 0.5
    # Placement and heading stay as written; the model scales around its origin.
    assert spec.state == pytest.approx({
        "x": 1.0, "y": 0.12, "z": -2.0, "yaw": -0.5235987756,
        "roll": 0.0, "pitch": 0.0})
    physics = spec.shape.physics
    assert physics.stand_height == pytest.approx(0.06)
    assert physics.hip_arm == pytest.approx(0.04)
    assert physics.limb == pytest.approx(0.034)
    assert physics.stance_tolerance == pytest.approx(0.0015)
    assert physics.hip_radius == pytest.approx(0.0065)
    assert physics.thigh_radius == pytest.approx(0.005)
    expected_legs = {"rb": (0.036, 0.044), "lb": (-0.036, 0.044),
                     "lf": (-0.036, -0.044), "rf": (0.036, -0.044)}
    for leg in spec.shape.legs:
        assert (leg.hip_x, leg.hip_z) == pytest.approx(expected_legs[leg.id])
    body = spec.view.parts["body"]
    assert body["position"] == pytest.approx((0.0, 0.075, 0.0))
    assert body["scale"] == pytest.approx((0.8, 0.3, 1.0))
    assert spec.view.parts["floor"]["grid_step"] == pytest.approx(0.2)
    assert spec.camera.eye_height == pytest.approx(0.05)
    assert spec.camera.near == pytest.approx(0.04)
    assert spec.camera.focal_scale == pytest.approx(0.9)


def test_primary_scale_scales_articulated_parts_only():
    scene = '''spec_version = 1
name = "scaled-figure"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.0, 0.0]
scale = 0.5
'''
    model = '''spec_version = 1
name = "articulated-figure"
joints = []
[view.articulated_parts]
left_boot = { primitive = "sphere", position = [0.105, 0.049, 0.052], scale = [1.1, 0.98, 2.4], color = "#514b45" }
'''
    spec = parse_world_spec(scene, model_resolver=lambda path: model.encode("utf-8"))
    boot = spec.view.articulated_parts["left_boot"]
    assert boot["position"] == pytest.approx((0.0525, 0.0245, 0.026))
    assert boot["scale"] == pytest.approx((0.55, 0.49, 1.2))


def test_hero_primary_scale_scales_legs_physics_and_articulated_parts():
    demo = Path(__file__).resolve().parents[1] / "demos"
    scene = '''spec_version = 1
name = "scaled-hero"
primary = "hero"
[[instances]]
id = "hero"
model = "sim_hero/hero.toml"
position = [0.0, 0.44, 0.0]
scale = 0.5
'''
    spec = parse_world_spec(scene, model_resolver=lambda path: (demo / path).read_bytes())
    assert spec.shape.physics.stand_height == pytest.approx(0.44)
    assert spec.shape.physics.limb == pytest.approx(0.41)
    assert [leg.id for leg in spec.shape.legs] == ["left", "right"]
    assert all(abs(leg.hip_x) == pytest.approx(0.0525) for leg in spec.shape.legs)
    assert all(leg.hip_z == pytest.approx(-0.41) for leg in spec.shape.legs)
    knee = spec.view.articulated_parts["left_knee_pivot"]
    assert knee["position"] == pytest.approx((0.0, -0.275, 0.0))
    assert [part for part in spec.view.articulated_parts.values()
            if part.get("joint") == "left_hip"]


def test_scene_primary_scale_range_is_validated():
    scene = ('spec_version = 1\nname = "bad"\nprimary = "a"\n'
             '[[instances]]\nid = "a"\nmodel = "m.toml"\n'
             'position = [0, 0, 0]\nscale = 0.001\n')
    with pytest.raises(WorldSpecError, match=r"instances\[0\]\.scale"):
        parse_world_spec(scene, model_resolver=lambda _: MINIMAL)


def test_scene_props_are_explicit_and_do_not_inherit_old_camera_targets():
    scene = 'spec_version = 1\nname = "scene"\nprimary = "pot-a"\n'
    old_target = ('\n[[props]]\nid = "old-pillar"\nkind = "camera_pillar"\n'
                  'position = [0, 0, 2]\nheight = 1.4\n')
    old_marker = ('\n[[props]]\nid = "marker"\nkind = "floor_marker"\n'
                  'position = [0.6, 0.001, 0.6]\n')
    source = MINIMAL + old_target + old_marker

    def parse(props=""):
        return parse_world_spec(scene + props + PLACEMENT, model_resolver=lambda _: source)

    assert [prop.id for prop in parse_world_spec(source).props] == ["old-pillar", "marker"]
    assert [prop.id for prop in parse().props] == ["marker"]
    assert parse("props = []\n").props == ()
    explicit = parse(old_target.replace("old-pillar", "scene-pillar"))
    assert [(prop.id, prop.position) for prop in explicit.props] == [("scene-pillar", (0, 0, 2))]
    with pytest.raises(WorldSpecError, match=r"scene\.props.*duplicates"):
        parse(old_target * 2)


@pytest.mark.parametrize("entry", ["multi_model_world.toml", "autonomous_fuxi_world.toml",
                                  "sim_spider/spider_world.toml"])
def test_ordinary_spider_scenes_keep_floor_markers_but_no_camera_pillars(entry):
    demo = Path(__file__).resolve().parents[1] / "demos"
    spec = load_world_spec(demo / entry)
    assert [prop.kind for prop in spec.props] == ["floor_marker"] * 4
    assert [prop.kind for prop in _spider_spec().props] == ["floor_marker"] * 4


def test_instance_structures_require_explicit_local_resolution():
    demo = Path(__file__).resolve().parents[1] / "demos"
    entry = demo / "autonomous_fuxi_world.toml"
    with pytest.raises(WorldSpecError, match="requires a local filesystem world"):
        load_world_spec(entry, allow_structures=False)
    text = entry.read_text(encoding="utf-8")
    with pytest.raises(WorldSpecError, match="safe relative SQL path"):
        parse_world_spec(text.replace("sim_fuxi/autonomous.sql", "../outside.sql"),
                         model_resolver=lambda name: (demo / name).read_bytes(),
                         structure_resolver=lambda name: demo / name)
    world = load_world_spec(entry)
    assert world.instances[0].structure == world.instances[1].structure == demo / "sim_fuxi/autonomous.sql"
    assert world.instances[2].structure is None


@pytest.mark.parametrize("body,error", [
    ('[physics]\nbackend = "mujoco"\n', "backend"),
    ('[physics.biped]\nthigh = 0.5\n', "unknown key"),
    ('[physics.claw]\nlength = 0.02\n', "unknown key"),
    ('[physics.rigid_body]\nshape = "box"\nsize = [1, 1, 1]\n', "unknown key"),
    ('[physics]\nchassis_size = [0.1, 0.1, 0.1]\n', "unknown key"),
    ('[physics]\nchassis_mass = 1.0\n', "unknown key"),
    ('[physics]\nservo_kp = 16\n', "unknown key"),
])
def test_removed_physics_engine_fields_are_rejected(body, error):
    with pytest.raises(WorldSpecError, match=error):
        parse_world_spec(_with("\n" + body))


def test_instance_rigid_body_override_is_rejected():
    demo = Path(__file__).resolve().parents[1] / "demos"
    scene = (demo / "autonomous_fuxi_world.toml").read_text(encoding="utf-8")
    with pytest.raises(WorldSpecError, match="unknown key"):
        parse_world_spec(scene.replace('[[instances]]\nid = "fuxi-left"',
                                       '[[instances]]\nid = "fuxi-left"\nrigid_body = {shape = "box", size = [1, 1, 1]}'),
                         model_resolver=lambda name: (demo / name).read_bytes(),
                         structure_resolver=lambda name: demo / name)


def test_world_can_use_different_model_files():
    placements = PLACEMENT + PLACEMENT.replace("pot-a", "crate-b").replace("pot.toml", "crate.toml")
    definitions = {"models/pot.toml": MODEL,
                   "models/crate.toml": MODEL.replace("parts.pot", "parts.crate")
                                             .replace("cylinder", "cube")}
    first, second = parse_world_spec(_with(placements), model_resolver=definitions.__getitem__).instances
    assert first.parts["pot"]["primitive"] == "cylinder"
    assert second.parts["crate"]["primitive"] == "cube"


def test_the_shipped_example_parses():
    spec = load_world_spec(EXAMPLE)
    assert spec.name == "sim-spider"
    assert len(spec.shape.joints) == 14
    assert len(spec.shape.legs) == 4
    assert len(spec.bindings) == 14
    assert len(spec.devices) == 3


def test_the_example_matches_the_built_in_spider_world():
    """The documented example and the built-in profile must not drift apart."""
    parsed = load_world_spec(EXAMPLE)
    built = _spider_spec()
    assert _joints(parsed) == _joints(built)
    assert _legs(parsed) == _legs(built)
    assert _devices(parsed) == _devices(built)
    assert _bindings(parsed) == _bindings(built)
    assert _props(parsed) == _props(built)
    assert parsed.camera == built.camera
    assert parsed.view.order == built.view.order
    assert parsed.view.parts == built.view.parts


def test_a_loaded_spec_builds_the_same_rig_as_the_built_in_profile():
    loaded = build_rig_from_spec(load_world_spec(EXAMPLE))
    built = build_rig("spider")
    assert loaded.world.joints == built.world.joints
    assert loaded.world.snapshot() == built.world.snapshot()
    assert loaded.devices() == built.devices()


def test_an_unknown_top_level_key_is_rejected():
    with pytest.raises(WorldSpecError, match="unknown key"):
        parse_world_spec(_with("\nnot_a_field = 1\n"))


def test_an_unsupported_version_is_rejected():
    with pytest.raises(WorldSpecError, match="not supported"):
        parse_world_spec(MINIMAL.replace("spec_version = 1", "spec_version = 2"))


def test_a_missing_name_is_rejected():
    with pytest.raises(WorldSpecError, match="requires 'name'"):
        parse_world_spec(MINIMAL.replace('name = "unit"\n', ""))


def test_a_duplicate_joint_id_is_rejected():
    body = '[[joints]]\nid = "a"\nindex = 1\nneutral = 0.0\nrole = "aux"\n'
    with pytest.raises(WorldSpecError, match="duplicates"):
        parse_world_spec(_with(body))


def test_joint_indexes_must_cover_the_range():
    body = '[[joints]]\nid = "b"\nindex = 0\nneutral = 0.0\nrole = "aux"\n'
    with pytest.raises(WorldSpecError, match="duplicates"):
        parse_world_spec(_with(body))


def test_a_dangling_binding_joint_is_rejected():
    body = """\
[[devices]]
id = "d"
type = "servo_bank"
bus = "i2c"
path = "sim://x"
address = "0x20"
[[bindings]]
device = "d"
channel = 1
joint = "nope"
"""
    with pytest.raises(WorldSpecError, match="unknown joint"):
        parse_world_spec(_with(body))


def test_a_dangling_binding_device_is_rejected():
    body = '[[bindings]]\ndevice = "nope"\nchannel = 1\njoint = "a"\n'
    with pytest.raises(WorldSpecError, match="unknown device"):
        parse_world_spec(_with(body))


def test_a_duplicate_bus_slot_is_rejected():
    body = """\
[[devices]]
id = "one"
type = "servo_bank"
bus = "i2c"
path = "sim://x"
address = "0x20"
[[devices]]
id = "two"
type = "servo_bank"
bus = "i2c"
path = "sim://x"
address = "0x20"
"""
    with pytest.raises(WorldSpecError, match="duplicates bus slot"):
        parse_world_spec(_with(body))


def test_an_unknown_component_type_is_rejected():
    body = ('[[devices]]\nid = "d"\ntype = "laser"\nbus = "i2c"\n'
            'path = "sim://x"\naddress = "0x20"\n')
    with pytest.raises(WorldSpecError, match="must be one of"):
        parse_world_spec(_with(body))


def test_a_physical_bus_path_is_rejected():
    body = ('[[devices]]\nid = "d"\ntype = "servo_bank"\nbus = "i2c"\n'
            'path = "/dev/i2c-1"\naddress = "0x20"\n')
    with pytest.raises(WorldSpecError, match="must be a sim:// bus"):
        parse_world_spec(_with(body))


def test_an_unknown_colour_is_rejected():
    body = ('[[props]]\nid = "p"\nkind = "floor_marker"\n'
            'position = [0.0, 0.0, 0.0]\ncolor = "hotpink"\n')
    with pytest.raises(WorldSpecError, match="must be one of"):
        parse_world_spec(_with(body))


def test_an_out_of_range_number_is_rejected():
    with pytest.raises(WorldSpecError, match="must be <="):
        parse_world_spec(MINIMAL.replace('name = "unit"', 'name = "unit"\ndt = 5.0'))


def test_a_leg_referencing_an_unknown_joint_is_rejected():
    body = ('[[legs]]\nid = "l"\nyaw = 0.0\nhip_x = 0.0\nhip_z = 0.0\n'
            'joints = ["a", "b", "c"]\n')
    with pytest.raises(WorldSpecError, match="unknown joint"):
        parse_world_spec(_with(body))


def test_a_support_group_referencing_an_unknown_leg_is_rejected():
    body = '[physics]\nsupport_groups = { left = ["nope"] }\n'
    with pytest.raises(WorldSpecError, match="unknown leg"):
        parse_world_spec(_with(body))


def test_a_camera_referencing_an_unknown_joint_is_rejected():
    body = '[camera]\nyaw_joint = "nope"\n'
    with pytest.raises(WorldSpecError, match="unknown joint"):
        parse_world_spec(_with(body))


def test_too_many_props_are_rejected():
    body = ('[limits]\nmax_props = 1\n'
            '[[props]]\nid = "p1"\nkind = "floor_marker"\nposition = [0.0, 0.0, 0.0]\n'
            '[[props]]\nid = "p2"\nkind = "floor_marker"\nposition = [1.0, 0.0, 0.0]\n')
    with pytest.raises(WorldSpecError, match="over the limit"):
        parse_world_spec(_with(body))


def test_too_many_joints_are_rejected():
    body = ('[limits]\nmax_joints = 1\n'
            '[[joints]]\nid = "b"\nindex = 1\nneutral = 0.0\nrole = "aux"\n')
    with pytest.raises(WorldSpecError, match="over the limit"):
        parse_world_spec(_with(body))


def test_a_missing_file_is_reported():
    with pytest.raises(WorldSpecError, match="cannot read world spec"):
        load_world_spec(EXAMPLE.with_name("does-not-exist.toml"))


def test_broken_toml_is_reported():
    with pytest.raises(WorldSpecError, match="not valid TOML"):
        parse_world_spec("spec_version = \n")


def test_a_spec_may_not_carry_a_code_path():
    """No key may smuggle in a path, a URL or an import."""
    with pytest.raises(WorldSpecError, match="unknown key"):
        parse_world_spec(_with('\nsource = "https://example.com/world"\n'))


# ------------------------------------------------------- structure topology

PHYSICAL_STRUCTURE = """\
CREATE TABLE I2C (name String, path String);
INSERT INTO I2C (name, path) VALUES ('i2c-1', '/dev/i2c-1');
CREATE TABLE PCA9685 (name String, I2C String, address String);
INSERT INTO PCA9685 (name, I2C, address) VALUES ('pca9685-0', '$i2c-1', '0x40');
CREATE TABLE Servo (name String, max String, min String, offset String,
                    controller String, channel String);
INSERT INTO Servo (name, max, min, offset, controller, channel)
  VALUES ('s1', 90, -, -5, 'pca9685-0', 11);
INSERT INTO Servo (name, max, min, offset, controller, channel)
  VALUES ('s2', -180, -, 0, 'pca9685-0', 12);
"""

DEMO_STRUCTURE = (Path(__file__).resolve().parents[1] / "demos" / "sim_spider"
                  / "spider_sim.sql").read_text(encoding="utf-8")

_MODULE_PATHS = [Path(__file__).resolve().parents[1] / "demos" / "sim_spider" / "modules",
                  Path(__file__).resolve().parent / "fixtures" / "basic"]

# A spec whose joint matches the structure below.
STRUCT_SPEC = """\
spec_version = 1
name = "unit"
[[joints]]
id = "s1"
index = 0
neutral = 0.0
role = "hip"
"""


def test_a_structure_yields_its_topology():
    topology = parse_structure_topology(PHYSICAL_STRUCTURE)
    assert topology.servo_names == ("s1", "s2")
    assert topology.controllers == (("pca9685-0", "i2c-1", "0x40"),)
    assert topology.buses == (("i2c-1", "/dev/i2c-1"),)
    assert topology.bus_path("i2c-1") == "/dev/i2c-1"


def test_a_physical_bus_needs_an_explicit_mapping():
    """A simulation cannot open /dev/i2c-1, so the mapping must be stated."""
    with pytest.raises(WorldSpecError, match="which a simulation cannot open"):
        apply_structure(parse_world_spec(STRUCT_SPEC), PHYSICAL_STRUCTURE)


def test_a_mapped_bus_becomes_a_simulation_bus():
    merged = apply_structure(parse_world_spec(STRUCT_SPEC), PHYSICAL_STRUCTURE,
                             bus_map={"i2c-1": "sim://spider"})
    assert [(d.id, d.type, d.path, d.address) for d in merged.devices] == [
        ("pca9685-0", "pca9685", "sim://spider", 0x40)]
    assert [(b.device, b.channel, b.joint) for b in merged.bindings] == [
        ("pca9685-0", 11, "s1"), ("pca9685-0", 12, "s2")]


def test_builtin_spider_geometry_does_not_pin_structure_wiring():
    from pymybot.sim import build_robot_rig

    sql = DEMO_STRUCTURE.replace("'0x40'", "'0x41'").replace("11);", "0);")
    rig = build_robot_rig(sql)
    chip = rig.device("i2c", 0x41, "sim://spider")
    assert chip.channels[0] == rig.world.shape.joint_index("s1")
    assert len(rig.world.shape.legs) == 4


def test_merged_structure_rejects_duplicate_bus_slots():
    sql = PHYSICAL_STRUCTURE + """
        INSERT INTO PCA9685 (name, I2C, address) VALUES ('second', '$i2c-1', '0x40');
    """
    with pytest.raises(WorldSpecError, match="second.*share bus slot"):
        apply_structure(parse_world_spec(STRUCT_SPEC), sql,
                        bus_map={"i2c-1": "sim://spider"})


def test_merged_structure_rejects_duplicate_channels():
    sql = PHYSICAL_STRUCTURE.replace("'pca9685-0', 12", "'pca9685-0', 11")
    with pytest.raises(WorldSpecError, match="share channel"):
        apply_structure(parse_world_spec(STRUCT_SPEC), sql,
                        bus_map={"i2c-1": "sim://spider"})


def test_the_structure_owns_the_joint_count():
    merged = apply_structure(parse_world_spec(STRUCT_SPEC), PHYSICAL_STRUCTURE,
                             bus_map={"i2c-1": "sim://spider"})
    assert [joint.id for joint in merged.shape.joints] == ["s1", "s2"]


def test_a_structure_keeps_a_joint_rate_override():
    spec = parse_world_spec(STRUCT_SPEC.replace('role = "hip"',
                                                 'role = "hip"\nmax_rate = 42'))
    merged = apply_structure(spec, PHYSICAL_STRUCTURE,
                             bus_map={"i2c-1": "sim://spider"})
    assert [joint.max_rate for joint in merged.shape.joints] == [42.0, None]


def test_a_spec_may_not_invent_a_joint():
    spec = parse_world_spec(STRUCT_SPEC + '\n[[joints]]\nid = "ghost"\nindex = 1\n'
                             'neutral = 0.0\nrole = "aux"\n')
    with pytest.raises(WorldSpecError, match="joints the structure does not have"):
        apply_structure(spec, PHYSICAL_STRUCTURE, bus_map={"i2c-1": "sim://spider"})


def test_a_conflicting_binding_is_rejected():
    """The spec may be self-consistent and still contradict the structure."""
    spec = parse_world_spec(STRUCT_SPEC + '\n[[joints]]\nid = "s2"\nindex = 1\n'
                             'neutral = 0.0\nrole = "aux"\n\n'
                             '[[devices]]\nid = "pca9685-0"\ntype = "pca9685"\n'
                             'bus = "i2c"\npath = "sim://spider"\naddress = "0x40"\n\n'
                             '[[bindings]]\ndevice = "pca9685-0"\nchannel = 11\njoint = "s2"\n')
    with pytest.raises(WorldSpecError, match="the structure drives"):
        apply_structure(spec, PHYSICAL_STRUCTURE, bus_map={"i2c-1": "sim://spider"})


def test_a_conflicting_controller_address_is_rejected():
    spec = parse_world_spec(STRUCT_SPEC + '\n[[devices]]\nid = "pca9685-0"\n'
                             'type = "pca9685"\nbus = "i2c"\npath = "sim://spider"\n'
                             'address = "0x41"\n')
    with pytest.raises(WorldSpecError, match="but the structure says"):
        apply_structure(spec, PHYSICAL_STRUCTURE, bus_map={"i2c-1": "sim://spider"})


def test_a_structure_and_a_spec_build_the_same_world_as_the_built_in_one():
    """The demo structure plus the demo spec must rebuild the built-in rig."""
    spec = load_world_spec(EXAMPLE)
    merged = build_rig_from_spec(spec, structure=DEMO_STRUCTURE)
    built = build_rig("spider")
    assert merged.world.snapshot() == built.world.snapshot()
    assert merged.devices() == built.devices()


def test_the_demo_structure_topology_matches_the_built_in_world():
    topology = parse_structure_topology(DEMO_STRUCTURE)
    built = _spider_spec()
    assert len(topology.servos) == 14
    assert topology.controllers == (("pca9685-0", "i2c-sim", "0x40"),)
    # Every channel the structure declares reaches a joint of the built-in body.
    channels = {binding.channel: binding.joint for binding in built.bindings}
    for _name, _max, _min, _offset, _controller, channel in topology.servos:
        assert int(channel) in channels


def test_a_robot_builds_its_world_from_a_spec():
    """The Robot takes a world spec and assembles the rig from it."""
    from pymybot.robot import Robot
    structure = DEMO_STRUCTURE
    spec = load_world_spec(EXAMPLE)
    robot = Robot(structure, module_paths=_MODULE_PATHS, world_spec=spec)
    assert robot.sim is not None
    assert robot.sim.world.snapshot() == build_rig("spider").world.snapshot()
    assert robot.sim.devices() == build_rig("spider").devices()


def test_a_robot_without_a_world_keeps_the_default_profile():
    from pymybot.robot import Robot
    robot = Robot(DEMO_STRUCTURE, module_paths=_MODULE_PATHS)
    assert robot.sim is None
    assert robot.hal.sim.world.snapshot() == build_rig("spider").world.snapshot()


