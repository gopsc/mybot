from pathlib import Path
import sys

import pytest

from conftest import usable_symlink
from pymybot import paths


def test_source_assets_fall_back_to_the_checkout(tmp_path, monkeypatch):
    package = tmp_path / "pkg"
    packaged = package / "assets" / "modules"
    packaged.mkdir(parents=True)
    monkeypatch.setattr(paths, "package_dir", lambda: package)
    monkeypatch.setattr(paths, "source_root", lambda: tmp_path)

    assert paths.asset_path("modules") == packaged
    source_robots = tmp_path / "assets" / "robots"
    source_robots.mkdir(parents=True)
    (source_robots / "demo.sql").write_text("", encoding="utf-8")
    assert paths.asset_path("robots") == source_robots
    assert paths.asset_path("shared") == tmp_path / "shared"
    (package / "assets" / "shared").mkdir()
    assert paths.asset_path("shared") == package / "assets" / "shared"


def test_frozen_assets_come_from_meipass(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    expected = bundle / "pymybot" / "assets"
    expected.mkdir(parents=True)
    monkeypatch.setattr(paths, "package_dir", lambda: tmp_path / "pkg")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

    assert paths.asset_dir() == expected
    assert paths.asset_path("modules") == expected / "modules"
    # Missing frozen assets must not silently fall back to a checkout.
    assert paths.asset_path("robots") == expected / "robots"


def test_nuitka_assets_resolve_beside_executable(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(paths, "__compiled__", object(), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "pymybot.exe"))
    expected = tmp_path / "pymybot" / "assets" / "modules"
    expected.mkdir(parents=True)
    assert paths.asset_path("modules") == expected


def test_nuitka_build_counts_as_frozen(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert not paths.frozen()
    monkeypatch.setattr(paths, "__compiled__", object(), raising=False)
    assert paths.frozen()


def test_real_checkout_uses_top_level_directories():
    assert paths.asset_path("modules") == paths.source_root() / "modules"
    assert paths.asset_path("scripts") == paths.source_root() / "scripts"
    assert paths.asset_path("prompts") == paths.source_root() / "prompts"


def test_bytecode_only_source_assets_do_not_shadow_the_checkout(tmp_path, monkeypatch):
    # Regression: a leftover assets/modules/__pycache__ (only .pyc files) made
    # asset_path("modules") return an empty root, so no driver could be found.
    monkeypatch.setattr(paths, "package_dir", lambda: tmp_path / "pkg")
    monkeypatch.setattr(paths, "source_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "frozen", lambda: False)
    cache = tmp_path / "assets" / "modules" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "Dev_enum.cpython-313.pyc").write_bytes(b"\0")
    (tmp_path / "assets" / "scripts").mkdir()

    assert paths.asset_path("modules") == tmp_path / "modules"
    assert paths.asset_path("scripts") == tmp_path / "scripts"


@pytest.mark.parametrize("with_pyproject", [False, True], ids=["skill-copy", "checkout"])
def test_source_bundle_roots_protect_skill_root(tmp_path, monkeypatch, with_pyproject):
    skill = tmp_path / "skill"
    package = skill / "scripts" / "pymybot"
    package.mkdir(parents=True)
    if with_pyproject:
        (skill / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    source = skill if with_pyproject else skill / "scripts"
    assets = {source / "assets" / kind for kind in ("robots", "modules", "scripts")}
    for asset in assets:
        asset.mkdir(parents=True)
        (asset / "placeholder.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(paths, "package_dir", lambda: package)
    monkeypatch.setattr(paths, "frozen", lambda: False)

    assert paths.bundle_roots() == {skill, package, package / "assets", *assets}


def test_wheel_bundle_roots_do_not_protect_all_site_packages(tmp_path, monkeypatch):
    site_packages = tmp_path / "site-packages"
    package = site_packages / "pymybot"
    assets = package / "assets"
    kinds = {assets / kind for kind in ("robots", "modules", "scripts")}
    for kind in kinds:
        kind.mkdir(parents=True)
    monkeypatch.setattr(paths, "package_dir", lambda: package)
    monkeypatch.setattr(paths, "frozen", lambda: False)

    roots = paths.bundle_roots()

    assert roots == {package, assets, *kinds}
    assert not any((site_packages / "another-package").is_relative_to(root) for root in roots)


@pytest.mark.parametrize("runtime", ["pyinstaller", "pyinstaller-no-meipass", "nuitka"])
def test_frozen_bundle_roots_include_executable_and_extraction(tmp_path, monkeypatch, runtime):
    executable_dir = tmp_path / "install"
    executable_dir.mkdir()
    package = tmp_path / "package" / "pymybot"
    package.mkdir(parents=True)
    bundle = tmp_path / "extraction" if runtime == "pyinstaller" else executable_dir
    assets = bundle / "pymybot" / "assets"
    kinds = {assets / kind for kind in ("robots", "modules", "scripts")}
    for kind in kinds:
        kind.mkdir(parents=True)
    monkeypatch.setattr(paths, "package_dir", lambda: package)
    monkeypatch.setattr(sys, "executable", str(executable_dir / "pymybot.exe"))
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.delattr(paths, "__compiled__", raising=False)
    if runtime == "nuitka":
        monkeypatch.setattr(paths, "__compiled__", object(), raising=False)
    else:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    if runtime == "pyinstaller":
        monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

    assert paths.bundle_roots() == {package, assets, *kinds, executable_dir, bundle}


@pytest.mark.parametrize("runtime", ["source", "pyinstaller", "nuitka"])
def test_bundle_roots_resolve_directory_and_executable_aliases(tmp_path, monkeypatch, runtime):
    real = {}
    aliases = {}
    for name in ("package", "assets", "robots", "modules", "scripts", "extraction"):
        real[name] = tmp_path / "real" / name
        real[name].mkdir(parents=True)
        aliases[name] = tmp_path / (name + "-alias")
        if not usable_symlink(aliases[name], real[name]):
            pytest.skip("symlinks are not usable on this platform")
    executable_dir = tmp_path / "install"
    executable_dir.mkdir()
    executable = executable_dir / "pymybot.exe"
    executable.write_text("test executable\n", encoding="utf-8")
    launcher = tmp_path / "pymybot-alias.exe"
    if not usable_symlink(launcher, executable):
        pytest.skip("symlinks are not usable on this platform")
    monkeypatch.setattr(paths, "package_dir", lambda: aliases["package"])
    monkeypatch.setattr(paths, "asset_dir", lambda: aliases["assets"])
    monkeypatch.setattr(paths, "asset_path", lambda kind: aliases[kind])
    monkeypatch.setattr(sys, "executable", str(launcher))
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.delattr(paths, "__compiled__", raising=False)
    expected = {real[kind] for kind in ("package", "assets", "robots", "modules", "scripts")}
    if runtime == "pyinstaller":
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(aliases["extraction"]), raising=False)
        expected.add(real["extraction"])
    elif runtime == "nuitka":
        monkeypatch.setattr(paths, "__compiled__", object(), raising=False)
    if runtime != "source":
        expected.add(executable_dir)

    assert paths.bundle_roots() == expected


def test_home_prefers_dot_mybot_beside_the_executable(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    (bundle / ".mybot").mkdir(parents=True)
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", str(bundle / "pymybot.exe"))
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path / "user")

    assert paths.mybot_home() == bundle / ".mybot"


def test_home_prefers_dot_mybot_beside_the_checkout(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    (checkout / ".mybot").mkdir(parents=True)
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: False)
    monkeypatch.setattr(paths, "source_root", lambda: checkout)
    monkeypatch.setattr(sys, "argv", ["pytest-ish"])
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path / "user")

    assert paths.mybot_home() == checkout / ".mybot"


def test_home_prefers_dot_mybot_beside_the_invoked_script(tmp_path, monkeypatch):
    launcher = tmp_path / "launchers"
    launcher.mkdir()
    (launcher / ".mybot").mkdir()
    (launcher / "start.py").write_text("", encoding="utf-8")
    elsewhere = tmp_path / "site-packages"
    elsewhere.mkdir()
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: False)
    monkeypatch.setattr(paths, "source_root", lambda: elsewhere)
    monkeypatch.setattr(sys, "argv", [str(launcher / "start.py")])
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path / "user")

    assert paths.mybot_home() == launcher / ".mybot"


def test_mybot_home_ignores_the_package_dir_for_python_m(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    (checkout / ".mybot").mkdir(parents=True)
    package = checkout / "pymybot"
    package.mkdir()
    main = package / "__main__.py"
    main.write_text("", encoding="utf-8")
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: False)
    monkeypatch.setattr(paths, "package_dir", lambda: package)
    monkeypatch.setattr(paths, "source_root", lambda: checkout)
    monkeypatch.setattr(sys, "argv", [str(main)])
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path / "user")

    # `python -m pymybot` reports __main__.py as argv[0]; that is not a launcher.
    assert paths.mybot_home() == checkout / ".mybot"


def test_explicit_mybot_home_beats_portable_dir(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    (bundle / ".mybot").mkdir(parents=True)
    explicit = tmp_path / "explicit"
    explicit.mkdir()
    monkeypatch.setattr(paths, "frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", str(bundle / "pymybot.exe"))
    monkeypatch.setenv("MYBOT_HOME", str(explicit))

    assert paths.mybot_home() == explicit


def test_home_falls_back_to_user_home_without_portable_dir(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: False)
    monkeypatch.setattr(paths, "source_root", lambda: checkout)
    monkeypatch.setattr(sys, "argv", ["pytest-ish"])
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path / "user")

    assert paths.mybot_home() == tmp_path / "user" / ".mybot"


def test_dot_mybot_file_is_not_a_portable_home(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".mybot").write_text("", encoding="utf-8")
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: False)
    monkeypatch.setattr(paths, "source_root", lambda: checkout)
    monkeypatch.setattr(sys, "argv", ["pytest-ish"])
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path / "user")

    assert paths.mybot_home() == tmp_path / "user" / ".mybot"


def test_runtime_roots_follow_a_portable_home(tmp_path, monkeypatch):
    from pymybot import config, prompts, roles, session_log, source

    checkout = tmp_path / "checkout"
    home = checkout / ".mybot"
    home.mkdir(parents=True)
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.delenv("MYBOT_CONFIG", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: False)
    monkeypatch.setattr(paths, "source_root", lambda: checkout)
    monkeypatch.setattr(sys, "argv", ["pytest-ish"])

    assert config.home() == home
    assert config.default_path() == home / "config.toml"
    assert session_log.session_root() == home / "sessions"
    assert roles.roles_root() == home / "roles"
    assert source.default_cache_root() == home / "cache" / "dnfs"
    library = prompts.PromptLibrary(defaults=Path(__file__).resolve().parent / "fixtures" / "prompts")
    assert library.home == home / "prompts"


def test_discover_config_finds_portable_dot_mybot_beside_checkout(tmp_path, monkeypatch):
    from pymybot.source import discover_config_path

    checkout = tmp_path / "checkout"
    manifest = checkout / ".mybot" / "dnfs.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("[robots.demo]\nroot = 1\nstructure = 'demo.sql'\n", encoding="utf-8")
    monkeypatch.delenv("MYBOT_DNFS_CONFIG", raising=False)
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: False)
    monkeypatch.setattr(paths, "source_root", lambda: checkout)
    monkeypatch.setattr(sys, "argv", ["pytest-ish"])

    assert discover_config_path() == manifest


def test_discover_config_finds_portable_dot_mybot_beside_executable(tmp_path, monkeypatch):
    from pymybot.source import discover_config_path

    bundle = tmp_path / "bundle"
    manifest = bundle / ".mybot" / "dnfs.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("[robots.demo]\nroot = 1\nstructure = 'demo.sql'\n", encoding="utf-8")
    monkeypatch.delenv("MYBOT_DNFS_CONFIG", raising=False)
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr(paths, "frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", str(bundle / "pymybot.exe"))
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path / "user")

    assert discover_config_path() == manifest
