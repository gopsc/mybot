"""Pluggable content sources for a robot's structure, drivers and action scripts.

Historically the controller read these from the operator's filesystem. This
module introduces a small abstraction so the *same* ``Robot``/CLI machinery can
consume them from a remote tree-notes site (dnfs) instead, without changing how
drivers are compiled or how Lua ``require`` resolves them.

Phase 1 (this module) is a *materialise-to-cache* provider: :class:`DnfsSource`
downloads the robot's subtree from the dnfs API into ``$MYBOT_HOME/cache/dnfs``
and hands back ordinary filesystem paths. The controller still reads files, but
the source of truth is dnfs and the cache is an implementation detail. This
avoids touching ``compile_driver`` / ``LuaState`` and keeps every existing
safety gate (compile, validate, ``--allow-hardware``) intact.

Security model
--------------
Pulling drivers is executing remote code, so the *mapping* from dnfs nodes to
"this is a driver" lives in an **operator-owned** config file
(``dnfs.toml`` in the runtime root: ``$MYBOT_HOME``, else ``.mybot`` beside
the executable/script, else ``~/.mybot``), never in the remote tree. A hostile node title cannot
escape the cache directory: titles used as module relative paths are validated
segment by segment (no absolute paths, ``..``, drive letters, backslashes or
control characters). Remote content is still untrusted data fed to the same
compiler and validators as a local file.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import sys
import time
import tomllib
import warnings

from . import paths
from .qsont_notes import (
    DEFAULT_BASE_URL,
    DEFAULT_TARGET_URL,
    QsontNotesClient,
    QsontNotesError,
)
from .world_spec import WorldSpecError, load_world_spec, parse_world_spec, validate_texture


class SourceError(Exception):
    """A content source could not be configured or resolved."""


def default_cache_root() -> Path:
    return paths.mybot_home() / "cache" / "dnfs"


def _home_config_path() -> Path:
    return paths.mybot_home() / "dnfs.toml"


def default_config_path() -> Path:
    """Where ``dnfs init`` writes a new manifest.

    Deliberately always the operator home (or the explicit env override). It
    must not point at an existing file discovered beside the executable, or
    ``dnfs init`` could overwrite a bundled manifest in place.
    """
    explicit = os.environ.get("MYBOT_DNFS_CONFIG")
    return Path(explicit).expanduser() if explicit and explicit.strip() else _home_config_path()


def discover_config_path() -> Path:
    """Find an existing operator-owned ``dnfs.toml`` when none was specified.

    Search order: the explicit ``MYBOT_DNFS_CONFIG`` env var, then ``dnfs.toml``
    beside the executable / script (portable builds and source checkouts), then
    the runtime root's manifest (``$MYBOT_HOME``; without it, a ``.mybot``
    directory beside the executable/script; else ``~/.mybot``). The first
    existing file wins; when none exists the runtime path is returned so error
    messages still point somewhere sensible.

    "Beside the executable/script" uses the same frozen-vs-wheel-vs-checkout
    rules as the rest of the package (see ``pymybot.paths``): PyInstaller reads
    from ``sys._MEIPASS``/the executable directory, Nuitka from the executable
    directory, and a source checkout from its root.
    """
    explicit = os.environ.get("MYBOT_DNFS_CONFIG")
    if explicit and explicit.strip():
        return Path(explicit).expanduser()

    roots = []
    if paths.frozen():
        roots.append(Path(sys.executable).resolve().parent)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            meipass_root = Path(meipass).resolve()
            if meipass_root not in roots:
                roots.append(meipass_root)
    else:
        roots.append(paths.source_root())
    for root in roots:
        candidate = root / "dnfs.toml"
        if candidate.is_file():
            return candidate
    return _home_config_path()


_ILLEGAL = set('<>:"\\|?*')


def _safe_component(name: str, what: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise SourceError(f"{what} is an empty title")
    name = name.strip()
    if name in (".", "..") or any(ch in _ILLEGAL or ord(ch) < 0x20 for ch in name):
        raise SourceError(f"{what} {name!r} is not a safe path component")
    if name != name.rstrip(". "):
        raise SourceError(f"{what} {name!r} has a trailing dot or space")
    return name


def _safe_relpath(title: str, what: str) -> Path:
    """Validate a dnfs title used as a *relative* module path (may contain '/')."""
    if not isinstance(title, str) or not title.strip():
        raise SourceError(f"{what} is an empty title")
    if "\\" in title or ":" in title:
        raise SourceError(f"{what} {title!r} contains a backslash or drive colon")
    parts = title.split("/")
    clean = []
    for segment in parts:
        clean.append(_safe_component(segment, f"{what} segment"))
    return Path(*clean)


_LUA_REQUIRE = re.compile(r"""require\s*\(?\s*['"]([^'"]+)['"]""")


def _lua_requires(text):
    return _LUA_REQUIRE.findall(text or "")


def _require_to_title(target):
    """Map a Lua require target to a modules-group child title."""
    name = (target or "").strip()
    if not name:
        return None
    if name.endswith(".lua"):
        return name
    return name.replace(".", "/") + ".lua"


# Lua modules the runtime resolves itself. ``mpath`` is preloaded by the driver
# bootstrap, and the rest ship with the host Lua build, so they are never files
# in the modules group: a ``require`` for one of them is not a missing driver.
_RUNTIME_LUA_MODULES = frozenset({
    "mpath", "ffi", "bit", "bit32", "jit",
    "string", "table", "math", "os", "io", "coroutine", "utf8", "package",
    "debug", "python",
})


def _required_titles(text):
    """Modules-group titles a Lua driver requires, minus runtime-provided ones.

    This is a static scan. A ``require`` guarded by ``pcall`` in a form the
    pattern recognises (for example ``pcall(function() return require("x") end)``)
    is still treated as a hard dependency; ``pcall(require, "x")`` is not,
    because the comma keeps the call out of the pattern.
    """
    titles = []
    for target in _lua_requires(text):
        name = (target or "").strip()
        if not name or name in _RUNTIME_LUA_MODULES:
            continue
        title = _require_to_title(name)
        if title:
            titles.append(title)
    return titles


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
    base_url: str = DEFAULT_BASE_URL
    target_url: str = DEFAULT_TARGET_URL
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
        base_url=server.get("base_url", DEFAULT_BASE_URL),
        target_url=server.get("target_url", DEFAULT_TARGET_URL),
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
        paths = tuple(item.strip() for item in raw)
        return paths[0] if len(paths) == 1 else paths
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


@contextmanager
def _cache_lock(cache: Path):
    """Serialize local cache access across GUI and agent processes."""
    # Keep a stable sibling even when the cache directory is replaced. Never
    # unlink it while another opener may be waiting. '@' cannot occur in the
    # sanitized robot directory name.
    path = cache.with_name(f".lock@{cache.name}")
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        except OSError as exc:
            raise SourceError(f"cannot lock dnfs cache at {cache}: {exc}") from exc
        yield  # Closing the file releases the lock, including on exceptions.


class DnfsSource:
    """Materialise a robot's subtree from dnfs into a managed cache directory."""
    def __init__(self, config: DnfsConfig, *, refresh: bool = False,
                 client: QsontNotesClient | None = None, cached_only: bool = False):
        self.config = config
        self.refresh = refresh
        # ``cached_only`` skips the network whenever a complete cache exists.
        # Confirming a cache is a login, a root lookup and a fingerprint, which
        # together cost seconds -- fine before running a robot, far too slow to
        # wait for when the only goal is to show its world in a viewer.
        self.cached_only = cached_only
        self.client = client or QsontNotesClient(
            config.base_url, target_url=config.target_url, timeout=30.0)
        self._logged_in = False

    # -- public -----------------------------------------------------------
    def prepare(self, robot: str) -> Layout:
        spec = self.config.robots.get(robot)
        if spec is None:
            known = ", ".join(sorted(self.config.robots)) or "(none)"
            raise SourceError(f"robot {robot!r} is not in dnfs config; known: {known}")
        try:
            return self._prepare(spec)
        except WorldSpecError as exc:
            # Validity depends on the operator's groups, not only on the tree.
            raise SourceError(f"world spec for robot {spec.name!r} is invalid: {exc}") from None

    def _prepare(self, spec: RobotSpec) -> Layout:
        cache = self._robot_cache_dir(spec.name)
        marker = cache / ".fingerprint"
        # The GUI hardware refresh and the serve agent can prepare the same robot
        # from two processes at once; a shared staging name lets one rmtree the
        # other's in-progress build (WinError 5 on the delete-pending name).
        build = cache.with_name(f"{cache.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        self._sweep_stale_builds(cache)
        if self.cached_only and not self.refresh:
            cached = self._cached_layout(cache, spec)
            if cached is not None:
                return cached
        try:
            self._ensure_login()
            root_id = self._resolve_root(spec)
            fingerprint = self._fingerprint(root_id)
            if spec.world:
                fingerprint = hashlib.sha256(f"{fingerprint}\nworld:{spec.world}".encode()).hexdigest()
            if spec.bindings:
                fingerprint = hashlib.sha256(f"{fingerprint}\nbindings:{spec.bindings}".encode()).hexdigest()
            if not self.refresh:
                cached = self._cached_layout(cache, spec, fingerprint)
                if cached is not None:
                    return cached
            self._download(root_id, spec, build)
            # The marker travels with the build so the cache is complete the
            # instant it is renamed into place; a concurrent prepare can then
            # recognise an identical snapshot instead of replacing it again.
            (build / ".fingerprint").write_text(fingerprint, encoding="utf-8")
            # Keep downloads parallel. Only one publisher may check the
            # existing snapshot, replace it and validate the resulting layout.
            with _cache_lock(cache):
                self._install(build, cache, fingerprint, spec=spec)
                return self._layout(cache, spec)
        except QsontNotesError as exc:
            shutil.rmtree(build, ignore_errors=True)
            if cache.parent.is_dir():
                with _cache_lock(cache):
                    if marker.is_file():
                        warnings.warn(f"dnfs unreachable ({exc}); using cached copy at {cache}", RuntimeWarning)
                        return self._layout(cache, spec)
            raise SourceError(f"dnfs download failed and no cache exists: {exc}") from exc
        except BaseException:
            shutil.rmtree(build, ignore_errors=True)
            raise

    # -- auth / resolution ------------------------------------------------
    def _ensure_login(self) -> None:
        if self._logged_in or not self.config.username:
            return
        password = os.environ.get("MYBOT_DNFS_PASSWORD")
        if not password:
            raise SourceError("dnfs config has a username but MYBOT_DNFS_PASSWORD is not set")
        try:
            self.client.login(self.config.username, password)
        except QsontNotesError as exc:
            raise SourceError(f"dnfs login failed: {exc}") from exc
        self._logged_in = True

    def _resolve_root(self, spec: RobotSpec) -> int:
        if isinstance(spec.root, int):
            return spec.root
        node = self._find_child(0, spec.root)
        if node is None:
            raise SourceError(f"dnfs root title {spec.root!r} not found under pid 0")
        return int(node["id"])

    def _resolve_path(self, root_id: int, path: str) -> dict:
        pid = root_id
        node = None
        for segment in path.split("/"):
            node = self._find_child(pid, segment)
            if node is None:
                raise SourceError(f"dnfs path {path!r} not found (segment {segment!r})")
            pid = int(node["id"])
        if node is None:
            raise SourceError(f"dnfs path {path!r} is empty")
        return node

    def _find_child(self, pid: int, title: str) -> dict | None:
        for node in self.client.iter_children(pid):
            if node.get("title") == title:
                return node
        return None

    # -- cache helpers ----------------------------------------------------
    def _cached_layout(self, cache: Path, spec: RobotSpec, fingerprint: str | None = None) -> Layout | None:
        if not cache.parent.is_dir():
            return None
        with _cache_lock(cache):
            marker = cache / ".fingerprint"
            if not marker.is_file():
                return None
            if fingerprint is not None and marker.read_text(encoding="utf-8") != fingerprint:
                return None
            try:
                return self._layout(cache, spec)
            except SourceError:
                return None  # Incomplete cache: fall through to a fresh download.

    @staticmethod
    def _install(build: Path, cache: Path, fingerprint: str = "", *, spec: RobotSpec | None = None) -> None:
        # The caller holds the cache lock through layout validation. Keep the
        # retry for Windows delete-pending names held by indexers and for
        # older clients that can still publish without taking the lock.
        marker = cache / ".fingerprint"
        for attempt in range(10):
            try:
                if fingerprint and marker.is_file():
                    if marker.read_text(encoding="utf-8") == fingerprint:
                        try:
                            if spec is not None:
                                DnfsSource._layout(cache, spec)
                        except SourceError:
                            pass  # Replace an incomplete cache, even with the same fingerprint.
                        else:
                            shutil.rmtree(build, ignore_errors=True)
                            return
                if cache.exists():
                    shutil.rmtree(cache)
                os.replace(build, cache)
                return
            except OSError:
                if attempt == 9:
                    raise
                time.sleep(0.1 * (attempt + 1))

    @staticmethod
    def _sweep_stale_builds(cache: Path) -> None:
        # Unique staging names mean a killed run leaks its build dir; drop
        # siblings older than a day (a live download never takes that long).
        cutoff = time.time() - 86400
        candidates = [cache.with_name(cache.name + ".tmp")]  # legacy fixed name
        candidates += cache.parent.glob(cache.name + ".*.tmp")
        for stale in candidates:
            try:
                if stale.is_dir() and stale.stat().st_mtime < cutoff:
                    shutil.rmtree(stale, ignore_errors=True)
            except OSError:
                pass

    def _robot_cache_dir(self, robot: str) -> Path:
        domain = self.config.base_url.split("://", 1)[-1].split("/", 1)[0]
        safe_domain = "".join(ch if ch.isalnum() or ch in ".-" else "_" for ch in domain)
        safe_robot = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in robot)
        return self.config.cache_root / safe_domain / safe_robot

    def _fingerprint(self, root_id: int) -> str:
        digest = hashlib.sha256()
        pairs = sorted((int(node["id"]), str(node.get("updated_at") or ""))
                       for node, _depth in self.client.walk(root_id))
        for node_id, updated in pairs:
            digest.update(f"{node_id}:{updated}\n".encode("utf-8"))
        return digest.hexdigest()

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

    # -- download ---------------------------------------------------------
    def _download(self, root_id: int, spec: RobotSpec, build: Path) -> None:
        robots_dir = build / "robots"
        modules_dir = build / "modules"
        scripts_dir = build / "scripts"
        robots_dir.mkdir(parents=True)
        modules_dir.mkdir(parents=True)
        scripts_dir.mkdir(parents=True)
        # structure SQL
        name = PurePosixPath(spec.structure).name
        node = self._resolve_path(root_id, spec.structure)
        data = QsontNotesClient._content_to_bytes(self.client.get_note_content(int(node["id"])), name)
        (robots_dir / name).write_bytes(data)
        # world spec (optional): the space and physics the structure cannot say.
        # It is validated before it reaches the cache, so a broken world never
        # reaches a session.
        if spec.world:
            world_node = self._resolve_path(root_id, spec.world)
            world_data = QsontNotesClient._content_to_bytes(
                self.client.get_note_content(int(world_node["id"])), "world.toml")
            parent = PurePosixPath(spec.world).parent
            models = {}

            def fetch_model(relative):
                path = (parent / relative).as_posix()
                node = self._resolve_path(root_id, path)
                raw = QsontNotesClient._content_to_bytes(
                    self.client.get_note_content(int(node["id"])), PurePosixPath(relative).name)
                models[relative] = raw
                return raw

            textures = {}
            total_texture_bytes = 0

            def fetch_texture(relative):
                nonlocal total_texture_bytes
                if relative not in textures:
                    if len(textures) >= 64:
                        raise WorldSpecError("world references more than 64 textures")
                    node = self._resolve_path(root_id, (parent / relative).as_posix())
                    raw = QsontNotesClient._content_to_bytes(
                        self.client.get_note_content(int(node["id"])), PurePosixPath(relative).name)
                    validate_texture(raw, relative)
                    total_texture_bytes += len(raw)
                    if total_texture_bytes > 16 * 1024 * 1024:
                        raise WorldSpecError("world textures exceed 16 MiB")
                    textures[relative] = raw
                return relative

            # Instance structures are resolved by their own dnfs node paths, so
            # this pass only tells us which instances exist before downloading.
            try:
                loaded = parse_world_spec(world_data, model_resolver=fetch_model,
                                          structure_resolver=Path, texture_resolver=fetch_texture)
            except WorldSpecError as exc:
                raise SourceError(f"world spec for robot {spec.name!r} is invalid: {exc}") from None
            assets = models | textures
            folded = {relative.lower() for relative in assets}
            if len(folded) != len(assets) or any(
                prefix in folded for relative in folded for prefix in
                (parent.as_posix() for parent in PurePosixPath(relative).parents)
            ):
                raise WorldSpecError("world has conflicting model and texture paths")
            for relative, raw in assets.items():
                target = build / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
            (build / "world.toml").write_bytes(world_data)
            self._download_instances(root_id, spec, loaded, build)
        # drivers: fetch only what this structure needs (approach A), not the whole group
        self._download_modules(root_id, spec, modules_dir, data.decode("utf-8", "replace"),
                               base_dir=robots_dir)
        # action scripts (small set; children are single file names under a subdir)
        for script in spec.scripts:
            group_node = self._resolve_path(root_id, script.group)
            target = scripts_dir / script.subdir if script.subdir else scripts_dir
            self._write_group(group_node, target, relative=False)
        # bindings: validated against the downloaded scripts before they can
        # enter the cache, so a remote node cannot point at an arbitrary file.
        if spec.bindings:
            from .bindings import BindingError, parse_bindings
            node = self._resolve_path(root_id, spec.bindings)
            raw = QsontNotesClient._content_to_bytes(
                self.client.get_note_content(int(node["id"])), "bindings.toml")
            try:
                parse_bindings(raw, scripts_dir=scripts_dir)
            except BindingError as exc:
                raise SourceError(f"bindings for robot {spec.name!r} are invalid: {exc}") from exc
            (build / "bindings.toml").write_bytes(raw)

    def _download_instances(self, root_id: int, spec: RobotSpec, world, build: Path) -> None:
        """Fetch each scene instance's structure and every driver it instantiates.

        The instance's own structure decides which drivers it needs; the
        operator's module groups still say which node holds them. An instance
        whose drivers are not available there is rejected here, before a
        session can half-start it.
        """
        for instance in world.instances:
            if instance.structure is None:
                continue
            folder = build / "instances" / instance.id
            folder.mkdir(parents=True)
            try:
                node = self._resolve_path(root_id, instance.structure.as_posix())
                data = QsontNotesClient._content_to_bytes(
                    self.client.get_note_content(int(node["id"])), instance.structure.name)
                text = data.decode("utf-8")
                (folder / instance.structure.name).write_bytes(data)
                # The child robot reads INCLUDEs relative to this structure, not
                # relative to the entry robot's scripts directory. Materialise
                # them next to the structure before drivers are resolved or any
                # child is validated.
                self._download_instance_scripts(root_id, instance.structure, folder,
                                                text, instance.id)
                self._download_instance_modules(root_id, spec, folder / "modules", text, instance.id,
                                                base_dir=folder)
            except UnicodeDecodeError as exc:
                raise SourceError(f"instance structure is not valid UTF-8: {exc}") from None
            except (SourceError, OSError, UnicodeDecodeError) as exc:
                raise SourceError(f"instance {instance.id!r} in robot {spec.name!r}: {exc}") from None

    def _download_instance_scripts(self, root_id: int, structure: Path, folder: Path,
                                   structure_text: str, ident: str) -> None:
        """Fetch the MT files an instance structure includes, beside the SQL.

        A child robot resolves INCLUDE relative to its own structure path. The
        paths are written by the remote world, so they still go through the
        same relative-path validation the SQL loader uses; only the structure's
        own dnfs folder may supply them.
        """
        from .sql import parse_sql

        try:
            includes = [statement.values[0] for statement in parse_sql(structure_text)
                        if statement.kind == "INCLUDE"]
        except Exception as exc:
            raise SourceError(f"structure INCLUDE declarations cannot be parsed: {exc}") from None
        if not includes:
            return
        parent = structure.parent.as_posix()
        parent_id = (root_id if parent in {"", "."}
                     else int(self._resolve_path(root_id, parent)["id"]))
        folders, files = set(), set()
        for relative in includes:
            parts = PurePosixPath(relative).parts
            (folders if len(parts) > 1 else files).add(parts[0] if len(parts) > 1 else relative)
        for name in sorted(folders):
            group = self._find_child(parent_id, name)
            if group is None:
                raise SourceError(f"scripts folder {name!r} for instance {ident!r} not found")
            self._write_group(group, folder / name, relative=False)
        for name in sorted(files):
            node = self._find_child(parent_id, name)
            if node is None:
                raise SourceError(f"included script {name!r} for instance {ident!r} not found")
            target = folder / _safe_component(name, "script title")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(QsontNotesClient._content_to_bytes(
                self.client.get_note_content(int(node["id"])), name))

    def _module_index(self, root_id: int, spec: RobotSpec) -> dict[str, dict]:
        """Map every modules-group child title to its node, without fetching content."""
        index: dict[str, dict] = {}
        for group in spec.modules:
            group_node = self._resolve_path(root_id, group)
            for child in self.client.iter_children(int(group_node["id"])):
                title = child.get("title") or ""
                if title:
                    index[title] = child
        return index

    def _fetch_closure(self, modules_dir: Path, index: dict[str, dict],
                       needed: set[str]) -> None:
        """Download ``needed`` plus its Lua ``require`` closure; a missing driver fails.

        The main robot and every scene instance share this, so an incomplete
        module set is reported here instead of surfacing later as an opaque Lua
        ``require`` failure with no hint about which driver pulled it in.
        """
        missing = sorted(title for title in needed if title not in index)
        if missing:
            raise SourceError(f"drivers not available in the configured modules: {', '.join(missing)}")
        queue, fetched = list(needed), set()
        while queue:
            title = queue.pop()
            if title in fetched:
                continue
            text = self._write_indexed_module(modules_dir, title, index[title])
            fetched.add(title)
            if title.endswith(".lua") and text is not None:
                for dep in _required_titles(text):
                    if dep in fetched:
                        continue
                    if dep not in index:
                        raise SourceError(f"driver {dep!r} required by {title!r} is not available")
                    queue.append(dep)

    def _download_instance_modules(self, root_id: int, spec: RobotSpec, modules_dir: Path,
                                   structure_text: str, ident: str, base_dir=None) -> None:
        index = self._module_index(root_id, spec)
        needed = self._needed_module_titles(index, structure_text, base_dir=base_dir)
        if needed is None:
            # A Daemon table or an unknown driver: the drivers are only known at
            # run time, so the instance gets the same whole-group copy the main
            # robot gets in that case.
            if not index and self._driver_table_names(structure_text, base_dir=base_dir):
                raise SourceError("configured modules groups provide no drivers for this structure")
            for title, child in index.items():
                self._write_indexed_module(modules_dir, title, child)
            return
        self._fetch_closure(modules_dir, index, needed)

    def _download_modules(self, root_id: int, spec: RobotSpec, modules_dir: Path,
                          structure_text: str, base_dir=None) -> None:
        """Fetch only drivers the structure instantiates, plus shared libs and their
        Lua ``require`` closure, instead of the whole modules group."""
        if not spec.modules:
            return
        index = self._module_index(root_id, spec)
        needed = self._needed_module_titles(index, structure_text, base_dir=base_dir)
        if needed is None:  # static analysis unsure -> fetch everything (safe)
            if not index and self._driver_table_names(structure_text, base_dir=base_dir):
                raise SourceError("configured modules groups provide no drivers for this structure")
            for title, child in index.items():
                self._write_indexed_module(modules_dir, title, child)
            return
        self._fetch_closure(modules_dir, index, needed)

    def _needed_module_titles(self, index: dict[str, dict], structure_text: str, base_dir=None):
        """Set of module titles the structure needs, or None to fall back to all."""
        try:
            from .sql import load_structure
            tables = load_structure(structure_text, base_dir=base_dir, topology_only=True)
        except Exception:
            return None
        needed: set[str] = set()
        for name, table in tables.items():
            if name in {"Alias", "Vars", "Action"}:
                continue
            if len(getattr(table, "rows", ())) <= 1:
                continue  # declared but no instances -> no driver is loaded
            if name == "Daemon":
                return None  # chunk/driver come from Daemon rows -> fetch all (safe)
            hit = next((name + ext for ext in (".py", ".lua") if name + ext in index), None)
            if hit is None:
                return None  # unknown driver -> fetch all (safe)
            needed.add(hit)
        # Shared Lua libs, top-level helpers, and every Python driver are cheap to
        # include and avoid missing an import that only shows up at run time.
        for title in index:
            if title.startswith("lib/") or title in {"bitcompat.lua", "dummy.lua"} or title.endswith(".py"):
                needed.add(title)
        return needed

    def _write_indexed_module(self, modules_dir: Path, title: str, child: dict):
        rel = _safe_relpath(title, "module title")
        path = modules_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        data = QsontNotesClient._content_to_bytes(self.client.get_note_content(int(child["id"])), title)
        path.write_bytes(data)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def _write_group(self, group_node: dict, dest_root: Path, *, relative: bool) -> None:
        for child in self.client.iter_children(int(group_node["id"])):
            title = child.get("title") or ""
            rel = _safe_relpath(title, "module title") if relative else _safe_component(title, "script title")
            path = dest_root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            data = QsontNotesClient._content_to_bytes(self.client.get_note_content(int(child["id"])), title)
            path.write_bytes(data)
