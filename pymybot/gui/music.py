"""Looping background music for the GUI (operator-managed ``<home>/bgm`` files)."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, QUrl

from ..paths import mybot_home

BACKGROUND_MUSIC_NAME = "百妖行.mp3"
AUDIO_SUFFIXES = (".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac")
_AUTO = object()


def background_music_path():
    """Locate the looping background track under the runtime root.

    ``<mybot home>/bgm/`` is the canonical folder. The named track is preferred;
    if it is missing, the first supported audio file in the folder is used so
    replacing the music only requires dropping another file in. ``MYBOT_GUI_BGM``
    overrides the lookup (a path uses that file, ``0``/``off`` disables music).
    Video files are ignored here; the opening movie is handled by ``splash.py``.
    """
    override = os.environ.get("MYBOT_GUI_BGM")
    if override is not None and override.strip():
        value = override.strip()
        if value.lower() in {"0", "false", "no", "off"}:
            return None
        candidate = Path(value).expanduser()
        return candidate if candidate.is_file() else None
    home = mybot_home()
    directories = []
    for parts in (("bgm",), (".mybot", "bgm")):
        directory = home.joinpath(*parts)
        if directory not in directories:
            directories.append(directory)
    for directory in directories:
        for suffix in AUDIO_SUFFIXES:
            preferred = directory / f"{Path(BACKGROUND_MUSIC_NAME).stem}{suffix}"
            if preferred.is_file():
                return preferred
        if not directory.is_dir():
            continue
        try:
            matches = sorted(path for path in directory.iterdir()
                             if path.is_file() and path.suffix.lower() in AUDIO_SUFFIXES)
        except OSError:
            matches = []
        if matches:
            return matches[0]
    return None


class BackgroundMusic(QObject):
    """Loop one audio file through QtMultimedia, degrading safely when absent."""

    DEFAULT_VOLUME = 0.4

    def __init__(self, parent=None, path=_AUTO, volume=DEFAULT_VOLUME):
        super().__init__(parent)
        if path is _AUTO:
            path = background_music_path()
        self._path = Path(path) if path else None
        self._volume = max(0.0, min(1.0, float(volume)))
        self._player = None
        self._output = None
        self._failed = False
        self._playing = False

    @property
    def path(self):
        return self._path

    @property
    def playing(self):
        return self._playing

    def play(self):
        if self._failed or self._path is None:
            return False
        try:
            if self._player is not None:
                self._player.play()
                self._playing = True
                return True
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        except (ImportError, RuntimeError):
            self._failed = True
            self._playing = False
            return False
        player = output = None
        try:
            player = QMediaPlayer(self)
            output = QAudioOutput(self)
            output.setVolume(self._volume)
            player.setAudioOutput(output)
            player.mediaStatusChanged.connect(self._on_media_status)
            player.errorOccurred.connect(self._on_error)
            if hasattr(QMediaPlayer, "Loops"):
                try:
                    player.setLoops(QMediaPlayer.Loops.Infinite)
                except (AttributeError, RuntimeError, TypeError):
                    pass
            player.setSource(QUrl.fromLocalFile(str(self._path)))
            player.play()
        except Exception:
            for item in (player, output):
                if item is not None:
                    try:
                        item.deleteLater()
                    except RuntimeError:
                        pass
            self._failed = True
            self._playing = False
            return False
        self._player, self._output = player, output
        self._playing = True
        return True

    def _on_media_status(self, status):
        try:
            from PySide6.QtMultimedia import QMediaPlayer
        except ImportError:
            return
        if status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._failed = True
            self._playing = False
            return
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._player is not None:
            # Loop even when the multimedia backend ignores setLoops().
            try:
                self._player.setPosition(0)
                self._player.play()
            except RuntimeError:
                pass

    def _on_error(self, *_args):
        try:
            from PySide6.QtMultimedia import QMediaPlayer
        except ImportError:
            self._failed = True
            self._playing = False
            return
        player = self._player
        if player is None:
            return
        try:
            if player.error() != QMediaPlayer.Error.NoError:
                self._failed = True
                self._playing = False
        except RuntimeError:
            self._failed = True
            self._playing = False

    def stop(self):
        player, output = self._player, self._output
        self._player = self._output = None
        self._playing = False
        if player is not None:
            for signal, handler in ((player.mediaStatusChanged, self._on_media_status),
                                    (player.errorOccurred, self._on_error)):
                try:
                    signal.disconnect(handler)
                except (RuntimeError, TypeError):
                    pass
            try:
                player.stop()
                player.setAudioOutput(None)
            except RuntimeError:
                pass
            player.deleteLater()
        if output is not None:
            try:
                output.setMuted(True)
            except RuntimeError:
                pass
            output.deleteLater()

    close = stop
