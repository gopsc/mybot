"""Content sources for a robot's structure, drivers and action scripts.

Historically the controller read these from the operator's filesystem. A
``dnfs.toml`` mapping can point a robot at a previously materialised cache under
``$MYBOT_HOME/cache/dnfs`` instead. This module is *cache-only*: the application
never talks to a remote dnfs site. Fetching/refreshing content is an operator
and Agent action performed by the executable helpers in the
``skills/pymybot-dnfs/scripts/`` skill; the controller only validates and reads
the local cached snapshot.

Security model
--------------
The mapping from robot names to cached structure/drivers/scripts lives in an
**operator-owned** config file (``dnfs.toml`` in the runtime root:
``$MYBOT_HOME``, else ``.mybot`` beside the executable/script, else
``~/.mybot``), never in downloaded content. Cache validation still rejects
missing structure, drivers, world/instance files, INCLUDE scripts or bindings.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path, PurePosixPath
import sys
import tomllib

from . import paths
from .world_spec import WorldSpecError, load_world_spec


class SourceError(Exception):
    """A content source could not be configured or resolved."""


def default_cache_root() -> Path:
    return paths.mybot_home() / "cache" / "dnfs"


def _home_config_path() -> Path:
    return paths.mybot_home() / "dnfs.toml"


def discover_config_path() -> Path:
    """Find an existing operator-owned ``dnfs.toml`` when none was specified.

    Search order: the explicit ``MYBOT_DNFS_CONFIG`` env var, then ``dnfs.toml``
    in the portable ``.mybot`` directory beside the executable / script /
    checkout, then a bare ``dnfs.toml`` beside the executable / script /
    checkout (legacy portable builds and source checkouts), then the runtime
    root's manifest (``$MYBOT_HOME``; without it, a ``.mybot`` directory
    beside the executable/script; else ``~/.mybot``). The first existing file
    wins; when none exists the runtime path is returned so error messages
    still point somewhere sensible.
    """
    explicit = os.environ.get("MYBOT_DNFS_CONFIG")
    if explicit and explicit.strip():
        return Path(explicit).expanduser()

    roots = paths.beside_roots()
    for root in roots:
        candidate = root / ".mybot" / "dnfs.toml"
        if candidate.is_file():
            return candidate

    bare_roots = list(roots)
    if paths.frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            meipass_root = Path(meipass).resolve()
            if meipass_root not in bare_roots:
                bare_roots.append(meipass_root)
    for root in bare_roots:
        candidate = root / "dnfs.toml"
        if candidate.is_file():
            return candidate
    return _home_config_path()


def resolve_config_path(value=None) -> Path:
    """Resolve a configured ``dnfs.toml`` path, rediscovering when it is stale.

    A portable ``.mybot`` moved beside another executable/script may still
    carry an absolute ``dnfs_config`` path from its previous location. When
    the configured file does not exist, fall back to
    :func:`discover_config_path` if it finds one; otherwise return the
    configured path so the caller reports it.
    """
    if value is not None and str(value).strip():
        explicit = Path(value).expanduser()
        if not explicit.is_absolute():
            explicit = paths.mybot_home() / explicit
        if explicit.is_file():
            return explicit
        discovered = discover_config_path()
        return discovered if discovered.is_file() else explicit
    return discover_config_path()


def cache_domain(base_url: str) -> str:
    """Sanitised domain component used under the dnfs cache root."""
    domain = str(base_url).split("://", 1)[-1].split("/", 1)[0]
    return "".join(ch if ch.isalnum() or ch in ".-" else "_" for ch in domain)


def cache_base_dir(config: "DnfsConfig") -> Path:
    return config.cache_root / cache_domain(config.base_url)


def robot_cache_dir(config: "DnfsConfig", robot: str) -> Path:
    safe_robot = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in robot)
    return cache_base_dir(config) / safe_robot


@dataclass(frozen=True)
class Layout:
    """Resolved local paths the controller loads from."""

    structure: Path
    module_paths: tuple[Path, ...]
    scripts_dir: Path
    world: Path | None = None
    # Event bindings downloaded for the primary robot, already validated against
    # ``scripts_dir`` by the loader. None means this robot has no bindings node.
    bindings: Path | None = None
    # Where relative model paths in ``world`` resolve; the world file names its
    # entries relative to its own dnfs node, cached beside it.
    model_root: Path | None = None
    # Instance ID -> {module relative path: its file in this robot's cache}, for
    # scene instances whose structure the remote world named and we materialised.
    instance_modules: dict[str, dict[str, Path]] = field(default_factory=dict)

    def resolve_input(self, value: str) -> Path:
        """Resolve a ``--input`` value against the scripts directory."""
        path = Path(value)
        if path.is_absolute() and path.is_file():
            return path
        candidate = self.scripts_dir / value
        if candidate.is_file():
            return candidate
        raise SourceError(f"action script not found in dnfs scripts: {value!r}")


@dataclass(frozen=True)
class ScriptSpec:
    group: str
    subdir: str

    @classmethod
    def parse(cls, raw) -> "ScriptSpec":
        if isinstance(raw, str):
            return cls(group=raw, subdir=raw)
        if isinstance(raw, dict):
            group = raw.get("group")
            if not isinstance(group, str) or not group:
                raise SourceError("scripts entry requires a non-empty 'group'")
            subdir = raw.get("subdir", group)
            if not isinstance(subdir, str):
                raise SourceError("scripts entry 'subdir' must be a string")
            return cls(group=group, subdir=subdir)
        raise SourceError("scripts entry must be a string or a {group, subdir} table")


@dataclass(frozen=True)
class RobotSpec:
    name: str
    root: int | str
    structure: str
    modules: tuple[str, ...]
    scripts: tuple[ScriptSpec, ...]
    # One dnfs node path, or several to compose in the order listed.
    prompts: str | tuple[str, ...] | None = None
    world: str | None = None
    # One dnfs node path for event bindings (keyboard/camera → local .mt files).
    bindings: str | None = None


@dataclass(frozen=True)
class DnfsConfig:
    base_url: str = "https://qsont.me"
    target_url: str = "http://127.0.0.1:8006"
    username: str | None = None
    cache_root: Path = field(default_factory=default_cache_root)
    robots: dict[str, RobotSpec] = field(default_factory=dict)


def load_dnfs_config(path=None) -> DnfsConfig:
    """Load and validate the operator-owned ``dnfs.toml`` manifest."""
    # Empty strings arrive from the GUI when the operator leaves the manifest
    # path unset; treat them exactly like None so auto-discovery can run.
    target = (Path(path).expanduser()
              if path is not None and str(path).strip()
              else discover_config_path())
    if not target.is_file():
        raise SourceError(f"dnfs config not found: {target}")
    try:
        raw = target.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):  # tolerate a UTF-8 BOM from Windows editors
            raw = raw[3:]
        document = tomllib.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise SourceError(f"cannot read dnfs config {target}: {exc}") from None
    if not isinstance(document, dict):
        raise SourceError("dnfs config must be a TOML table")
    server = document.get("server", {}) or {}
    cache_root = Path(server.get("cache_dir")).expanduser() if server.get("cache_dir") else default_cache_root()
    robots_doc = document.get("robots", {}) or {}
    if not isinstance(robots_doc, dict) or not robots_doc:
        raise SourceError("dnfs config requires a non-empty [robots.*] section")
    robots = {}
    for name, entry in robots_doc.items():
        robots[name] = _parse_robot(name, entry)
    return DnfsConfig(
        base_url=server.get("base_url", "https://qsont.me"),
        target_url=server.get("target_url", "http://127.0.0.1:8006"),
        username=server.get("username"),
        cache_root=cache_root,
        robots=robots,
    )


def _prompt_paths(name, raw):
    """Read a robot's ``prompts``: one dnfs node path, or a list of them.

    Several nodes let a deployment share one set of layers and add its own on
    top, with the shared ones listed first. A single path stays a plain string
    so existing configurations and callers see no change.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        if not raw.strip():
            raise SourceError(f"robot {name!r} 'prompts' must be a non-empty dnfs node path")
        return raw
    if isinstance(raw, (list, tuple)):
        if not raw:
            raise SourceError(f"robot {name!r} 'prompts' must name at least one dnfs node")
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                raise SourceError(
                    f"robot {name!r} 'prompts' entries must be non-empty dnfs node paths")
        paths_tuple = tuple(item.strip() for item in raw)
        return paths_tuple[0] if len(paths_tuple) == 1 else paths_tuple
    raise SourceError(f"robot {name!r} 'prompts' must be a dnfs node path or a list of them")


def _parse_robot(name, entry) -> RobotSpec:
    if not isinstance(entry, dict):
        raise SourceError(f"robot {name!r} must be a table")
    root = entry.get("root")
    if isinstance(root, bool) or not isinstance(root, (int, str)) or (isinstance(root, str) and not root):
        raise SourceError(f"robot {name!r} requires a 'root' pid (int) or title (str)")
    structure = entry.get("structure")
    if not isinstance(structure, str) or not structure:
        raise SourceError(f"robot {name!r} requires a non-empty 'structure'")
    raw_modules = entry.get("modules", [])
    if isinstance(raw_modules, str):
        raw_modules = [raw_modules]
    if not isinstance(raw_modules, list) or not all(isinstance(m, str) and m for m in raw_modules):
        raise SourceError(f"robot {name!r} 'modules' must be a list of group titles")
    raw_scripts = entry.get("scripts", [])
    if isinstance(raw_scripts, (str, dict)):
        raw_scripts = [raw_scripts]
    if not isinstance(raw_scripts, list):
        raise SourceError(f"robot {name!r} 'scripts' must be a list")
    scripts = tuple(ScriptSpec.parse(item) for item in raw_scripts)
    prompts = _prompt_paths(name, entry.get("prompts"))
    world = entry.get("world")
    if world is not None and (not isinstance(world, str) or not world.strip()):
        raise SourceError(f"robot {name!r} 'world' must be a non-empty dnfs node path")
    bindings = entry.get("bindings")
    if bindings is not None and (not isinstance(bindings, str) or not bindings.strip()):
        raise SourceError(f"robot {name!r} 'bindings' must be a non-empty dnfs node path")
    return RobotSpec(name=name, root=root, structure=structure,
                     modules=tuple(raw_modules), scripts=scripts, prompts=prompts,
                     world=world, bindings=bindings)


class FilesystemSource:
    """The historical behaviour: consume paths exactly as given (no download)."""

    def __init__(self, structure, module_paths=None, scripts_dir=None, world=None, bindings=None):
        self._structure = Path(structure)
        self._module_paths = tuple(Path(p) for p in (module_paths or []))
        self._scripts_dir = Path(scripts_dir) if scripts_dir else self._structure.parent
        self._world = Path(world) if world else None
        self._bindings = Path(bindings) if bindings else None

    def prepare(self, robot: str | None = None) -> Layout:
        if not self._structure.is_file():
            raise SourceError(f"structure file not found: {self._structure}")
        world = None
        if self._world is not None:
            if not self._world.is_file():
                raise SourceError(f"world spec not found: {self._world}")
            world = self._world.resolve()
        bindings = None
        if self._bindings is not None:
            if not self._bindings.is_file():
                raise SourceError(f"bindings file not found: {self._bindings}")
            bindings = self._bindings.resolve()
        return Layout(structure=self._structure.resolve(),
                      module_paths=tuple(p.resolve() for p in self._module_paths),
                      scripts_dir=self._scripts_dir.resolve(),
                      world=world, bindings=bindings)


class DnfsSource:
    """Read a robot's previously materialised dnfs cache; never contacts a server.

    Refreshing the cache is an explicit operator/Agent action performed by the
    ``pymybot-dnfs`` skill scripts (for example ``scripts/dnfs_prepare.py``).
    """
    def __init__(self, config: DnfsConfig):
        self.config = config

    # -- public -----------------------------------------------------------
    def prepare(self, robot: str) -> Layout:
        spec = self.config.robots.get(robot)
        if spec is None:
            known = ", ".join(sorted(self.config.robots)) or "(none)"
            raise SourceError(f"robot {robot!r} is not in dnfs config; known: {known}")
        cache = self._robot_cache_dir(spec.name)
        if not (cache / ".fingerprint").is_file():
            raise SourceError(
                f"dnfs cache for robot {spec.name!r} is missing at {cache}; "
                f"run the pymybot-dnfs skill script scripts/dnfs_prepare.py --robot {spec.name}")
        try:
            return self._layout(cache, spec)
        except SourceError as exc:
            raise SourceError(
                f"dnfs cache for robot {spec.name!r} is incomplete at {cache}: {exc}; "
                f"run the pymybot-dnfs skill script scripts/dnfs_prepare.py --robot {spec.name}") from None
        except WorldSpecError as exc:
            raise SourceError(f"world spec for robot {spec.name!r} is invalid: {exc}") from None

    def has_complete_cache(self, robot: str) -> bool:
        """True when ``robot`` has a complete cached snapshot on disk."""
        spec = self.config.robots.get(robot)
        if spec is None:
            return False
        return self._cached_layout(spec) is not None

    def _cached_layout(self, spec: RobotSpec) -> Layout | None:
        cache = self._robot_cache_dir(spec.name)
        if not (cache / ".fingerprint").is_file():
            return None
        try:
            return self._layout(cache, spec)
        except (SourceError, WorldSpecError):
            return None

    def _robot_cache_dir(self, robot: str) -> Path:
        return robot_cache_dir(self.config, robot)

    @staticmethod
    def _cached_world(cache: Path, spec: RobotSpec) -> object:
        """Parse the cached world with the instance resolution the download used."""
        world = cache / "world.toml"
        if not world.is_file():
            raise SourceError(f"cached world spec missing: {world}")
        try:
            return load_world_spec(world, model_root=cache, instance_structures=True)
        except (OSError, UnicodeDecodeError) as exc:
            raise SourceError(f"cached world spec for robot {spec.name!r} cannot be read: {exc}") from None

    # Tables that never load a driver module.
    _NO_DRIVER_TABLES = frozenset({"Alias", "Vars", "Action"})

    @staticmethod
    def _driver_table_names(structure_text: str, base_dir=None) -> list[str]:
        """Driver table names with at least one data row, or [] if unreadable."""
        try:
            from .sql import load_structure
            tables = load_structure(structure_text, base_dir=base_dir, topology_only=True)
        except Exception:
            return []
        return [name for name, table in tables.items()
                if name not in DnfsSource._NO_DRIVER_TABLES
                and len(getattr(table, "rows", ())) > 1]

    @staticmethod
    def _missing_cached_drivers(modules: Path, structure_text: str, base_dir=None) -> list[str]:
        """Driver tables that prove a cached modules copy is absent.

        Scene instances resolve their drivers through the operator's module
        groups even when those live outside the instance's own dnfs subtree, so
        the download copies them beside the structure. A cache whose modules
        folder is missing or empty cannot serve a structure that declares
        drivers; it is treated as incomplete and fetched again. A populated
        folder is accepted as-is, which keeps the historical unknown-driver
        whole-group fallback working.
        """
        names = [name for name in DnfsSource._driver_table_names(structure_text, base_dir=base_dir)
                 if name != "Daemon"]  # rows may name a Reflex, a chunk or drivers
        if not names:
            return []
        if modules.is_dir() and any(path.is_file() for path in modules.rglob("*")):
            return []
        return names

    @staticmethod
    def _layout(cache: Path, spec: RobotSpec) -> Layout:
        structure = cache / "robots" / PurePosixPath(spec.structure).name
        if not structure.is_file():
            raise SourceError(f"cached structure missing: {structure}")
        modules = cache / "modules"
        if spec.modules:
            try:
                structure_text = structure.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise SourceError(f"cached structure for robot {spec.name!r} cannot be read: {exc}") from None
            missing = DnfsSource._missing_cached_drivers(modules, structure_text,
                                                         base_dir=structure.parent)
            if missing:
                raise SourceError(f"cached drivers for robot {spec.name!r} are incomplete: {', '.join(missing)}")
        world = None
        if spec.world:
            world = cache / "world.toml"
            if not world.is_file():
                raise SourceError(f"cached world spec missing: {world}")
            try:
                # Same resolution as _cached_world: a cached structure lands under
                # instances/<id>/, which is what makes a remote instance runnable.
                parsed = DnfsSource._cached_world(cache, spec)
            except WorldSpecError as exc:
                raise SourceError(f"cached world spec for robot {spec.name!r} is invalid: {exc}") from None
        instance_modules = {}
        if spec.world:
            for instance in parsed.instances:
                if instance.structure is None:
                    continue
                folder = cache / "instances" / instance.id
                sibling = folder / instance.structure.name
                if not sibling.is_file():
                    raise SourceError(f"cached structure for instance {instance.id!r} is missing")
                from .sql import parse_sql
                try:
                    sibling_text = sibling.read_text(encoding="utf-8")
                    includes = [statement.values[0]
                                for statement in parse_sql(sibling_text)
                                if statement.kind == "INCLUDE"]
                except Exception as exc:
                    raise SourceError(f"cached structure for instance {instance.id!r} cannot be read: {exc}") from None
                for relative in includes:
                    if not (folder / relative).is_file():
                        raise SourceError(f"cached included script {relative!r} for instance {instance.id!r} is missing")
                missing = DnfsSource._missing_cached_drivers(folder / "modules", sibling_text,
                                                              base_dir=folder)
                if missing:
                    raise SourceError(
                        f"cached drivers for instance {instance.id!r} are incomplete: {', '.join(missing)}")
                files = instance_modules.setdefault(instance.id, {})
                for path in sorted(folder.rglob("*")):
                    if path.is_file() and not path.name.startswith("."):
                        files[path.relative_to(folder).as_posix()] = path
        bindings = None
        if spec.bindings:
            from .bindings import BindingError, load_bindings
            bindings = cache / "bindings.toml"
            if not bindings.is_file():
                raise SourceError(f"cached bindings missing: {bindings}")
            try:
                load_bindings(bindings, scripts_dir=cache / "scripts")
            except BindingError as exc:
                raise SourceError(f"cached bindings for robot {spec.name!r} are invalid: {exc}") from None
        return Layout(structure=structure,
                      module_paths=(modules,) if modules.is_dir() else (),
                      scripts_dir=cache / "scripts", world=world, bindings=bindings,
                      model_root=world.parent if world else None,
                      instance_modules=instance_modules)
