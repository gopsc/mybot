"""The operator configuration file: parsing, precedence, secrets and CLI wiring."""
import json
import os
import sys
import threading
from pathlib import Path

import pytest

from pymybot import cli, config


SAMPLE = """\
# operator notes survive edits
[agent]
model = "deepseek:deepseek-chat"
timeout = 120
api_key_env = "DEEPSEEK_API_KEY"

[paths]
workspace = "work"
module_path = ["modules", "shared/modules"]

[defaults]
robot = "spider"
timeout = 30

[robots.spider]
robot = "robots/spider.sql"
input = "scripts/walk.mt"
read_var = ["battery"]
vars = { mode = "demo" }

[devices]
uart_arm = "/dev/ttyUSB0"
i2c_bus = "/dev/i2c-1"
"""


def write(tmp_path, text=SAMPLE, name="config.toml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# -- loading ----------------------------------------------------------------
def test_missing_file_is_an_empty_configuration(tmp_path):
    settings = config.load(tmp_path / "absent.toml")
    assert settings.exists is False and settings.data == {}
    assert settings.get("agent.model") is None
    assert settings.preset("anything") == {}


def test_load_reads_sections_presets_and_paths(tmp_path):
    settings = config.load(write(tmp_path))
    assert settings.get("agent.model") == "deepseek:deepseek-chat"
    assert settings.section("defaults")["robot"] == "spider"
    preset = settings.preset("spider")
    assert preset["robot"] == "robots/spider.sql"
    assert preset["timeout"] == 30  # [defaults] still applies
    assert settings.resolve("robots/spider.sql") == str(tmp_path / "work" / "robots" / "spider.sql")
    assert settings.resolve("~/work") == str(Path.home() / "work")


def test_relative_paths_follow_the_workspace(tmp_path):
    path = write(tmp_path, '[paths]\nworkspace = "work"\n[robots.a]\nrobot = "robots/a.sql"\n')
    settings = config.load(path)
    assert settings.resolve("robots/a.sql") == str(tmp_path / "work" / "robots" / "a.sql")


def test_bare_names_are_not_turned_into_paths(tmp_path):
    settings = config.load(write(tmp_path))
    assert settings.resolve_or_keep("spider") == "spider"
    assert settings.resolve_or_keep("robots/spider.sql") == str(tmp_path / "work" / "robots" / "spider.sql")


def test_malformed_toml_is_a_clear_error(tmp_path):
    path = write(tmp_path, "[agent\nmodel = 1\n")
    with pytest.raises(config.ConfigError, match="config.toml"):
        config.load(path)


def test_wrong_type_names_the_key(tmp_path):
    path = write(tmp_path, '[agent]\ntimeout = "soon"\n')
    with pytest.raises(config.ConfigError, match=r"agent\.timeout"):
        config.load(path)


def test_unknown_keys_warn_but_do_not_fail(tmp_path):
    path = write(tmp_path, "[agent]\nmodle = 'typo'\n[extra]\nx = 1\n")
    settings = config.load(path)
    joined = " ".join(settings.warnings)
    assert "agent.modle" in joined and "[extra]" in joined


def test_bad_robot_preset_and_device_names_are_rejected(tmp_path):
    with pytest.raises(config.ConfigError, match="robot preset name"):
        config.load(write(tmp_path, '[robots."bad.name"]\nrobot = "x"\n'))
    with pytest.raises(config.ConfigError, match="safe identifier"):
        config.load(write(tmp_path, '[devices]\n"bad name" = "/dev/x"\n'))


# -- precedence and secrets -------------------------------------------------
def test_environment_wins_over_the_file(monkeypatch, tmp_path):
    monkeypatch.delenv("MYBOT_MODEL", raising=False)
    settings = config.load(write(tmp_path))
    assert config.agent_fallbacks(settings)["model"] == "deepseek:deepseek-chat"
    monkeypatch.setenv("MYBOT_MODEL", "openai:gpt-4o")
    assert config.agent_fallbacks(settings)["model"] == "openai:gpt-4o"


def test_plaintext_key_is_redacted_exported_and_flagged(tmp_path):
    path = write(tmp_path, '[agent]\napi_key = "sk-secret"\n')
    settings = config.load(path)
    assert config.redacted(settings)["agent"]["api_key"] == "***"
    exported = config.canonical(settings)
    assert "sk-secret" not in exported and "api_key =" not in exported
    if sys.platform != "win32":
        os.chmod(path, 0o644)
        warnings = " ".join(config.load(path).warnings)
        assert "plaintext API key" in warnings


def test_canonical_rewrites_home_paths(tmp_path):
    home_path = str(Path.home() / "robot-work" / "spider.sql")
    # A Windows path contains backslashes, which are escapes inside a TOML basic
    # string; JSON string escaping is TOML-compatible for the values we accept.
    settings = config.load(write(tmp_path, f'[paths]\nworkspace = {json.dumps(home_path)}\n'))
    assert 'workspace = "~/robot-work/spider.sql"' in config.canonical(settings)


# -- editing ----------------------------------------------------------------
def test_update_preserves_comments_and_unknown_content(tmp_path):
    path = write(tmp_path)
    config.update(path, {"agent.timeout": 200, "devices.uart_arm": "COM3",
                         "defaults.robot": None})
    text = path.read_text(encoding="utf-8")
    assert "# operator notes survive edits" in text
    assert "timeout = 200" in text and "timeout = 120" not in text
    assert 'uart_arm = "COM3"' in text
    settings = config.load(path)
    assert settings.get("agent.timeout") == 200
    assert settings.get("devices.uart_arm") == "COM3"
    # [defaults].robot was removed; [robots.spider].robot is a different key.


def test_update_creates_missing_sections(tmp_path):
    path = write(tmp_path, "# fresh\n")
    config.update(path, {"agent.model": "anthropic:claude", "devices.uart": "/dev/ttyUSB1"})
    settings = config.load(path)
    assert settings.get("agent.model") == "anthropic:claude"
    assert settings.get("devices.uart") == "/dev/ttyUSB1"
    assert path.read_text(encoding="utf-8").startswith("# fresh")


def test_update_removes_the_key_only(tmp_path):
    path = write(tmp_path)
    config.update(path, {"defaults.timeout": None})
    text = path.read_text(encoding="utf-8")
    assert "timeout = 30" not in text and "timeout = 120" in text


def test_set_values_rejects_and_rolls_back(tmp_path):
    path = write(tmp_path)
    before = path.read_text(encoding="utf-8")
    with pytest.raises(config.ConfigError, match="agent.timeout"):
        config.set_values(path, {"agent.timeout": "soon"})
    assert path.read_text(encoding="utf-8") == before
    config.set_values(path, {"agent.timeout": 45})
    assert config.load(path).get("agent.timeout") == 45


def test_validate_key_rejects_unknown_sections(tmp_path):
    for key in ("agent.nope", "nope.x", "devices.bad name", "robots.a.b.robot"):
        with pytest.raises(config.ConfigError):
            config.validate_key(key)
    config.validate_key("robots.spider.robot")
    config.validate_key("devices.uart_arm")


def test_parse_value_understands_toml_scalars():
    assert config.parse_value("60") == 60
    assert config.parse_value("true") is True
    assert config.parse_value("deepseek:chat") == "deepseek:chat"
    assert config.parse_value('["a", "b"]') == ["a", "b"]


# -- bindings ---------------------------------------------------------------
def test_devices_and_vars_become_bindings(monkeypatch, tmp_path):
    settings = config.load(write(tmp_path))
    bindings = settings.bindings(settings.preset("spider"))
    assert bindings == {"uart_arm": "/dev/ttyUSB0", "i2c_bus": "/dev/i2c-1", "mode": "demo"}
    monkeypatch.setenv("MYBOT_DEVICE_UART_ARM", "/dev/ttyUSB9")
    assert settings.bindings(settings.preset("spider"))["uart_arm"] == "/dev/ttyUSB9"


def test_invalid_binding_name_is_rejected(tmp_path):
    with pytest.raises(config.ConfigError, match="safe identifier"):
        config.load(write(tmp_path, '[devices]\n"bad name" = "/dev/x"\n'))


# -- CLI wiring -------------------------------------------------------------
def test_robot_and_input_come_from_the_preset(tmp_path):
    path = write(tmp_path)
    args = cli.parse_args(["run", "--config", str(path), "--allow-hardware"])
    assert args.robot == str(tmp_path / "work" / "robots" / "spider.sql")
    assert args.input == str(tmp_path / "work" / "scripts" / "walk.mt")
    assert args.timeout == 30
    assert args.module_path == [str(tmp_path / "work" / "modules"), str(tmp_path / "work" / "shared" / "modules")]


def test_explicit_flags_beat_the_file(tmp_path):
    path = write(tmp_path)
    robot = tmp_path / "other.sql"
    args = cli.parse_args(["run", "--config", str(path), "--robot", str(robot),
                           "--timeout", "5", "--module-path", str(tmp_path)])
    assert args.robot == str(robot) and args.timeout == 5
    assert args.module_path == [str(tmp_path)]


@pytest.mark.parametrize("flags", [(), ("--source", "dnfs"), ("--source=dnfs",)])
def test_config_supplies_dnfs_names_without_path_resolution(tmp_path, flags):
    path = write(tmp_path, '[paths]\nworkspace = "work"\n'
                           '[defaults]\nrobot = "spider"\nsource = "dnfs"\n'
                           '[robots.spider]\nrobot = "robot.local"\ninput = "group/walk.mt"\n')
    args = cli.parse_args(["run", "--config", str(path), *flags])
    assert args.source == "dnfs"
    assert args.robot == "robot.local" and args.input == "group/walk.mt"


@pytest.mark.parametrize(("flags", "source"), [
    (("--source", "filesystem", "--source=dnfs"), "dnfs"),
    (("--source=dnfs", "--source", "filesystem"), "filesystem"),
    (("--source=filesystem",), "filesystem"),
])
def test_last_source_flag_controls_config_path_resolution(tmp_path, flags, source):
    path = write(tmp_path, '[paths]\nworkspace = "work"\n'
                           '[defaults]\nrobot = "spider"\nsource = "dnfs"\n'
                           '[robots.spider]\nrobot = "robots/spider.sql"\ninput = "group/walk.mt"\n')
    args = cli.parse_args(["run", "--config", str(path), *flags])
    assert args.source == source
    if source == "dnfs":
        assert args.robot == "robots/spider.sql" and args.input == "group/walk.mt"
    else:
        assert args.robot == str(tmp_path / "work" / "robots" / "spider.sql")
        assert args.input == str(tmp_path / "work" / "group" / "walk.mt")


def test_no_agent_keeps_preset_dnfs_group_input(tmp_path):
    path = write(tmp_path, '[defaults]\nrobot = "demo"\nsource = "dnfs"\n'
                           '[robots.demo]\ninput = "group/walk.mt"\n')
    args = cli.parse_args(["--no-agent", "--config", str(path)])
    assert (args.command, args.source, args.input) == ("run", "dnfs", "group/walk.mt")


def test_explicit_filesystem_inputs_keep_current_directory_priority(tmp_path, monkeypatch):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    path = write(config_dir)
    monkeypatch.chdir(tmp_path)
    Path("cli").mkdir()
    Path("cli/robot.sql").touch()
    Path("cli/walk.mt").touch()
    args = cli.parse_args(["run", "--config", str(path), "--robot", "cli/robot.sql", "--input", "cli/walk.mt"])
    assert args.robot == "cli/robot.sql" and args.input == "cli/walk.mt"


def test_existing_documented_env_names_still_work(monkeypatch, tmp_path):
    path = write(tmp_path)
    robot = tmp_path / "r.sql"
    monkeypatch.setenv("MYBOT_MODEL", "anthropic:claude")
    args = cli.parse_args(["agent", "--config", str(path), "--robot", str(robot),
                           "--task", "hi", "--no-session-log"])
    assert args.model == "anthropic:claude"
    monkeypatch.delenv("MYBOT_MODEL")
    args = cli.parse_args(["agent", "--config", str(path), "--robot", str(robot),
                           "--task", "hi", "--no-session-log"])
    assert args.model == "deepseek:deepseek-chat"


def test_missing_robot_is_a_usage_error_with_a_hint(tmp_path, monkeypatch):
    monkeypatch.setenv("MYBOT_CONFIG", str(tmp_path / "absent.toml"))
    with pytest.raises(cli.UsageError, match="--robot is required"):
        cli.parse_args(["run", "--input", "a.mt"])


def test_invalid_config_file_is_a_usage_error(tmp_path):
    path = write(tmp_path, "[agent]\ntimeout = 'soon'\n")
    with pytest.raises(cli.UsageError, match=r"agent\.timeout"):
        cli.parse_args(["doctor", "--config", str(path)])


def test_device_bindings_reach_session_bindings_and_var_wins(tmp_path):
    path = write(tmp_path)
    args = cli.parse_args(["run", "--config", str(path), "--var", "uart_arm=COM7"])
    assert cli.session_bindings(args)["uart_arm"] == "COM7"
    assert cli.session_bindings(args)["mode"] == "demo"


# -- GUI shares the same file ----------------------------------------------
def test_gui_and_cli_share_one_file(tmp_path, monkeypatch):
    from pymybot.gui.config import GuiConfig
    monkeypatch.delenv("MYBOT_MODEL", raising=False)
    path = tmp_path / "config.toml"
    cfg = GuiConfig(workspace=str(tmp_path), model="openai:gpt-4o", timeout=45,
                    module_paths=[str(tmp_path / "modules")], read_vars=["v0"],
                    robot=str(tmp_path / "robots" / "a.sql"), session_log=False,
                    max_context_tokens=32768, vars={"user": "secret"}, allow_hardware=True)
    cfg.store(path)
    text = path.read_text(encoding="utf-8")
    assert "allow_hardware" not in text and "vars" not in text and "secret" not in text
    loaded = GuiConfig.load(path)
    assert loaded.model == "openai:gpt-4o" and loaded.timeout == 45
    assert loaded.session_log is False and loaded.read_vars == ["v0"]
    assert loaded.allow_hardware is False
    args = cli.parse_args(["agent", "--config", str(path), "--task", "hi"])
    assert args.model == "openai:gpt-4o" and args.timeout == 45
    assert args.read_var == ["v0"]
    config.set_values(path, {"agent.model": "deepseek:chat", "agent.timeout": 30})
    assert GuiConfig.load(path).model == "deepseek:chat"


def test_gui_store_keeps_operator_comments(tmp_path):
    from pymybot.gui.config import GuiConfig
    path = tmp_path / "config.toml"
    path.write_text("# keep me\n[agent]\nmodel = \"x:y\"\n", encoding="utf-8")
    GuiConfig(model="openai:new").store(path)
    assert "# keep me" in path.read_text(encoding="utf-8")
    assert GuiConfig.load(path).model == "openai:new"


def test_gui_imports_legacy_settings_once(tmp_path, monkeypatch):
    import json
    from pymybot.gui import config as gui_config
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    monkeypatch.delenv("MYBOT_CONFIG", raising=False)
    legacy = tmp_path / "legacy"
    monkeypatch.setattr(gui_config, "config_home", lambda: legacy)
    legacy.mkdir()
    (legacy / "settings.json").write_text(json.dumps({"model": "openai:old"}), encoding="utf-8")
    loaded = gui_config.GuiConfig.load(gui_config.userconfig.default_path())
    assert loaded.model == "openai:old"

def test_config_init_show_set_export_import(tmp_path, monkeypatch):
    target = tmp_path / "mybot.toml"
    monkeypatch.setenv("MYBOT_CONFIG", str(target))
    init = cli.execute(cli.parse_args(["config", "init"]), threading.Event())
    assert init["written"] == str(target) and target.is_file()
    assert "[agent]" in target.read_text(encoding="utf-8")

    cli.execute(cli.parse_args(["config", "set", "agent.model", "deepseek:chat"]), threading.Event())
    shown = cli.execute(cli.parse_args(["config", "show"]), threading.Event())
    assert shown["sections"]["agent"]["model"] == "deepseek:chat"

    cli.execute(cli.parse_args(["config", "set", "agent.api_key", "sk-plain"]), threading.Event())
    shown = cli.execute(cli.parse_args(["config", "show"]), threading.Event())
    assert shown["sections"]["agent"]["api_key"] == "***"

    exported = tmp_path / "portable.toml"
    cli.execute(cli.parse_args(["config", "export", "--path", str(exported)]), threading.Event())
    assert "sk-plain" not in exported.read_text(encoding="utf-8")

    other = write(tmp_path, '[agent]\nmodel = "openai:gpt-4o"\n', name="other.toml")
    imported = cli.execute(cli.parse_args(["config", "import", str(other)]), threading.Event())
    assert imported["path"] == str(other)
    assert config.load(target).get("agent.model") == "openai:gpt-4o"


def test_config_set_unset_and_validation(tmp_path, monkeypatch):
    target = write(tmp_path)
    monkeypatch.setenv("MYBOT_CONFIG", str(target))
    with pytest.raises(cli.UsageError, match="unknown key"):
        cli.execute(cli.parse_args(["config", "set", "agent.nope", "1"]), threading.Event())
    with pytest.raises(cli.UsageError):
        cli.execute(cli.parse_args(["config", "set", "agent.timeout", "soon"]), threading.Event())
    cli.execute(cli.parse_args(["config", "set", "agent.model", "--unset"]), threading.Event())
    assert config.load(target).get("agent.model") is None


def test_config_export_never_overwrites_without_force(tmp_path, monkeypatch):
    target = tmp_path / "used.toml"
    target.write_text("x", encoding="utf-8")
    monkeypatch.setenv("MYBOT_CONFIG", str(target))
    with pytest.raises(cli.UsageError, match="--force"):
        cli.execute(cli.parse_args(["config", "init"]), threading.Event())


def test_doctor_reports_config_agent_and_devices(tmp_path, monkeypatch, capsys):
    import json
    target = write(tmp_path, '[agent]\nmodel = "deepseek:deepseek-chat"\n'
                             '[devices]\nloop = "/dev/null"\n')
    monkeypatch.setenv("MYBOT_CONFIG", str(target))
    monkeypatch.delenv("MYBOT_MODEL", raising=False)
    code = cli.main(["doctor"])
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert code == 0 and payload["ok"] is True
    assert payload["config"]["exists"] is True
    assert payload["agent"]["model"] == "deepseek:deepseek-chat"
    item = payload["devices"]["items"][0]
    assert item["path"] == "/dev/null"
    if sys.platform != "win32":
        assert item["exists"] is True


def test_config_export_guards_existing_and_live(tmp_path, monkeypatch):
    target = write(tmp_path)
    monkeypatch.setenv("MYBOT_CONFIG", str(target))
    existing = tmp_path / "out.toml"
    existing.write_text("x", encoding="utf-8")
    with pytest.raises(cli.UsageError, match="--force"):
        cli.execute(cli.parse_args(["config", "export", "--path", str(existing)]),
                    threading.Event())
    with pytest.raises(cli.UsageError, match="live"):
        cli.execute(cli.parse_args(["config", "export", "--path", str(target)]),
                    threading.Event())


def test_no_agent_does_not_apply_agent_defaults(tmp_path):
    path = write(tmp_path)
    script = tmp_path / "a.mt"
    script.write_text("1;\n", encoding="utf-8")
    args = cli.parse_args(["--no-agent", "--config", str(path), "--input", str(script)])
    assert args.command == "run"
    assert args.model is None and args.api_key_env is None and args.api_key is None
    assert args.robot == str(tmp_path / "work" / "robots" / "spider.sql")


def test_gui_store_backs_up_an_unparsable_file(tmp_path):
    from pymybot.gui.config import GuiConfig
    path = tmp_path / "config.toml"
    path.write_text("[agent\n", encoding="utf-8")
    GuiConfig(model="openai:x").store(path)
    assert (tmp_path / "config.toml.bak").read_text(encoding="utf-8") == "[agent\n"
    assert GuiConfig.load(path).model == "openai:x"


def test_default_path_follows_home_and_override(monkeypatch, tmp_path):
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path))
    monkeypatch.delenv("MYBOT_CONFIG", raising=False)
    assert config.default_path() == tmp_path / "config.toml"
    monkeypatch.setenv("MYBOT_CONFIG", str(tmp_path / "x.toml"))
    assert config.default_path() == tmp_path / "x.toml"


def test_flag_beats_environment_and_file(monkeypatch, tmp_path):
    path = write(tmp_path)
    monkeypatch.setenv("MYBOT_MODEL", "anthropic:from-env")
    args = cli.parse_args(["agent", "--config", str(path), "--robot", str(tmp_path / "r.sql"),
                           "--task", "hi", "--model", "openai:from-flag"])
    assert args.model == "openai:from-flag"


def test_gui_resolves_tilde_and_relative_paths_from_the_file(tmp_path, monkeypatch):
    from pymybot.gui.config import GuiConfig
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    path = write(tmp_path, '[paths]\nworkspace = "~/w"\nmodule_path = ["~/w/modules"]\n'
                           'scripts_dir = "scripts"\n[defaults]\nrobot = "robots/a.sql"\n')
    cfg = GuiConfig.load(path)
    assert cfg.workspace == str(home / "w")
    assert cfg.module_paths == [str(home / "w" / "modules")]
    assert cfg.scripts_dir == str(home / "w" / "scripts")
    assert cfg.robot == str(home / "w" / "robots" / "a.sql")


def test_merge_args_expands_tilde_from_cli(tmp_path):
    from types import SimpleNamespace
    from pymybot.gui.config import GuiConfig, merge_args
    merged = merge_args(GuiConfig(), SimpleNamespace(workspace_dir="~/here"))
    assert merged.workspace == str(Path("~/here").expanduser())


def test_cli_expands_tilde_in_explicit_paths():
    args = cli.parse_args(["check", "--robot", "~/r.sql", "--module-path", "~/m"])
    assert args.robot == str(Path("~/r.sql").expanduser())
    assert args.module_path == [str(Path("~/m").expanduser())]


# -- agent tool gates supplied by the file -----------------------------------
@pytest.mark.parametrize("flag", ["enable_file_tools", "enable_shell"])
def test_config_file_tools_use_the_declared_workspace(tmp_path, flag):
    (tmp_path / "work").mkdir()
    (tmp_path / "r.sql").write_text("", encoding="utf-8")
    path = write(tmp_path, f'[paths]\nworkspace = "work"\n[agent]\n{flag} = true\n')
    args = cli.parse_args(["agent", "--config", str(path), "--robot", str(tmp_path / "r.sql"),
                           "--task", "hi"])
    assert args.workspace_dir == str(tmp_path / "work")
    assert args.enable_shell is (flag == "enable_shell")


def test_agent_workspace_dir_beats_paths_workspace(tmp_path):
    (tmp_path / "files").mkdir()
    (tmp_path / "r.sql").write_text("", encoding="utf-8")
    path = write(tmp_path, '[paths]\nworkspace = "work"\n'
                           '[agent]\nenable_file_tools = true\nworkspace_dir = "files"\n')
    args = cli.parse_args(["agent", "--config", str(path), "--robot", str(tmp_path / "r.sql"),
                           "--task", "hi"])
    # A relative agent.workspace_dir follows the same rule as every other path.
    assert args.workspace_dir == str(tmp_path / "work" / "files")


def test_explicit_workspace_dir_beats_the_file(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "r.sql").write_text("", encoding="utf-8")
    path = write(tmp_path, '[paths]\nworkspace = "work"\n[agent]\nenable_file_tools = true\n')
    args = cli.parse_args(["agent", "--config", str(path), "--robot", str(tmp_path / "r.sql"),
                           "--task", "hi", "--workspace-dir", str(other)])
    assert args.workspace_dir == str(other)


def test_file_tools_without_any_directory_are_rejected(tmp_path):
    (tmp_path / "r.sql").write_text("", encoding="utf-8")
    path = write(tmp_path, "[agent]\nenable_file_tools = true\n")
    with pytest.raises(cli.UsageError, match="enable_file_tools"):
        cli.parse_args(["agent", "--config", str(path), "--robot", str(tmp_path / "r.sql"),
                        "--task", "hi"])


def test_dnfs_prompt_node_comes_from_the_file_for_the_cli(tmp_path):
    (tmp_path / "r.sql").write_text("", encoding="utf-8")
    path = write(tmp_path, '[agent]\ndnfs_prompts = "mybot/spider_prompts"\n')
    base = ["agent", "--config", str(path), "--robot", str(tmp_path / "r.sql"), "--task", "hi"]
    assert cli.parse_args(base).dnfs_prompts == "mybot/spider_prompts"
    assert cli.parse_args([*base, "--dnfs-prompts", "other/node"]).dnfs_prompts == "other/node"


def test_tool_error_receipts_switch_reaches_both_entry_points(tmp_path):
    from pymybot.gui.config import GuiConfig
    (tmp_path / "r.sql").write_text("", encoding="utf-8")
    path = tmp_path / "config.toml"
    GuiConfig(debug_tool_errors=True).store(path)
    assert "debug_tool_errors = true" in path.read_text(encoding="utf-8")
    assert GuiConfig.load(path).debug_tool_errors is True
    args = cli.parse_args(["agent", "--config", str(path), "--robot", str(tmp_path / "r.sql"),
                           "--task", "hi"])
    assert args.debug_tool_errors is True
