"""Headless Qt tests with real UDP sockets and the simulated camera HAL."""
import socket
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pymybot.gui import udp_preview
from pymybot.gui.app import App
from pymybot.gui.config import GuiConfig
from pymybot.gui.udp_preview import ReceiveSettings, UdpPreview
from pymybot.hal import HALManager
from pymybot.udp_camera import JpegPublisher, camera_jpeg


@pytest.fixture
def qt(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("MYBOT_GUI_3D", "0")
    return QApplication.instance() or QApplication([])


def _bound_socket():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", 0))
        return sock
    except BaseException:
        sock.close()
        raise


def _free_port():
    with _bound_socket() as sock:
        return sock.getsockname()[1]


def _wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def _assert_released(port):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", port))


def test_receiver_settings_default_to_loopback_and_require_lan_opt_in():
    assert ReceiveSettings().validated() == ReceiveSettings()
    assert ReceiveSettings(" ::1 ", 9000, "::1", 1234).validated().bind_host == "::1"
    assert ReceiveSettings("192.0.2.2", 9000, "192.0.2.3", allow_lan=True).validated().allow_lan
    for settings in (
        ReceiveSettings("192.0.2.2", 9000, "192.0.2.3"),
        ReceiveSettings("0.0.0.0", 9000, "192.0.2.3", allow_lan=True),
        ReceiveSettings("127.0.0.1", 9000, "::1"),
        ReceiveSettings("127.0.0.1", 9000, "127.0.0.1", 0),
        ReceiveSettings("127.0.0.1", 0, "127.0.0.1"),
        ReceiveSettings("127.0.0.1", 9000, "192.0.2.3", allow_lan=True),
    ):
        with pytest.raises(ValueError):
            settings.validated()


def test_settings_dialog_rejects_lan_until_explicitly_enabled(qt):
    from pymybot.gui.udp_preview import _SettingsDialog

    preview = UdpPreview()
    dialog = _SettingsDialog(preview, preview.settings)
    try:
        dialog.show()
        dialog.bind_host.setText("192.0.2.2")
        dialog.peer_host.setText("192.0.2.3")
        dialog.peer_port.setValue(0)
        dialog.accept()
        assert dialog.isVisible() and "可信局域网" in dialog.error.text()
        dialog.allow_lan.setChecked(True)
        dialog.accept()
        assert not dialog.isVisible()
        assert dialog.settings == ReceiveSettings("192.0.2.2", 9000, "192.0.2.3", None, True)
        assert preview._worker is None
    finally:
        dialog.close()
        preview.shutdown()
        preview.close()


def test_preview_reports_bind_error_then_can_restart(qt):
    preview = UdpPreview()
    try:
        with _bound_socket() as occupied:
            port = occupied.getsockname()[1]
            preview.settings = ReceiveSettings(bind_port=port)
            preview.start_button.click()
            _wait_for(lambda: preview.state == "error")
            assert "udp_open" in preview.status_label.text()
            assert preview.settings_button.isEnabled()
        preview.start_button.click()
        _wait_for(lambda: preview.state == "waiting")
        assert not preview.settings_button.isEnabled()
        preview.start_button.click()
        _wait_for(lambda: preview.state == "idle")
        _assert_released(port)
    finally:
        preview.shutdown()
        preview.close()


def test_main_window_plays_simulated_stream_recovers_and_releases(qt, monkeypatch, tmp_path):
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    monkeypatch.setattr(App, "_refresh_hardware", lambda self, *args, **kwargs: None)
    # Advance only the presentation clock; the transport uses the real socket clock.
    class PreviewClock:
        offset = 0.0

        @classmethod
        def monotonic(cls):
            return real_clock.monotonic() + cls.offset

    real_clock = udp_preview.time
    monkeypatch.setattr(udp_preview, "time", PreviewClock)
    window = App(GuiConfig(workspace=str(tmp_path)), tmp_path / "config.toml")
    window._start_timer.stop()
    hal = HALManager()
    preview = window.udp_preview
    port = _free_port()
    states = []
    preview.state_changed.connect(states.append)
    try:
        window.show()
        assert window.center_tabs.currentWidget() is window.scene_tab
        window.center_tabs.setCurrentWidget(preview)
        assert preview.state == "idle" and preview._worker is None
        handle = hal.call("udp_open")
        peer_port = hal.call("udp_endpoint", handle)["port"]
        preview.settings = ReceiveSettings(bind_port=port, peer_port=peer_port)
        preview.start_button.click()
        _wait_for(lambda: preview.state == "waiting")
        camera = hal.call("camera_open", "sim://camera", 160, 120)
        jpeg = camera_jpeg(hal.call("camera_capture", camera))
        publisher = JpegPublisher(hal, handle, "127.0.0.1", port)
        assert publisher.send(jpeg)
        _wait_for(lambda: preview.state == "live")
        assert f"127.0.0.1:{peer_port}" in preview.metrics_label.text()
        assert "160×120" in preview.metrics_label.text()
        first = preview._shown
        assert not first.image.isNull() and not preview.surface.grab().isNull()

        PreviewClock.offset = udp_preview.STALE_SECONDS + 0.1
        _wait_for(lambda: preview.state == "stale")
        assert preview._shown is first and "最后一帧" in preview.surface.accessibleDescription()
        assert "断流" in window.center_tabs.tabText(window.center_tabs.indexOf(preview))

        window.center_tabs.setCurrentWidget(window.scene_tab)
        assert not preview.isVisible()
        assert publisher.send(jpeg)
        _wait_for(lambda: preview.state == "live" and preview._shown is not first)
        assert not preview.surface.accessibleDescription()
        assert window.center_tabs.currentWidget() is window.scene_tab
        assert states == ["starting", "waiting", "live", "stale", "live"]

        closed = window.close()
        assert closed
        assert preview._worker is None and not preview._timer.isActive()
        _assert_released(port)
    finally:
        hal.close()
        window.shutdown()
        window.close()
        window.wait_for_shutdown()


def test_structure_daemon_feeds_gui_without_standalone_sender(qt):
    from pathlib import Path
    from pymybot.robot import Robot

    demos = Path(__file__).resolve().parents[1] / "demos"
    demo = demos / "udp"
    port = _free_port()
    sql = (demo / "stream.sql").read_text(encoding="utf-8").replace("9000", str(port))
    preview = UdpPreview()
    try:
        preview.settings = ReceiveSettings(bind_port=port)
        preview.start_button.click()
        _wait_for(lambda: preview.state == "waiting")
        from PySide6.QtCore import QEventLoop, QTimer
        # Exercise the real Qt event loop. Repeated qWait calls can hold the GIL
        # across the sender's 100 ms datagram deadline on Windows.
        loop = QEventLoop()
        received = []

        def observe():
            if preview.state == "live" and (not received or preview._shown is not received[-1]):
                received.append(preview._shown)
                if len(received) == 2:
                    loop.quit()

        preview._timer.timeout.connect(observe)
        timeout = QTimer(loop)
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        with Robot(sql, base_dir=demo, module_paths=[demo / "modules", demos / "sim_spider" / "modules"]) as robot:
            timeout.start(5000)
            loop.exec()
            sent = robot.registry["video_task"].read()
            assert len(received) == 2, (sent, preview.state, preview.status_label.text())
            assert all((item.image.width(), item.image.height()) == (640, 480) for item in received)
    finally:
        preview.shutdown()
        preview.close()
    _assert_released(port)


def test_gui_load_streams_before_chat_and_survives_reset(qt, tmp_path):
    from pathlib import Path
    import sys
    from PySide6.QtCore import QEventLoop, QTimer

    root = Path(__file__).resolve().parents[1]
    demo = root / "demos/udp"
    port = _free_port()
    path = tmp_path / "stream.sql"
    path.write_text((demo / "stream.sql").read_text(encoding="utf-8").replace("9000", str(port)),
                    encoding="utf-8")
    (tmp_path / "_stream.mt").write_bytes((demo / "_stream.mt").read_bytes())
    cfg = GuiConfig(workspace=str(root), robot=str(path), scripts_dir=str(tmp_path), python=sys.executable,
                    module_paths=[str(demo / "modules"), str(root / "demos/sim_spider/modules")])
    window = App(cfg, tmp_path / "config.toml")
    preview = window.udp_preview
    preview.settings = ReceiveSettings(bind_port=port)
    loop = QEventLoop()
    timer = QTimer(loop)
    timer.setInterval(30)
    timeout = QTimer(loop)
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    frames = []

    def observe():
        if preview.state != "live":
            return
        if not frames:
            frames.append(preview._shown)
            window.new_conversation()
        elif "机器人保持运行" in window.chat.toPlainText() and preview._shown is not frames[0]:
            frames.append(preview._shown)
            loop.quit()

    try:
        window.show()
        timer.timeout.connect(observe)
        timer.start()
        timeout.start(20000)
        loop.exec()
        timer.stop()
        assert len(frames) == 2, (window.hardware_note.text(), window.serve_state, window.chat.toPlainText())
        assert frames[0].peer == frames[1].peer and window._robot_active
        assert "已激活" in window.hardware_note.text()
    finally:
        window.shutdown()
        window.close()
        window.wait_for_shutdown()
    _assert_released(port)


def test_video_surface_keeps_aspect_ratio(qt):
    from PySide6.QtGui import QImage
    from pymybot.gui.udp_preview import _VideoSurface

    surface = _VideoSurface()
    surface.resize(200, 200)
    frame = QImage(160, 80, QImage.Format.Format_RGB32)
    frame.fill(QColor("red"))
    surface.set_image(frame)
    surface.show()
    try:
        rendered = surface.grab().toImage()
        center = rendered.pixelColor(rendered.width() // 2, rendered.height() // 2)
        top = rendered.pixelColor(rendered.width() // 2, rendered.height() // 8)
        assert center == QColor("red") and top != center
    finally:
        surface.close()
