"""Tests for the dnfs content source (Phase 1: materialise-to-cache).

A tiny in-process fake serves the ``/get_notes`` and ``/get_note_content`` reads
so :class:`DnfsSource` can be exercised end to end: materialisation layout,
fingerprint cache hits, offline fallback, path-traversal rejection, and a real
``Robot`` loading a driver from the materialised cache.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from pymybot.robot import Robot
from pymybot.source import (
    DnfsSource,
    FilesystemSource,
    SourceError,
    load_dnfs_config,
)

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "pymybot-dnfs" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from _dnfs_remote import RemoteDnfsSource  # noqa: E402

STRUCTURE_SQL = "CREATE TABLE LoopbackProbe (name String);\nINSERT INTO LoopbackProbe (name) VALUES ('probe');\n"
DRIVER_PY = (
    "class Driver:\n"
    "    def __init__(self, context):\n"
    "        self.context = context\n"
    "    def build(self, data):\n"
    "        return {'result': 'OK'}\n"
    "    def call(self, data):\n"
    "        return {'result': 'OK'}\n"
)
I2C_LUA = "-- fake i2c hal\nfunction build(d) return {result='OK'} end\n"
JUMP_MT = "@Action\nprobe.x;\n1;\n@\n"
HEAD_MT = "@Action\nprobe.x;\n2;\n@\n"
BINDINGS_TOML = (
    'spec_version = 1\n'
    '[[binding]]\n'
    'event = "key"\n'
    'key = "Ctrl+1"\n'
    'script = "spider/jump.mt"\n'
    '[[binding]]\n'
    'event = "camera_orbit"\n'
    'script = "spider/head-mv.mt"\n'
    'yaw_var = "H"\n'
    'pitch_var = "V"\n'
)
BINDINGS_BAD_TOML = (
    'spec_version = 1\n'
    '[[binding]]\n'
    'event = "key"\n'
    'key = "Ctrl+1"\n'
    'script = "../evil.mt"\n'
)
WORLD_SPEC_TOML = (
    'spec_version = 1\n'
    'name = "unit"\n'
    '[[joints]]\n'
    'id = "s1"\n'
    'index = 0\n'
    'neutral = 0.0\n'
    'role = "hip"\n'
)
BROKEN_WORLD_TOML = "spec_version = \n"


class FakeDnfs:
    def __init__(self):
        self.nodes: dict[int, dict] = {}
        self.next_id = 100
        self.content_calls = 0
        self.notes_calls = 0
        self.down = False
        self._build()

    def _add(self, pid, title, content):
        node_id = self.next_id
        self.next_id += 1
        self.nodes[node_id] = {"id": node_id, "pid": pid, "title": title, "content": content}
        return node_id

    def _build(self):
        mybot = self._add(0, "mybot", "# mybot\n")
        a2 = self._add(mybot, "A2", "# structures\n")
        self._add(a2, "spider1.sql", STRUCTURE_SQL)
        self._add(a2, "spider.world.toml", WORLD_SPEC_TOML)
        self._add(a2, "broken.world.toml", BROKEN_WORLD_TOML)
        basic = self._add(mybot, "basic", "# drivers\n")
        self._add(basic, "LoopbackProbe.py", DRIVER_PY)
        self._add(basic, "lib/hal/i2c.lua", I2C_LUA)   # title holds a relative path
        spider = self._add(mybot, "spider", "# scripts\n")
        self._add(spider, "jump.mt", JUMP_MT)
        ptu = self._add(mybot, "PTU_2", "# ptu scripts\n")
        self._add(ptu, "head-mv.mt", HEAD_MT)
        self._add(mybot, "controls.toml", BINDINGS_TOML)
        self._add(mybot, "bad-controls.toml", BINDINGS_BAD_TOML)

    def _children(self, pid):
        return sorted((n for n in self.nodes.values() if n["pid"] == pid), key=lambda n: n["id"])

    @staticmethod
    def _sp_type(content):
        if isinstance(content, str) and content.lstrip().startswith('{"_sp"'):
            try:
                return json.loads(content).get("_sp")
            except ValueError:
                return None
        return None

    def _meta(self, node):
        return {"id": node["id"], "pid": node["pid"], "title": node["title"],
                "child_count": len(self._children(node["id"])),
                "sp_type": self._sp_type(node["content"]),
                "is_public": 1, "everyone_editable": 0}

    def handle(self, method, path, body):
        if self.down:
            return 503, {"error": "service down"}
        data = json.loads(body) if body else {}
        if method == "POST" and path == "/get_notes":
            self.notes_calls += 1
            pid = data.get("pid", 0)
            items = [self._meta(n) for n in self._children(pid)]
            if "page" in data or "page_size" in data:
                size = int(data.get("page_size", 10))
                page = int(data.get("page", 1))
                start = (page - 1) * size
                return 200, {"items": items[start:start + size], "total": len(items), "page": page,
                             "page_size": size, "total_pages": max(1, (len(items) + size - 1) // size)}
            return 200, items
        if method == "POST" and path == "/get_note_content":
            self.content_calls += 1
            node = self.nodes.get(data.get("id"))
            if node is None:
                return 404, {"error": "not found"}
            return 200, {"id": node["id"], "content": node["content"]}
        return 404, {"error": "not found"}


@pytest.fixture
def dnfs_server():
    api = FakeDnfs()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _dispatch(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8") if length else ""
            status, payload = api.handle(self.command.upper(), urlsplit(self.path).path, body)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = lambda self: self._dispatch()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", api
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def write_config(path, base, cache_dir, *, world=None, bindings=None):
    world_line = f'world = "{world}"\n' if world else ""
    bindings_line = f'bindings = "{bindings}"\n' if bindings else ""
    path.write_text(
        f"""
[server]
base_url = "{base}"
cache_dir = "{Path(cache_dir).as_posix()}"

[robots.demo]
root = 100
structure = "A2/spider1.sql"
modules = ["basic"]
scripts = ["spider", {{ group = "PTU_2", subdir = "spider" }}]
prompts = "mybot/spider_prompts"
{world_line}{bindings_line}""",
        encoding="utf-8",
    )


def make_source(dnfs_server, tmp_path, *, refresh=False, world=None, bindings=None):
    base, api = dnfs_server
    config_path = tmp_path / "dnfs.toml"
    write_config(config_path, base, tmp_path / "cache", world=world, bindings=bindings)
    config = load_dnfs_config(config_path)
    return RemoteDnfsSource(config, refresh=refresh), api


def test_prepare_materialises_layout(dnfs_server, tmp_path):
    source, _ = make_source(dnfs_server, tmp_path)
    layout = source.prepare("demo")
    assert layout.structure.is_file()
    assert layout.structure.read_text(encoding="utf-8") == STRUCTURE_SQL
    modules = layout.module_paths[0]
    assert (modules / "LoopbackProbe.py").read_text(encoding="utf-8") == DRIVER_PY
    # a title with '/' becomes a nested module path
    assert (modules / "lib" / "hal" / "i2c.lua").read_text(encoding="utf-8") == I2C_LUA
    assert (layout.scripts_dir / "spider" / "jump.mt").read_text(encoding="utf-8") == JUMP_MT
    assert (layout.scripts_dir / "spider" / "head-mv.mt").read_text(encoding="utf-8") == HEAD_MT
    assert layout.resolve_input("spider/jump.mt").is_file()


def test_bindings_downloaded_and_validated(dnfs_server, tmp_path):
    from pymybot.bindings import load_bindings
    source, _ = make_source(dnfs_server, tmp_path, bindings="controls.toml")
    layout = source.prepare("demo")
    assert layout.bindings == layout.scripts_dir.parent / "bindings.toml"
    rules = load_bindings(layout.bindings, scripts_dir=layout.scripts_dir)
    assert [rule.event for rule in rules] == ["key", "camera_orbit"]
    assert rules[1].yaw_var == "H" and rules[1].pitch_var == "V"


def test_bad_bindings_reject_the_download(dnfs_server, tmp_path):
    source, _ = make_source(dnfs_server, tmp_path, bindings="bad-controls.toml")
    with pytest.raises(SourceError, match="bindings.*invalid"):
        source.prepare("demo")


def test_fingerprint_and_cached_only_include_bindings(dnfs_server, tmp_path):
    source, api = make_source(dnfs_server, tmp_path, bindings="controls.toml")
    source.prepare("demo")
    config_path = tmp_path / "dnfs.toml"
    write_config(config_path, dnfs_server[0], tmp_path / "cache", bindings="controls.toml")
    cached = RemoteDnfsSource(load_dnfs_config(config_path), cached_only=True)
    notes = api.notes_calls
    layout = cached.prepare("demo")
    assert layout.bindings.is_file()
    assert api.notes_calls == notes


def test_cache_hit_skips_redownload(dnfs_server, tmp_path):
    source, api = make_source(dnfs_server, tmp_path)
    source.prepare("demo")
    first = api.content_calls
    source.prepare("demo")  # fingerprint matches -> no content fetch
    assert api.content_calls == first


def test_refresh_forces_redownload(dnfs_server, tmp_path):
    source, api = make_source(dnfs_server, tmp_path)
    source.prepare("demo")
    before = api.content_calls
    refreshed, _ = make_source(dnfs_server, tmp_path, refresh=True)
    refreshed.prepare("demo")
    assert api.content_calls > before


def test_cached_only_never_contacts_the_server(dnfs_server, tmp_path):
    """One-shot CLI commands must not pay for a tree walk on every call."""
    source, api = make_source(dnfs_server, tmp_path)
    source.prepare("demo")
    notes = api.notes_calls
    api.down = True  # any request would now fail
    cached = RemoteDnfsSource(source.config, cached_only=True)
    layout = cached.prepare("demo")
    assert layout.structure.read_text(encoding="utf-8") == STRUCTURE_SQL
    assert api.notes_calls == notes


def test_cached_only_still_downloads_an_empty_cache(dnfs_server, tmp_path):
    # An incomplete cache falls through to the normal path instead of failing.
    source, api = make_source(dnfs_server, tmp_path)
    cached = RemoteDnfsSource(source.config, cached_only=True)
    layout = cached.prepare("demo")
    assert layout.structure.is_file() and api.content_calls > 0


def test_has_complete_cache_reports_disk_snapshot_only(dnfs_server, tmp_path):
    source, api = make_source(dnfs_server, tmp_path)
    program = DnfsSource(source.config)
    assert program.has_complete_cache("demo") is False
    assert program.has_complete_cache("missing") is False
    source.prepare("demo")
    notes = api.notes_calls
    api.down = True  # reporting a complete cache must not need the server
    assert DnfsSource(source.config).has_complete_cache("demo") is True
    assert api.notes_calls == notes


def test_concurrent_prepare_uses_private_staging(dnfs_server, tmp_path):
    # GUI hardware refresh and the serve agent prepare the same robot from two
    # processes; each call must stage in its own directory, not a shared name.
    a, _ = make_source(dnfs_server, tmp_path, refresh=True)
    b, _ = make_source(dnfs_server, tmp_path, refresh=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        layouts = list(pool.map(lambda s: s.prepare("demo"), (a, b)))
    for layout in layouts:
        assert layout.structure.read_text(encoding="utf-8") == STRUCTURE_SQL
    cache = a._robot_cache_dir("demo")
    assert not list(cache.parent.glob("demo.*.tmp"))


def test_install_retries_transient_permission_error(dnfs_server, tmp_path, monkeypatch):
    # Windows delete-pending names raise WinError 5 on replace; retry instead of failing.
    source, _ = make_source(dnfs_server, tmp_path)
    real_replace = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr("_dnfs_remote.os.replace", flaky)
    layout = source.prepare("demo")
    assert layout.structure.is_file()
    assert len(calls) >= 2


def test_stale_staging_dirs_are_swept(dnfs_server, tmp_path):
    source, _ = make_source(dnfs_server, tmp_path)
    cache = source._robot_cache_dir("demo")
    cache.parent.mkdir(parents=True)
    legacy = cache.with_name("demo.tmp")
    stale = cache.with_name("demo.999.deadbeef.tmp")
    fresh = cache.with_name("demo.1234.cafef00d.tmp")
    for d in (legacy, stale, fresh):
        d.mkdir()
    old = time.time() - 2 * 86400
    os.utime(legacy, (old, old))
    os.utime(stale, (old, old))
    source.prepare("demo")
    assert not legacy.exists() and not stale.exists()
    assert fresh.is_dir()


def test_offline_fallback_uses_cache(dnfs_server, tmp_path):
    source, api = make_source(dnfs_server, tmp_path)
    source.prepare("demo")
    api.down = True
    offline, _ = make_source(dnfs_server, tmp_path)
    with pytest.warns(RuntimeWarning):
        layout = offline.prepare("demo")
    assert layout.structure.is_file()


def test_unsafe_module_title_is_rejected(dnfs_server, tmp_path):
    _, api = dnfs_server
    basic = next(n for n in api.nodes.values() if n["title"] == "basic")
    # A "lib/" node is always fetched (shared libs), so traversal is exercised.
    api._add(basic["id"], "lib/../evil.lua", I2C_LUA)
    source, _ = make_source(dnfs_server, tmp_path)
    with pytest.raises(SourceError, match="not a safe path component"):
        source.prepare("demo")


def test_robot_loads_driver_from_materialised_cache(dnfs_server, tmp_path):
    source, _ = make_source(dnfs_server, tmp_path)
    layout = source.prepare("demo")
    sql = layout.structure.read_text(encoding="utf-8")
    robot = Robot(sql, module_paths=[str(p) for p in layout.module_paths])
    robot._validate(robot.tables)  # compiles LoopbackProbe.py from the cache
    assert "LoopbackProbe" in robot.tables


def test_program_dnfs_source_reads_cache_only(dnfs_server, tmp_path):
    """The application source never downloads; the skill scripts populate the cache."""
    base, api = dnfs_server
    config_path = tmp_path / "dnfs.toml"
    write_config(config_path, base, tmp_path / "cache")
    config = load_dnfs_config(config_path)
    source = DnfsSource(config)
    assert source.has_complete_cache("demo") is False
    with pytest.raises(SourceError, match="dnfs_prepare.py"):
        source.prepare("demo")
    calls = (api.notes_calls, api.content_calls)
    with pytest.raises(SourceError, match="dnfs_prepare.py"):
        source.prepare("demo")
    assert (api.notes_calls, api.content_calls) == calls
    assert not hasattr(source, "_download") and not hasattr(source, "refresh")

    RemoteDnfsSource(config).prepare("demo")
    layout = source.prepare("demo")
    assert layout.structure.is_file()
    assert source.has_complete_cache("demo") is True
    assert not hasattr(__import__("pymybot"), "qsont_notes")


def test_program_prepare_rejects_incomplete_cache(dnfs_server, tmp_path):
    base, api = dnfs_server
    config_path = tmp_path / "dnfs.toml"
    write_config(config_path, base, tmp_path / "cache")
    config = load_dnfs_config(config_path)
    layout = RemoteDnfsSource(config).prepare("demo")
    layout.structure.unlink()
    with pytest.raises(SourceError, match="incomplete"):
        DnfsSource(config).prepare("demo")


def test_filesystem_source_passthrough(tmp_path):
    structure = tmp_path / "robot.sql"
    structure.write_text(STRUCTURE_SQL, encoding="utf-8")
    layout = FilesystemSource(structure, module_paths=[tmp_path]).prepare()
    assert layout.structure == structure.resolve()
    assert layout.module_paths == (tmp_path.resolve(),)


def test_cli_apply_dnfs_source_rewrites_args(dnfs_server, tmp_path):
    from pymybot.cli import _apply_dnfs_source
    base, _ = dnfs_server
    config_path = tmp_path / "dnfs.toml"
    write_config(config_path, base, tmp_path / "cache")
    RemoteDnfsSource(load_dnfs_config(config_path)).prepare("demo")
    args = argparse.Namespace(robot="demo", source="dnfs", dnfs_config=str(config_path),
                              dnfs_robot=None, input=None,
                              module_path=None, scripts_dir=None)
    _apply_dnfs_source(args)
    assert args.robot.endswith("spider1.sql")
    assert any(Path(p).name == "modules" for p in args.module_path)
    assert Path(args.scripts_dir).name == "scripts"
    assert args.dnfs_prompts == "mybot/spider_prompts"  # from dnfs.toml [robots.demo].prompts


def test_cli_configured_dnfs_uses_group_script_from_cache(dnfs_server, tmp_path):
    from pymybot.cli import execute, parse_args

    source, api = make_source(dnfs_server, tmp_path)
    layout = source.prepare("demo")
    # A local file with the same preset-relative name must not shadow the cache.
    local_script = tmp_path / "spider" / "jump.mt"
    local_script.parent.mkdir()
    local_script.write_text(HEAD_MT, encoding="utf-8")
    config_path = tmp_path / "config.toml"
    config_path.write_text('[defaults]\nsource = "dnfs"\nrobot = "demo"\ndnfs_config = "dnfs.toml"\n'
                           '[robots.demo]\ninput = "spider/jump.mt"\n', encoding="utf-8")
    requests = (api.notes_calls, api.content_calls)
    api.down = True
    args = parse_args(["--config", str(config_path), "check"])
    result = execute(args, threading.Event())
    assert result["valid"] is True and result["activated"] is False
    assert Path(args.input) == layout.scripts_dir / "spider" / "jump.mt"

    # An explicit absolute local script still works with a cached robot.
    local = parse_args(["check", "--config", str(config_path), "--input", str(local_script)])
    assert execute(local, threading.Event())["valid"] is True
    assert Path(local.input) == local_script
    assert (api.notes_calls, api.content_calls) == requests


def test_cli_apply_dnfs_prompts_explicit_wins(dnfs_server, tmp_path):
    from pymybot.cli import _apply_dnfs_source
    base, _ = dnfs_server
    config_path = tmp_path / "dnfs.toml"
    write_config(config_path, base, tmp_path / "cache")
    RemoteDnfsSource(load_dnfs_config(config_path)).prepare("demo")
    args = argparse.Namespace(robot="demo", source="dnfs", dnfs_config=str(config_path),
                              dnfs_robot=None, input=None,
                              module_path=None, scripts_dir=None, dnfs_prompts="explicit/node")
    _apply_dnfs_source(args)
    assert args.dnfs_prompts == "explicit/node"  # explicit --dnfs-prompts is not overridden


# --- other entry points wiring --------------------------------------------

class _FakeParams:
    def __init__(self, data):
        self._data = data

    def text(self, key, default=None, required=False, cap=None):
        return self._data.get(key, default)

    def flag(self, key, default=False):
        return self._data.get(key, default)


def test_serve_resolve_dnfs_helper(dnfs_server, tmp_path):
    from pymybot.serve import _resolve_dnfs
    base, _ = dnfs_server
    config_path = tmp_path / "dnfs.toml"
    write_config(config_path, base, tmp_path / "cache")
    RemoteDnfsSource(load_dnfs_config(config_path)).prepare("demo")
    params = _FakeParams({"dnfsConfig": str(config_path), "dnfsRobot": "demo"})
    structure, mods, scripts, prompts, world, root, _bindings = _resolve_dnfs(params, "demo", None)
    assert structure.endswith("spider1.sql")
    assert Path(mods[0]).name == "modules"
    assert Path(scripts).name == "scripts"
    assert prompts == "mybot/spider_prompts"
    assert world is None
    # The robot root travels with the rest: prompt paths are relative to it.
    assert root is not None


def test_dnfs_world_spec_reaches_the_cache(dnfs_server, tmp_path):
    """A robot's world mapping downloads and lands in the cache."""
    from pymybot.world_spec import load_world_spec
    source, _ = make_source(dnfs_server, tmp_path, refresh=True,
                            world="A2/spider.world.toml")
    layout = source.prepare("demo")
    assert layout.world is not None and layout.world.is_file()
    assert layout.world.name == "world.toml"
    spec = load_world_spec(layout.world)
    assert spec.name == "unit"
    assert [joint.id for joint in spec.shape.joints] == ["s1"]


def test_dnfs_downloads_relative_models_once_and_repairs_incomplete_cache(dnfs_server, tmp_path):
    from pymybot.world_spec import load_world_spec

    source, api = make_source(dnfs_server, tmp_path, world="A2/multi.toml")
    parent = next(node["id"] for node in api.nodes.values() if node["title"] == "A2")
    models = api._add(parent, "models", "")
    demos = Path(__file__).resolve().parents[1] / "demos"
    planter = demos / "sim_planter" / "planter.toml"
    spider = demos / "sim_spider" / "spider_world.toml"
    from base64 import b64encode
    from io import BytesIO
    import json

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (16, 16), "green").save(buffer, format="JPEG")
    images = api._add(models, "textures", "")
    api._add(images, "pot.jpg", json.dumps({"_sp": "file", "data": b64encode(buffer.getvalue()).decode()}))
    api._add(models, "planter.toml", planter.read_text(encoding="utf-8").replace(
        "[view.pot]", '[view.pot]\ntexture = "textures/pot.jpg"'))
    api._add(models, "spider.toml", spider.read_text(encoding="utf-8"))
    entry = ('spec_version = 1\nname = "test-scene"\nprimary = "spider"\n'
             '[[instances]]\nid = "spider"\nmodel = "models/spider.toml"\n'
             'position = [0, 0.12, 0]\n') + ''.join(
        f'\n[[instances]]\nid = "plant-{x}"\nmodel = "models/planter.toml"\nposition = [{x}, 0, 0]\n'
        for x in (1, 2)
    )
    api._add(parent, "ground.jpg", json.dumps({"_sp": "file", "data": b64encode(buffer.getvalue()).decode()}))
    api._add(parent, "multi.toml", entry + '\n[view.floor]\ntexture = "ground.jpg"\n')
    fetched = []
    original = source.client.get_note_content

    def record(node_id):
        fetched.append(api.nodes[node_id]["title"])
        return original(node_id)

    source.client.get_note_content = record
    layout = source.prepare("demo")
    spec = load_world_spec(layout.world)
    assert len(spec.shape.joints) == 14
    assert len(spec.shape.legs) == 4
    assert fetched.count("spider.toml") == 1
    instances = spec.instances
    assert len(instances) == 2
    image_path = layout.world.parent / "models" / "textures" / "pot.jpg"
    assert image_path.read_bytes() == buffer.getvalue()
    assert all(item.parts["pot"]["texture"] == str(image_path) for item in instances)
    assert fetched.count("pot.jpg") == 1
    assert fetched.count("ground.jpg") == 1
    assert spec.view.parts["floor"]["texture"] == str(layout.world.parent / "ground.jpg")
    assert {device.type for device in instances[0].source_spec.devices} == {"bme280", "bh1750"}
    assert fetched.count("planter.toml") == 1
    source.prepare("demo")
    assert fetched.count("planter.toml") == 1
    model = layout.world.parent / "models" / "planter.toml"
    model.unlink()
    source.prepare("demo")
    assert model.is_file()
    assert fetched.count("planter.toml") == 2


INSTANCE_SQL = (
    "CREATE TABLE I2C (name String, path String, proto String);\n"
    "INSERT INTO I2C (name, path, proto) VALUES ('bus', 'sim://actor', 'sim');\n"
    "CREATE TABLE PCA9685 (name String, I2C String, address String);\n"
    "INSERT INTO PCA9685 (name, I2C, address) VALUES ('pwm', '$bus', '0x40');\n"
    "CREATE TABLE Servo (name String, max String, min String, offset String, controller String, channel String);\n"
    "INSERT INTO Servo (name, max, min, offset, controller, channel) VALUES ('arm', 180, 0, 0, 'pwm', 0);\n"
)
ACTOR_TOML = (
    'spec_version = 1\n'
    'name = "actor"\n'
    '[physics]\n'
    'backend = "kinematic"\n'
    'model = "static_support"\n'
    '[[joints]]\n'
    'id = "arm"\n'
    'index = 0\n'
    'neutral = 90.0\n'
    'role = "aux"\n'
    '[view.body]\n'
    'primitive = "cube"\n'
    'position = [0, 0.3, 0]\n'
    'scale = [3, 6, 3]\n'
)
SCENE_TOML = (
    'spec_version = 1\n'
    'name = "scene"\n'
    'primary = "body"\n'
    '[physics]\n'
    'backend = "kinematic"\n'
    '[[instances]]\n'
    'id = "body"\n'
    'model = "spider.world.toml"\n'
    'position = [0.0, 0.12, 0.0]\n'
)
ACTOR_INSTANCE = (
    '\n[[instances]]\n'
    'id = "actor"\n'
    'model = "actor.toml"\n'
    'structure = "A3/actor.sql"\n'
    'position = [0.3, 0.0, 0.2]\n'
)


def add_actor_scene(api, *, actor_driver=True):
    a2 = next(node["id"] for node in api.nodes.values() if node["title"] == "A2")
    api._add(a2, "actor.toml", ACTOR_TOML)
    api._add(a2, "scene.toml", SCENE_TOML + ACTOR_INSTANCE)
    a3 = api._add(next(node["id"] for node in api.nodes.values() if node["title"] == "mybot"),
                  "A3", "# instance structures\n")
    api._add(a3, "actor.sql", INSTANCE_SQL)
    if actor_driver:
        basic = next(node["id"] for node in api.nodes.values() if node["title"] == "basic")
        api._add(basic, "I2C.lua", I2C_LUA)
        api._add(basic, "PCA9685.lua", I2C_LUA)
        api._add(basic, "Servo.lua", I2C_LUA)


def test_dnfs_instance_structure_drives_its_own_robot(dnfs_server, tmp_path):
    from pymybot.sim import build_rig_from_spec
    from pymybot.world_spec import load_world_spec

    source, api = make_source(dnfs_server, tmp_path, refresh=True, world="A2/scene.toml")
    add_actor_scene(api)
    layout = source.prepare("demo")
    assert set(layout.instance_modules) == {"actor"}
    files = layout.instance_modules["actor"]
    assert {"actor.sql", "modules/I2C.lua", "modules/PCA9685.lua", "modules/Servo.lua"} <= set(files)
    assert files["modules/Servo.lua"].is_file() and files["modules/I2C.lua"].is_file()
    spec = load_world_spec(layout.world, model_root=layout.model_root)
    assert spec.instances[0].structure == layout.instance_modules["actor"]["actor.sql"]
    rig = build_rig_from_spec(
        spec, structure=(Path(__file__).resolve().parents[1] / "demos" / "sim_spider"
                         / "spider_sim.sql").read_text(encoding="utf-8"),
        instance_modules=layout.instance_modules)
    assert list(rig.instances) == ["actor"]
    rig.world.instance_worlds["actor"].set_joint(0, 120)
    rig.world.step(0.5)
    assert rig.snapshot()["instance_joints"]["actor"][0] > 100


def test_dnfs_gui_loads_model_events_for_two_copies_of_one_sql(dnfs_server, tmp_path):
    import asyncio
    import io

    from pymybot import serve

    _source, api = make_source(dnfs_server, tmp_path, world="A2/scene.toml")
    add_actor_scene(api)
    nodes = {row["title"]: row for row in api.nodes.values()}
    nodes["scene.toml"]["content"] += ACTOR_INSTANCE.replace('id = "actor"', 'id = "actor2"')
    nodes["scene.toml"]["content"] = nodes["scene.toml"]["content"].replace(
        'model = "spider.world.toml"', 'model = "actor.toml"')
    nodes["spider1.sql"]["content"] = INSTANCE_SQL
    nodes["actor.toml"]["content"] += (
        '\n[[events]]\nevent = "key"\nkey = "Ctrl+1"\nscript = "spider/jump.mt"\n'
        '[[events]]\nevent = "camera_orbit"\nscript = "missing.mt"\n')
    for name in ("I2C.lua", "PCA9685.lua", "Servo.lua"):
        nodes[name]["content"] += "function call(d) return {result='OK'} end\n"
    nodes["jump.mt"]["content"] = "@Action\narm.angle;\n120;\n@\n"

    _source.prepare("demo")

    async def scenario():
        cancel = threading.Event()
        server = serve.Server(io.StringIO(), cancel, enable_agent=False)
        server.requests[1] = {"hooks": []}
        try:
            info = await server.m_gui_load(1, serve.Params({"generation": 1, "source": "dnfs",
                "robot": "demo", "dnfsConfig": str(tmp_path / "dnfs.toml")}), cancel)
            _, actor, actor2 = info["instances"]
            assert [actor["id"], actor2["id"]] == ["actor", "actor2"]
            assert actor["rules"] == actor2["rules"] and actor2["rules"][0]["script"] == "spider/jump.mt"
            assert len(actor2["skipped"]) == 1 and "missing.mt" in actor2["skipped"][0]
            assert server.active_rig.instances["actor"][0].parent.name == "actor"
            assert server.active_rig.instances["actor2"][0].parent.name == "actor2"
            result = await server.m_gui_run(2, serve.Params({"generation": 1, "instance": "actor2",
                "input": "spider/jump.mt", "timeout": 5}), cancel)
            assert result["outputs"] == [{"result": "OK"}]
        finally:
            server.requests.clear()
            await server.shutdown()

    asyncio.run(scenario())


def test_dnfs_instance_includes_are_materialised_and_repaired(dnfs_server, tmp_path):
    """An instance's INCLUDE path resolves beside its own cached structure."""
    from pymybot.sql import load_structure

    source, api = make_source(dnfs_server, tmp_path, refresh=True, world="A2/scene.toml")
    add_actor_scene(api)
    a3 = next(node["id"] for node in api.nodes.values() if node["title"] == "A3")
    scripts = api._add(a3, "scripts", "# scripts\n")
    api._add(scripts, "_wave.mt", "@Reflex(Wave)\narm.angle; 90;\n@\n")
    actor = next(node["id"] for node in api.nodes.values() if node["title"] == "actor.sql")
    api.nodes[actor]["content"] = "INCLUDE 'scripts/_wave.mt';\n" + INSTANCE_SQL

    layout = source.prepare("demo")
    files = layout.instance_modules["actor"]
    included = files["scripts/_wave.mt"]
    assert included.is_file()
    tables = load_structure(files["actor.sql"].read_text(encoding="utf-8"),
                             base_dir=included.parent.parent)
    assert "Wave" in tables.reflexes

    # A stale cache from before INCLUDE support must be repaired, not reused.
    included.unlink()
    layout = source.prepare("demo")
    assert layout.instance_modules["actor"]["scripts/_wave.mt"].is_file()


def test_dnfs_instance_modules_outside_instance_subtree_and_cache_repair(dnfs_server, tmp_path):
    """Instance drivers are shared operator-group nodes, copied beside each instance.

    The drivers live in the entry robot's ``modules`` group, not under the
    instance's own dnfs subtree. An old cache that lacks the copied modules
    folder must be rebuilt instead of being reused and failing at activation.
    """
    import shutil

    source, api = make_source(dnfs_server, tmp_path, refresh=True, world="A2/scene.toml")
    add_actor_scene(api)
    layout = source.prepare("demo")
    files = layout.instance_modules["actor"]
    assert files["modules/I2C.lua"].is_file()
    assert files["modules/PCA9685.lua"].is_file()
    assert files["modules/Servo.lua"].is_file()

    # Drop the copied driver folders, as a cache materialised by an older
    # build would have been left; the fingerprint still matches the remote.
    shutil.rmtree(files["actor.sql"].parent / "modules")
    shutil.rmtree(layout.module_paths[0])
    repaired = source.prepare("demo")
    files = repaired.instance_modules["actor"]
    assert files["modules/I2C.lua"].is_file()
    assert files["modules/Servo.lua"].is_file()
    assert (repaired.module_paths[0] / "LoopbackProbe.py").is_file()


def test_dnfs_instance_daemon_copies_the_whole_operator_group(dnfs_server, tmp_path):
    """A Daemon table hides which drivers a row calls, so the group is copied."""
    source, api = make_source(dnfs_server, tmp_path, refresh=True, world="A2/scene.toml")
    add_actor_scene(api)
    api.nodes[max(api.nodes)]["content"] += (
        "CREATE TABLE Daemon (name String, target String, interval Number);\n"
        "INSERT INTO Daemon (name, target, interval) VALUES ('idle', 'Wave', 1100);\n")
    layout = source.prepare("demo")
    files = layout.instance_modules["actor"]
    assert "modules/LoopbackProbe.py" in files and "modules/Servo.lua" in files


def test_a_broken_world_spec_never_reaches_the_cache(dnfs_server, tmp_path):
    """A world that does not parse is refused before it is installed."""
    from pymybot.source import SourceError
    source, _ = make_source(dnfs_server, tmp_path, refresh=True,
                            world="A2/broken.world.toml")
    with pytest.raises(SourceError, match="world spec"):
        source.prepare("demo")
    cache = Path(tmp_path / "cache")
    assert not list(cache.rglob("world.toml"))


def test_gui_cli_args_emits_dnfs_flags():
    from pymybot.gui.protocol import cli_args
    args = cli_args("hardware", robot="demo", source="dnfs",
                    dnfs_config="C:/x/dnfs.toml", dnfs_robot="demo")
    assert "--source=dnfs" in args
    assert "--dnfs-config=C:/x/dnfs.toml" in args
    assert "--dnfs-robot=demo" in args
    # filesystem mode adds none of the dnfs flags
    plain = cli_args("hardware", robot="robot.sql", source="filesystem")
    assert not any(a.startswith("--dnfs") or a == "--source=dnfs" for a in plain)


def test_gui_cli_args_never_emit_removed_cache_flags():
    from pymybot.gui.protocol import cli_args
    args = cli_args("check", robot="demo", source="dnfs")
    assert "--refresh" not in args and "--cached-only" not in args
    with pytest.raises(TypeError):
        cli_args("check", robot="demo", cached_only=True)


def test_cli_refresh_and_cached_only_flags_removed():
    from pymybot.cli import UsageError, parse_args
    with pytest.raises(UsageError):
        parse_args(["check", "--robot", "x.sql", "--refresh"])
    with pytest.raises(UsageError):
        parse_args(["check", "--robot", "x.sql", "--cached-only"])


def test_gui_config_source_field_sanitized():
    from pymybot.gui.config import GuiConfig
    assert GuiConfig(source="bogus").sanitized().source == "filesystem"
    good = GuiConfig(source="dnfs", dnfs_robot="spider", dnfs_config="C:/x/dnfs.toml").sanitized()
    assert good.source == "dnfs" and good.dnfs_robot == "spider"


# --- dnfs helper commands --------------------------------------------------

def test_dnfs_cli_subcommand_removed():
    from pymybot.cli import UsageError, parse_args
    with pytest.raises(UsageError):
        parse_args(["dnfs", "list"])


def test_install_adopts_a_winning_identical_snapshot(tmp_path):
    from _dnfs_remote import RemoteDnfsSource as DnfsSource

    cache = tmp_path / "demo"
    (cache / "robots").mkdir(parents=True)
    (cache / ".fingerprint").write_text("same", encoding="utf-8")
    (cache / "robots" / "x.sql").write_text("winner", encoding="utf-8")
    build = tmp_path / "demo.1.tmp"
    (build / "robots").mkdir(parents=True)
    (build / ".fingerprint").write_text("same", encoding="utf-8")
    (build / "robots" / "x.sql").write_text("loser", encoding="utf-8")

    DnfsSource._install(build, cache, "same")
    assert not build.exists()
    assert (cache / "robots" / "x.sql").read_text(encoding="utf-8") == "winner"

    other = tmp_path / "demo.2.tmp"
    other.mkdir()
    (other / ".fingerprint").write_text("new", encoding="utf-8")
    (other / "robots").mkdir()
    (other / "robots" / "x.sql").write_text("newer", encoding="utf-8")
    DnfsSource._install(other, cache, "new")
    assert (cache / ".fingerprint").read_text(encoding="utf-8") == "new"
    assert (cache / "robots" / "x.sql").read_text(encoding="utf-8") == "newer"


MANIFEST = '[robots.demo]\nroot = 1\nstructure = "demo.sql"\n'


def test_discover_config_prefers_explicit_env(monkeypatch, tmp_path):
    from pymybot.source import discover_config_path

    explicit = tmp_path / "custom.toml"
    explicit.write_text(MANIFEST, encoding="utf-8")
    monkeypatch.setenv("MYBOT_DNFS_CONFIG", str(explicit))
    assert discover_config_path() == explicit


def test_discover_config_finds_manifest_beside_script(monkeypatch, tmp_path):
    from pymybot.source import discover_config_path, load_dnfs_config

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    beside = checkout / "dnfs.toml"
    beside.write_text(MANIFEST, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    (home / "dnfs.toml").write_text('[robots.home]\nroot = 2\nstructure = "x.sql"\n', encoding="utf-8")
    monkeypatch.delenv("MYBOT_DNFS_CONFIG", raising=False)
    monkeypatch.setenv("MYBOT_HOME", str(home))
    monkeypatch.setattr("pymybot.paths.source_root", lambda: checkout)

    assert discover_config_path() == beside
    # An empty path (as sent by the GUI with no field) reaches the same file.
    assert "demo" in load_dnfs_config("").robots


def test_discover_config_falls_back_to_home(monkeypatch, tmp_path):
    from pymybot.source import discover_config_path, load_dnfs_config

    home = tmp_path / "home"
    home.mkdir()
    in_home = home / "dnfs.toml"
    in_home.write_text(MANIFEST, encoding="utf-8")
    monkeypatch.delenv("MYBOT_DNFS_CONFIG", raising=False)
    monkeypatch.setenv("MYBOT_HOME", str(home))
    monkeypatch.setattr("pymybot.paths.source_root", lambda: tmp_path / "no-manifest-here")

    assert discover_config_path() == in_home
    assert "demo" in load_dnfs_config(None).robots


def test_resolve_config_path_falls_back_when_configured_manifest_is_missing(monkeypatch, tmp_path):
    from pymybot.source import resolve_config_path

    checkout = tmp_path / "checkout"
    manifest = checkout / ".mybot" / "dnfs.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(MANIFEST, encoding="utf-8")
    monkeypatch.delenv("MYBOT_DNFS_CONFIG", raising=False)
    monkeypatch.delenv("MYBOT_HOME", raising=False)
    monkeypatch.setattr("pymybot.paths.frozen", lambda: False)
    monkeypatch.setattr("pymybot.paths.source_root", lambda: checkout)
    monkeypatch.setattr(sys, "argv", ["pytest-ish"])

    stale = tmp_path / "moved" / "dnfs.toml"
    assert resolve_config_path(str(stale)) == manifest

    explicit = tmp_path / "custom.toml"
    explicit.write_text(MANIFEST, encoding="utf-8")
    assert resolve_config_path(str(explicit)) == explicit


def test_gui_config_dnfs_config_relative_to_config_root(tmp_path):
    from pymybot.gui.config import GuiConfig

    (tmp_path / "workspace").mkdir()
    manifest = tmp_path / "dnfs.toml"
    manifest.write_text(MANIFEST, encoding="utf-8")
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[paths]\nworkspace = "workspace"\n[defaults]\nsource = "dnfs"\ndnfs_config = "dnfs.toml"\n',
        encoding="utf-8",
    )

    config = GuiConfig.load(config_path)

    assert Path(config.dnfs_config) == manifest


def _add_module(api, title, content):
    """Add one node to the fake ``basic`` modules group."""
    basic = next(node["id"] for node in api.nodes.values() if node["title"] == "basic")
    return api._add(basic, title, content)


def test_runtime_provided_lua_modules_are_not_missing_drivers(dnfs_server, tmp_path):
    """``require("ffi")`` resolves in the host Lua build, not in the modules group.

    The instance path used to treat it as a missing driver and refuse the
    download outright; the main robot silently dropped it. Both now skip
    runtime-provided modules and still follow real modules-group dependencies.
    """
    source, api = make_source(dnfs_server, tmp_path)
    _add_module(api, "lib/HAL.lua",
                'local ffi = require("ffi")\n'
                'local bit = require("bit")\n'
                'local mpath = require("mpath")\n'
                'local bus = require("lib.bus_contract")\n')
    _add_module(api, "lib/bus_contract.lua", "-- contract\n")

    modules = source.prepare("demo").module_paths[0]
    assert (modules / "lib" / "HAL.lua").is_file()
    assert (modules / "lib" / "bus_contract.lua").is_file()


def test_instance_download_skips_runtime_provided_lua_modules(dnfs_server, tmp_path):
    """The instance path must not mistake ``require("ffi")`` for a missing driver.

    It used to raise SourceError and refuse the whole download, which made any
    instance whose modules group ships ``lib/HAL.lua`` unusable.
    """
    source, api = make_source(dnfs_server, tmp_path, refresh=True, world="A2/scene.toml")
    add_actor_scene(api)
    _add_module(api, "lib/HAL.lua",
                'local ffi = require("ffi")\n'
                'local bus = require("lib.bus_contract")\n')
    _add_module(api, "lib/bus_contract.lua", "-- contract\n")

    files = source.prepare("demo").instance_modules["actor"]
    assert files["modules/lib/HAL.lua"].is_file()
    assert files["modules/lib/bus_contract.lua"].is_file()


def test_missing_lua_dependency_fails_the_download(dnfs_server, tmp_path):
    """A ``require`` the modules group cannot satisfy is reported at download time.

    The main robot used to skip it and fail later with an opaque Lua error; it
    now fails here, naming the driver that pulled the dependency in.
    """
    source, api = make_source(dnfs_server, tmp_path)
    _add_module(api, "lib/needs_missing.lua", 'local absent = require("lib.absent")\n')

    with pytest.raises(SourceError) as excinfo:
        source.prepare("demo")
    message = str(excinfo.value)
    assert "lib/absent.lua" in message
    assert "lib/needs_missing.lua" in message


def test_unknown_driver_falls_back_to_the_whole_group(dnfs_server, tmp_path):
    """An unresolvable driver name keeps the safe whole-group fallback.

    ``_needed_module_titles`` returns None when a table's driver is absent from
    the index, so the download widens to the whole group instead of failing.
    """
    source, api = make_source(dnfs_server, tmp_path)
    # Drop the only driver the structure declares, so its name resolves to nothing.
    api.nodes = {nid: node for nid, node in api.nodes.items()
                 if node["title"] != "LoopbackProbe.py"}

    modules = source.prepare("demo").module_paths[0]
    assert (modules / "lib" / "hal" / "i2c.lua").is_file()

