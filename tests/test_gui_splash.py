"""Entry screen: opening movie playback, path lookup and Enter-to-enter."""
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest

from pymybot.gui import splash as splash_module


def test_splash_video_path_prefers_mv_then_bgm(tmp_path, monkeypatch):
    monkeypatch.delenv("MYBOT_GUI_SPLASH_VIDEO", raising=False)
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    assert splash_module.splash_video_path() is None

    bgm = tmp_path / "bgm" / splash_module.SPLASH_VIDEO_NAME
    bgm.parent.mkdir()
    bgm.write_bytes(b"video")
    assert splash_module.splash_video_path() == bgm

    mv = tmp_path / "mv" / splash_module.SPLASH_VIDEO_NAME
    mv.parent.mkdir()
    mv.write_bytes(b"video")
    assert splash_module.splash_video_path() == mv

    monkeypatch.setenv("MYBOT_GUI_SPLASH_VIDEO", "0")
    assert splash_module.splash_video_path() is None
    monkeypatch.setenv("MYBOT_GUI_SPLASH_VIDEO", str(bgm))
    assert splash_module.splash_video_path() == bgm
    monkeypatch.setenv("MYBOT_GUI_SPLASH_VIDEO", str(tmp_path / "missing.mp4"))
    assert splash_module.splash_video_path() is None


def test_splash_without_video_keeps_retro_entry_and_enter(qapp, monkeypatch):
    monkeypatch.setenv("MYBOT_HOME", str(Path(__file__).parent / "no-such-home"))
    monkeypatch.delenv("MYBOT_GUI_SPLASH_VIDEO", raising=False)
    events = []
    splash = splash_module.SplashScreen(lambda: ("初始化：启动中", "提示文字"))
    splash.entered.connect(lambda: events.append("entered"))
    try:
        assert splash._video_mode is False
        assert not splash.logo.pixmap().isNull()
        assert "启动中" in splash.status.text()
        assert splash.hint.text() == "提示文字"
        splash.show()
        qapp.processEvents()
        QTest.keyClick(splash, Qt.Key.Key_Return)
        qapp.processEvents()
        assert events == ["entered"]
        assert splash._player is None
    finally:
        splash.close()


def test_splash_video_mode_overlays_status_and_waits_for_enter(qapp, tmp_path, monkeypatch):
    video = tmp_path / splash_module.SPLASH_VIDEO_NAME
    video.write_bytes(b"stub")
    monkeypatch.setattr(splash_module.SplashScreen, "_start_video", lambda self, path: True)
    events = []
    splash = splash_module.SplashScreen(lambda: ("初始化：启动中", "按 Enter 进入游戏"),
                                        video_path=video)
    splash.entered.connect(lambda: events.append("entered"))
    try:
        assert splash._video_mode is True
        assert splash._brand.isHidden()
        assert splash.enter_button.text() == "进入 ↵"
        assert splash.hint.text() == "按 Enter 进入游戏"
        frame = QImage(90, 160, QImage.Format.Format_RGB32)
        frame.fill(QColor("#ff0000"))
        splash._video_frame = frame
        splash._video_sized = True
        image = splash.grab().toImage()
        pixel = QColor(image.pixel(image.width() // 2, image.height() // 4))
        assert pixel.red() > 120 and pixel.blue() < 80
        # Rounded corners are transparent on every side of the movie frame.
        for x, y in ((0, 0), (image.width() - 1, 0),
                     (0, image.height() - 1), (image.width() - 1, image.height() - 1)):
            assert image.pixelColor(x, y).alpha() == 0
        inside = image.pixelColor(image.width() // 2, image.height() // 4)
        assert inside.alpha() == 255
        splash.show()
        qapp.processEvents()
        QTest.keyClick(splash, Qt.Key.Key_Return)
        qapp.processEvents()
        assert events == ["entered"]
        assert splash._player is None
    finally:
        splash.close()


def test_video_letterbox_bars_are_cropped_and_filled(qapp, tmp_path, monkeypatch):
    video = tmp_path / splash_module.SPLASH_VIDEO_NAME
    video.write_bytes(b"stub")
    monkeypatch.setattr(splash_module.SplashScreen, "_start_video", lambda self, path: True)
    splash = splash_module.SplashScreen(video_path=video)
    try:
        frame = QImage(100, 200, QImage.Format.Format_RGB32)
        frame.fill(QColor("#000000"))
        from PySide6.QtGui import QPainter
        painter = QPainter(frame)
        painter.fillRect(0, 12, 100, 176, QColor("#3080ff"))
        painter.end()
        margins = splash._video_content_margins(frame)
        assert margins is not None
        assert margins[1] == 12 and margins[3] == 12
        assert margins[0] == 0 and margins[2] == 0
        splash._video_margins = margins
        masked = splash._masked_frame(frame, splash.VIDEO_RADIUS)
        # Top/bottom pixels are now content, not the baked-in black bars.
        top = masked.pixelColor(masked.width() // 2, 3)
        assert top.blue() > 200 and top.red() < 120
        # Corners stay transparent after cropping and status gradient.
        assert masked.pixelColor(0, 0).alpha() == 0
    finally:
        splash.close()


def test_invalid_video_falls_back_to_retro_splash(qapp, tmp_path):
    video = tmp_path / "broken.mp4"
    video.write_bytes(b"not a real movie")
    splash = splash_module.SplashScreen(video_path=video)
    try:
        assert splash._video_mode is True
        from PySide6.QtCore import QEventLoop, QTimer
        loop = QEventLoop()
        QTimer.singleShot(1200, loop.quit)
        loop.exec()
        assert splash._video_mode is False
        assert not splash._brand.isHidden()
        assert splash.size().width() == 760
        assert splash._player is None
    finally:
        splash.close()
