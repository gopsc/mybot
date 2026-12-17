"""Remote dnfs fetching into the program's local cache (skill-owned code).

The application itself never talks to dnfs; it only reads the cache layout this
module writes (``$MYBOT_HOME/cache/dnfs/<domain>/<robot>/``). Kept inside the
pymybot-dnfs skill so dnfs operations stay behind the skill scripts.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import time
import warnings

from _dnfs_client import QsontNotesClient, QsontNotesError
from pymybot.source import (
    DnfsConfig,
    DnfsSource,
    Layout,
    RobotSpec,
    SourceError,
    robot_cache_dir,
)
from pymybot.world_spec import WorldSpecError, parse_world_spec, validate_texture

_ILLEGAL = set('<>:"\\|?*')
_LUA_REQUIRE = re.compile(r"""require\s*\(?\s*['"]([^'"]+)['"]""")
_RUNTIME_LUA_MODULES = frozenset({
    "mpath", "ffi", "bit", "bit32", "jit",
    "string", "table", "math", "os", "io", "coroutine", "utf8", "package",
    "debug", "python",
})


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


def _required_titles(text):
    """Modules-group titles a Lua driver requires, minus runtime-provided ones."""
    titles = []
    for target in _lua_requires(text):
        name = (target or "").strip()
        if not name or name in _RUNTIME_LUA_MODULES:
            continue
        title = _require_to_title(name)
        if title:
            titles.append(title)
    return titles


class RemoteDnfsSource:
    """Materialise a robot's subtree from dnfs into the managed cache directory."""

    def __init__(self, config: DnfsConfig, *, refresh: bool = False,
                 client: QsontNotesClient | None = None, cached_only: bool = False):
        self.config = config
        self.refresh = refresh
        self.cached_only = cached_only
        self.client = client or QsontNotesClient(
            config.base_url, target_url=config.target_url, timeout=30.0)
        self._logged_in = False

    def prepare(self, robot: str) -> Layout:
        spec = self.config.robots.get(robot)
        if spec is None:
            known = ", ".join(sorted(self.config.robots)) or "(none)"
            raise SourceError(f"robot {robot!r} is not in dnfs config; known: {known}")
        try:
            return self._prepare(spec)
        except WorldSpecError as exc:
            raise SourceError(f"world spec for robot {spec.name!r} is invalid: {exc}") from None

    def _prepare(self, spec: RobotSpec) -> Layout:
        cache = self._robot_cache_dir(spec.name)
        marker = cache / ".fingerprint"
        build = cache.with_name(f"{cache.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        self._sweep_stale_builds(cache)
        if self.cached_only and not self.refresh:
            cached = self._cached_layout(spec)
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
            if (not self.refresh and marker.is_file()
                    and marker.read_text(encoding="utf-8") == fingerprint):
                cached = self._cached_layout(spec)
                if cached is not None:
                    return cached
            self._download(root_id, spec, build)
            (build / ".fingerprint").write_text(fingerprint, encoding="utf-8")
            self._install(build, cache, fingerprint, spec=spec)
        except QsontNotesError as exc:
            shutil.rmtree(build, ignore_errors=True)
            if marker.is_file():
                warnings.warn(f"dnfs unreachable ({exc}); using cached copy at {cache}", RuntimeWarning)
                return self._layout(cache, spec)
            raise SourceError(f"dnfs download failed and no cache exists: {exc}") from exc
        except BaseException:
            shutil.rmtree(build, ignore_errors=True)
            raise
        return self._layout(cache, spec)

    def _cached_layout(self, spec: RobotSpec) -> Layout | None:
        cache = self._robot_cache_dir(spec.name)
        if not (cache / ".fingerprint").is_file():
            return None
        try:
            return self._layout(cache, spec)
        except SourceError:
            return None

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

    @staticmethod
    def _install(build: Path, cache: Path, fingerprint: str = "", *, spec: RobotSpec | None = None) -> None:
        marker = cache / ".fingerprint"
        for attempt in range(10):
            try:
                if fingerprint and marker.is_file():
                    if marker.read_text(encoding="utf-8") == fingerprint:
                        try:
                            if spec is not None:
                                DnfsSource._layout(cache, spec)
                        except SourceError:
                            pass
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
        cutoff = time.time() - 86400
        candidates = [cache.with_name(cache.name + ".tmp")]
        candidates += cache.parent.glob(cache.name + ".*.tmp")
        for stale in candidates:
            try:
                if stale.is_dir() and stale.stat().st_mtime < cutoff:
                    shutil.rmtree(stale, ignore_errors=True)
            except OSError:
                pass

    def _robot_cache_dir(self, robot: str) -> Path:
        return robot_cache_dir(self.config, robot)

    def _fingerprint(self, root_id: int) -> str:
        digest = hashlib.sha256()
        pairs = sorted((int(node["id"]), str(node.get("updated_at") or ""))
                       for node, _depth in self.client.walk(root_id))
        for node_id, updated in pairs:
            digest.update(f"{node_id}:{updated}\n".encode("utf-8"))
        return digest.hexdigest()

    @staticmethod
    def _layout(cache: Path, spec: RobotSpec) -> Layout:
        return DnfsSource._layout(cache, spec)

    @staticmethod
    def _driver_table_names(structure_text: str, base_dir=None) -> list[str]:
        return DnfsSource._driver_table_names(structure_text, base_dir=base_dir)

    # -- download ---------------------------------------------------------
    def _download(self, root_id: int, spec: RobotSpec, build: Path) -> None:
        robots_dir = build / "robots"
        modules_dir = build / "modules"
        scripts_dir = build / "scripts"
        robots_dir.mkdir(parents=True)
        modules_dir.mkdir(parents=True)
        scripts_dir.mkdir(parents=True)
        name = PurePosixPath(spec.structure).name
        node = self._resolve_path(root_id, spec.structure)
        data = QsontNotesClient._content_to_bytes(self.client.get_note_content(int(node["id"])), name)
        (robots_dir / name).write_bytes(data)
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
        self._download_modules(root_id, spec, modules_dir, data.decode("utf-8", "replace"),
                               base_dir=robots_dir)
        for script in spec.scripts:
            group_node = self._resolve_path(root_id, script.group)
            target = scripts_dir / script.subdir if script.subdir else scripts_dir
            self._write_group(group_node, target, relative=False)
        if spec.bindings:
            from pymybot.bindings import BindingError, parse_bindings
            node = self._resolve_path(root_id, spec.bindings)
            raw = QsontNotesClient._content_to_bytes(
                self.client.get_note_content(int(node["id"])), "bindings.toml")
            try:
                parse_bindings(raw, scripts_dir=scripts_dir)
            except BindingError as exc:
                raise SourceError(f"bindings for robot {spec.name!r} are invalid: {exc}") from exc
            (build / "bindings.toml").write_bytes(raw)

    def _download_instances(self, root_id: int, spec: RobotSpec, world, build: Path) -> None:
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
                self._download_instance_scripts(root_id, instance.structure, folder, text, instance.id)
                self._download_instance_modules(root_id, spec, folder / "modules", text, instance.id,
                                                base_dir=folder)
            except UnicodeDecodeError as exc:
                raise SourceError(f"instance structure is not valid UTF-8: {exc}") from None
            except (SourceError, OSError, UnicodeDecodeError) as exc:
                raise SourceError(f"instance {instance.id!r} in robot {spec.name!r}: {exc}") from None

    def _download_instance_scripts(self, root_id: int, structure: Path, folder: Path,
                                   structure_text: str, ident: str) -> None:
        from pymybot.sql import parse_sql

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
            if not index and self._driver_table_names(structure_text, base_dir=base_dir):
                raise SourceError("configured modules groups provide no drivers for this structure")
            for title, child in index.items():
                self._write_indexed_module(modules_dir, title, child)
            return
        self._fetch_closure(modules_dir, index, needed)

    def _download_modules(self, root_id: int, spec: RobotSpec, modules_dir: Path,
                          structure_text: str, base_dir=None) -> None:
        if not spec.modules:
            return
        index = self._module_index(root_id, spec)
        needed = self._needed_module_titles(index, structure_text, base_dir=base_dir)
        if needed is None:
            if not index and self._driver_table_names(structure_text, base_dir=base_dir):
                raise SourceError("configured modules groups provide no drivers for this structure")
            for title, child in index.items():
                self._write_indexed_module(modules_dir, title, child)
            return
        self._fetch_closure(modules_dir, index, needed)

    def _needed_module_titles(self, index: dict[str, dict], structure_text: str, base_dir=None):
        try:
            from pymybot.sql import load_structure
            tables = load_structure(structure_text, base_dir=base_dir, topology_only=True)
        except Exception:
            return None
        needed: set[str] = set()
        for name, table in tables.items():
            if name in {"Alias", "Vars", "Action"}:
                continue
            if len(getattr(table, "rows", ())) <= 1:
                continue
            if name == "Daemon":
                return None
            hit = next((name + ext for ext in (".py", ".lua") if name + ext in index), None)
            if hit is None:
                return None
            needed.add(hit)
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
