"""Object-space tiling: real UV ranges and an offscreen pixel check."""
import math

import pytest
from PIL import Image

from pymybot.surface import surface_mesh, tile_extent
from pymybot.world_spec import WorldSpecError, parse_world_spec


@pytest.mark.parametrize("bad", ['tile_size = 0.1', 'texture_mode = "stretch"',
                                 'texture = "a.png"\ntile_size = 0',
                                 'texture = "a.png"\ntexture_mode = "fit"',
                                 'texture = "a.png"\ntexture_mode = "stretch"\ntile_size = 0.2'])
def test_invalid_options(bad):
    with pytest.raises(WorldSpecError, match="tile_size|texture_mode"):
        parse_world_spec('spec_version = 1\nname = "test"\njoints = []\n[view.body]\n' + bad)


def test_per_face_and_curved_uv():
    tile = tile_extent({}, (64, 32))
    assert tile == (0.1, 0.05)
    vertices, _ = surface_mesh("cube", (0.45, 0.1, 0.2), tile)
    for index, span in enumerate(((4.5, 2), (2, 2), (4.5, 4))):
        for side in (0, 4):
            assert vertices[8 * index + side + 2][2] == pytest.approx(span)
    cylinder, _ = surface_mesh("cylinder", (0.1, 0.125, 0.1), tile)
    assert cylinder[97][2] == pytest.approx((math.pi, 2.5))
    assert cylinder[98][2] == pytest.approx((0.5, 1))
    assert tile_extent({"texture_mode": "stretch"}, (64, 32)) is None


def test_qml_scaled_mesh(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    import struct
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtWidgets import QApplication
    from pymybot.gui.scene3d import _QML, _SurfaceFactory, _scene_instances

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_QML)))
    root = component.create()
    factory = _SurfaceFactory(engine)
    root.setProperty("surfaceFactory", factory)
    path = tmp_path / "wide.png"
    Image.new("RGB", (64, 32)).save(path)
    part = {"texture": str(path), "scale": [4, 1, 2], "tile_size": 0.2}
    root.setProperty("sceneInstances", _scene_instances([
        {"id": "board", "parts": {"wood": part}, "position": [0, 0, 0], "yawDeg": 0, "scale": 2}]))
    app.processEvents()
    node = root.findChild(QObject, "wood")
    assert node.property("source").isEmpty()
    mesh, = factory.meshes.values()
    assert struct.unpack_from("=2f", bytes(mesh.vertexData()), 2 * 32 + 24) == pytest.approx((4, 2))
    root.setProperty("sceneInstances", [])
    app.processEvents()
    root.deleteLater()
