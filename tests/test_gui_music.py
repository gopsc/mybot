"""Looping background music: runtime lookup and QtMultimedia lifecycle."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QObject, Signal

from pymybot.gui import music as music_module


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    application = QApplication.instance() or QApplication([])
    yield application


def test_background_music_path_prefers_named_track_and_ignores_video(tmp_path, monkeypatch):
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    monkeypatch.delenv("MYBOT_GUI_BGM", raising=False)
    assert music_module.background_music_path() is None

    bgm = tmp_path / "bgm"
    bgm.mkdir()
    (bgm / "百妖行.mp4").write_bytes(b"video")
    assert music_module.background_music_path() is None

    track = bgm / music_module.BACKGROUND_MUSIC_NAME
    track.write_bytes(b"audio")
    assert music_module.background_music_path() == track

    monkeypatch.setenv("MYBOT_GUI_BGM", "0")
    assert music_module.background_music_path() is None
    monkeypatch.setenv("MYBOT_GUI_BGM", str(track))
    assert music_module.background_music_path() == track
    monkeypatch.setenv("MYBOT_GUI_BGM", str(tmp_path / "missing.mp3"))
    assert music_module.background_music_path() is None


def test_background_music_path_falls_back_to_other_audio_files(tmp_path, monkeypatch):
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    monkeypatch.delenv("MYBOT_GUI_BGM", raising=False)
    bgm = tmp_path / "bgm"
    bgm.mkdir()
    track = bgm / "other.ogg"
    track.write_bytes(b"audio")
    assert music_module.background_music_path() == track


def test_background_music_plays_loops_and_stops(qapp, tmp_path, monkeypatch):
    track = tmp_path / "track.mp3"
    track.write_bytes(b"audio")
    players = []
    outputs = []

    class FakeStatus:
        EndOfMedia = 1
        InvalidMedia = 2

    class FakeError:
        NoError = 0
        FormatError = 1

    class FakeLoops:
        Infinite = 99

    class FakeOutput:
        def __init__(self, parent=None):
            self.parent = parent
            self.volume = None
            self.muted = False
            self.deleted = False
            outputs.append(self)

        def setVolume(self, value):
            self.volume = value

        def setMuted(self, value):
            self.muted = value

        def deleteLater(self):
            self.deleted = True

    class FakePlayer(QObject):
        mediaStatusChanged = Signal(object)
        errorOccurred = Signal(object, str)
        MediaStatus = FakeStatus
        Error = FakeError
        Loops = FakeLoops

        def __init__(self, parent=None):
            super().__init__(parent)
            self.source = None
            self.output = None
            self.played = 0
            self.stopped = 0
            self.position = None
            self.loops = None
            self.deleted = False
            self._error = FakeError.NoError
            players.append(self)

        def setAudioOutput(self, output):
            self.output = output

        def setSource(self, url):
            self.source = url.toLocalFile()

        def setLoops(self, loops):
            self.loops = loops

        def play(self):
            self.played += 1

        def stop(self):
            self.stopped += 1

        def setPosition(self, position):
            self.position = position

        def error(self):
            return self._error

        def deleteLater(self):
            self.deleted = True

    monkeypatch.setitem(sys.modules, "PySide6.QtMultimedia", SimpleNamespace(
        QMediaPlayer=FakePlayer, QAudioOutput=FakeOutput))

    bgm = music_module.BackgroundMusic(path=track, volume=0.5)
    try:
        assert bgm.path == track
        assert bgm.play() is True
        player = players[-1]
        output = outputs[-1]
        assert Path(player.source) == track
        assert player.played == 1
        assert player.loops == FakeLoops.Infinite
        assert output.volume == 0.5
        assert bgm.playing is True

        player.mediaStatusChanged.emit(FakeStatus.EndOfMedia)
        assert player.position == 0
        assert player.played == 2

        player.mediaStatusChanged.emit(FakeStatus.InvalidMedia)
        assert bgm.playing is False

        bgm.stop()
        assert player.stopped == 1
        assert player.deleted is True
        assert output.deleted is True
        assert bgm.playing is False
    finally:
        bgm.stop()


def test_background_music_missing_or_disabled_is_silent(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    monkeypatch.delenv("MYBOT_GUI_BGM", raising=False)
    bgm = music_module.BackgroundMusic()
    assert bgm.path is None
    assert bgm.play() is False
    assert bgm.playing is False
    bgm.stop()


def test_app_music_starts_once_and_stops():
    from pymybot.gui import app as gui_app

    calls = []
    dummy = SimpleNamespace(
        _music_started=False, _stopping=False,
        music=SimpleNamespace(play=lambda: calls.append("play"),
                              stop=lambda: calls.append("stop")))
    gui_app.App.start_background_music(dummy)
    gui_app.App.start_background_music(dummy)
    assert calls == ["play"]
    gui_app.App.stop_background_music(dummy)
    assert calls == ["play", "stop"]
    assert dummy._music_started is False
