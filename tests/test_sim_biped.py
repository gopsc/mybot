"""Dynamic MuJoCo biped schema, physics and visual pose tests."""
import math
from pathlib import Path

import pytest

from pymybot.world_spec import (WorldSpecError, apply_structure, load_world_spec,
                                parse_world_spec)

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "demos" / "sim_hero" / "hero.toml"
SQL = (ROOT / "demos" / "sim_hero" / "hero_sim.sql").read_text(encoding="utf-8")


def _scene(scale=1.0, backend="mujoco", position_y=None):
    if position_y is None:
        position_y = 0.88 * scale
    return ('spec_version = 1\nname = "biped-test"\nprimary = "hero"\n'
            '[physics]\nbackend = "%s"\n'
            '[[instances]]\nid = "hero"\nmodel = "sim_hero/hero.toml"\n'
            'position = [0.0, %.6f, 0.0]\nscale = %s\n'
            % (backend, position_y, scale))


def _parse_scene(scale=1.0):
    return parse_world_spec(
        _scene(scale), model_resolver=lambda path: (ROOT / "demos" / path).read_bytes())


def test_biped_spec_defaults_scale_and_visual_pivots():
    spec = load_world_spec(HERO)
    biped = spec.shape.physics.biped
    assert biped is not None
    assert biped["thigh"] == pytest.approx(0.55)
    assert biped["shin"] == pytest.approx(0.23)
    assert biped["ankle_height"] == pytest.approx(0.12)
    assert biped["hip_height"] == pytest.approx(0.90)
    assert biped["foot_length"] == pytest.approx(0.80)
    assert biped["foot_width"] == pytest.approx(0.50)
    assert biped["waist_sway"] == pytest.approx(0.20)
    assert biped["turn_deadband"] == pytest.approx(0.12)
    assert biped["turn_gain"] == pytest.approx(2.9)
    assert biped["turn_kp"] == pytest.approx(8.0)
    assert biped["turn_kd"] == pytest.approx(0.5)
    assert biped["turn_torque"] == pytest.approx(2.0)
    assert biped["turn_stance_gain"] == pytest.approx(0.6)
    internal = ["waist_roll", "waist_pitch", "attack_yaw", "attack_pitch",
                "attack_stance", "attack_side"]
    assert [joint.id for joint in spec.shape.joints[6:]] == internal
    assert all(joint.internal for joint in spec.shape.joints[6:])
    merged = apply_structure(spec, SQL)
    assert [joint.id for joint in merged.shape.joints[6:]] == internal
    assert spec.view.articulated_parts["left_knee_pivot"]["axis"] == "x"
    assert spec.view.articulated_parts["left_ankle_pivot"]["joint"] == "left_foot"
    assert spec.view.articulated_parts["left_ankle_pivot"]["axis"] == "x"
    assert spec.view.articulated_parts["waist_pivot"]["joint"] == "waist_roll"
    assert spec.view.articulated_parts["chest_pivot"]["joint"] == "waist_pitch"
    assert spec.view.articulated_parts["torso_pivot"]["parent"] == "chest_pivot"
    assert spec.view.articulated_parts["torso_pivot"]["joint"] == "attack_stance"
    assert spec.view.articulated_parts["strike_slide"]["parent"] == "chest_pivot"
    assert spec.view.articulated_parts["strike_slide"]["joint"] == "attack_side"
    assert spec.view.articulated_parts["strike_slide"]["axis"] == "none"
    assert spec.view.articulated_parts["strike_slide"]["slide"] == pytest.approx(
        (0.001, 0.0, 0.0))
    assert spec.view.articulated_parts["strike_aim"]["parent"] == "strike_slide"
    assert spec.view.articulated_parts["strike_aim"]["joint"] == "attack_yaw"
    assert spec.view.articulated_parts["strike_pivot"]["parent"] == "strike_aim"
    assert spec.view.articulated_parts["strike_pivot"]["joint"] == "attack_pitch"
    assert spec.view.articulated_parts["left_arm_pivot"]["parent"] == "strike_pivot"
    assert spec.view.articulated_parts["right_arm_pivot"]["parent"] == "strike_pivot"
    assert spec.view.articulated_parts["spear_pivot"]["parent"] == "strike_pivot"
    assert spec.view.articulated_parts["spear_shaft"]["parent"] == "spear_pivot"
    assert spec.view.articulated_parts["shirt"]["parent"] == "torso_pivot"
    assert spec.view.articulated_parts["left_sleeve"]["parent"] == "chest_pivot"

    scaled = _parse_scene(0.5)
    sb = scaled.shape.physics.biped
    for key in ("thigh", "shin", "ankle_height", "hip_height",
                "foot_length", "foot_width", "foot_height", "foot_forward"):
        assert sb[key] == pytest.approx(biped[key] * 0.5)
    # Masses, gains and controller parameters are authored at unit scale and
    # scaled/derived by the MuJoCo backend, not rewritten by _scale_physics.
    assert sb["pelvis_mass"] == pytest.approx(biped["pelvis_mass"])
    assert sb["kp"] == pytest.approx(biped["kp"])
    assert scaled.shape.physics.stand_height == pytest.approx(0.44)
    waist = scaled.view.articulated_parts["waist_pivot"]
    assert waist["position"] == pytest.approx((0.0, 0.49, 0.0))
    assert scaled.view.articulated_parts["strike_slide"]["slide"] == pytest.approx(
        (0.0005, 0.0, 0.0))
    ankle = scaled.view.articulated_parts["left_ankle_pivot"]
    assert ankle["position"] == pytest.approx((0.0, -0.115, 0.0))


def test_biped_table_is_strict_and_requires_two_legs():
    text = HERO.read_text(encoding="utf-8")
    with pytest.raises(WorldSpecError, match="unknown key"):
        parse_world_spec(text.replace("foot_width = 0.50", "foot_width = 0.50\nbogus = 1"),
                         model_resolver=lambda path: (ROOT / "demos" / path).read_bytes())
    with pytest.raises(WorldSpecError, match="hip_height must equal"):
        parse_world_spec(text.replace("hip_height = 0.90", "hip_height = 0.95"))
    one_leg = '''spec_version = 1
name = "one-leg"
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
hip_z = 0.0
joints = ["left_hip", "left_knee", "left_foot"]
[physics]
friction = 4.0
stand_height = 0.88
[physics.biped]
'''
    with pytest.raises(WorldSpecError, match="exactly two legs"):
        parse_world_spec(one_leg)


def test_biped_stand_and_walkable_world_uses_real_mujoco_contacts():
    pytest.importorskip("mujoco")
    for scale in (1.0, 0.25):
        spec = _parse_scene(scale)
        from pymybot.sim import build_rig_from_spec
        rig = build_rig_from_spec(spec, structure=SQL)
        world = rig.world
        engine = world._engine
        assert engine.biped
        # A free joint: the body is held up by contacts rather than a kinematic
        # height rule.
        assert engine.model.body_jntnum[1] == 1
        assert engine.model.body_dofnum[1] == 6
        for _ in range(180):
            world.step(1.0 / 60.0)
        snapshot = world.snapshot()
        assert world.contact
        assert world.y == pytest.approx(0.88 * scale, abs=0.02 * scale)
        assert abs(world.roll) + abs(world.pitch) < 0.05
        assert snapshot["joints"][:6] == pytest.approx([90.0] * 6, abs=1.0)
        assert snapshot["joints"][6:] == pytest.approx([0.0] * 6, abs=1.0)
        assert len(snapshot["robot_geometry"]["links"]) == 4


def test_hero_model_binds_walk_stand_and_turn_keys():
    spec = load_world_spec(HERO)
    rules = {rule.key: (rule.script, rule.mode, rule.final) for rule in spec.events}
    assert rules["w"] == ("hero/walk.mt", "keep", "hero/stand.mt")
    assert rules["Space"] == ("hero/stand.mt", "keep", "")
    assert rules["a"] == ("hero/left-turn.mt", "press", "")
    assert rules["d"] == ("hero/right-turn.mt", "press", "")
    assert rules["j"] == ("hero/attack.mt", "press", "")


def test_two_hand_spear_and_waist_pivot_are_one_articulated_pose():
    spec = load_world_spec(HERO)
    from pymybot.mujoco_camera import _part_transforms

    nodes = []
    for name, part in spec.view.articulated_parts.items():
        joint = part.get("joint")
        joint_index = spec.shape.joint_index(joint) if joint else None
        zero = spec.shape.joint_by_id(joint).neutral if joint else 0.0
        nodes.append({**part, "id": name, "jointIndex": joint_index, "zero": zero})
    joints = [joint.neutral for joint in
              sorted(spec.shape.joints, key=lambda joint: joint.index)]
    waist_roll_index = spec.shape.joint_index("waist_roll")
    waist_pitch_index = spec.shape.joint_index("waist_pitch")
    attack_indices = {joint.id: joint.index for joint in spec.shape.joints
                      if joint.id in ("attack_yaw", "attack_pitch",
                                      "attack_stance", "attack_side")}

    def transforms(values):
        return {part["id"]: (position, rotation)
                for part, position, rotation in _part_transforms(nodes, values)}

    attack_pose = list(joints)
    attack_pose[attack_indices["attack_yaw"]] = -10.0
    attack_pose[attack_indices["attack_pitch"]] = 84.0
    attack_pose[attack_indices["attack_stance"]] = 70.0
    attack_pose[attack_indices["attack_side"]] = 100.0
    waist_pose = list(joints)
    waist_pose[waist_roll_index] += 9.0
    waist_pose[waist_pitch_index] += 4.0
    stance_pose = list(joints)
    stance_pose[attack_indices["attack_stance"]] = 70.0
    slide_pose = list(joints)
    slide_pose[attack_indices["attack_side"]] = 100.0
    desired_bottom = 0.305
    for pose_values in (joints, waist_pose, attack_pose):
        table = transforms(pose_values)
        shaft_pos, shaft_rot = table["spear_shaft"]
        shaft_up = shaft_rot[:, 1]
        shaft_half = spec.view.articulated_parts["spear_shaft"]["scale"][1] * 0.05
        if pose_values is joints:
            assert shaft_pos[1] - shaft_half == pytest.approx(desired_bottom, abs=1e-6)
            assert shaft_pos[1] - shaft_half > 0.2
        for hand in ("left_hand", "right_hand"):
            hand_pos, _ = table[hand]
            offset = shaft_rot.T @ (hand_pos - shaft_pos)
            # Both hands lie on the shaft's local Y axis (no lateral/forward gap).
            assert offset[0] == pytest.approx(0.0, abs=1e-4)
            assert offset[2] == pytest.approx(0.0, abs=1e-4)
        assert (table["left_hand"][0] - table["right_hand"][0]) @ shaft_up > 0.1
        if pose_values is attack_pose:
            # The strike swings the shared arm/spear carrier forward almost
            # horizontally while the two-hand grip stays rigid.
            assert shaft_up[1] < 0.2 and shaft_up[2] > 0.9
            tip = shaft_pos + shaft_up * shaft_half
            assert tip[2] > 0.7 and tip[1] > 0.8
            # Side stance + lateral slide keep the whole shaft clear of the
            # shirt ellipsoid instead of passing through the torso.
            shirt_pos, shirt_rot = table["shirt"]
            axes = spec.view.articulated_parts["shirt"]["scale"]
            for step in range(-40, 41):
                point = shaft_pos + shaft_up * (step * shaft_half / 40.0)
                local = shirt_rot.T @ (point - shirt_pos)
                assert sum((local[k] / (axes[k] * 0.05)) ** 2 for k in range(3)) > 1.0
    rest = transforms(joints)
    posed = transforms(waist_pose)
    assert (posed["left_hand"][0] - rest["left_hand"][0]).dot(
        posed["spear_shaft"][0] - rest["spear_shaft"][0]) > 0
    # The upper body rotates around the waist joint instead of sliding.
    assert abs(rest["head"][0][1] - posed["head"][0][1]) > 0.01
    assert abs(rest["left_hand"][0][0] - posed["left_hand"][0][0]) > 0.005
    # The bladed stance turns torso/head without moving the arms or spear.
    stance = transforms(stance_pose)
    assert abs(stance["collar_left"][0][0] - rest["collar_left"][0][0]) > 0.05
    assert abs(stance["head"][1][0, 2] - rest["head"][1][0, 2]) > 0.1
    assert stance["left_hand"][0] == pytest.approx(rest["left_hand"][0], abs=1e-6)
    # The lateral carrier slide shifts both hands and the spear together.
    slid = transforms(slide_pose)
    shifted = slid["spear_shaft"][0] - rest["spear_shaft"][0]
    assert shifted == pytest.approx((0.1, 0.0, 0.0), abs=1e-6)
    for hand in ("left_hand", "right_hand"):
        assert slid[hand][0] - rest[hand][0] == pytest.approx(
            (0.1, 0.0, 0.0), abs=1e-6)
