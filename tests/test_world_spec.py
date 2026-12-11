"""World spec parsing and strict validation.

A spec is data an operator (or a dnfs tree) hands to the simulator, so the
parser is the trust boundary: it must reject anything it does not fully
understand rather than half-load a world.
"""
from pathlib import Path

import pytest

from pymybot.sim import build_rig, build_rig_from_spec, _spider_spec
from pymybot.world_spec import (WorldSpecError, load_world_spec,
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


def test_a_minimal_spec_parses():
    spec = parse_world_spec(MINIMAL)
    assert spec.name == "unit"
    assert len(spec.shape.joints) == 1
    assert spec.shape.joints[0].id == "a"
    assert spec.shape.neutrals == [0.0]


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
