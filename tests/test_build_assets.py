"""Check the runtime asset plan and the distribution smoke assertions."""
import io
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from bundle_assets import asset_datas  # noqa: E402
from ci_smoke import GUI_ASSETS, SDIST_REQUIRED_FILES, asset_manifest, verify_sdist, verify_wheel_assets  # noqa: E402


def test_asset_plan_covers_all_runtime_roots():
    datas = asset_datas(ROOT)
    destinations = {Path(destination).as_posix() for _, destination in datas}
    sources = {Path(source) for source, _ in datas}

    # Skills and the GUI assets are always packaged.
    assert "pymybot/assets/skills" in destinations
    assert {ROOT / "pymybot" / name for name in GUI_ASSETS} <= sources
    assert "pymybot/gui/assets" in destinations
    assert all(source.is_file() for source in sources)
    assert not any(source.name.endswith(".pyc") for source in sources)

    # Bundled runtime assets may be migrated to dnfs and absent; when present they
    # must map to their packaged destination.
    for name in ("modules", "robots", "scripts", "prompts"):
        if (ROOT / name).is_dir():
            assert f"pymybot/assets/{name}" in destinations


@pytest.mark.parametrize("missing", [
    "demos/claw_block.toml",
    "demos/industrial_mt/inspection/_survey.mt",
    "demos/industrial_mt/fleet/world.toml",
    "demos/industrial_mt/weld/modules/Welder.py",
    "tools/bench_industrial_mt.py",
    "tests/fixtures/sim_baseline.json",
    "docs/config.toml.example",
    "docs/dnfs.toml.example",
    "docs/sim-world-spec.example.toml",
])
def test_sdist_requires_examples_and_offline_fixtures(tmp_path, missing):
    path = tmp_path / "pymybot-test.tar.gz"

    def build_archive(omit=None):
        with tarfile.open(path, "w:gz") as archive:
            for name in SDIST_REQUIRED_FILES:
                if name != omit:
                    data = b"fixture"
                    member = tarfile.TarInfo(f"pymybot-test/{name}")
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))

    build_archive(omit=missing)
    with pytest.raises(RuntimeError, match=missing):
        verify_sdist(path)
    build_archive()
    verify_sdist(path)


def test_wheel_checks_gui_and_skills_without_legacy_modules(tmp_path):
    package = tmp_path / "pymybot"
    assets = package / "assets"
    skill = assets / "skills" / "example" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("example", encoding="utf-8")
    expected = asset_manifest(assets)

    logo, scene = (package / name for name in GUI_ASSETS)
    logo.parent.mkdir(parents=True)
    logo.touch()
    with pytest.raises(RuntimeError, match="missing GUI assets: gui/assets/robot_scene.qml"):
        verify_wheel_assets(package, expected)

    scene.touch()
    verify_wheel_assets(package, expected)
    skill.write_text("changed", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed=.*skills/example/SKILL.md"):
        verify_wheel_assets(package, expected)
