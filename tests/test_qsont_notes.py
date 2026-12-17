"""Tests for the qsont.me tree-notes client against an in-process fake server.

The fake implements the documented ``ca`` auth + ``dnfs2`` notes subset on a
loopback ephemeral port, including the ``Target-Url`` requirement for writes,
so the client and its two-way file mirror run without any external network.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "pymybot-dnfs" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from _dnfs_client import (  # noqa: E402
    QsontApiError,
    QsontAuthError,
    QsontNotesClient,
    QsontNotesError,
)

USER, PASSWORD = "owner@example.com", "P@ssw0rd"
TARGET = "http://127.0.0.1:8006"


def code_node(code):
    return json.dumps({"_sp": "code", "code": code}, ensure_ascii=False)


class FakeNotesApi:
    """In-memory ca auth + dnfs2 notes tree."""

    def __init__(self):
        self.lock = threading.Lock()
        self.token = "tok-1"
        self.next_id = 1
        self.nodes: dict[int, dict] = {}
        self.requests: list[tuple[str, str, dict]] = []
        self.last_write: dict | None = None
        self.responder = None
        # mybot(1) -> basic(2)[a.lua(4), b.py(5)], spider(3)[jump.mt(6)]
        self._add(1, 0, "mybot", "# mybot\n")
        self._add(2, 1, "basic", "# basic\n")
        self._add(3, 1, "spider", "# spider\n")
        self._add(4, 2, "a.lua", code_node("old-a"))
        self._add(5, 2, "b.py", code_node("line-b\n"))
        self._add(6, 3, "jump.mt", code_node("old-jump"))

    def _add(self, node_id, pid, title, content, *, owner=USER, is_public=1, everyone_editable=0):
        self.nodes[node_id] = {
            "id": node_id, "pid": pid, "title": title, "content": content,
            "owner": owner, "is_public": is_public, "everyone_editable": everyone_editable,
            "views": 0, "created_at": None, "updated_at": "2026-12-05 10:00:00",
        }
        self.next_id = max(self.next_id, node_id + 1)

    def add_node(self, pid, title, content):
        node_id = self.next_id
        self._add(node_id, pid, title, content)
        return node_id

    def _children(self, pid):
        return [n for n in self.nodes.values() if n["pid"] == pid]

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
            "id": node["id"], "pid": node["pid"], "owner": node["owner"],
            "title": node["title"], "created_at": node["created_at"],
            "updated_at": node["updated_at"], "views": node["views"],
            "is_public": node["is_public"], "everyone_editable": node["everyone_editable"],
            "can_operate": True, "child_count": len(self._children(node["id"])),
            "sp_type": self._sp_type(node["content"]),
        }

    def _require_write(self, headers):
        if headers.get("authorization") != f"Bearer {self.token}":
            return 401, {"error": "unauthorized"}
        if headers.get("target-url") != TARGET:
            return 400, {"error": "missing Target-Url"}
        return None

    def handle(self, method, path, headers, body):
        with self.lock:
            self.requests.append((method, path, {
                "authorization": headers.get("authorization"),
                "target-url": headers.get("target-url"),
                "cookie": headers.get("cookie"),
            }))
            if self.responder is not None:
                forced = self.responder(method, path, headers, body)
                if forced is not None:
                    return forced
            data = json.loads(body) if body else {}

            if method == "GET" and path == "/captcha/image":
                return 200, b"\x89PNG-fake", {"X-Captcha-Token": "cap-1", "Content-Type": "image/png"}
            if method == "POST" and path == "/login":
                if data.get("password") == PASSWORD:
                    return 200, {"success": True, "data": {"token": self.token}}, {"Set-Cookie": "q4_token=cook-1; Path=/; HttpOnly"}
                return 401, {"success": False, "code": 1001, "message": "bad credentials"}
            if method == "POST" and path == "/whoami":
                if headers.get("authorization") == f"Bearer {self.token}":
                    return 200, {"login": True, "user": USER, "is_admin": False}
                return 200, {"login": False}
            if method == "POST" and path == "/refresh_token":
                if headers.get("authorization") != f"Bearer {self.token}":
                    return 401, {"error": "unauthorized"}
                self.token = "tok-2"
                return 200, {"success": True, "data": {"token": self.token}}
            if method == "POST" and path == "/logout":
                return 200, {"success": True}
            if method == "POST" and path == "/get_notes":
                pid = data.get("pid", 0)
                children = sorted(self._children(pid), key=lambda n: n["id"])
                items = [self._meta(n) for n in children]
                if "page" in data or "page_size" in data:
                    page = int(data.get("page", 1))
                    size = int(data.get("page_size", 10))
                    start = (page - 1) * size
                    total = len(items)
                    return 200, {"items": items[start:start + size], "total": total,
                                 "page": page, "page_size": size,
                                 "total_pages": max(1, (total + size - 1) // size)}
                return 200, items
            if method == "POST" and path == "/get_note_content":
                node = self.nodes.get(data.get("id"))
                if node is None:
                    return 404, {"error": "not found"}
                return 200, {"id": node["id"], "content": node["content"]}
            if method == "POST" and path == "/add_note":
                refused = self._require_write(headers)
                if refused:
                    return refused
                pid = data["pid"]
                if pid != 0 and pid not in self.nodes:
                    return 400, {"error": "parent not found"}
                self.last_write = data
                self.add_node(pid, data["title"], data["content"])
                return 200, {"success": True}
            if method == "POST" and path == "/update_note":
                refused = self._require_write(headers)
                if refused:
                    return refused
                node = self.nodes.get(data.get("id"))
                if node is None:
                    return 404, {"error": "not found"}
                self.last_write = data
                node["title"] = data.get("title", node["title"])
                node["content"] = data.get("content", node["content"])
                node["pid"] = data.get("pid", node["pid"])
                if "is_public" in data:
                    node["is_public"] = data["is_public"]
                if "everyone_editable" in data:
                    node["everyone_editable"] = data["everyone_editable"]
                return 200, {"success": True}
            if method == "POST" and path == "/delete_note":
                refused = self._require_write(headers)
                if refused:
                    return refused
                node = self.nodes.get(data.get("id"))
                if node is None:
                    return 404, {"error": "not found"}
                if self._children(node["id"]):
                    return 400, {"error": "this node has a child"}
                del self.nodes[node["id"]]
                return 200, {"success": True}
            return 404, {"error": "not found"}


@pytest.fixture
def notes_server():
    api = FakeNotesApi()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _dispatch(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8") if length else ""
            parts = urlsplit(self.path)
            headers = {key.lower(): value for key, value in self.headers.items()}
            result = api.handle(self.command.upper(), parts.path, headers, body)
            status, payload = result[0], result[1]
            extra = result[2] if len(result) > 2 else None
            if isinstance(payload, bytes):
                raw = payload
            else:
                raw = json.dumps(payload).encode("utf-8")
                extra = dict(extra or {})
                extra.setdefault("Content-Type", "application/json")
            self.send_response(status)
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_PUT = do_DELETE = lambda self: self._dispatch()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", api
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def client_for(base):
    return QsontNotesClient(base, target_url=TARGET, timeout=10)


def test_login_whoami_captcha(notes_server):
    base, _ = notes_server
    client = client_for(base)
    captcha = client.get_captcha()
    assert captcha["token"] == "cap-1" and captcha["image"].startswith(b"\x89PNG")
    token = client.login(USER, PASSWORD)
    assert token == "tok-1" and client.token == "tok-1"
    assert client.cookie == "cook-1"  # captured from Set-Cookie
    assert client.whoami()["login"] is True


def test_raw_responses_obey_the_size_ceiling(notes_server, monkeypatch):
    """get_captcha() uses raw=True; that branch must not skip the bounded read."""
    base, _ = notes_server
    monkeypatch.setattr("_dnfs_client.MAX_RESPONSE_BYTES", 4)
    with pytest.raises(QsontNotesError, match="size ceiling"):
        client_for(base).get_captcha()


def test_login_bad_password_raises(notes_server):
    base, _ = notes_server
    with pytest.raises(QsontAuthError, match="bad credentials"):
        client_for(base).login(USER, "wrong")


def test_get_notes_list_and_paginated(notes_server):
    base, _ = notes_server
    client = client_for(base)
    listing = client.get_notes(1)
    assert isinstance(listing, list)
    assert {n["title"] for n in listing} == {"basic", "spider"}
    page = client.get_notes(2, page=1, page_size=1)
    assert page["total"] == 2 and page["total_pages"] == 2 and len(page["items"]) == 1


def test_get_code_reads_envelope(notes_server):
    base, _ = notes_server
    client = client_for(base)
    assert client.get_note_content(4) == code_node("old-a")
    assert client.get_code(4) == "old-a"
    with pytest.raises(QsontNotesError, match="not a code node"):
        client.get_code(1)  # group node holds plain Markdown


def test_iter_children_pages_through_all(notes_server):
    base, _ = notes_server
    client = client_for(base)
    titles = [n["title"] for n in client.iter_children(2, page_size=1)]
    assert titles == ["a.lua", "b.py"]


def test_write_requires_login_and_target(notes_server):
    base, api = notes_server
    with pytest.raises(QsontAuthError):
        client_for(base).add_note(1, "x.lua", code_node("x"))
    client = client_for(base)
    client.login(USER, PASSWORD)
    client.add_note(1, "x.lua", code_node("x"))
    write = next(r for r in api.requests if r[1] == "/add_note")
    assert write[2]["target-url"] == TARGET and write[2]["authorization"] == "Bearer tok-1"


def test_add_update_delete_roundtrip(notes_server):
    base, api = notes_server
    client = client_for(base)
    client.login(USER, PASSWORD)
    client.add_note(2, "c.lua", code_node("c"))
    created = next(n for n in api.nodes.values() if n["title"] == "c.lua")
    client.update_code(created["id"], 2, "c.lua", "c2")
    assert api.nodes[created["id"]]["content"] == code_node("c2")
    assert client.get_code(created["id"]) == "c2"
    # a node with children refuses deletion
    with pytest.raises(QsontApiError, match="has a child"):
        client.delete_note(2)
    client.delete_note(created["id"])
    assert created["id"] not in api.nodes


def test_update_only_sends_permissions_when_given(notes_server):
    base, api = notes_server
    client = client_for(base)
    client.login(USER, PASSWORD)
    client.update_note(4, 2, "a.lua", code_node("a2"))
    assert "is_public" not in api.last_write and "everyone_editable" not in api.last_write
    client.update_note(4, 2, "a.lua", code_node("a2"), is_public=False)
    assert api.last_write["is_public"] == 0


def test_pull_tree_mirrors_files_and_dirs(notes_server, tmp_path):
    base, _ = notes_server
    client = client_for(base)
    actions = client.pull_tree(1, tmp_path / "out")
    root = tmp_path / "out"
    assert (root / "basic" / "a.lua").read_text(encoding="utf-8") == "old-a"
    assert (root / "basic" / "b.py").read_text(encoding="utf-8") == "line-b\n"
    assert (root / "spider" / "jump.mt").read_text(encoding="utf-8") == "old-jump"
    assert any(a["action"] == "mkdir" for a in actions)
    assert sum(a["action"] == "write" for a in actions) == 3


def test_pull_tree_rejects_unsafe_title(notes_server, tmp_path):
    base, api = notes_server
    api.add_node(1, "../evil", code_node("x"))
    with pytest.raises(QsontNotesError, match="unsafe node title"):
        client_for(base).pull_tree(1, tmp_path / "out")


def test_plan_push_dry_run_does_not_mutate(notes_server, tmp_path):
    base, api = notes_server
    src = tmp_path / "src"
    (src / "basic").mkdir(parents=True)
    (src / "spider").mkdir()
    (src / "basic" / "a.lua").write_text("new-a", encoding="utf-8")   # differs -> update
    (src / "basic" / "b.py").write_text("line-b\n", encoding="utf-8")  # same -> noop
    (src / "basic" / "c.lua").write_text("c", encoding="utf-8")        # new -> add
    (src / "spider" / "jump.mt").write_text("old-jump", encoding="utf-8")
    before = len(api.nodes)
    plan = client_for(base).plan_push(1, src)
    after = len(api.nodes)
    kinds = {(a["action"], a["path"].split("src")[-1].replace("\\", "/")) for a in plan}
    assert ("update", "/basic/a.lua") in kinds
    assert ("noop", "/basic/b.py") in kinds
    assert ("add", "/basic/c.lua") in kinds
    assert before == after  # dry run left the tree untouched


def test_push_tree_creates_and_updates(notes_server, tmp_path):
    base, api = notes_server
    src = tmp_path / "src"
    (src / "basic").mkdir(parents=True)
    (src / "basic" / "a.lua").write_text("new-a", encoding="utf-8")
    (src / "basic" / "c.lua").write_text("c", encoding="utf-8")
    client = client_for(base)
    client.login(USER, PASSWORD)
    client.push_tree(1, src)
    titles = {n["title"]: n for n in api.nodes.values()}
    assert titles["a.lua"]["content"] == code_node("new-a")
    assert titles["c.lua"]["content"] == code_node("c")


def test_push_delete_missing(notes_server, tmp_path):
    base, api = notes_server
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.lua").write_text("old-a", encoding="utf-8")  # b.py omitted
    client = client_for(base)
    client.login(USER, PASSWORD)
    plan = client.push_tree(2, src, delete_missing=True)
    assert any(a["action"] == "delete" for a in plan)
    assert not any(n["title"] == "b.py" for n in api.nodes.values())


def test_redirect_is_not_followed(notes_server):
    base, api = notes_server
    api.responder = lambda method, path, headers, body: (
        (307, {"error": "redirect"}, {"Location": "http://evil.example/"})
        if path == "/get_notes" else None)
    with pytest.raises(QsontApiError) as excinfo:
        client_for(base).get_notes(1)
    assert excinfo.value.status == 307
