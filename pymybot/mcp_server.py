"""Standard MCP over stdio or Streamable HTTP; one configured robot per process.

The server is a thin protocol adapter over RobotExecutor, so it inherits the
same owner-thread serialization, bounded receipts and fault latching as agent
mode. It is read-only by default: execution tools answer ``not_executed``
unless ``--allow-execution`` was passed, and physical hardware still requires
the separate ``--allow-hardware`` switch. The config file, trusted .mt scripts
and Lua drivers are operator-owned inputs, not a sandbox.

For stdio, stdout is reserved for MCP JSON-RPC; fd 1 is redirected to stderr
while serving, so Lua or native output cannot corrupt the protocol stream.
HTTP mode serves the Streamable HTTP transport at ``/mcp`` and is unauthenticated:
bind it to loopback unless an authenticating proxy or trusted network protects it.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import ipaddress
import math
import os
import sys
import threading
import time
from urllib.parse import quote

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.stdio import stdio_server
try:
    from mcp.shared.exceptions import McpError
except ImportError:  # MCP SDK 2.x renamed the class.
    from mcp.shared.exceptions import MCPError as McpError

from . import __version__
from .agent_executor import EXECUTION_TOOLS, MAX_LIST, ExecutorRequest, RobotExecutor
from .mcp_output import protocol_output
from .security import MAX_BODY, dumps

MAX_LINE = MAX_BODY + 1024 * 1024
INSTRUCTIONS = (
    "Control only the operator-configured robot and trusted action scripts. "
    "Static queries do not activate hardware. Execution, reads, capture and teardown can have physical effects. "
    "An unknown outcome is not a rollback: do not retry it. Check get_status after cancellation or failure. "
    "Only the operator may change launch permissions or restart a faulted process. "
    "Reference resources describe SQL, MT and Lua; they do not grant execution permission."
)
RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "executed": {"type": "boolean"},
        "state": {"enum": ["completed", "not_executed", "unknown"]},
        "data": {"type": "object"},
        "error": {"type": "object"},
        "truncated": {"type": "boolean"},
        "output": {"type": "string"},
    },
    "required": ["ok", "executed", "state"],
    "additionalProperties": False,
}


def tool_definitions(timeout):
    ident = {"type": "string", "minLength": 1, "maxLength": 256}
    script = {"type": "string", "minLength": 1, "maxLength": 4096}
    seconds = {"type": "number", "exclusiveMinimum": 0, "maximum": timeout}
    entries = [
        ("get_status", "Read current state, the last receipt and any latched fault receipt.", {}, []),
        ("list_hardware", "List declared hardware without activating drivers.", {}, []),
        ("list_action_scripts", "List relative .mt paths inside the trusted scripts directory, with each script's leading '#' comment block as a description. Files whose name starts with '_' are Include/Merge/Replay fragments and are omitted.", {}, []),
        ("read_action_script", "Read one trusted .mt script without executing it.",
         {"script": script}, ["script"]),
        ("query_sql", "Read structure tables using SHOW TABLES or SELECT *; no mutations.",
         {"sql": {"type": "string", "maxLength": MAX_BODY}}, ["sql"]),
        ("run_action_script", "Execute an existing trusted MT script. Never retry an unknown outcome.",
         {"script": script, "vars": {"type": "object", "maxProperties": MAX_LIST,
          "additionalProperties": {"type": "string", "maxLength": 65536}}, "timeout": seconds}, ["script"]),
        ("read_variables", "Read allowlisted variables. Activation and reads may write to devices.",
         {"names": {"type": "array", "items": ident, "minItems": 1, "maxItems": MAX_LIST,
                    "uniqueItems": True}, "timeout": seconds}, ["names"]),
        ("capture_image", "Capture an allowlisted Camera and return MCP image content. May activate hardware.",
         {"name": ident, "timeout": seconds}, ["name"]),
        ("deactivate", "Release an idle robot; not an emergency stop and never clears a fault.", {}, []),
    ]
    return [types.Tool(
        name=name, description=description,
        inputSchema={"type": "object", "properties": properties,
                     "required": required, "additionalProperties": False},
        outputSchema=RESULT_SCHEMA,
        annotations=types.ToolAnnotations(
            readOnlyHint=name not in EXECUTION_TOOLS and name != "deactivate",
            destructiveHint=name in EXECUTION_TOOLS,
            idempotentHint=name not in EXECUTION_TOOLS,
            openWorldHint=name in EXECUTION_TOOLS),
    ) for name, description, properties, required in entries]


def _not_executed(message):
    return {"ok": False, "executed": False, "state": "not_executed",
            "error": {"type": "PermissionError", "message": message}}


def tool_result(receipt):
    receipt = dict(receipt)
    images = list(receipt.pop("images", ()))
    image = receipt.pop("image", None)
    if image is not None:
        images.append(image)
    content = [types.TextContent(type="text", text=dumps(receipt))]
    content.extend(types.ImageContent(type="image", mimeType=image["media_type"],
                                      data=base64.b64encode(image["data"]).decode("ascii"))
                   for image in images)
    return types.CallToolResult(content=content, structuredContent=receipt, isError=not receipt["ok"])


def create_server(executor, *, timeout=180, allow_execution=False):
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or not 0 < timeout <= 3600):
        raise ValueError("Timeout must be finite, positive and at most 3600 seconds")
    if type(allow_execution) is not bool:
        raise ValueError("allow_execution must be a boolean")
    tools = tool_definitions(timeout)
    definitions = {tool.name: tool for tool in tools}
    resource_map = {}
    owner = asyncio.Lock()

    async def request(name, arguments, seconds):
        # Queue here so a cancelled waiter never submits work to the robot
        # thread. Keep the original deadline, including time spent in line.
        pending = ExecutorRequest()
        async with owner:
            await anyio.lowlevel.checkpoint_if_cancelled()
            if name == "deactivate":
                operation = executor.deactivate()
            else:
                operation = executor.call(name, arguments, timeout=seconds, request=pending)
            # AnyIO repeatedly delivers cancellation at each await. Isolate
            # the owner's wait, signal exactly this request, then join it.
            task = asyncio.create_task(operation)
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                pending.cancel()
                with anyio.CancelScope(shield=True):
                    await task
                raise

    async def list_tools():
        return tools

    async def call_tool(name, arguments):
        if name not in definitions:
            return tool_result(_not_executed("Unknown tool"))
        arguments = dict(arguments)
        seconds = arguments.pop("timeout", timeout)
        if name == "get_status":
            status = executor.status()
            state = "faulted" if status["faulted"] else ("active" if status["active"] else "loaded")
            receipt = {"ok": True, "executed": False, "state": "completed",
                       "data": {**status, "state": state}}
        elif name in EXECUTION_TOOLS and not allow_execution:
            receipt = _not_executed(
                "Execution is disabled; the operator must restart with --allow-execution")
        else:
            receipt = await request(name, arguments, seconds)
        # The SDK must observe cancellation instead of replying a second time.
        await anyio.lowlevel.checkpoint()
        return tool_result(receipt)

    async def resource_data(name, arguments):
        result = await request(name, arguments, timeout)
        await anyio.lowlevel.checkpoint()
        if not result["ok"] or result.get("truncated"):
            raise _resource_error("Resource unavailable, busy or exceeds the output limit")
        return result["data"]

    async def list_resources():
        entries, mapping = [], {}
        index = await resource_data("list_action_scripts", {})
        for script in index["scripts"]:
            uri = "mybot://scripts/" + quote(script, safe="/")
            entries.append(types.Resource(uri=uri, name=script, mimeType="text/plain"))
            mapping[uri] = ("read_action_script", {"script": script})
        skills = await request("list_skills", {}, timeout)
        await anyio.lowlevel.checkpoint()
        if skills["ok"]:
            for skill in skills["data"]["skills"]:
                for reference in skill["files"]:
                    if len(entries) >= MAX_LIST:
                        raise _resource_error("Too many reference resources")
                    uri = ("mybot://skills/" + quote(skill["name"], safe="")
                           + "/" + quote(reference, safe="/"))
                    entries.append(types.Resource(uri=uri, name=f"{skill['name']}/{reference}",
                                                  description=skill["description"], mimeType="text/markdown"))
                    mapping[uri] = ("read_skill", {"name": skill["name"], "file": reference})
        resource_map.clear()
        resource_map.update(mapping)
        return entries

    async def read_resource(uri):
        if not resource_map:
            await list_resources()
        entry = resource_map.get(str(uri))
        if entry is None:
            raise _resource_error("Unknown resource")
        name, arguments = entry
        data = await resource_data(name, arguments)
        return [ReadResourceContents(content=data["content"],
                                     mime_type="text/markdown" if name == "read_skill" else "text/plain")]

    options = {"version": __version__, "instructions": INSTRUCTIONS}
    if hasattr(Server, "list_tools"):
        server = Server("pymybot", **options)
        server.list_tools()(list_tools)
        server.call_tool()(call_tool)
        server.list_resources()(list_resources)
        server.read_resource()(read_resource)
        return server

    # SDK 2.x uses typed callbacks and does not validate tool schemas for
    # low-level callbacks. Keep the same closed inputs as the 1.x decorator.
    from jsonschema import ValidationError, validate

    async def on_call_tool(ctx, params):
        arguments = params.arguments or {}
        tool = definitions.get(params.name)
        if tool is not None:
            try:
                validate(instance=arguments, schema=tool.input_schema)
            except ValidationError:
                return tool_result(_not_executed("Invalid tool arguments"))
        return await call_tool(params.name, arguments)

    async def on_list_tools(ctx, params):
        return types.ListToolsResult(tools=await list_tools())

    async def on_list_resources(ctx, params):
        return types.ListResourcesResult(resources=await list_resources())

    async def on_read_resource(ctx, params):
        contents = await read_resource(params.uri)
        return types.ReadResourceResult(contents=[
            types.TextResourceContents(uri=params.uri, text=item.content, mimeType=item.mime_type)
            for item in contents
        ])

    return Server("pymybot", **options, on_list_tools=on_list_tools, on_call_tool=on_call_tool,
                  on_list_resources=on_list_resources, on_read_resource=on_read_resource)


def _resource_error(message):
    return McpError(types.ErrorData(code=-32002, message=message))


class _Input:
    """Async line iterator over a raw descriptor; never holds a buffered lock."""

    def __init__(self, fd, on_disconnect):
        self.queue = asyncio.Queue()
        self.loop = asyncio.get_running_loop()
        self.on_disconnect = on_disconnect
        threading.Thread(target=self._read, args=(fd,), name="mcp-stdin", daemon=True).start()

    def _put(self, value):
        try:
            if value is None:
                # The SDK may be blocked handing off a response and no longer
                # pulling stdin. EOF still has to stop the owner and writer.
                self.loop.call_soon_threadsafe(self.on_disconnect)
            else:
                self.loop.call_soon_threadsafe(self.queue.put_nowait, value)
        except RuntimeError:
            pass  # The session exited while the reader was still blocked.

    def _read(self, fd):
        pending = b""
        discarding = False
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    if discarding:
                        self._put(ValueError("Message exceeds the line limit"))
                    elif pending:
                        self._emit(pending)
                    break
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    if discarding or len(line) > MAX_LINE:
                        self._put(ValueError("Message exceeds the line limit"))
                    elif line.strip():
                        self._emit(line)
                    discarding = False
                if len(pending) > MAX_LINE:
                    pending = b""
                    discarding = True
        except (OSError, ValueError) as exc:
            print(f"pymybot mcp: stdin: {exc}", file=sys.stderr)
        finally:
            self._put(None)

    def _emit(self, line):
        try:
            self._put(line.decode("utf-8"))
        except UnicodeDecodeError:
            self._put(ValueError("Message is not UTF-8"))

    def __aiter__(self):
        return self

    async def __anext__(self):
        while True:
            value = await self.queue.get()
            if not isinstance(value, ValueError):
                return value
            # A bad frame must not tear down the whole robot session.
            print(f"pymybot mcp: stdin: {value}", file=sys.stderr)


def _http_app(server):
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from starlette.applications import Starlette
    from starlette.routing import Mount

    manager = StreamableHTTPSessionManager(app=server)

    @asynccontextmanager
    async def lifespan(_app):
        async with manager.run():
            yield

    return Starlette(routes=[Mount("/mcp", app=manager.handle_request)], lifespan=lifespan)


def _loopback_host(host):
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def _serve_http(server, stop, host, port):
    try:
        import uvicorn
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            f"HTTP MCP transport requires uvicorn ({exc}); install pymybot[mcp]"
        ) from None
    app = _http_app(server)
    http_server = uvicorn.Server(uvicorn.Config(
        app, host=host, port=port, log_level="warning", access_log=False,
        timeout_graceful_shutdown=5,
    ))
    display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if not _loopback_host(host):
        print(f"pymybot mcp: warning: unauthenticated Streamable HTTP is binding to {host}; "
              "use a firewall or authenticating reverse proxy", file=sys.stderr, flush=True)
    print(f"pymybot mcp: Streamable HTTP listening on http://{display_host}:{port}/mcp",
          file=sys.stderr, flush=True)

    async def watch_stop():
        while not stop.is_set():
            await anyio.sleep(0.05)
        http_server.should_exit = True

    watcher = asyncio.create_task(watch_stop())
    try:
        await http_server.serve()
    finally:
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass


async def _run(out, stop, *, timeout, allow_execution, transport="stdio", host="127.0.0.1",
               port=8765, **config):
    executor = RobotExecutor(**config)
    server = create_server(executor, timeout=timeout, allow_execution=allow_execution)
    try:
        context = await executor.start(deadline=time.monotonic() + timeout)
        if context.get("ok") is False:
            raise RuntimeError("Cannot load robot, scripts or reference skills; check local configuration")
        if transport == "http":
            await _serve_http(server, stop, host, port)
            return
        async with anyio.create_task_group() as group:
            def disconnect():
                executor.cancel()
                out.stop()
                group.cancel_scope.cancel()

            async def watch_stop():
                while not stop.is_set():
                    await anyio.sleep(0.05)
                disconnect()

            out.on_disconnect = disconnect
            group.start_soon(watch_stop)
            try:
                async with stdio_server(stdin=_Input(sys.stdin.fileno(), disconnect), stdout=out) as streams:
                    try:
                        await server.run(*streams, server.create_initialization_options())
                    finally:
                        out.stop()
            finally:
                group.cancel_scope.cancel()
    finally:
        with anyio.CancelScope(shield=True):
            await executor.close()


def run_server(stop, *, robot_path, scripts_dir, module_paths=None, camera_src_root=None,
               vars=None, allow_execution=False, allow_hardware=False, read_vars=(), camera_vars=(),
               timeout=180, skills_dir=None, structure_base=None, debug_tool_errors=False,
               transport="stdio", host="127.0.0.1", port=8765):
    """Serve MCP on stdout (stdio) or Streamable HTTP; errors go to stderr."""
    if allow_hardware and not allow_execution:
        raise ValueError("--allow-hardware requires --allow-execution")
    if transport not in {"stdio", "http"}:
        raise ValueError("transport must be 'stdio' or 'http'")
    if transport == "http":
        if (not isinstance(host, str) or not host or host != host.strip()
                or any(character.isspace() for character in host)):
            raise ValueError("host must be a non-empty host name or address without whitespace")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("port must be an integer between 1 and 65535")
    from .agent_skills import SkillsLibrary, default_skills_root
    try:
        skills = SkillsLibrary(skills_dir if skills_dir is not None else default_skills_root(),
                               required=skills_dir is not None)
    except Exception as exc:
        print(f"pymybot mcp: cannot load skills: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    try:
        with protocol_output() as out:
            asyncio.run(_run(out, stop, timeout=timeout, allow_execution=allow_execution,
                             robot_path=robot_path, scripts_dir=scripts_dir, structure_base=structure_base,
                             module_paths=module_paths, camera_src_root=camera_src_root,
                             vars=vars, allow_hardware=allow_hardware, read_vars=read_vars,
                             camera_vars=camera_vars, skills=skills, debug_stderr=debug_tool_errors,
                             transport=transport, host=host, port=port))
    except KeyboardInterrupt:
        # The CLI installs SIGINT/SIGTERM handlers that set stop; a direct or
        # embedded Ctrl+C still reaches this branch after asyncio has cleaned up.
        return {"stopped": True}
    except SystemExit:
        raise
    except BaseException as exc:
        print(f"pymybot mcp: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    return {"stopped": stop.is_set()}
