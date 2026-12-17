"""Tests for the executable scripts under ``skills/pymybot-dnfs/scripts/``.

The scripts are run as real subprocesses against a tiny in-process fake dnfs
HTTP server so their CLI contract (JSON stdout, exit codes, dry-run defaults,
login/header checks and offline cache behavior) is exercised end to end.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "pymybot-dnfs" / "scripts"
TARGET = "http://127.0.0.1:8006"
STRUCTURE_SQL = (
    "CREATE TABLE LoopbackProbe (name String);\n"
    "INSERT INTO LoopbackProbe (name) VALUES ('probe');\n"
)


class FakeDnfs:
    def __init__(self):
        self.nodes: dict[int, dict] = {}
        self.next_id = 100
        self.requests: list[tuple[str, dict, dict]] = []
        self.down = False
        self._build()

    def _add(self, pid, title, content):
        node_id = self.next_id
        self.next_id += 1
        self.nodes[node_id] = {"id": node_id, "pid": pid, "title": title, "content": content}
        return node_id

    def _build(self):
        self.root = self._add(0, "mybot", "# robot\n")
        a2 = self._add(self.root, "A2", "# structures\n")
        self.structure = self._add(a2, "spider.sql", STRUCTURE_SQL)
        scripts = self._add(self.root, "scripts", "# scripts\n")
        self.jump = self._add(
            scripts, "jump.mt",
            json.dumps({"_sp": "code", "code": "@Action\nprobe.x;\n1;\n@\n"}))
        self.prompts = self._add(self.root, "prompts", "# prompts\n")
        self.core = self._add(self.prompts, "010_core.md",
                              json.dumps({"_sp": "code", "code": "CORE LAYER"}))
        self.target = self._add(self.root, "target", "# target\n")
        self.old = self._add(self.target, "old.mt", json.dumps({"_sp": "code", "code": "old"}))

    def _children(self, pid):
        return sorted((node for node in self.nodes.values() if node["pid"] == pid),
                      key=lambda node: node["id"])

    @staticmethod
    def _sp_type(content):
        if isinstance(content, str) and content.lstrip().startswith('{"_sp"'):
            try:
                return json.loads(content).get("_sp")
            except ValueError:
                return None
        return None

    def _meta(self, node):
        return {
            "id": node["id"], "pid": node["pid"], "title": node["title"],
            "child_count": len(self._children(node["id"])),
            "sp_type": self._sp_type(node["content"]),
            "is_public": 1, "everyone_editable": 0, "can_operate": True,
        }

    def handle(self, method, path, headers, body):
        if self.down:
            return 503, {"error": "down"}
        data = json.loads(body) if body else {}
        self.requests.append((path, headers, data))
        if method == "POST" and path == "/login":
            if data.get("username") == "operator" and data.get("password") == "secret":
                return 200, {"success": True, "data": {"token": "tok-1"}}
            return 200, {"success": False, "message": "bad credentials"}
        if method == "POST" and path == "/get_notes":
            pid = data.get("pid", 0)
            items = [self._meta(node) for node in self._children(pid)]
            if "page" in data or "page_size" in data:
                size = int(data.get("page_size", 100))
                page = int(data.get("page", 1))
                start = (page - 1) * size
                return 200, {
                    "items": items[start:start + size], "total": len(items), "page": page,
                    "page_size": size, "total_pages": max(1, (len(items) + size - 1) // size),
                }
            return 200, items
        if method == "POST" and path == "/get_note_content":
            node = self.nodes.get(data.get("id"))
            if node is None:
                return 404, {"error": "not found"}
            return 200, {"id": node["id"], "content": node["content"]}
        if method == "POST" and path in {"/add_note", "/update_note", "/delete_note"}:
            if headers.get("authorization") != "Bearer tok-1":
                return 401, {"error": "unauthorized"}
            if headers.get("target-url") != TARGET:
                return 400, {"error": "missing target"}
            if path == "/add_note":
                node_id = self._add(int(data["pid"]), data["title"], data["content"])
                return 200, {"success": True, "data": {"id": node_id}}
            if path == "/update_note":
                node = self.nodes.get(int(data["id"]))
                if node is None:
                    return 404, {"error": "not found"}
                node["pid"] = int(data["pid"])
                node["title"] = data["title"]
                node["content"] = data["content"]
                return 200, {"success": True}
            node = self.nodes.get(int(data["id"]))
            if node is None:
                return 404, {"error": "not found"}
            if self._children(node["id"]):
                return 200, {"success": False, "message": "node has a child"}
            del self.nodes[node["id"]]
            return 200, {"success": True}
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
            headers = {key.lower(): value for key, value in self.headers.items()}
            status, payload = api.handle(self.command.upper(), urlsplit(self.path).path, headers, body)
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


def write_config(path, base, cache_dir, *, username=None):
    user_line = f'username = "{username}"\n' if username else ""
    path.write_text(
        f'[server]\nbase_url = "{base}"\ncache_dir = "{Path(cache_dir).as_posix()}"\n{user_line}'
        '[robots.demo]\nroot = "mybot"\nstructure = "A2/spider.sql"\nprompts = "prompts"\n',
        encoding="utf-8",
    )
    return path


def run_script(name, *args, env=None, expect=0):
    environment = os.environ.copy()
    environment.pop("MYBOT_DNFS_CONFIG", None)
    environment.pop("MYBOT_DNFS_PASSWORD", None)
    environment["PYTHONIOENCODING"] = "utf-8"
    if env:
        environment.update(env)
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / name), *map(str, args)], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", env=environment, timeout=60)
    if expect is not None:
        assert result.returncode == expect, f"stdout={result.stdout}\nstderr={result.stderr}"
    return result


def json_ok(result):
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    return payload


def json_err(result):
    payload = json.loads(result.stderr)
    assert payload["ok"] is False
    return payload


def test_inspect_robots_status_groups_and_read(dnfs_server, tmp_path):
    base, api = dnfs_server
    config = write_config(tmp_path / "dnfs.toml", base, tmp_path / "cache")

    robots = json_ok(run_script("dnfs_inspect.py", "robots", "--dnfs-config", config))
    assert [row["name"] for row in robots["robots"]] == ["demo"]
    demo = robots["robots"][0]
    assert demo["root"] == "mybot"
    assert demo["structure"] == "A2/spider.sql"
    assert demo["prompts"] == "prompts"

    status = json_ok(run_script("dnfs_inspect.py", "status", "--dnfs-config", config))
    assert status["robots"][0]["complete_cache"] is False
    assert status["robots"][0]["fingerprint"] is None

    groups = json_ok(run_script("dnfs_inspect.py", "groups", "--dnfs-config", config, "--robot", "demo"))
    assert {child["title"] for child in groups["children"]} == {"A2", "scripts", "prompts", "target"}
    nested = json_ok(run_script("dnfs_inspect.py", "groups", "--dnfs-config", config,
                                "--robot", "demo", "--path", "A2"))
    assert [child["title"] for child in nested["children"]] == ["spider.sql"]

    anonymous = json_ok(run_script("dnfs_inspect.py", "groups", "--base-url", base, "--pid", api.root))
    assert any(child["title"] == "A2" for child in anonymous["children"])

    read = json_ok(run_script("dnfs_inspect.py", "read", "--dnfs-config", config, "--id", api.jump))
    assert read["sp_type"] == "code" and "@Action" in read["content"]
    by_path = json_ok(run_script("dnfs_inspect.py", "read", "--dnfs-config", config,
                                 "--robot", "demo", "--path", "A2/spider.sql"))
    assert by_path["sp_type"] is None and "LoopbackProbe" in by_path["content"]
    raw = json_ok(run_script("dnfs_inspect.py", "read", "--dnfs-config", config,
                             "--id", api.core, "--raw"))
    assert raw["raw"].startswith('{"_sp"')

    missing = run_script("dnfs_inspect.py", "read", "--dnfs-config", config, "--id", 999999, expect=1)
    assert "404" in json_err(missing)["error"]


def test_prepare_cache_status_and_offline_modes(dnfs_server, tmp_path):
    base, api = dnfs_server
    config = write_config(tmp_path / "dnfs.toml", base, tmp_path / "cache")

    prepared = json_ok(run_script("dnfs_prepare.py", "--dnfs-config", config, "--robot", "demo"))
    assert prepared["complete_cache"] is True
    assert prepared["warnings"] == []
    structure = Path(prepared["structure"])
    assert structure.is_file() and "LoopbackProbe" in structure.read_text(encoding="utf-8")
    assert prepared["cache_dir"] == str(structure.parent.parent)
    assert Path(prepared["prompts_cache"]).is_file()
    from pymybot.prompt_dnfs import DnfsPromptLibrary
    from pymybot.source import load_dnfs_config
    library = DnfsPromptLibrary("prompts", config=load_dnfs_config(config), root="mybot")
    assert library.read("10")["content"] == "CORE LAYER"

    status = json_ok(run_script("dnfs_inspect.py", "status", "--dnfs-config", config, "--robot", "demo"))
    assert status["robots"][0]["complete_cache"] is True
    assert len(status["robots"][0]["fingerprint"]) == 64

    calls = len(api.requests)
    api.down = True
    cached = json_ok(run_script("dnfs_prepare.py", "--dnfs-config", config, "--robot", "demo", "--cached-only"))
    assert cached["complete_cache"] is True and cached["warnings"] == []
    assert len(api.requests) == calls

    fallback = json_ok(run_script("dnfs_prepare.py", "--dnfs-config", config, "--robot", "demo", "--refresh"))
    assert fallback["complete_cache"] is True
    assert fallback["warnings"] and "unreachable" in fallback["warnings"][0]

    both = run_script("dnfs_prepare.py", "--dnfs-config", config, "--robot", "demo",
                      "--refresh", "--cached-only", expect=1)
    assert "mutually exclusive" in json_err(both)["error"]


def test_pull_dry_run_mirror_and_overwrite_modes(dnfs_server, tmp_path):
    base, api = dnfs_server
    config = write_config(tmp_path / "dnfs.toml", base, tmp_path / "cache")
    dest = tmp_path / "pulled"

    planned = json_ok(run_script("dnfs_pull.py", "--dnfs-config", config, "--robot", "demo",
                                 "--dest", dest, "--dry-run"))
    assert not dest.exists()
    kinds = {item["action"] for item in planned["actions"]}
    assert {"mkdir", "write"} <= kinds
    assert planned["summary"]["write"] == 4

    pulled = json_ok(run_script("dnfs_pull.py", "--dnfs-config", config, "--robot", "demo", "--dest", dest))
    assert pulled["dry_run"] is False
    assert (dest / "A2" / "spider.sql").read_text(encoding="utf-8").startswith("CREATE TABLE LoopbackProbe")
    assert (dest / "scripts" / "jump.mt").read_text(encoding="utf-8").startswith("@Action")
    assert (dest / "prompts" / "010_core.md").read_text(encoding="utf-8") == "CORE LAYER"
    assert (dest / "target" / "old.mt").read_text(encoding="utf-8") == "old"

    local = dest / "scripts" / "jump.mt"
    local.write_text("local edit", encoding="utf-8")
    skipped = json_ok(run_script("dnfs_pull.py", "--dnfs-config", config, "--robot", "demo",
                                 "--dest", dest, "--no-overwrite"))
    assert skipped["summary"]["skip"] == 4
    assert local.read_text(encoding="utf-8") == "local edit"

    json_ok(run_script("dnfs_pull.py", "--dnfs-config", config, "--robot", "demo", "--dest", dest))
    assert local.read_text(encoding="utf-8").startswith("@Action")


def test_push_is_dry_run_by_default_and_apply_requires_login(dnfs_server, tmp_path):
    base, api = dnfs_server
    config = write_config(tmp_path / "dnfs.toml", base, tmp_path / "cache")
    src = tmp_path / "src"
    src.mkdir()
    (src / "new.mt").write_text("hello", encoding="utf-8")

    plan = json_ok(run_script("dnfs_push.py", "--dnfs-config", config, "--pid", api.target, "--src", src))
    assert plan["dry_run"] is True and plan["changed"] == 1
    assert plan["summary"]["add"] == 1
    assert not any(node["title"] == "new.mt" for node in api.nodes.values())

    denied = run_script("dnfs_push.py", "--dnfs-config", config, "--pid", api.target,
                        "--src", src, "--apply", expect=1)
    assert "writing needs" in json_err(denied)["error"]
    assert not any(node["title"] == "new.mt" for node in api.nodes.values())

    write_config(config, base, tmp_path / "cache", username="operator")
    applied = json_ok(run_script("dnfs_push.py", "--dnfs-config", config, "--pid", api.target,
                                 "--src", src, "--apply", env={"MYBOT_DNFS_PASSWORD": "secret"}))
    assert applied["dry_run"] is False and applied["changed"] == 1
    created = next(node for node in api.nodes.values() if node["title"] == "new.mt")
    assert json.loads(created["content"]) == {"_sp": "code", "code": "hello"}
    assert any(path == "/add_note" and headers.get("target-url") == TARGET
               and headers.get("authorization") == "Bearer tok-1"
               for path, headers, _data in api.requests)

    deleted = json_ok(run_script("dnfs_push.py", "--dnfs-config", config, "--pid", api.target,
                                 "--src", src, "--delete-missing", "--apply",
                                 env={"MYBOT_DNFS_PASSWORD": "secret"}))
    assert any(item["action"] == "delete" and item["node_id"] == api.old for item in deleted["actions"])
    assert "old.mt" not in {node["title"] for node in api.nodes.values()}


def test_prompts_script_reads_composes_and_never_writes(dnfs_server, tmp_path):
    base, api = dnfs_server
    config = write_config(tmp_path / "dnfs.toml", base, tmp_path / "cache")

    listed = json_ok(run_script("dnfs_prompts.py", "--dnfs-config", config, "--robot", "demo", "--list"))
    assert listed["node_ids"] == [api.prompts]
    assert [(layer["id"], layer["file"]) for layer in listed["layers"]] == [("10", "010_core.md")]

    layer = json_ok(run_script("dnfs_prompts.py", "--dnfs-config", config, "--robot", "demo", "--read", "10"))
    assert layer["layer"]["content"] == "CORE LAYER"

    composed = json_ok(run_script("dnfs_prompts.py", "--dnfs-config", config, "--robot", "demo", "--compose"))
    assert "CORE LAYER" in composed["text"]
    assert composed["sections"] == ["10"]

    direct = json_ok(run_script("dnfs_prompts.py", "--dnfs-config", config,
                                "--node", "prompts", "--root", api.root, "--compose"))
    assert "CORE LAYER" in direct["text"]

    pulled = json_ok(run_script("dnfs_prompts.py", "--dnfs-config", config, "--robot", "demo", "--pull"))
    assert Path(pulled["cached"]).is_file()
    from pymybot.prompt_dnfs import DnfsPromptLibrary
    from pymybot.source import load_dnfs_config
    library = DnfsPromptLibrary("prompts", config=load_dnfs_config(config), root="mybot")
    assert library.read("10")["content"] == "CORE LAYER"

    assert api.requests
    assert all(path not in {"/add_note", "/update_note", "/delete_note"}
               for path, _headers, _data in api.requests)

    denied = run_script("dnfs_prompts.py", "--dnfs-config", config, "--robot", "demo", "--read", "99", expect=1)
    assert "known prompt layer" in json_err(denied)["error"]
