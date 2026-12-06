"""Frozen bundles must include every runtime asset, not just the demo files."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from bundle_assets import asset_datas  # noqa: E402


def test_asset_plan_covers_all_runtime_roots():
    datas = asset_datas(ROOT)
    destinations = {Path(destination).as_posix() for _, destination in datas}
    sources = {Path(source) for source, _ in datas}

    # skills and the GUI SVG assets are always packaged.
    assert "pymybot/assets/skills" in destinations
    assert "pymybot/gui/assets" in destinations
    assert all(source.is_file() for source in sources)
    assert not any(source.name.endswith(".pyc") for source in sources)

    # Bundled runtime assets may be migrated to dnfs and absent; when present they
    # must map to their packaged destination.
    for name in ("modules", "robots", "scripts", "prompts"):
        if (ROOT / name).is_dir():
            assert f"pymybot/assets/{name}" in destinations
