"""Retro entry screen shown while the window and its serve child initialise."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QPropertyAnimation, QRectF, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QImage, QKeySequence, QLinearGradient,
                           QPainter, QPainterPath, QPen, QShortcut)
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QVBoxLayout, QWidget)

from .. import __version__
from ..paths import mybot_home
from .branding import logo_pixmap

SPLASH_STYLE = """
QWidget { color: #334155; }
QLabel { background: transparent; }
QLabel#splashTitle {
    color: #0f172a; font-weight: 700; letter-spacing: 4px;
}
QLabel#splashSubtitle { color: #2563eb; letter-spacing: 1px; }
QLabel#splashStatus { color: #334155; }
QLabel#splashDetail { color: #64748b; }
QProgressBar {
    background: #e2e8f0; border: none; border-radius: 4px;
    max-height: 8px; min-height: 8px;
}
QProgressBar::chunk { background: #2563eb; border-radius: 4px; }
QPushButton#enterButton {
    background: #2563eb; color: #ffffff; border: 1px solid #2563eb;
    border-radius: 6px; padding: 9px 26px; font-weight: 600;
}
QPushButton#enterButton:hover { background: #1d4ed8; border-color: #1d4ed8; }
QPushButton#enterButton:pressed { background: #1e40af; border-color: #1e40af; }
QPushButton#enterButton:disabled { background: #475569; border-color: #475569; color: #cbd5e1; }
"""

# Overrides applied when the opening movie fills the window; the status line,
# progress bar and Enter hint sit on the dark gradient painted at the bottom.
SPLASH_VIDEO_STYLE = """
QLabel#splashStatus { color: #f8fafc; font-weight: 600; }
QLabel#splashDetail { color: #e2e8f0; }
QProgressBar { background: rgba(226, 232, 240, 90); }
QProgressBar::chunk { background: #60a5fa; }
"""

SPLASH_VIDEO_NAME = "百妖行.mp4"
_AUTO_VIDEO = object()


def splash_video_path():
    """Locate the entry movie under the operator runtime root.

    ``<mybot home>/mv/百妖行.mp4`` is the canonical location; the older
    ``bgm`` folder (and a nested ``.mybot/bgm`` left by an earlier runtime
    layout) is accepted as a fallback so an existing library keeps working.
    ``MYBOT_GUI_SPLASH_VIDEO`` overrides the lookup: a file path uses that
    file, ``0``/``off`` disables video and restores the retro entry screen.
    """
    override = os.environ.get("MYBOT_GUI_SPLASH_VIDEO")
    if override is not None and override.strip():
        value = override.strip()
        if value.lower() in {"0", "false", "no", "off"}:
            return None
        candidate = Path(value).expanduser()
        return candidate if candidate.is_file() else None
    home = mybot_home()
    for parts in (("mv", SPLASH_VIDEO_NAME), ("bgm", SPLASH_VIDEO_NAME),
                  (".mybot", "bgm", SPLASH_VIDEO_NAME)):
        candidate = home.joinpath(*parts)
        if candidate.is_file():
            return candidate
    return None


class SplashScreen(QWidget):
    """Frameless scan-line entry screen with a real, operator-pressed entry."""

    entered = Signal()
    cancelled = Signal()

    VIDEO_RADIUS = 28.0

    def __init__(self, status_provider=None, parent=None, video_path=_AUTO_VIDEO,
                 can_enter=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedSize(760, 470)
        self.setStyleSheet(SPLASH_STYLE)
        self.status_provider = status_provider
        self._can_enter = can_enter
        self._enter_ready = None
        self._phase = 0.0
        self._entered = False
        self._fade = None
        self._video_mode = False
        self._video_frame = None
        self._video_masked = None
        self._video_margins = None
        self._video_sized = False
        self._player = None
        self._audio = None
        self._sink = None
        self._build()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)
        self._poll = QTimer(self)
        self._poll.timeout.connect(self.refresh_status)
        self._poll.start(150)
        shortcut = QShortcut(QKeySequence("Return"), self)
        shortcut.activated.connect(self.enter)
        keypad = QShortcut(QKeySequence("Enter"), self)
        keypad.activated.connect(self.enter)
        escape = QShortcut(QKeySequence("Escape"), self)
        escape.activated.connect(self.cancel)
        if video_path is _AUTO_VIDEO:
            video_path = splash_video_path()
        if video_path:
            self._enable_video(Path(video_path))
        self.refresh_status()
        self._sync_enter_state(force=True)

    def _enter_allowed(self):
        if self._can_enter is None:
            return True
        try:
            return bool(self._can_enter())
        except Exception:
            return False

    def _ready_button_text(self):
        return "进入 ↵" if self._video_mode else "进入游戏  ↵"

    def _sync_enter_state(self, *, force=False):
        ready = self._enter_allowed()
        if not force and ready == self._enter_ready:
            return
        self._enter_ready = ready
        self.enter_button.setEnabled(ready)
        self.enter_button.setText(self._ready_button_text() if ready else "加载中…")

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(46, 40, 46, 34)
        self._layout = layout
        self._brand = QWidget()
        top = QHBoxLayout(self._brand)
        top.setContentsMargins(0, 0, 0, 0)
        self.logo = QLabel()
        self.logo.setPixmap(logo_pixmap(116))
        self.logo.setFixedSize(116, 116)
        top.addWidget(self.logo)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.title = QLabel("MYBOT")
        self.title.setObjectName("splashTitle")
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono.setPointSizeF(30)
        mono.setBold(True)
        self.title.setFont(mono)
        self.subtitle = QLabel(f"ROBOT CONTROL STATION // v{__version__}")
        self.subtitle.setObjectName("splashSubtitle")
        subtitle_font = QFont(mono)
        subtitle_font.setPointSizeF(10)
        self.subtitle.setFont(subtitle_font)
        self.detail = QLabel("结构 SQL  ·  Lua 驱动  ·  MT 动作  ·  Agent  ·  MCP")
        self.detail.setObjectName("splashDetail")
        self.detail.setFont(subtitle_font)
        text.addStretch()
        text.addWidget(self.title)
        text.addWidget(self.subtitle)
        text.addWidget(self.detail)
        text.addStretch()
        top.addLayout(text, 1)
        layout.addWidget(self._brand)
        layout.addStretch()

        self.status = QLabel("正在加载设置与资源…")
        self.status.setObjectName("splashStatus")
        self.status.setWordWrap(True)
        status_font = QFont(mono)
        status_font.setPointSizeF(10)
        self.status.setFont(status_font)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        self._bottom = QWidget()
        bottom = QHBoxLayout(self._bottom)
        bottom.setContentsMargins(0, 0, 0, 0)
        self.hint = QLabel("初始化在后台进行；按 Enter 进入游戏")
        self.hint.setObjectName("splashDetail")
        self.hint.setFont(subtitle_font)
        self.hint.setWordWrap(True)
        bottom.addWidget(self.hint, 1)
        self.enter_button = QPushButton("进入游戏  ↵")
        self.enter_button.setObjectName("enterButton")
        self.enter_button.clicked.connect(self.enter)
        bottom.addWidget(self.enter_button)
        layout.addWidget(self._bottom)

    # -- opening movie -----------------------------------------------------
    def _enable_video(self, path):
        self._video_mode = True
        if not self._start_video(path):
            self._video_mode = False
            return
        self._brand.hide()
        self._layout.setContentsMargins(26, 22, 26, 22)
        self.setStyleSheet(SPLASH_STYLE + SPLASH_VIDEO_STYLE)
        status_font = self.status.font()
        status_font.setPointSizeF(9)
        self.status.setFont(status_font)
        self.hint.setFont(status_font)
        self._sync_enter_state(force=True)
        self.setFixedSize(*self._video_size(9.0 / 16.0))
        self._center()

    def _start_video(self, path):
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
        except ImportError:
            return False
        player = audio = sink = None
        try:
            player = QMediaPlayer(self)
            audio = QAudioOutput(self)
            sink = QVideoSink(self)
            player.setAudioOutput(audio)
            player.setVideoOutput(sink)
            sink.videoFrameChanged.connect(self._on_video_frame)
            player.errorOccurred.connect(self._on_video_error)
            player.mediaStatusChanged.connect(self._on_media_status)
            player.setSource(QUrl.fromLocalFile(str(path)))
            player.play()
        except Exception:
            for item in (player, audio, sink):
                if item is not None:
                    item.deleteLater()
            return False
        self._player, self._audio, self._sink = player, audio, sink
        return True

    def _stop_video(self, *, keep_frame=True):
        player, audio, sink = self._player, self._audio, self._sink
        self._player = self._audio = self._sink = None
        if sink is not None:
            try:
                sink.videoFrameChanged.disconnect(self._on_video_frame)
            except (RuntimeError, TypeError):
                pass
            sink.deleteLater()
        if player is not None:
            try:
                player.stop()
                player.setVideoOutput(None)
                player.setAudioOutput(None)
            except RuntimeError:
                pass
            player.deleteLater()
        if audio is not None:
            try:
                audio.setMuted(True)
            except RuntimeError:
                pass
            audio.deleteLater()
        if not keep_frame:
            self._video_frame = None
            self._video_masked = None
            self._video_margins = None

    def _on_video_frame(self, frame):
        if not self._video_mode:
            return
        try:
            if not frame.isValid():
                return
            image = frame.toImage()
        except RuntimeError:
            return
        if image.isNull():
            return
        self._video_frame = image
        self._video_masked = None
        if self._video_margins is None:
            margins = self._video_content_margins(image)
            if margins is not None:
                self._video_margins = margins
        if not self._video_sized and self._video_margins is not None:
            left, top, right, bottom = self._video_margins
            content_w = max(1, image.width() - left - right)
            content_h = max(1, image.height() - top - bottom)
            self._video_sized = True
            self.setFixedSize(*self._video_size(content_w / content_h))
            self._center()
        self.update()

    @staticmethod
    def _video_content_margins(frame):
        """Detect pure-black letterbox bars baked into the movie frames.

        Returns ``(left, top, right, bottom)`` in frame pixels, or ``None`` while
        the frame is still too dark (fade-in) to tell bars from content.
        Sampling a sparse grid keeps this cheap enough for every frame, and the
        result is cached on the splash once a usable frame arrives.
        """
        width, height = frame.width(), frame.height()
        if width <= 0 or height <= 0:
            return None

        def bright(value):
            return ((value >> 16) & 0xFF) > 12 or ((value >> 8) & 0xFF) > 12 or (value & 0xFF) > 12

        step_x = max(1, width // 64)
        step_y = max(1, height // 64)
        # A dark fade-in frame must not be mistaken for letterboxing.
        lit = sum(1 for y in range(height // 4, 3 * height // 4, max(1, height // 16))
                  for x in range(width // 4, 3 * width // 4, max(1, width // 16))
                  if bright(frame.pixel(x, y)))
        if lit < 4:
            return None
        limit_y = max(4, int(height * 0.12))
        limit_x = max(4, int(width * 0.12))

        def row_has_content(y):
            return any(bright(frame.pixel(x, y)) for x in range(0, width, step_x))

        def col_has_content(x):
            return any(bright(frame.pixel(x, y)) for y in range(0, height, step_y))

        top = 0
        while top < limit_y and not row_has_content(top):
            top += 1
        bottom = 0
        while bottom < limit_y and not row_has_content(height - 1 - bottom):
            bottom += 1
        left = 0
        while left < limit_x and not col_has_content(left):
            left += 1
        right = 0
        while right < limit_x and not col_has_content(width - 1 - right):
            right += 1
        if (top >= limit_y or bottom >= limit_y or left >= limit_x or right >= limit_x
                or top + bottom >= height or left + right >= width):
            return (0, 0, 0, 0)
        return (left, top, right, bottom)

    def _masked_frame(self, frame, radius):
        """Crop baked-in bars, fill the window, and bake rounded corners.

        The rounded clip and the bottom status gradient are applied on an
        offscreen image in physical pixels, so the movie bitmap itself has
        transparent rounded corners regardless of widget clipping/DPI details.
        Content is scaled with aspect-fill so no letterbox remains.
        """
        dpr = max(1.0, float(self.devicePixelRatioF()))
        width = max(1, int(round(self.width() * dpr)))
        height = max(1, int(round(self.height() * dpr)))
        left, top, right, bottom = self._video_margins or (0, 0, 0, 0)
        content_w = max(1, frame.width() - left - right)
        content_h = max(1, frame.height() - top - bottom)
        source = QRectF(left, top, content_w, content_h)
        scale = max(width / content_w, height / content_h)
        draw_w, draw_h = content_w * scale, content_h * scale
        target = QRectF((width - draw_w) / 2.0, (height - draw_h) / 2.0, draw_w, draw_h)
        canvas = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rounded = QPainterPath()
        radius_px = radius * dpr
        rounded.addRoundedRect(QRectF(0, 0, width, height), radius_px, radius_px)
        painter.setClipPath(rounded)
        painter.drawImage(target, frame, source)
        band = 190.0 * dpr
        gradient = QLinearGradient(0, height - band, 0, height)
        gradient.setColorAt(0.0, QColor(2, 6, 23, 0))
        gradient.setColorAt(1.0, QColor(2, 6, 23, 220))
        painter.fillRect(QRectF(0, height - band, width, band), gradient)
        painter.end()
        canvas.setDevicePixelRatio(dpr)
        return canvas

    def _on_video_error(self, *_args):
        player = self._player
        if player is None:
            return
        try:
            from PySide6.QtMultimedia import QMediaPlayer
            if player.error() == QMediaPlayer.Error.NoError:
                return
        except (ImportError, RuntimeError):
            pass
        self._video_failed()

    def _on_media_status(self, status):
        try:
            from PySide6.QtMultimedia import QMediaPlayer
        except ImportError:
            return
        if status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._video_failed()
            return
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._player is not None:
            # Loop the opening movie until the operator presses Enter.
            self._player.setPosition(0)
            self._player.play()

    def _video_failed(self):
        if not self._video_mode:
            return
        self._stop_video(keep_frame=False)
        self._video_mode = False
        self._video_sized = False
        self._brand.show()
        self._layout.setContentsMargins(46, 40, 46, 34)
        self.setStyleSheet(SPLASH_STYLE)
        self._enter_ready = None
        self._sync_enter_state(force=True)
        self.setFixedSize(760, 470)
        self._center()
        self.update()

    def _video_size(self, aspect):
        aspect = max(0.1, min(10.0, float(aspect)))
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            max_height = max(240, int(available.height() * 0.88))
            max_width = max(220, int(available.width() * 0.88))
        else:
            max_height, max_width = 960, 540
        height = min(max_height, 960)
        width = int(round(height * aspect))
        if width > max_width:
            width = max_width
            height = int(round(width / aspect))
        return max(200, width), max(200, height)

    def _center(self):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            self.move(screen.availableGeometry().center() - self.rect().center())

    def _tick(self):
        if self._video_mode:
            return
        self._phase = (self._phase + 0.012) % 1.0
        self.update()

    def refresh_status(self):
        if self.status_provider is None or self._entered:
            return
        try:
            text = self.status_provider()
        except Exception as exc:
            text = f"状态不可用：{type(exc).__name__}"
        if isinstance(text, tuple):
            text, hint = text
            self.hint.setText(str(hint))
        self.status.setText(str(text))
        self._sync_enter_state()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.enter()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            event.accept()
            return
        super().keyPressEvent(event)

    def enter(self):
        if self._entered or not self._enter_allowed():
            if not self._entered:
                self._sync_enter_state()
            return
        self._entered = True
        self._timer.stop()
        self._poll.stop()
        self._stop_video(keep_frame=True)
        self.entered.emit()

    def cancel(self):
        if self._entered:
            return
        self._entered = True
        self._timer.stop()
        self._poll.stop()
        self._stop_video(keep_frame=True)
        self.cancelled.emit()

    def closeEvent(self, event):
        if not self._entered:
            self._entered = True
            self._timer.stop()
            self._poll.stop()
            self._stop_video(keep_frame=False)
            self.cancelled.emit()
        else:
            self._stop_video(keep_frame=False)
        super().closeEvent(event)

    def fade_out(self, finished=None):
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(220)
        self._fade.setStartValue(float(self.windowOpacity()))
        self._fade.setEndValue(0.0)
        self._fade.setEasingCurve(QEasingCurve.Type.InCubic)

        def done():
            self.close()
            if finished is not None:
                finished()

        self._fade.finished.connect(done)
        self._fade.start()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._video_mode:
            radius = self.VIDEO_RADIUS
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#020617"))
            painter.drawRoundedRect(rect, radius, radius)
            frame = self._video_frame
            if frame is not None and not frame.isNull():
                if self._video_masked is None:
                    self._video_masked = self._masked_frame(frame, radius)
                painter.drawImage(QRectF(0, 0, self.width(), self.height()), self._video_masked)
            painter.end()
            return
        painter.setBrush(QColor("#ffffff"))
        painter.setPen(QPen(QColor("#dbe3ec"), 1))
        painter.drawRoundedRect(rect, 16, 16)
        painter.setClipRect(rect)
        scan_y = int(self._phase * self.height())
        gradient = QLinearGradient(0, scan_y - 32, 0, scan_y + 32)
        gradient.setColorAt(0.0, QColor(37, 99, 235, 0))
        gradient.setColorAt(0.5, QColor(37, 99, 235, 14))
        gradient.setColorAt(1.0, QColor(37, 99, 235, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRect(0, scan_y - 32, self.width(), 64)
        accent = QPen(QColor("#2563eb"))
        accent.setWidth(3)
        accent.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(accent)
        painter.drawLine(46, self.height() - 22, 46 + 120, self.height() - 22)
        painter.end()
