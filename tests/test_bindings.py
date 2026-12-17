import pytest

from pymybot.bindings import BindingError, load_bindings, parse_bindings


def test_parse_key_and_camera_rules():
    rules = parse_bindings("""
spec_version = 1
name = "demo"

[[binding]]
event = "key"
key = "Ctrl+1"
script = "std.mt"
vars = {SPEED = "30"}

[[binding]]
event = "camera_orbit"
script = "head-mv.mt"
throttle_ms = 120
deadzone_deg = 0.5
yaw_var = "H"
pitch_var = "V"
""")
    assert [rule.event for rule in rules] == ["key", "camera_orbit"]
    assert rules[0].key == "Ctrl+1" and rules[0].vars == {"SPEED": "30"}
    assert rules[1].throttle_ms == 120 and rules[1].yaw_var == "H" and rules[1].pitch_var == "V"


@pytest.mark.parametrize("document", [
    "spec_version = 2",
    "spec_version = 1",
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "std.mt"\nexec = "x"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "../std.mt"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "/abs/std.mt"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "std.py"',
    'spec_version = 1\n[[binding]]\nevent = "nope"\nscript = "std.mt"',
    'spec_version = 1\n[[binding]]\nevent = "mouse"\nscript = "a.mt"',
    'spec_version = 1\n[[binding]]\nevent = "mouse"\nbutton = "side"\nscript = "a.mt"',
    'spec_version = 1\n[[binding]]\nevent = "mouse"\nbutton = "right"\nscript = "a.mt"\nkey = "F1"',
    'spec_version = 1\n[[binding]]\nevent = "mouse"\nbutton = "right"\nscript = "a.mt"\nfollow = true',
    'spec_version = 1\n[[binding]]\nevent = "mouse"\nbutton = "right"\nscript = "a.mt"\nfinal = "b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "mouse"\nbutton = "right"\nscript = "a.mt"\n[[binding]]\nevent = "mouse"\nbutton = "right"\nscript = "b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nbutton = "right"\nscript = "a.mt"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\nbutton = "right"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "std.mt"\nkey = "F1"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "std.mt"\nthrottle_ms = 1',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "std.mt"\nyaw_var = "H"\npitch_var = "H"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n[[binding]]\nevent = "key"\nkey = "CTRL+1"\nscript = "b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\n[[binding]]\nevent = "camera_orbit"\nscript = "b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+Alt+Shift+Meta+F36"\nscript = "a.mt"',
    # A press-mode rule has nothing to run after the key goes up.
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "a.mt"\nfinal = "b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "a.mt"\nmode = "hold"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\nmode = "keep"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\nfinal = "b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "a.mt"\nmode = "keep"\nfinal = "../b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "a.mt"\nfollow = true',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nfollow = true\nscript = "a.mt"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nfollow = "yes"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nfollow = true\nvars = {SPEED = "30"}',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nfollow = true\nyaw_var = "H"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nfollow = true\n[[binding]]\nevent = "camera_orbit"\nscript = "b.mt"',
])
def test_rejects_bad_documents(document):
    with pytest.raises(BindingError):
        parse_bindings(document)


def test_parse_mouse_rules_and_button_modes():
    rules = parse_bindings("""
spec_version = 1

[[binding]]
event = "mouse"
button = "right"
script = "attack.mt"

[[binding]]
event = "mouse"
button = "middle"
script = "walk.mt"
mode = "keep"
final = "stand.mt"
vars = {SPEED = "30"}
""")
    attack, walk = rules
    assert (attack.event, attack.button, attack.key) == ("mouse", "right", "")
    assert (attack.script, attack.mode) == ("attack.mt", "press")
    assert attack.as_dict()["button"] == "right"
    assert (walk.button, walk.mode, walk.final) == ("middle", "keep", "stand.mt")
    assert walk.vars == {"SPEED": "30"}


def test_parse_combo_rule_with_own_script_and_move(tmp_path):
    (tmp_path / "walk-fl.mt").write_text("@Action\nx;1;@\n", encoding="utf-8")
    rule = parse_bindings("""
spec_version = 1
[[binding]]
event = "combo"
keys = ["w", "a"]
script = "walk-fl.mt"
mode = "keep"
final = "walk-fl.mt"
move = { forward = 0.6, right = -0.3 }
""", scripts_dir=tmp_path)[0]
    assert rule.event == "combo" and rule.keys == ("w", "a")
    assert rule.script == "walk-fl.mt" and rule.final == "walk-fl.mt"
    assert rule.mode == "keep"
    assert rule.move == {"forward": 0.6, "right": -0.3}
    assert rule.as_dict()["keys"] == ["w", "a"]
    assert rule.as_dict()["move"] == {"forward": 0.6, "right": -0.3}


@pytest.mark.parametrize("document", [
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "a"]\nscript = "a.mt"',
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "a"]\nscript = "a.mt"\nmode = "press"',
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w"]\nscript = "a.mt"\nmode = "keep"',
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "w"]\nscript = "a.mt"\nmode = "keep"',
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "Ctrl+a"]\nscript = "a.mt"\nmode = "keep"',
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "a"]\nmode = "keep"',
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "a"]\nscript = "a.mt"\nmode = "keep"\nkey = "w"',
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "a"]\nscript = "a.mt"\nmode = "keep"\nbutton = "left"',
    'spec_version = 1\n[[binding]]\nevent = "combo"\nkeys = ["w", "a"]\nscript = "a.mt"\nmode = "keep"\n'
    '[[binding]]\nevent = "combo"\nkeys = ["a", "w"]\nscript = "b.mt"\nmode = "keep"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\nkeys = ["w", "a"]',
])
def test_rejects_bad_combo_rules(document):
    with pytest.raises(BindingError):
        parse_bindings(document)


def test_parse_keep_movement_rule_with_and_without_animation_script(tmp_path):
    (tmp_path / "walk.mt").write_text("@Action\nx;1;@\n", encoding="utf-8")
    rules = parse_bindings("""
spec_version = 1

[[binding]]
event = "key"
key = "w"
script = "walk.mt"
mode = "keep"
final = "walk.mt"
move = { forward = 0.6 }

[[binding]]
event = "mouse"
button = "middle"
mode = "keep"
move = { right = -0.3, yaw_rate = 100 }
""", scripts_dir=tmp_path)
    walk, strafe = rules
    assert walk.move == {"forward": 0.6}
    assert walk.script == "walk.mt" and walk.final == "walk.mt"
    assert walk.as_dict()["move"] == {"forward": 0.6}
    assert strafe.script == "" and strafe.final == ""
    assert strafe.move == {"right": -0.3, "yaw_rate": 100.0}


@pytest.mark.parametrize("document", [
    # Movement is a held control, never a press-mode one-shot.
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nscript = "a.mt"\nmove = { forward = 0.6 }',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nmove = { forward = 0.6 }',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nmode = "keep"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nmode = "keep"\nmove = { sideways = 1 }',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nmode = "keep"\nmove = { forward = true }',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nmode = "keep"\nmove = { forward = nan }',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nmode = "keep"\nmove = { forward = 0 }',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nmode = "keep"\nmove = { forward = 101 }',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "w"\nmode = "keep"\nmove = { yaw_rate = 3601 }',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\nmove = { forward = 1 }',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nfollow = true\nmove = { forward = 1 }',
])
def test_rejects_bad_move_rules(document):
    with pytest.raises(BindingError):
        parse_bindings(document)


def test_parse_camera_follow_rule_without_script():
    rules = parse_bindings("""
spec_version = 1

[[binding]]
event = "camera_orbit"
follow = true
throttle_ms = 40
deadzone_deg = 0.5
""")
    rule = rules[0]
    assert rule.event == "camera_orbit" and rule.follow is True
    assert rule.script == "" and rule.vars == {}
    assert (rule.throttle_ms, rule.deadzone_deg) == (40, 0.5)
    assert rule.as_dict()["follow"] is True


def test_camera_follow_does_not_resolve_a_script_file(tmp_path):
    rule = parse_bindings('spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nfollow = true',
                          scripts_dir=tmp_path)[0]
    assert rule.follow and rule.script == ""


def test_parse_keep_mode_with_final_action():
    rules = parse_bindings("""
spec_version = 1

[[binding]]
event = "key"
key = "Ctrl+1"
script = "walk.mt"
mode = "keep"
final = "stand.mt"
vars = {SPEED = "30"}

[[binding]]
event = "key"
key = "Ctrl+2"
script = "sit.mt"
""")
    keep, press = rules
    assert (keep.mode, keep.final, keep.script) == ("keep", "stand.mt", "walk.mt")
    assert keep.vars == {"SPEED": "30"}
    # The default stays press, so existing configs keep their one-shot meaning.
    assert (press.mode, press.final) == ("press", "")


def test_keep_mode_without_final_is_allowed():
    rule = parse_bindings('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\n'
                          'script = "a.mt"\nmode = "keep"')[0]
    assert (rule.mode, rule.final) == ("keep", "")


def test_keep_final_must_exist_under_the_scripts_root(tmp_path):
    (tmp_path / "walk.mt").write_text("@Action\nx;1;@\n", encoding="utf-8")
    document = 'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "walk.mt"\n' \
               'mode = "keep"\nfinal = "stand.mt"'
    with pytest.raises(BindingError):
        parse_bindings(document, scripts_dir=tmp_path)
    (tmp_path / "stand.mt").write_text("@Action\nx;1;@\n", encoding="utf-8")
    assert parse_bindings(document, scripts_dir=tmp_path)[0].final == "stand.mt"


def test_script_root_is_enforced(tmp_path):
    (tmp_path / "std.mt").write_text("@Action\nx;1;@\n", encoding="utf-8")
    assert parse_bindings('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "std.mt"',
                          scripts_dir=tmp_path)[0].script == "std.mt"
    with pytest.raises(BindingError):
        parse_bindings('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "missing.mt"',
                       scripts_dir=tmp_path)


def test_script_duration_estimation_sums_inherited_timer_delays():
    from pathlib import Path

    from pymybot.bindings import estimate_script_duration_ms

    assert estimate_script_duration_ms(
        "@Action\na.p beat.delay;\n1 100;\n2 -;\n3 50;\n@\n") == 250
    assert estimate_script_duration_ms("@Action\na.p;\n1;\n@\n") == 0
    assert estimate_script_duration_ms(
        "@Action\n@while(1==1)\na.p beat.delay;\n1 100;\n@\n@\n@\n") == 0
    assert estimate_script_duration_ms(
        "@Action\na.p beat.delay;\n1 $(DELAY);\n@\n") == 0
    root = Path(__file__).resolve().parents[1]
    attack = root / "demos" / "sim_hero" / "scripts" / "attack.mt"
    assert estimate_script_duration_ms(attack.read_text(encoding="utf-8")) == 1250


def test_load_bindings_from_cache(tmp_path):
    path = tmp_path / "bindings.toml"
    path.write_text('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F2"\nscript = "a.mt"\n',
                    encoding="utf-8")
    assert load_bindings(path)[0].key == "F2"
    path.write_text("x" * (65 * 1024), encoding="utf-8")
    with pytest.raises(BindingError):
        load_bindings(path)
