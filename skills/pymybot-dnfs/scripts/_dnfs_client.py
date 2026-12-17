"""Client for the qsont.me tree-notes service (``ca`` auth + ``dnfs2`` notes).

The site exposes two HTTP API families, both reached at the same origin
(``https://qsont.me`` by default):

* ``ca`` authentication -- ``/login``, ``/whoami``, ``/refresh_token``,
  ``/logout`` and account/captcha helpers. Successful calls answer
  ``{"success": true, "data": {...}}``; failures answer
  ``{"success": false, "code": ..., "message": ...}``.
* ``dnfs2`` notes -- a tree of nodes keyed by integer ``id`` and parent ``pid``
  (``pid == 0`` is the virtual root). ``/get_notes`` and ``/get_note_content``
  are public reads (a token only adds the caller's private nodes and the
  ``can_operate`` flag); ``/add_note``, ``/update_note`` and ``/delete_note``
  are protected writes that additionally require a ``Target-Url`` request
  header and pass content through AI moderation.

This module wraps both families and adds a two-way file mirror:

* :meth:`QsontNotesClient.pull_tree` walks a remote subtree and writes it to a
  local directory (a node with children becomes a directory, a leaf becomes a
  file named by its title).
* :meth:`QsontNotesClient.plan_push` / :meth:`QsontNotesClient.push_tree`
  diff a local directory against the remote subtree and add/update/delete nodes
  to match it. ``plan_push`` is a dry run and never mutates the server.

Safety notes, matching the rest of the project:

* Remote content is untrusted data. Node titles are validated as single safe
  path components before they are ever used as file names, so a hostile
  ``title`` such as ``../x`` cannot escape the destination directory.
* The default URL opener bypasses any system proxy (``ProxyHandler({})``) and
  refuses to follow redirects, so a 3xx surfaces as an error instead of being
  silently replayed against another host -- the same posture as the HAL HTTP
  bus. Callers may inject a custom opener when they need different transport.
* Only the standard library is used; there is no new dependency.

Only ``sp_type == "code"`` special nodes hold the migrated action scripts
(``*.mt``), structures (``*.sql``) and drivers (``*.lua`` / ``*.py``); their
``content`` is a ``{"_sp": "code", "code": "..."}`` envelope. The mirror
understands ``code``, ``js``, ``style``, ``theme`` and ``file`` envelopes and
falls back to writing raw text for plain Markdown notes.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Iterator
import urllib.error
import urllib.request


DEFAULT_BASE_URL = "https://qsont.me"
# Protected writes must route through the signed chain that injects identity;
# the value below is the documented Target-Url the gateway expects.
DEFAULT_TARGET_URL = "http://127.0.0.1:8006"

# The documented request body ceiling is 10MB; responses may carry base64 file
# payloads (~2.6MB decoded), so allow a generous but bounded read ceiling.
MAX_REQUEST_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 32 * 1024 * 1024

# Characters that are illegal in a path component on at least one supported OS.
_ILLEGAL_NAME = set('<>:"/\\|?*')
_SP_PREFIX = '{"_sp"'


class QsontNotesError(Exception):
    """Base class for every qsont notes client failure."""


class QsontAuthError(QsontNotesError):
    """Authentication required, rejected, or an expired/invalid token (401)."""


class QsontApiError(QsontNotesError):
    """A non-2xx response from the notes/auth API, with status and payload kept."""

    def __init__(self, status: int, message: str, *, payload=None, code=None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message
        self.payload = payload
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """3xx must surface as a status; never follow to another host silently."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _safe_name(title: str) -> str:
    """Validate a node title as one portable path component."""
    if not isinstance(title, str):
        raise QsontNotesError("node title is not a string")
    name = title.strip()
    if not name:
        raise QsontNotesError("node title is empty; cannot map it to a file name")
    if name in (".", ".."):
        raise QsontNotesError(f"unsafe node title {title!r}: refuses to write")
    if any(ch in _ILLEGAL_NAME or ord(ch) < 0x20 for ch in name):
        raise QsontNotesError(f"unsafe node title {title!r}: illegal path character")
    # A trailing dot or space is stripped by Windows and would break the mirror.
    if name != name.rstrip(". "):
        raise QsontNotesError(f"unsafe node title {title!r}: trailing dot or space")
    return name


_UNSET = object()


class QsontNotesClient:
    """Talk to the qsont.me tree-notes API and mirror it to/from a directory."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL, *, target_url: str = DEFAULT_TARGET_URL,
                 timeout: float = 30.0, opener=None):
        if not isinstance(base_url, str) or not base_url:
            raise QsontNotesError("base_url must be a non-empty string")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise QsontNotesError("timeout must be a positive number")
        self.base_url = base_url.rstrip("/")
        self.target_url = target_url
        self.timeout = float(timeout)
        self._opener = opener if opener is not None else _default_opener()
        self.token: str | None = None
        self.cookie: str | None = None

    # ------------------------------------------------------------------ transport
    def _absorb_cookies(self, headers) -> None:
        if headers is None:
            return
        try:
            values = headers.get_all("Set-Cookie") or []
        except AttributeError:
            values = []
        for value in values:
            pair = value.split(";", 1)[0].strip()
            if pair.startswith("q4_token="):
                self.cookie = pair[len("q4_token="):].strip() or None

    def _request(self, path: str, payload=None, *, method: str = "POST", auth: bool = False,
                 target: bool = False, raw: bool = False):
        """Run one request. Returns parsed JSON (or ``(bytes, headers)`` when ``raw``)."""
        url = self.base_url + path
        data = None
        if payload is not None:
            try:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise QsontNotesError(f"cannot encode request body: {exc}") from None
            if len(data) > MAX_REQUEST_BYTES:
                raise QsontNotesError("request body exceeds the 10MB limit")
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json; charset=utf-8")
        if auth:
            if not self.token:
                raise QsontAuthError("not logged in: call login() first")
            request.add_header("Authorization", f"Bearer {self.token}")
        if target:
            request.add_header("Target-Url", self.target_url)
        if self.cookie:
            request.add_header("Cookie", f"q4_token={self.cookie}")
        try:
            response = self._opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            # 4xx/5xx (and 3xx, since redirects are refused) are real responses.
            with error:
                self._absorb_cookies(error.headers)
                body = error.read(MAX_RESPONSE_BYTES + 1)
            self._handle_error(error.code, body)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise QsontNotesError(
                f"request to {url} failed: {getattr(error, 'reason', error)}") from error
        with response:
            self._absorb_cookies(response.headers)
            body = response.read(MAX_RESPONSE_BYTES + 1)
            # The ceiling applies to raw reads too (for example captcha images);
            # returning a silently truncated body would hide the failure.
            if len(body) > MAX_RESPONSE_BYTES:
                raise QsontNotesError("response exceeds the size ceiling")
            if raw:
                headers = {key.lower(): value for key, value in response.headers.items()}
                return body, headers
        return self._parse_json(body)

    def _handle_error(self, status: int, body: bytes):
        text = body.decode("utf-8", "replace") if body else ""
        payload = message = code = None
        try:
            document = json.loads(text) if text else None
        except ValueError:
            document = None
        if isinstance(document, dict):
            payload = document
            message = document.get("message") or document.get("error") or text or f"HTTP {status}"
            code = document.get("code")
        elif text:
            message = text
        else:
            message = f"HTTP {status}"
        if status == 401:
            raise QsontAuthError(message)
        raise QsontApiError(status, message, payload=payload, code=code)

    @staticmethod
    def _parse_json(body: bytes):
        if not body:
            return None
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise QsontNotesError(f"response is not valid JSON: {exc}") from None

    # ------------------------------------------------------------------ auth (ca)
    def get_captcha(self) -> dict:
        """Fetch an image captcha. Returns ``{"image": <png bytes>, "token": <hex>}``."""
        body, headers = self._request("/captcha/image", None, method="GET", raw=True)
        return {"image": body, "token": headers.get("x-captcha-token")}

    def login(self, username: str, password: str, *,
              captcha_token: str | None = None, captcha_answer: str | None = None) -> str:
        """Log in and store the bearer token (and any ``q4_token`` cookie)."""
        payload = {"username": username, "password": password}
        if captcha_token is not None and captcha_answer is not None:
            payload["captcha_token"] = captcha_token
            payload["captcha_answer"] = captcha_answer
        document = self._request("/login", payload)
        if not isinstance(document, dict) or not document.get("success"):
            message = document.get("message") if isinstance(document, dict) else None
            raise QsontAuthError(message or "login failed")
        data = document.get("data") or {}
        token = data.get("token")
        if not token:
            raise QsontAuthError("login response did not include a token")
        self.token = token
        return token

    def whoami(self) -> dict:
        """Return the current identity (``{"login": false}`` when anonymous)."""
        return self._request("/whoami", {}, auth=self.token is not None)

    def refresh_token(self) -> str:
        """Exchange a still-valid token for a fresh one and store it."""
        document = self._request("/refresh_token", {}, auth=True)
        token = None
        if isinstance(document, dict):
            data = document.get("data") or {}
            token = (data.get("token") if isinstance(data, dict) else None) or document.get("token")
        if not token:
            raise QsontAuthError("refresh did not return a token; log in again")
        self.token = token
        return token

    def logout(self) -> None:
        """Revoke the current token and clear local session state."""
        try:
            if self.token:
                self._request("/logout", {}, auth=True)
        finally:
            self.token = None
            self.cookie = None

    # ------------------------------------------------------------------ notes (dnfs2)
    def get_notes(self, pid: int = 0, *, noread: bool = False,
                  page: int | None = None, page_size: int | None = None):
        """List child metadata. Returns a bare list, or a page dict when paginated."""
        if isinstance(pid, bool) or not isinstance(pid, int) or pid < 0:
            raise QsontNotesError("pid must be a non-negative integer")
        payload: dict = {"pid": pid}
        if noread:
            payload["noread"] = True
        if page is not None:
            payload["page"] = int(page)
        if page_size is not None:
            payload["page_size"] = int(page_size)
        return self._request("/get_notes", payload, auth=self.token is not None)

    def get_note_content(self, node_id: int) -> str:
        """Return one node's raw ``content`` string."""
        document = self._request("/get_note_content", {"id": int(node_id)},
                                 auth=self.token is not None)
        if not isinstance(document, dict) or "content" not in document:
            raise QsontNotesError(f"node {node_id} response has no content")
        return document["content"]

    def add_note(self, pid: int, title: str, content: str, *,
                 is_public: bool | None = None, everyone_editable: bool | None = None) -> dict:
        """Create a child node under ``pid``. Requires a logged-in owner/admin."""
        payload = {"pid": int(pid), "title": title, "content": content}
        if is_public is not None:
            payload["is_public"] = int(bool(is_public))
        if everyone_editable is not None:
            payload["everyone_editable"] = int(bool(everyone_editable))
        return self._write("/add_note", payload)

    def update_note(self, node_id: int, pid: int, title: str, content: str, *,
                    is_public=_UNSET, everyone_editable=_UNSET) -> dict:
        """Update a node. Permission flags change only when passed explicitly."""
        payload = {"id": int(node_id), "pid": int(pid), "title": title, "content": content}
        if is_public is not _UNSET:
            payload["is_public"] = int(bool(is_public))
        if everyone_editable is not _UNSET:
            payload["everyone_editable"] = int(bool(everyone_editable))
        return self._write("/update_note", payload)

    def delete_note(self, node_id: int) -> dict:
        """Delete a childless node. Requires a logged-in owner/admin."""
        return self._write("/delete_note", {"id": int(node_id)})

    def _write(self, path: str, payload: dict) -> dict:
        document = self._request(path, payload, auth=True, target=True)
        if isinstance(document, dict) and document.get("success") is False:
            raise QsontApiError(200, document.get("message") or document.get("error") or "write rejected",
                                payload=document, code=document.get("code"))
        return document

    # ------------------------------------------------------------------ code helpers
    @staticmethod
    def decode_payload(content: str):
        """Split ``content`` into ``(sp_type, payload)``.

        Plain Markdown returns ``(None, content)``; a ``{"_sp": ...}`` envelope
        returns ``(type, dict)``. Malformed envelopes raise :class:`QsontNotesError`.
        """
        if not isinstance(content, str):
            raise QsontNotesError("content is not a string")
        if not content.lstrip().startswith(_SP_PREFIX):
            return None, content
        try:
            document = json.loads(content)
        except ValueError as exc:
            raise QsontNotesError(f"special node content is not valid JSON: {exc}") from None
        if not isinstance(document, dict) or "_sp" not in document:
            raise QsontNotesError("special node content is missing the _sp type")
        return document["_sp"], document

    @staticmethod
    def encode_code(code: str) -> str:
        """Wrap source text in the ``{"_sp": "code"}`` envelope the site stores."""
        if not isinstance(code, str):
            raise QsontNotesError("code must be a string")
        return json.dumps({"_sp": "code", "code": code}, ensure_ascii=False)

    def get_code(self, node_id: int) -> str:
        """Return the ``code`` field of a ``sp_type == "code"`` node."""
        sp_type, payload = self.decode_payload(self.get_note_content(node_id))
        if sp_type != "code" or not isinstance(payload, dict) or not isinstance(payload.get("code"), str):
            raise QsontNotesError(f"node {node_id} is not a code node (sp_type={sp_type!r})")
        return payload["code"]

    def add_code(self, pid: int, title: str, code: str, **kwargs) -> dict:
        return self.add_note(pid, title, self.encode_code(code), **kwargs)

    def update_code(self, node_id: int, pid: int, title: str, code: str, **kwargs) -> dict:
        return self.update_note(node_id, pid, title, self.encode_code(code), **kwargs)

    # ------------------------------------------------------------------ tree traversal
    def iter_children(self, pid: int = 0, *, page_size: int = 100) -> Iterator[dict]:
        """Yield every child of ``pid``, transparently paging through results."""
        page = 1
        while True:
            document = self.get_notes(pid, noread=True, page=page, page_size=page_size)
            if isinstance(document, list):  # server ignored pagination
                yield from document
                return
            if not isinstance(document, dict):
                raise QsontNotesError("get_notes returned an unexpected shape")
            for item in document.get("items", []):
                yield item
            total_pages = int(document.get("total_pages") or 1)
            if page >= total_pages:
                return
            page += 1

    def walk(self, pid: int = 0, depth: int = 0) -> Iterator[tuple[dict, int]]:
        """Depth-first yield ``(node, depth)`` for the subtree under ``pid``."""
        for node in self.iter_children(pid):
            yield node, depth
            if int(node.get("child_count") or 0) > 0:
                yield from self.walk(int(node["id"]), depth + 1)

    # ------------------------------------------------------------------ pull (remote -> local)
    def pull_tree(self, pid: int, dest, *, overwrite: bool = True) -> list[dict]:
        """Mirror the subtree under ``pid`` into directory ``dest``.

        A node with children becomes a directory named by its title; a leaf
        becomes a file named by its title. Returns a manifest of actions taken.
        """
        dest_dir = Path(dest).expanduser()
        actions: list[dict] = []
        self._pull_into(int(pid), dest_dir, overwrite, actions)
        return actions

    def _pull_into(self, pid: int, dest_dir: Path, overwrite: bool, actions: list[dict]) -> None:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for node in self.iter_children(pid):
            name = _safe_name(node.get("title") or "")
            if int(node.get("child_count") or 0) > 0:
                subdir = dest_dir / name
                actions.append({"action": "mkdir", "path": str(subdir), "node_id": node["id"]})
                self._pull_into(int(node["id"]), subdir, overwrite, actions)
                continue
            path = dest_dir / name
            if path.exists() and not overwrite:
                actions.append({"action": "skip", "path": str(path), "node_id": node["id"]})
                continue
            data = self._content_to_bytes(self.get_note_content(node["id"]), name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            actions.append({"action": "write", "path": str(path), "node_id": node["id"],
                            "bytes": len(data)})

    @classmethod
    def _content_to_bytes(cls, content: str, name: str) -> bytes:
        sp_type, payload = cls.decode_payload(content)
        if sp_type is None:
            return content.encode("utf-8")
        if sp_type in ("code", "js"):
            return str(payload.get("code", "")).encode("utf-8")
        if sp_type == "style":
            return str(payload.get("css", "")).encode("utf-8")
        if sp_type == "theme":
            return json.dumps(payload.get("vars", {}), ensure_ascii=False, indent=2).encode("utf-8")
        if sp_type == "file":
            try:
                return base64.b64decode(str(payload.get("data", "")), validate=True)
            except (ValueError, TypeError) as exc:
                raise QsontNotesError(f"file node {name!r} has invalid base64 data: {exc}") from None
        return content.encode("utf-8")

    # ------------------------------------------------------------------ push (local -> remote)
    def plan_push(self, pid: int, src, *, delete_missing: bool = False) -> list[dict]:
        """Dry run of :meth:`push_tree`; never mutates the server."""
        return self._push(int(pid), Path(src).expanduser(), delete_missing=delete_missing, dry_run=True)

    def push_tree(self, pid: int, src, *, delete_missing: bool = False) -> list[dict]:
        """Add/update (and optionally delete) remote nodes so they match ``src``.

        A local directory maps to a group node (created on demand); a local text
        file maps to a ``{"_sp": "code"}`` leaf node. Only UTF-8 text files are
        pushed. Returns the plan that was (or would be) executed.
        """
        return self._push(int(pid), Path(src).expanduser(), delete_missing=delete_missing, dry_run=False)

    def _push(self, pid: int, src: Path, *, delete_missing: bool, dry_run: bool) -> list[dict]:
        if not src.is_dir():
            raise QsontNotesError(f"push source {src} is not a directory")
        actions: list[dict] = []
        remote = {node.get("title"): node for node in self.iter_children(pid)}
        local_names = set()
        for entry in sorted(src.iterdir(), key=lambda item: item.name):
            name = entry.name
            local_names.add(name)
            node = remote.get(name)
            if entry.is_dir():
                if node is None:
                    actions.append({"action": "add-group", "path": str(entry)})
                    if not dry_run:
                        node = self._create_group(pid, name)
                elif int(node.get("child_count") or 0) == 0:
                    actions.append({"action": "conflict", "path": str(entry),
                                    "reason": "remote node is a file, not a group"})
                    continue
                if node is not None:
                    actions.extend(self._push(int(node["id"]), entry,
                                              delete_missing=delete_missing, dry_run=dry_run))
                continue
            # Leaf file -> code node.
            if node is not None and int(node.get("child_count") or 0) > 0:
                actions.append({"action": "conflict", "path": str(entry),
                                "reason": "remote node is a group, not a file"})
                continue
            try:
                text = entry.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                actions.append({"action": "skip", "path": str(entry),
                                "reason": f"unreadable as UTF-8: {exc}"})
                continue
            content = self.encode_code(text)
            if node is None:
                actions.append({"action": "add", "path": str(entry)})
                if not dry_run:
                    self.add_note(pid, name, content, is_public=1)
            elif self._payload_differs(self.get_note_content(node["id"]), content):
                actions.append({"action": "update", "path": str(entry), "node_id": node["id"]})
                if not dry_run:
                    self.update_note(int(node["id"]), pid, name, content)
            else:
                actions.append({"action": "noop", "path": str(entry), "node_id": node["id"]})
        if delete_missing:
            for title, node in remote.items():
                if title in local_names:
                    continue
                if int(node.get("child_count") or 0) > 0:
                    actions.append({"action": "skip-delete", "node_id": node["id"],
                                    "reason": "remote node has children"})
                    continue
                actions.append({"action": "delete", "node_id": node["id"]})
                if not dry_run:
                    self.delete_note(int(node["id"]))
        return actions

    def _create_group(self, pid: int, title: str) -> dict:
        # add_note returns only {"success": true}; re-query to learn the new id.
        self.add_note(pid, title, f"# {title}\n", is_public=1)
        for node in self.iter_children(pid):
            if node.get("title") == title:
                return node
        raise QsontNotesError(f"group {title!r} not found after creation")

    @classmethod
    def _payload_differs(cls, existing: str, desired: str) -> bool:
        try:
            sp_a, doc_a = cls.decode_payload(existing)
            sp_b, doc_b = cls.decode_payload(desired)
        except QsontNotesError:
            return existing != desired
        if sp_a != sp_b:
            return True
        if sp_a == "code" and isinstance(doc_a, dict) and isinstance(doc_b, dict):
            return doc_a.get("code") != doc_b.get("code")
        return existing != desired
