"""Entry screen: opening movie playback, path lookup and Enter-to-enter."""
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEventLoop, Qt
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


def test_startup_status_before_window_reports_waiting():
    from types import SimpleNamespace
    from pymybot.gui import app as gui_app

    text, hint = gui_app._startup_status(None)
    assert "等待进入游戏" in text
    assert "Enter" in hint
    loading = SimpleNamespace(serve_state="就绪（协议 1）", agent_available=False,
                              mcp_available=False, serve=object(), starting=False,
                              _restart_pending=False, _deferred_start=True,
                              _game_started=False, _robot_loaded=False,
                              _startup_ready=False, _loading_robot=object())
    text, hint = gui_app._startup_status(loading)
    assert "正在加载资源，加载完成后按 Enter" in hint
    loaded = SimpleNamespace(**{**loading.__dict__, "_robot_loaded": True,
                                "_loading_robot": None, "_startup_ready": True})
    text, hint = gui_app._startup_status(loaded)
    assert "加载完成" in hint and "Enter" in hint
    failed = SimpleNamespace(**{**loading.__dict__, "_startup_ready": True,
                                "_loading_robot": None})
    text, hint = gui_app._startup_status(failed)
    assert "加载未完成" in hint and "Enter" in hint


def test_splash_blocks_enter_until_loading_complete(qapp):
    state = {"ready": False}
    events = []
    splash = splash_module.SplashScreen(
        lambda: ("初始化：加载中", "正在加载资源"),
        can_enter=lambda: state["ready"])
    splash.entered.connect(lambda: events.append("entered"))
    try:
        assert not splash.enter_button.isEnabled()
        assert splash.enter_button.text() == "加载中…"
        splash.enter()
        splash.enter()
        assert events == []
        state["ready"] = True
        splash.refresh_status()
        assert splash.enter_button.isEnabled()
        assert "进入游戏" in splash.enter_button.text()
        QTest.keyClick(splash, Qt.Key.Key_Return)
        qapp.processEvents()
        assert events == ["entered"]
    finally:
        splash.close()


def test_run_gui_loads_during_splash_but_starts_game_on_enter(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtCore import QObject, QTimer, Signal
    from pymybot.gui import app as gui_app

    created = []
    windows = []
    events = []
    loops = []

    class FakeWindow(QObject):
        closed = Signal()

        def __init__(self, config, path, world=None, defer_start=False):
            super().__init__()
            created.append(defer_start)
            windows.append(self)
            self.defer_start = defer_start
            self.ready = False
            self.pending_task = ""
            events.append("created")

        def ready_to_enter(self):
            return self.ready

        def show(self):
            events.append("show")

        def start_game(self):
            events.append("start_game")

        def shutdown(self):
            events.append("shutdown")

        def close(self):
            events.append("close")

        def wait_for_shutdown(self, timeout=5):
            pass

        def deleteLater(self):
            pass

    class TestLoop(QEventLoop):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            loops.append(self)

    monkeypatch.setattr(gui_app, "App", FakeWindow)
    monkeypatch.setattr(gui_app, "QEventLoop", TestLoop)
    monkeypatch.setenv("MYBOT_GUI_SPLASH", "1")
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    monkeypatch.setattr(gui_app, "user_config_path", lambda: tmp_path / "config.toml")
    monkeypatch.setattr(gui_app, "_fade_in", lambda window: events.append("fade_in"))
    monkeypatch.setattr(gui_app.SplashScreen, "fade_out",
                        lambda self, finished=None: finished() if finished else None)

    def step():
        # The window is created (loading) while the splash is up, but the game
        # is neither started nor shown until loading completes and Enter is pressed.
        assert created == [True]
        assert len(windows) == 1 and windows[0].defer_start is True
        assert "start_game" not in events
        assert "show" not in events
        splashes = [w for w in qapp.topLevelWidgets() if isinstance(w, gui_app.SplashScreen)]
        assert len(splashes) == 1
        splashes[0].refresh_status()
        assert not splashes[0].enter_button.isEnabled()
        splashes[0].enter()
        qapp.processEvents()
        assert "start_game" not in events
        windows[0].ready = True
        splashes[0].refresh_status()
        assert splashes[0].enter_button.isEnabled()
        splashes[0].enter()
        qapp.processEvents()
        assert "start_game" in events
        assert events.index("created") < events.index("start_game") <= events.index("fade_in")
        windows[0].closed.emit()

    fallback = QTimer()
    fallback.setSingleShot(True)
    fallback.timeout.connect(lambda: [loop.quit() for loop in loops])
    fallback.start(3000)
    QTimer.singleShot(40, step)
    try:
        assert gui_app.run_gui(SimpleNamespace()) == {"closed": True}
    finally:
        fallback.stop()
    assert "shutdown" in events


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
