"""Qt-free checks for the GUI context-summarization preferences.

``pymybot.gui.config`` imports only the standard library, so these run without
PySide6 and verify that the new switches persist and are bounds-sanitized.
"""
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
