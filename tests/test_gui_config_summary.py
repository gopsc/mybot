"""Checks for GUI settings layout and context-summarization preferences."""
import pytest

from pymybot.gui.config import GuiConfig


def test_gui_config_summary_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    cfg = GuiConfig(workspace=str(tmp_path), max_context_tokens=32768,
                    context_summarize=True, summary_target_tokens=2048,
                    summary_keep_recent_turns=3)
    cfg.store(path)
    loaded = GuiConfig.load(path)
    assert loaded.context_summarize is True
    assert loaded.summary_target_tokens == 2048
    assert loaded.summary_keep_recent_turns == 3


def test_gui_defaults_enable_automatic_compression():
    cfg = GuiConfig()
    assert cfg.max_context_tokens == 64000
    assert cfg.context_summarize is True


def test_gui_config_summary_sanitized_bounds():
    sanitized = GuiConfig(context_summarize="yes", summary_target_tokens=99999,
                          summary_keep_recent_turns=99).sanitized()
    assert sanitized.context_summarize is False
    assert sanitized.summary_target_tokens == 1024
    assert sanitized.summary_keep_recent_turns == 2


def test_compact_settings_scrolls_without_moving_footer(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from pymybot.gui.app import SettingsDialog

    app = widgets.QApplication.instance() or widgets.QApplication([])
    dialog = SettingsDialog(None, GuiConfig(), str(tmp_path))
    loaded = []
    monkeypatch.setattr(dialog.prompts, "ensure_loaded", lambda: loaded.append(True))
    try:
        dialog.show()
        assert dialog.height() <= 540
        assert all(isinstance(dialog.tabs.widget(i), widgets.QScrollArea) for i in range(dialog.tabs.count()))
        dialog.tabs.setCurrentIndex(1)
        dialog.resize(dialog.width(), 380)
        app.processEvents()
        page = dialog.tabs.currentWidget()
        bar = page.verticalScrollBar()
        assert bar.isVisible() and bar.maximum() > 0
        footer = dialog.buttons.geometry()
        bar.setValue(bar.maximum())
        app.processEvents()
        assert page.widget().y() < 0
        assert dialog.buttons.isVisible() and dialog.buttons.geometry() == footer
        assert dialog.rect().contains(footer)
        assert loaded == []
        dialog.tabs.setCurrentIndex(dialog.tabs.count() - 1)
        assert loaded == [True]
    finally:
        dialog.close()


def test_settings_dialog_keeps_the_tool_error_switch(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from pymybot.gui.app import SettingsDialog

    widgets.QApplication.instance() or widgets.QApplication([])
    dialog = SettingsDialog(None, GuiConfig(debug_tool_errors=True), str(tmp_path))
    try:
        dialog._save()
        assert dialog.values["debug_tool_errors"] is True
        empty = SettingsDialog(None, GuiConfig(), str(tmp_path))
        try:
            empty._save()
            assert empty.values["debug_tool_errors"] is False
        finally:
            empty.close()
    finally:
        dialog.close()
