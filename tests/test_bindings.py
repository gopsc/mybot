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
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "std.mt"\nkey = "F1"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "std.mt"\nthrottle_ms = 1',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "std.mt"\nyaw_var = "H"\npitch_var = "H"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "a.mt"\n[[binding]]\nevent = "key"\nkey = "CTRL+1"\nscript = "b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "camera_orbit"\nscript = "a.mt"\n[[binding]]\nevent = "camera_orbit"\nscript = "b.mt"',
    'spec_version = 1\n[[binding]]\nevent = "key"\nkey = "Ctrl+Alt+Shift+Meta+F36"\nscript = "a.mt"',
])
def test_rejects_bad_documents(document):
    with pytest.raises(BindingError):
        parse_bindings(document)


def test_script_root_is_enforced(tmp_path):
    (tmp_path / "std.mt").write_text("@Action\nx;1;@\n", encoding="utf-8")
    assert parse_bindings('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "std.mt"',
                          scripts_dir=tmp_path)[0].script == "std.mt"
    with pytest.raises(BindingError):
        parse_bindings('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F1"\nscript = "missing.mt"',
                       scripts_dir=tmp_path)


def test_load_bindings_from_cache(tmp_path):
    path = tmp_path / "bindings.toml"
    path.write_text('spec_version = 1\n[[binding]]\nevent = "key"\nkey = "F2"\nscript = "a.mt"\n',
                    encoding="utf-8")
    assert load_bindings(path)[0].key == "F2"
    path.write_text("x" * (65 * 1024), encoding="utf-8")
    with pytest.raises(BindingError):
        load_bindings(path)
