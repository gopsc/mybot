"""Qt UDP camera view, independent of the robot and serve lifecycles."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import ipaddress
from threading import Event, Lock, Thread
import time

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPainter, QPalette
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout,
                               QLabel, QLineEdit, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from ..hal import HALManager
from ..udp_camera import JpegReceiver


STALE_SECONDS = 2.0
_STATUS_TEXT = {
    "idle": "未监听", "starting": "正在启动监听", "waiting": "等待首帧",
    "live": "实时画面", "stale": "信号中断 · 最后一帧", "stopping": "正在停止接收", "error": "接收异常",
}


def _endpoint(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


@dataclass(frozen=True)
class ReceiveSettings:
    bind_host: str = "127.0.0.1"
    bind_port: int = 9000
    peer_host: str = "127.0.0.1"
    peer_port: int | None = None
    allow_lan: bool = False

    def validated(self):
        try:
            bind = ipaddress.ip_address(self.bind_host.strip())
            peer = ipaddress.ip_address(self.peer_host.strip())
        except ValueError as exc:
            raise ValueError("请填写有效的本机监听 IP 和发送设备 IP，不支持域名。") from exc
        if any(ip.is_unspecified or ip.is_multicast or getattr(ip, "scope_id", None) is not None
               or getattr(ip, "ipv4_mapped", None) is not None or str(ip) == "255.255.255.255"
               for ip in (bind, peer)):
            raise ValueError("请填写具体的单播 IP，不支持通配、广播、多播或带区域的地址。")
        if bind.version != peer.version:
            raise ValueError("监听 IP 和发送设备 IP 必须同为 IPv4 或同为 IPv6。")
        if not self.allow_lan and not (bind.is_loopback and peer.is_loopback):
            raise ValueError("非回环地址需勾选「允许可信局域网接收」。")
        if bind.is_loopback != peer.is_loopback:
            raise ValueError("本机回环地址和局域网地址不能混用。")
        HALManager._integer(self.bind_port, 1, 65535)
        if self.peer_port is not None:
            HALManager._integer(self.peer_port, 1, 65535)
        return ReceiveSettings(str(bind), self.bind_port, str(peer), self.peer_port, self.allow_lan)


class _SettingsDialog(QDialog):
    def __init__(self, parent, settings):
        super().__init__(parent)
        self.setWindowTitle("图传接收设置")
        self.settings = settings
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.bind_host = QLineEdit(settings.bind_host)
        self.bind_port = QSpinBox()
        self.bind_port.setRange(1, 65535)
        self.bind_port.setValue(settings.bind_port)
        self.peer_host = QLineEdit(settings.peer_host)
        self.peer_port = QSpinBox()
        self.peer_port.setRange(0, 65535)
        self.peer_port.setSpecialValueText("不限")
        self.peer_port.setValue(settings.peer_port or 0)
        form.addRow("本机监听 IP", self.bind_host)
        form.addRow("本机监听端口", self.bind_port)
        form.addRow("允许的发送设备 IP", self.peer_host)
        form.addRow("发送设备端口（可选）", self.peer_port)
        self.allow_lan = QCheckBox("允许可信局域网接收")
        self.allow_lan.setChecked(settings.allow_lan)
        layout.addWidget(self.allow_lan)
        hint = QLabel("UDP 图传没有加密或身份认证。设置只在本次运行中生效，不会自动开始监听。")
        hint.setWordWrap(True)
        hint.setObjectName("secondaryText")
        layout.addWidget(hint)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.setMinimumWidth(370)

    def accept(self):
        try:
            self.settings = ReceiveSettings(
                self.bind_host.text(), self.bind_port.value(), self.peer_host.text(),
                self.peer_port.value() or None, self.allow_lan.isChecked(),
            ).validated()
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
        else:
            super().accept()


class _Stopped(Exception):
    pass


@dataclass(frozen=True)
class _Frame:
    image: QImage
    peer: tuple[str, int]
    received: float


class _ReceiverWorker(Thread):
    """Owns its socket; publishes only one decoded frame, not a Qt signal per frame."""

    def __init__(self, settings):
        super().__init__(name="mybot-udp-preview", daemon=True)
        self.settings = settings
        self._stop_requested = Event()
        self._lock = Lock()
        self._ready = False
        self._error = ""
        self._latest = None
        self._arrivals = deque(maxlen=256)

    def stop(self):
        self._stop_requested.set()

    def _check_stop(self):
        if self._stop_requested.is_set():
            raise _Stopped()

    def snapshot(self, now):
        with self._lock:
            while self._arrivals and self._arrivals[0] < now - 1.0:
                self._arrivals.popleft()
            return self._ready, self._error, self._latest, len(self._arrivals)

    def run(self):
        hal = HALManager(cancel_check=self._check_stop)
        cfg = self.settings
        try:
            handle = hal.call("udp_open", cfg.bind_host, cfg.bind_port, udp_loopback_only=not cfg.allow_lan)
            if handle < 0:
                raise OSError(hal.call("last_error"))
            receiver = JpegReceiver(hal, handle, cfg.peer_host, cfg.peer_port, loopback_only=not cfg.allow_lan)
            with self._lock:
                self._ready = True
            while not self._stop_requested.is_set():
                frame = receiver.receive(100)
                if frame is None:
                    continue
                received = time.monotonic()
                image = QImage.fromData(frame.jpeg, "JPEG")
                if image.isNull():
                    continue
                self._check_stop()
                with self._lock:
                    self._latest = _Frame(image, receiver.latest_peer, received)
                    self._arrivals.append(received)
        except _Stopped:
            # An explicit stop is a normal exit, not a receiver error.
            pass
        except Exception as exc:
            with self._lock:
                self._error = str(exc) or type(exc).__name__
        finally:
            hal.close()


class _VideoSurface(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("udpVideoSurface")
        self.setMinimumHeight(140)
        self.setAccessibleName("UDP 摄像头预览")
        self._image = QImage()
        self._message = ""

    def set_image(self, image=None):
        self._image = image if image is not None else QImage()
        self.update()

    def set_message(self, message):
        if message != self._message:
            self._message = message
            self.setAccessibleDescription(message)
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        bounds = self.rect()
        palette = self.palette()
        painter.fillRect(bounds, palette.color(QPalette.ColorRole.WindowText))
        if not self._image.isNull():
            size = self._image.size().scaled(bounds.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect((bounds.width() - size.width()) // 2, (bounds.height() - size.height()) // 2,
                           size.width(), size.height())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, self._image)
        if self._message:
            # Opaque badge keeps interruption text readable over any last frame.
            height = painter.fontMetrics().lineSpacing() * 2 + 12
            y = (bounds.height() - height) // 2 if self._image.isNull() else 8
            badge = QRect(8, y, max(0, bounds.width() - 16), height)
            painter.fillRect(badge, palette.color(QPalette.ColorRole.WindowText))
            painter.setPen(palette.color(QPalette.ColorRole.BrightText))
            painter.drawText(badge.adjusted(6, 0, -6, 0),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self._message)


def _text(value="", *, flexible=False):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName("secondaryText")
    if flexible:
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
    return label


class UdpPreview(QWidget):
    state_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = ReceiveSettings()
        self.state = ""
        self._worker = None
        self._stopping = False
        self._closed = False
        self._shown = None
        self._auto_receiver = False
        self._settings_dialog = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        header = QGridLayout()
        self.listen_label = _text(f"监听 {_endpoint(self.settings.bind_host, self.settings.bind_port)}", flexible=True)
        self.start_button = QPushButton("开始接收")
        self.start_button.clicked.connect(self._toggle)
        self.settings_button = QPushButton("接收设置")
        self.settings_button.clicked.connect(self._edit_settings)
        header.addWidget(self.listen_label, 0, 0, 1, 2)
        header.addWidget(self.start_button, 1, 0)
        header.addWidget(self.settings_button, 1, 1)
        header.setColumnStretch(1, 1)
        layout.addLayout(header)
        self.surface = _VideoSurface()
        layout.addWidget(self.surface, 1)
        self.status_label = _text(flexible=True)
        self.metrics_label = _text(flexible=True)
        layout.addWidget(self.status_label)
        layout.addWidget(self.metrics_label)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._poll)
        self._set_state("idle")
        self._set_metrics()

    def _edit_settings(self):
        if self._worker is not None or self._closed or self._settings_dialog is not None:
            return
        dialog = self._settings_dialog = _SettingsDialog(self, self.settings)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted and not self._closed:
                self.settings = dialog.settings
                self.listen_label.setText(f"监听 {_endpoint(self.settings.bind_host, self.settings.bind_port)}")
                self._set_state("idle")
                self._set_metrics()
        finally:
            self._settings_dialog = None
            dialog.deleteLater()

    def _set_state(self, state, detail=""):
        changed = self.state != state
        self.state = state
        title = _STATUS_TEXT[state]
        status = f"{title}：{detail}" if detail else title
        if self.status_label.text() != status:
            self.status_label.setText(status)
        message = {"idle": "未监听 · 点击「开始接收」", "waiting": "等待首帧 · 请启动摄像头推流"}.get(state, title)
        self.surface.set_message("" if state == "live" else message)
        if changed:
            busy = state in {"starting", "waiting", "live", "stale", "stopping"}
            self.start_button.setText("停止接收" if busy else "开始接收")
            self.start_button.setEnabled(state != "stopping")
            self.settings_button.setEnabled(not busy)
            self.state_changed.emit(state)

    def _set_metrics(self, latest=None, fps=0, now=0.0):
        if latest is None:
            text = "UDP / JPEG · 来源 — · 分辨率 — · 接收帧率 — · 最近帧 —"
        else:
            text = (f"UDP / JPEG · 来源 {_endpoint(*latest.peer)} · {latest.image.width()}×{latest.image.height()}"
                    f" · {fps} 帧/秒 · 最近帧 {max(0.0, now - latest.received):.1f} 秒前")
        if self.metrics_label.text() != text:
            self.metrics_label.setText(text)

    def _clear_frame(self):
        self._shown = None
        self.surface.set_image()
        self._set_metrics()

    def receive_local_stream(self, items):
        """Auto-listen only for an explicitly configured matching loopback sender."""
        if self._worker is not None or self._closed or self.settings.allow_lan or self._settings_dialog:
            return
        if not any(item.get("type") == "Daemon" for item in items):
            return
        for item in items:
            if item.get("type") != "VideoStream":
                continue
            metadata = item.get("metadata") or {}
            if (metadata.get("peer_host", "127.0.0.1") == self.settings.bind_host
                    and str(metadata.get("peer_port", 9000)) == str(self.settings.bind_port)):
                self._toggle()
                self._auto_receiver = self._worker is not None
                return

    def release_local_stream(self):
        if self._auto_receiver and self._worker is not None:
            self._timer.stop()
            self._worker.stop()
            self._worker.join(0.5)
            self._stopping = True
            self._poll()
            if self._worker is not None:
                self._timer.start()
        self._auto_receiver = False

    def _toggle(self):
        self._auto_receiver = False
        if self._closed:
            return
        if self._worker is not None:
            self._stopping = True
            self._worker.stop()
            self._clear_frame()
            self._set_state("stopping")
            return
        try:
            cfg = self.settings.validated()
            worker = _ReceiverWorker(cfg)
            worker.start()
        except (ValueError, RuntimeError) as exc:
            self._set_state("error", str(exc))
            return
        self._worker = worker
        self.listen_label.setText(f"监听 {_endpoint(cfg.bind_host, cfg.bind_port)}")
        self._set_state("starting")
        self._timer.start()

    def _poll(self):
        worker = self._worker
        if worker is None:
            return
        now = time.monotonic()
        ready, error, latest, fps = worker.snapshot(now)
        if not worker.is_alive():
            # Read the final status after observing thread completion.
            _, error, _, _ = worker.snapshot(now)
            self._worker = None
            self._timer.stop()
            self._clear_frame()
            if self._stopping:
                self._stopping = False
                self._set_state("idle")
            else:
                self._set_state("error", error or "接收线程已退出")
        elif not self._stopping:
            if latest is not None:
                if latest is not self._shown:
                    self._shown = latest
                    self.surface.set_image(latest.image)
                self._set_metrics(latest, fps, now)
                self._set_state("stale" if now - latest.received >= STALE_SECONDS else "live")
            elif ready:
                self._set_state("waiting")

    def shutdown(self):
        self._closed = True
        self._timer.stop()
        if self._settings_dialog is not None:
            self._settings_dialog.reject()
        if self._worker is not None:
            self._worker.stop()
            self._worker.join(0.5)
            self._worker = None
