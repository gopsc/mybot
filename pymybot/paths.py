"""Locate bundled assets in a source checkout, wheel or frozen build.

Nothing else in the package may assume that the current working directory is the
repository root. PyInstaller puts data under ``sys._MEIPASS`` and Nuitka next to
the executable; wheels place it under ``pymybot/assets``; editable checkouts read
the top-level source dirs.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = [
    "asset_dir", "asset_path", "beside_roots", "bundle_roots", "frozen", "mybot_home",
    "package_dir", "portable_home", "source_root",
]


def frozen() -> bool:
    """True inside a PyInstaller or Nuitka build."""
    # Nuitka deliberately leaves sys.frozen unset and injects __compiled__ instead.
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


def package_dir() -> Path:
    """Directory containing the installed ``pymybot`` package."""
    return Path(__file__).resolve().parent


def source_root() -> Path:
    """Repository root for a source checkout (first ancestor with pyproject.toml)."""
    package = package_dir()
    for candidate in (package.parent, *package.parents):
        if (candidate / "pyproject.toml").is_file():
            return candidate
    return package.parent


def asset_dir() -> Path:
    """Best existing bundle directory, or the expected frozen/wheel location."""
    package = package_dir()
    if frozen():
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        candidates = [
            base / "pymybot" / "assets",
            base / "assets",
            Path(sys.executable).parent / "pymybot" / "assets",
        ]
    else:
        candidates = [package / "assets"]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def asset_path(name: str) -> Path:
    """Return ``assets/<name>`` if packaged, else the source-tree directory.

    A frozen build must not silently fall back to a developer checkout; a
    missing asset is reported as a missing path instead.
    """
    packaged = asset_dir() / name
    if frozen() or packaged.exists():
        return packaged
    source = source_root()
    bundled = source / "assets" / name
    if _has_assets(bundled):
        return bundled
    wheel = asset_dir() / name
    if _has_assets(wheel) and wheel != bundled:
        return wheel
    return source / name


def _has_assets(directory: Path) -> bool:
    """True if a source ``assets/<kind>`` holds real files, not just bytecode caches.

    A stray ``assets/modules/__pycache__`` left by an old layout must not hide
    the checkout's top-level ``modules/`` directory.
    """
    if not directory.is_dir():
        return False
    return any(path.is_file() and "__pycache__" not in path.relative_to(directory).parts
               and path.suffix not in {".pyc", ".pyo"}
               for path in directory.rglob("*"))


def _script_dir() -> Path | None:
    """Directory of the invoked script, unless it is the package's own __main__."""
    if not sys.argv or not sys.argv[0] or sys.argv[0] in {"-c", "-m", "-"}:
        return None
    script = Path(sys.argv[0])
    if script.name == "__main__.py" or not script.is_file():
        return None
    parent = script.resolve().parent
    return None if parent == package_dir().resolve() else parent


def beside_roots() -> tuple[Path, ...]:
    """Directories that hold portable files beside the executable/script.

    Frozen builds use the executable's directory. Source and wheel runs use
    the checkout root and, for a wrapper launcher, the invoked script's
    directory.
    """
    if frozen():
        return (Path(sys.executable).resolve().parent,)
    roots = [source_root()]
    script = _script_dir()
    if script is not None and script not in roots:
        roots.append(script)
    return tuple(roots)


def portable_home() -> Path | None:
    """A ``.mybot`` directory beside the executable/script, when one exists.

    Frozen builds look beside the executable; a source run looks at the checkout
    root and the directory of the invoked script (wrapper launchers), skipping
    the package directory that ``python -m pymybot`` reports as ``argv[0]``.
    """
    for root in beside_roots():
        candidate = root / ".mybot"
        if candidate.is_dir():
            return candidate
    return None


def mybot_home() -> Path:
    """Operator runtime root: ``$MYBOT_HOME``, else portable ``.mybot``, else ``~/.mybot``.

    The portable directory holds config, prompts, roles, sessions and the dnfs
    cache next to the executable/script; ``MYBOT_HOME`` still overrides it.
    """
    override = os.environ.get("MYBOT_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    portable = portable_home()
    return portable if portable is not None else Path.home() / ".mybot"


def bundle_roots() -> set[Path]:
    package = package_dir().resolve()
    roots = {package, asset_dir().resolve()}
    roots.update(asset_path(kind).resolve() for kind in ("robots", "modules", "scripts"))
    if frozen():
        roots.add(Path(sys.executable).resolve().parent)
        if hasattr(sys, "_MEIPASS"):
            roots.add(Path(sys._MEIPASS).resolve())
    elif package.parent.name == "scripts":
        roots.add(package.parent.parent)
    return roots
