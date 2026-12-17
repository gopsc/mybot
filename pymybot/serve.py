"""Long-lived stdio JSON-RPC 2.0 server for IDE frontends; one JSON object per line.

stdout carries only protocol messages (fd 1 is redirected to stderr while serving,
so Lua or C output cannot corrupt it). One robot session or one agent conversation
owns the hardware at a time; all session robot calls run on one owner thread.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import threading
import traceback
import time

from . import __version__
from .errors import AgentInterrupted, BudgetExceeded
from .hardware import Budget, ensure_ok, safe_ident
from .robot import Robot
from .security import MAX_BODY, SecurityError, checked_text, dumps, read_file

PROTOCOL = 1
MAX_LINE = MAX_BODY + 1024 * 1024
MAX_SAMPLES = 1_000_000
MAX_TIMEOUT = 3600

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
EXECUTION_ERROR, BUSY, WRONG_STATE, CANCELLED = -32000, -32001, -32002, -32800


class _ClientCall:
    """A confirm request plus whether the client actually answered it.

    Cancellation and shutdown complete the future without a reply, so done()
    cannot decide whether the client should still receive a cancel notice.
    """
    __slots__ = ("future", "replied")

    def __init__(self, future):
        self.future = future
        self.replied = False


class RpcError(Exception):
    def __init__(self, code, message, **data):
        super().__init__(message)
        self.code = code
        self.data = data


class Params:
    def __init__(self, params):
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise RpcError(INVALID_PARAMS, "params must be an object")
        self.raw = params

    def _get(self, key, kinds, default, required):
        if key not in self.raw or self.raw[key] is None:
            if required:
                raise RpcError(INVALID_PARAMS, f"'{key}' is required")
            return default
        value = self.raw[key]
        if isinstance(value, bool) and bool not in kinds or not isinstance(value, kinds):
            raise RpcError(INVALID_PARAMS, f"'{key}' has the wrong type")
        return value

    def text(self, key, default=None, required=False, cap=MAX_BODY):
        value = self._get(key, (str,), default, required)
        try:
            return value if value is None else checked_text(value, cap)
        except SecurityError as exc:
            raise RpcError(INVALID_PARAMS, f"'{key}': {exc}") from None

    def choice(self, key, default, *choices):
        value = self.text(key, default, cap=32)
        if value not in (default, *choices):
            raise RpcError(INVALID_PARAMS, f"'{key}' must be one of {', '.join((default, *choices))}")
        return value

    def text_or_strings(self, key, default=None, cap=MAX_BODY):
        """A value that may arrive as one string or as a list of them.

        ``prompts`` takes either: one dnfs node, or several to compose in order.
        Keeping both shapes on the wire means an older client that sends a
        single path still works.
        """
        value = self._get(key, (str, list), default, False)
        if value is None:
            return default
        if isinstance(value, str):
            try:
                return checked_text(value, cap)
            except SecurityError as exc:
                raise RpcError(INVALID_PARAMS, f"'{key}': {exc}") from None
        if len(value) > 32 or not all(isinstance(item, str) for item in value):
            raise RpcError(INVALID_PARAMS, f"'{key}' must be a list of at most 32 strings")
        try:
            return [checked_text(item, cap) for item in value]
        except SecurityError as exc:
            raise RpcError(INVALID_PARAMS, f"'{key}': {exc}") from None

    def flag(self, key, default=False):
        return self._get(key, (bool,), default, False)

    def integer(self, key, low, high, default=None, required=False):
        value = self._get(key, (int,), default, required)
        if value is not None and not low <= value <= high:
            raise RpcError(INVALID_PARAMS, f"'{key}' must be in {low}..{high}")
        return value

    def seconds(self, key, default=None):
        value = self._get(key, (int, float), default, False)
        if value is not None and (not math.isfinite(value) or not 0 < value <= MAX_TIMEOUT):
            raise RpcError(INVALID_PARAMS, f"'{key}' must be positive and at most {MAX_TIMEOUT} seconds")
        return value

    def number(self, key, default=None, required=False, *, low=-1e6, high=1e6):
        value = self._get(key, (int, float), default, required)
        if value is not None and (not math.isfinite(value) or not low <= value <= high):
            raise RpcError(INVALID_PARAMS, f"'{key}' must be a finite number in {low:g}..{high:g}")
        return value

    def strings(self, key, ident=False):
        value = self._get(key, (list,), [], False)
        if len(value) > 256 or not all(isinstance(item, str) for item in value):
            raise RpcError(INVALID_PARAMS, f"'{key}' must be a list of at most 256 strings")
        try:
            return [safe_ident(item) if ident else checked_text(item, 64 * 1024) for item in value]
        except (ValueError, SecurityError) as exc:
            raise RpcError(INVALID_PARAMS, f"'{key}': {exc}") from None

    def bindings(self, key):
        value = self._get(key, (dict,), {}, False)
        if len(value) > 256:
            raise RpcError(INVALID_PARAMS, f"'{key}' has too many entries")
        try:
            return {safe_ident(name): checked_text(text, 64 * 1024) for name, text in value.items()}
        except (ValueError, SecurityError, TypeError) as exc:
            raise RpcError(INVALID_PARAMS, f"'{key}': {exc}") from None


def _reject_constant(token):
    raise ValueError(f"non-finite number {token}")


def agent_available():
    return importlib.util.find_spec("pydantic_ai") is not None


def _resolve_dnfs(params, robot, module_paths):
    """Resolve a cached dnfs robot for an RPC request (never contacts a server).

    Returns (structure, mods, scripts, prompts, world, root, bindings). The
    root is the robot's own dnfs root, which its prompt paths are relative to;
    bindings is the validated event-binding file for this robot, if any.
    """
    from .source import DnfsSource, SourceError, load_dnfs_config, resolve_config_path
    robot_name = params.text("dnfsRobot") or robot
    try:
        config = load_dnfs_config(resolve_config_path(params.text("dnfsConfig") or None))
        layout = DnfsSource(config).prepare(robot_name)
    except SourceError as exc:
        raise RpcError(INVALID_PARAMS, f"dnfs source: {exc}") from None
    spec = config.robots.get(robot_name)
    prompts = spec.prompts if spec is not None else None
    return (str(layout.structure), [str(path) for path in layout.module_paths],
            str(layout.scripts_dir), prompts, str(layout.world) if layout.world else None,
            spec.root if spec is not None else None,
            str(layout.bindings) if layout.bindings else None)


def _world_rig(world_path, structure_text, *, cached_world=False, structure_base=None):
    """Build a candidate world without publishing it."""
    from .sim import build_rig, build_rig_from_spec, build_robot_rig
    from .world_spec import WorldSpecError, load_world_spec
    try:
        if world_path:
            root = Path(world_path).parent
            world = load_world_spec(world_path, model_root=root, instance_structures=cached_world)
            modules = None
            if cached_world:
                modules = {item.id: {p.relative_to(item.structure.parent).as_posix(): p
                                     for p in item.structure.parent.rglob("*") if p.is_file()}
                           for item in world.instances if item.structure is not None}
            return build_rig_from_spec(world, structure=structure_text, instance_modules=modules,
                                       structure_base=structure_base)
        if structure_text is not None:
            return build_robot_rig(structure_text)
        return build_rig("spider")
    except WorldSpecError as exc:
        raise RpcError(INVALID_PARAMS, f"world spec: {exc}") from None


class Server:
    def __init__(self, out, stop, *, enable_agent=True, enable_session_log=True, config_path=None):
        self.out = out
        self.stop = stop
        self.enable_agent = enable_agent
        self.enable_session_log = enable_session_log
        self.config_path = config_path
        self._write_lock = threading.Lock()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="serve-robot")
        self.robot = None
        self.active_rig = None
        self.preview_rig = None
        self._preview_request = 0
        self._scene_revision = 0
        self._displayed_rig = None
        self._sim_task = None
        self._sim_interval = None
        self._sim_compact = False
        self.session = None
        self.robot_op = None
        # Ownership includes initialization and cleanup, not just published objects.
        self.owner = None
        self.robot_idle = asyncio.Event()
        self.robot_idle.set()
        self.deactivating = None
        self.requests = {}
        self.tasks = set()
        self.client_calls = {}
        self.client_seq = 0
        self.agent = None
        self.agent_key = None
        self.agent_lock = asyncio.Lock()
        self.gui_executor = None
        self.gui_key = None
        self.gui_generation = 0
        self.closing = False

    # -- transport -------------------------------------------------------
    def send(self, message):
        line = dumps({"jsonrpc": "2.0", **message})
        with self._write_lock:
            self.out.write(line + "\n")
            self.out.flush()

    def notify(self, method, params):
        self.send({"method": method, "params": params})

    def sim_rig(self):
        """Return the current display source without joining its lifecycle."""
        if self.active_rig is not None:
            return self.active_rig
        if self.preview_rig is None:
            from .sim import build_rig
            self.preview_rig = build_rig("spider")
        return self.preview_rig

    async def ask_client(self, method, params):
        self.client_seq += 1
        ident = f"s{self.client_seq}"
        call = _ClientCall(asyncio.get_running_loop().create_future())
        self.client_calls[ident] = call
        try:
            self.send({"id": ident, "method": method, "params": params})
            return await call.future
        finally:
            self.client_calls.pop(ident, None)
            if not call.replied:
                self.notify("cancel", {"id": ident})

    async def serve(self, lines):
        loop = asyncio.get_running_loop()
        while not self.closing:
            line = await lines.get()
            if line is None:
                break
            self.receive(line, loop)
        await self.shutdown()

    def receive(self, line, loop):
        if isinstance(line, Exception):
            self.send({"id": None, "error": {"code": PARSE_ERROR, "message": str(line)}})
            return
        try:
            message = json.loads(line, parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError) as exc:
            self.send({"id": None, "error": {"code": PARSE_ERROR, "message": f"Invalid JSON: {exc}"}})
            return
        ident = message.get("id") if isinstance(message, dict) else None
        valid_id = ident is None or (isinstance(ident, (str, int)) and not isinstance(ident, bool))
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not valid_id:
            self.send({"id": ident if valid_id else None,
                       "error": {"code": INVALID_REQUEST, "message": "Invalid JSON-RPC 2.0 message"}})
            return
        if "method" not in message:
            call = self.client_calls.get(ident)
            if call is not None and not call.future.done():
                call.replied = True
                call.future.set_result(message.get("result") if "error" not in message else None)
            return
        method = message["method"]
        if not isinstance(method, str):
            self.send({"id": ident, "error": {"code": INVALID_REQUEST, "message": "method must be a string"}})
            return
        if method == "cancel":
            self.cancel(message.get("params"))
            if ident is not None:
                self.send({"id": ident, "result": {}})
            return
        if ident is None:
            return  # Unknown notification: JSON-RPC forbids a reply.
        if ident in self.requests:
            self.send({"id": ident, "error": {"code": INVALID_REQUEST, "message": "Duplicate request id"}})
            return
        cancel = threading.Event()
        self.requests[ident] = {"cancel": cancel, "hooks": []}
        task = loop.create_task(self.handle(ident, method, message.get("params"), cancel))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def cancel(self, params):
        ident = params.get("id") if isinstance(params, dict) else None
        entry = self.requests.get(ident) if isinstance(ident, (str, int)) and not isinstance(ident, bool) else None
        if entry is None:
            return
        entry["cancel"].set()
        for hook in entry["hooks"]:
            hook()

    async def handle(self, ident, method, params, cancel):
        handler = getattr(self, "m_" + method.replace(".", "_").replace("-", "_"), None)
        try:
            if handler is None:
                raise RpcError(METHOD_NOT_FOUND, f"Unknown method: {method}")
            result = await handler(ident, Params(params), cancel)
            self.send({"id": ident, "result": result})
        except RpcError as exc:
            self.send({"id": ident, "error": {"code": exc.code, "message": str(exc), "data": exc.data}})
        except Exception as exc:
            interrupted = cancel.is_set() and isinstance(exc, (BudgetExceeded, AgentInterrupted))
            data = {"type": type(exc).__name__}
            for key in ("tool_events", "cleanup_errors"):
                if hasattr(exc, key):
                    data[key] = getattr(exc, key)
            print(f"pymybot serve: {method}: {exc}", file=sys.stderr)
            self.send({"id": ident, "error": {"code": CANCELLED if interrupted else EXECUTION_ERROR,
                                              "message": str(exc), "data": data}})
        finally:
            self.requests.pop(ident, None)

    # -- ownership --------------------------------------------------------
    async def finish(self, future, cancel=None):
        """Cancellation must not abandon initialization or owner cleanup."""
        cancelled = False
        while True:
            try:
                result = await asyncio.shield(future)
                break
            except asyncio.CancelledError:
                if future.cancelled():
                    raise
                cancelled = True
                if cancel is not None:
                    cancel()
        if cancelled:
            raise asyncio.CancelledError
        return result

    def require_owner(self, owner):
        if self.closing:
            raise RpcError(BUSY, "Server is shutting down")
        if self.gui_executor is not None and owner != "agent":
            raise RpcError(WRONG_STATE, "GUI owns the robot; unload it first")
        if self.owner is not None and self.owner != owner:
            if self.owner == "agent":
                raise RpcError(WRONG_STATE, "An agent conversation owns the robot; call agent.reset first")
            raise RpcError(WRONG_STATE, "A robot session owns the robot; deactivate it before using the agent")

    # -- session robot ----------------------------------------------------
    async def on_worker(self, fn, *args):
        future = asyncio.get_running_loop().run_in_executor(self.worker, fn, *args)
        operation = self.robot_op
        await_cancel = (lambda: self.cancel({"id": operation[0]})) if operation else None
        return await self.finish(future, await_cancel)

    def claim(self, ident, method):
        self.require_owner("session")
        if self.deactivating is not None:
            raise RpcError(BUSY, "Session is deactivating")
        if self.robot_op is not None:
            raise RpcError(BUSY, f"Session is busy with '{self.robot_op[1]}'")
        self.robot_op = (ident, method)
        self.robot_idle.clear()

    def release(self, ident):
        if self.robot_op and self.robot_op[0] == ident:
            self.robot_op = None
            self.robot_idle.set()

    def require_session(self):
        if self.robot is None:
            raise RpcError(WRONG_STATE, "No active session; call session.activate first")
        return self.robot

    @staticmethod
    def _device_key(key):
        return tuple(key.get(k) for k in ("robot", "modulePaths", "cameraSrcDir", "scriptsDir",
                                           "world", "allowHardware", "vars", "dnfsRoot"))

    async def _close_gui(self):
        executor = self.gui_executor
        if executor is None:
            return
        try:
            await executor.close()
        finally:
            self.gui_executor = self.gui_key = self.active_rig = None
            self.notify("session", self.status())

    async def m_gui_load(self, ident, params, cancel):
        """Replace GUI devices on their owner thread, independently of Agent availability."""
        from .agent_executor import RobotExecutor
        generation = params.integer("generation", 1, 2**53, required=True)
        self.require_owner("agent")
        if generation <= self.gui_generation:
            raise RpcError(CANCELLED, "Superseded structure selection")
        self.gui_generation = generation
        async with self.agent_lock:
            self.require_owner("agent")
            if generation != self.gui_generation or cancel.is_set():
                raise RpcError(CANCELLED, "Superseded structure selection")
            self.owner = "agent"
            executor = None
            try:
                await self.close_agent()
                await self._close_gui()
                path = params.text("robot")
                if not path:
                    return self.status()
                key = dict(robot=path, modulePaths=params.strings("modulePaths"),
                           cameraSrcDir=params.text("cameraSrcDir"), scriptsDir=params.text("scriptsDir"),
                           allowHardware=params.flag("allowHardware"), vars=params.bindings("vars"),
                           world=params.text("world"))
                dnfs = params.text("source") == "dnfs"
                bindings = None
                if dnfs:
                    path, mods, scripts, _, world, root, bindings = await asyncio.to_thread(
                        _resolve_dnfs, params, path, key["modulePaths"])
                    cached_world = not key["world"] and world is not None
                    key.update(robot=path, modulePaths=mods, scriptsDir=scripts,
                               world=key["world"] or world, dnfsRoot=root)
                else:
                    cached_world = False
                text = await asyncio.to_thread(read_file, path)
                sim = await asyncio.to_thread(_world_rig, key["world"], text, cached_world=cached_world,
                                              structure_base=Path(path).parent)
                if generation != self.gui_generation or cancel.is_set() or self.closing:
                    raise RpcError(CANCELLED, "Superseded structure selection")
                executor = RobotExecutor(path, module_paths=key["modulePaths"] or None,
                                         camera_src_root=key["cameraSrcDir"], sim=sim,
                                         scripts_dir=key["scriptsDir"] or Path(path).parent,
                                         structure_base=key["scriptsDir"] if dnfs else None,
                                         event_scripts_dir=key["scriptsDir"] if cached_world else None,
                                         allow_hardware=key["allowHardware"], vars=key["vars"])
                self.requests[ident]["hooks"].append(executor.cancel)
                preload = params.flag("preload")
                hardware = await (executor.preload_structure() if preload
                                  else executor.activate_structure())
                instances = await asyncio.to_thread(executor.gui_instances)
                if generation != self.gui_generation or cancel.is_set() or self.closing:
                    raise RpcError(CANCELLED, "Superseded structure selection")
                self.gui_executor, executor = executor, None
                self.gui_key, self.active_rig = self._device_key(key), sim
                self.notify("session", self.status())
                payload = {**self.status(), **hardware,
                           "bindings": bindings or "", "scriptsDir": key["scriptsDir"] or "",
                           "instances": instances}
                if preload:
                    payload["state"] = "Loaded"
                return payload
            finally:
                try:
                    if executor is not None:
                        await executor.close()
                finally:
                    self.owner = None

    async def m_gui_start(self, ident, params, cancel):
        """Activate a preloaded GUI structure once the operator enters.

        ``gui.load`` with ``preload=true`` finishes loading while the entry
        movie plays; this request builds the drivers, starts Daemons and the
        simulator clock, so the game truly begins only after entry.
        """
        generation = params.integer("generation", 1, 2**53, required=True)
        self.require_owner("agent")
        if generation != self.gui_generation:
            raise RpcError(WRONG_STATE, "GUI simulator is inactive or changed; reload the structure first")
        async with self.agent_lock:
            self.require_owner("agent")
            if cancel.is_set():
                raise RpcError(CANCELLED, "Start cancelled")
            executor = self.gui_executor
            if executor is None or generation != self.gui_generation or self.active_rig is None:
                raise RpcError(WRONG_STATE, "GUI simulator is inactive or changed; reload the structure first")
            hardware = await executor.activate_structure()
            if generation != self.gui_generation or self.closing:
                raise RpcError(CANCELLED, "Superseded structure selection")
            self.notify("session", self.status())
            return {**self.status(), **hardware}

    async def m_gui_run(self, ident, params, cancel):
        generation = params.integer("generation", 1, 2**53, required=True)
        event_vars = params.bindings("vars")
        action = params.text("input", required=True)
        instance = params.text("instance", cap=64)
        path = Path(action)
        structure = params.text("structure")
        if instance is None and (not path.is_absolute() or path.suffix.lower() != ".mt"):
            raise RpcError(INVALID_PARAMS, "Select a local .mt action script")
        if structure is not None and not Path(structure).is_absolute():
            raise RpcError(INVALID_PARAMS, "Expected an absolute structure path")
        timeout = params.seconds("timeout", 180)
        schedule = dict(parallel_depth=params.choice("parallelDepth", "shared", "path"),
                        parallel_yield=params.choice("parallelYield", "row", "action"),
                        parallel_wait=params.choice("parallelWait", "blocking", "timer"))
        self.require_owner("agent")
        if self.agent_lock.locked():
            raise RpcError(BUSY, "Robot is busy with another operation")
        async with self.agent_lock:
            if cancel.is_set():
                raise RpcError(CANCELLED, "Script run cancelled")
            executor = self.gui_executor
            if executor is None or generation != self.gui_generation or self.active_rig is None:
                raise RpcError(WRONG_STATE, "GUI simulator is inactive or changed; reload the structure first")
            run = (executor.run_gui_event(instance, action, timeout=timeout, cancel=cancel,
                                          vars=event_vars, **schedule) if instance is not None else
                   executor.run_gui_script(path, structure=Path(structure) if structure else None,
                                           timeout=timeout, cancel=cancel, vars=event_vars, **schedule))
            outputs = await self.finish(asyncio.create_task(run), cancel.set)
            return {"outputs": outputs}

    async def m_gui_camera(self, ident, params, cancel):
        """Apply a camera-follow binding while GUI actions may be running.

        This never takes ``agent_lock``: following the camera is a world-level
        orientation update, so it must keep working while a walk/attack script
        (or an editor/agent action) owns the robot worker.
        """
        generation = params.integer("generation", 1, 2**53, required=True)
        yaw = params.number("yaw", required=True)
        params.number("pitch", default=0.0)
        instance = params.text("instance", cap=64)
        if generation != self.gui_generation:
            raise RpcError(WRONG_STATE, "GUI simulator is inactive or changed; reload the structure first")
        executor = self.gui_executor
        if executor is None or self.active_rig is None:
            raise RpcError(WRONG_STATE, "GUI simulator is inactive or changed; reload the structure first")
        try:
            return executor.camera_follow(instance, yaw)
        except SecurityError as exc:
            raise RpcError(WRONG_STATE, str(exc)) from None

    async def m_gui_move(self, ident, params, cancel):
        """Apply or release a system movement binding without taking the action lock.

        The simulator world owns the velocity hold (keyed by ``source`` and
        summed across simultaneous bindings), so a gait/action script only
        animates and stays busy-safe while the body moves.
        """
        generation = params.integer("generation", 1, 2**53, required=True)
        source = params.text("source", required=True, cap=64)
        if not source:
            raise RpcError(INVALID_PARAMS, "'source' must not be empty")
        active = params.flag("active")
        instance = params.text("instance", cap=64)
        command = None
        if active:
            command = {
                "forward": params.number("forward", default=0.0, low=-100.0, high=100.0),
                "right": params.number("right", default=0.0, low=-100.0, high=100.0),
                "yaw_rate": params.number("yawRate", default=0.0, low=-3600.0, high=3600.0),
            }
        if generation != self.gui_generation:
            raise RpcError(WRONG_STATE, "GUI simulator is inactive or changed; reload the structure first")
        executor = self.gui_executor
        if executor is None or self.active_rig is None:
            raise RpcError(WRONG_STATE, "GUI simulator is inactive or changed; reload the structure first")
        try:
            return executor.gui_move(instance, source, command)
        except SecurityError as exc:
            raise RpcError(WRONG_STATE, str(exc)) from None

    def status(self):
        if self.gui_executor is not None:
            return {"state": "Active" if self.gui_executor.status()["active"] else "Inactive",
                    "gui": True, "generation": self.gui_generation, "robot": str(self.gui_executor.robot_path),
                    "agent": self.agent is not None, "busy": None}
        return {"state": "Active" if self.robot is not None else "Inactive",
                **(self.session or {}), "busy": self.robot_op[1] if self.robot_op else None,
                "agent": self.agent is not None}

    async def m_initialize(self, ident, params, cancel):
        return {"protocol": PROTOCOL, "version": __version__, "guiLoad": True,
                "agent": self.enable_agent and agent_available(),
                "mcp": importlib.util.find_spec("mcp") is not None,
                "status": self.status()}

    async def m_session_status(self, ident, params, cancel):
        return self.status()

    async def m_session_activate(self, ident, params, cancel):
        robot_path = params.text("robot", required=True)
        module_paths = params.strings("modulePaths") or None
        camera = params.text("cameraSrcDir")
        allow_hardware = params.flag("allowHardware")
        bindings = params.bindings("vars")
        scripts_dir = params.text("scriptsDir")
        world_path = params.text("world")
        from_dnfs = (params.text("source") or "filesystem") == "dnfs"
        if from_dnfs:
            robot_path, module_paths, scripts_dir, _prompts, dnfs_world, _root, _bindings = _resolve_dnfs(
                params, robot_path, module_paths)
            cached_world = not world_path and dnfs_world is not None
            world_path = world_path or dnfs_world
        else:
            cached_world = False
        self.require_owner("session")
        if self.deactivating is not None:
            raise RpcError(BUSY, "Session is deactivating")
        if self.robot is not None:
            raise RpcError(WRONG_STATE, "Session already active; deactivate it first")
        self.claim(ident, "session.activate")
        self.owner = "session"
        holder = {}
        self.requests[ident]["hooks"].append(lambda: holder.get("robot") and holder["robot"].stop_event.set())

        def activate():
            path = Path(robot_path).absolute()
            text = read_file(path)
            sim = _world_rig(world_path, text, cached_world=cached_world,
                             structure_base=path.parent)
            robot = Robot(text, module_paths=module_paths, camera_src_root=camera,
                          allow_hardware=allow_hardware, vars=bindings, sim=sim,
                          base_dir=scripts_dir if from_dnfs else path.parent)
            robot.structure_path = str(path)
            holder["robot"] = robot
            if cancel.is_set():
                robot.stop_event.set()
            robot.active()
            hardware = [{"name": name, "type": table.name,
                         "metadata": {col: table.inherited(row, i) for i, col in enumerate(table.header) if col != "name"}}
                        for name, (table, row) in robot._rows(robot.tables).items()
                        if table.name not in {"Alias", "Vars"}]
            return robot, hardware, sim

        try:
            robot, hardware, sim = await self.on_worker(activate)
            if cancel.is_set():
                raise BudgetExceeded("Stop requested; activation rolled back")
            self.robot = robot
            self.active_rig = sim
            self.session = {"robot": robot.structure_path, "allowHardware": allow_hardware,
                            "scriptsDir": scripts_dir, "since": time.time()}
        except BaseException:
            # The owner thread must also clean partially completed activation.
            if "robot" in holder:
                await self.on_worker(holder["robot"].deactivate)
            raise
        finally:
            self.release(ident)
            if self.robot is None and self.deactivating is None:
                self.owner = None
        self.notify("session", self.status())
        return {**self.status(), "hardware": hardware}

    async def m_session_deactivate(self, ident, params, cancel):
        await self.deactivate()
        return self.status()

    async def m_abort(self, ident, params, cancel):
        """Best-effort stop for whichever side currently owns the hardware."""
        if self.agent is not None:
            return await self._abort_agent()
        if self.gui_executor is not None:
            executor = self.gui_executor
            executor.cancel()
            async with self.agent_lock:
                if executor is self.gui_executor:
                    try:
                        result = await executor.abort()
                        return result.get("data", result)
                    finally:
                        await self._close_gui()
        if self.robot is not None:
            return await self._abort_session()
        return {"state": "Inactive", "aborted": False, "agent": False,
                "safe_failures": [], "destroy_failures": []}

    async def m_session_abort(self, ident, params, cancel):
        return await self._abort_session()

    async def _abort_session(self):
        """Best-effort stop for a direct robot session; always ends the session."""
        robot = self.robot
        if robot is None:
            return {"state": "Inactive", "aborted": False,
                    "safe_failures": [], "destroy_failures": []}
        self.require_owner("session")
        # Wake a running cooperative action before waiting for the owner thread;
        # the abort task itself is queued behind that action.
        robot.stop_event.set()
        if self.robot_op is not None:
            self.cancel({"id": self.robot_op[0]})
        try:
            receipt = await self.on_worker(robot.abort, "operator")
        finally:
            self.robot = None
            self.active_rig = None
            self.session = None
            self.owner = None
            self.notify("session", self.status())
        return receipt

    async def m_agent_abort(self, ident, params, cancel):
        return await self._abort_agent()

    async def _abort_agent(self):
        """Stop the active Agent executor and close an idle conversation."""
        agent = self.agent
        if agent is None:
            return {"state": "Inactive", "aborted": False, "agent": False,
                    "safe_failures": [], "destroy_failures": []}
        session = agent["session"]
        if self.gui_executor is not None:
            self.gui_executor.cancel()
        session.executor.cancel()
        result = await session.executor.abort()
        data = result.get("data") if isinstance(result, dict) else None
        receipt = data if isinstance(data, dict) else result
        closed = not self.agent_lock.locked()
        if closed:
            async with self.agent_lock:
                await self.close_agent()
                if self.owner == "agent":
                    self.owner = None
        if isinstance(result, dict) and result.get("ok") is False:
            receipt = {**result, "aborted": False}
        return {**receipt, "agent": True, "conversationClosed": closed}

    async def deactivate(self):
        cancelled = False
        while self.owner == "session":
            if self.deactivating is None or self.deactivating.cancelled():
                self.deactivating = asyncio.create_task(self._deactivate())
            try:
                await self.finish(self.deactivating)
                break
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def _deactivate(self):
        cancelled = False
        try:
            if self.robot_op is not None:
                self.cancel({"id": self.robot_op[0]})
            # Loop-wide cancellation can target this cleanup task directly.
            while True:
                try:
                    await self.robot_idle.wait()
                    break
                except asyncio.CancelledError:
                    cancelled = True
            if self.robot is not None:
                await self.on_worker(self.robot.deactivate)
        finally:
            self.robot = None
            self.active_rig = None
            self.session = None
            self.owner = None
            self.deactivating = None
            self.notify("session", self.status())
        if cancelled:
            raise asyncio.CancelledError

    async def m_run(self, ident, params, cancel):
        source = params.text("input", required=True)
        bindings = params.bindings("vars")
        timeout = params.seconds("timeout", 180)
        robot = self.require_session()
        self.claim(ident, "run")
        try:
            path = Path(source)
            scripts_dir = (self.session or {}).get("scriptsDir")
            if not path.is_absolute() and scripts_dir:
                candidate = Path(scripts_dir) / source
                if candidate.is_file():
                    path = candidate
            path = path.absolute()
            def run():
                return robot.run(read_file(path), base_dir=str(path.parent), vars=bindings,
                                 timeout=timeout, cancel=cancel)
            return {"outputs": await self.on_worker(run)}
        finally:
            self.release(ident)

    async def m_apply_sql(self, ident, params, cancel):
        sql = params.text("sql", required=True)
        robot = self.require_session()
        self.claim(ident, "apply-sql")
        try:
            output = await self.on_worker(lambda: robot.apply_sql(sql, cancel=cancel))
            hardware = [{"name": name, "type": table.name}
                        for name, (table, row) in robot._rows(robot.tables).items()
                        if table.name not in {"Alias", "Vars"}]
            return {"output": output, "hardware": hardware}
        finally:
            self.release(ident)

    async def m_sample(self, ident, params, cancel):
        name = params.text("name", required=True)
        try:
            safe_ident(name)
        except ValueError as exc:
            raise RpcError(INVALID_PARAMS, str(exc)) from None
        count = params.integer("count", 1, MAX_SAMPLES, default=1)
        interval = params.integer("intervalMs", 0, 60000, default=0) / 1000
        timeout = params.seconds("timeout")
        robot = self.require_session()
        self.claim(ident, "sample")
        try:
            return await self.on_worker(self.sample, robot, ident, name, count, interval, timeout, cancel)
        finally:
            self.release(ident)

    def sample(self, robot, ident, name, count, interval, timeout, cancel):
        budget = Budget(robot.stop_event, timeout, cancel)
        target = robot.registry.require(name)
        previous = [(var, var.budget) for var in robot.registry.values() if hasattr(var, "budget")]
        last_count, sent = 0, 0
        try:
            for var, _ in previous:
                var.budget = budget
            for index in range(count):
                budget.check()
                if index and interval:
                    cancel.wait(interval if budget.deadline is None
                                else min(interval, max(0, budget.deadline - time.monotonic())))
                    budget.check()
                if target.kind == "daemon":
                    while True:
                        try:
                            value = target.wait_for_sample(after=last_count, timeout=0.25)
                            break
                        except TimeoutError:
                            budget.check()
                    last_count = value["count"]
                else:
                    value = target.read()
                if isinstance(value, dict):
                    ensure_ok(value, f"sample {name}")
                if len(dumps(value).encode("utf-8")) > MAX_BODY:
                    raise SecurityError("One sample exceeds the 8 MiB message budget")
                budget.check()
                self.notify("sample", {"id": ident, "index": index, "value": value, "t": time.time()})
                sent += 1
                budget.check()
            return {"name": name, "count": sent}
        finally:
            for var, old in previous:
                var.budget = old

    # -- sim ---------------------------------------------------------------
    async def m_sim_preview(self, ident, params, cancel):
        """Load a robot's world for the viewer, without activating a session.

        Picking a robot in the GUI should change what is on screen at once. The
        only other path that builds a world is ``agent.ask``, which means a
        model call and a tool loop before anything moves -- far too slow for a
        drop-down. This builds the world directly and hands it to the viewer;
        activating a session later replaces it as usual.
        """
        robot = params.text("robot")
        source = params.text("source") or "filesystem"
        module_paths = params.strings("modulePaths") or None
        world_path = params.text("world")
        self._preview_request += 1
        request = self._preview_request
        if source == "dnfs":
            robot, module_paths, _scripts, _prompts, dnfs_world, _root, _bindings = await asyncio.to_thread(
                _resolve_dnfs, params, robot, module_paths)
            cached_world = not world_path and dnfs_world is not None
            world_path = world_path or dnfs_world
        else:
            cached_world = False
        if not robot and not world_path:
            return {"ok": False, "reason": "no robot or world named"}
        structure = None
        if robot:
            try:
                structure = await asyncio.to_thread(read_file, robot)
            except OSError as exc:
                if not world_path:
                    raise RpcError(INVALID_PARAMS, f"cannot read robot {robot}: {exc}") from None
        sim = await asyncio.to_thread(_world_rig, world_path, structure, cached_world=cached_world,
                                      structure_base=Path(robot).parent if robot else None)
        if request != self._preview_request or cancel.is_set():
            return {"ok": False, "reason": "preview superseded or cancelled"}
        self.preview_rig = sim
        scene = sim.snapshot().get("scene") or {}
        return {"ok": True, "legs": len(scene.get("legs") or []),
                "parts": len(scene.get("parts") or {}),
                "world": world_path or ""}

    async def m_sim_subscribe(self, ident, params, cancel):
        """Start (or keep) a throttled ``sim.state`` stream for GUI clients.

        ``compact`` keeps the static ``scene`` description out of frames whose
        ``scene_revision`` has already been sent; the first frame of a stream
        and every revision change still carry the full scene.
        """
        interval = params.integer("intervalMs", 16, 1000, default=33)
        compact = params.flag("compact")
        if (self._sim_task is None or self._sim_task.done()
                or self._sim_interval != interval or self._sim_compact != compact):
            await self.m_sim_unsubscribe(ident, params, cancel)
            self._sim_interval = interval
            self._sim_compact = compact
            self._sim_task = asyncio.create_task(self._sim_stream(interval / 1000.0, compact=compact))
        return {"ok": True, "intervalMs": interval}

    async def m_sim_unsubscribe(self, ident, params, cancel):
        task, self._sim_task = self._sim_task, None
        self._sim_interval = None
        self._sim_compact = False
        if task is not None:
            task.cancel()
        return {"ok": True}

    async def _sim_stream(self, dt, compact=False):
        loop = asyncio.get_running_loop()
        stop = threading.Event()
        tick = asyncio.Event()

        def pace():
            # asyncio.sleep() on Windows is limited by the ~15.6 ms system
            # timer tick, turning 16/33/66 ms into 32/47/78 ms. A dedicated
            # waiter wakes accurately and posts the tick onto the event loop.
            deadline = time.monotonic() + dt
            while not stop.wait(max(0.0, deadline - time.monotonic())):
                now = time.monotonic()
                if now - deadline >= 8 * dt:
                    deadline = now - 7 * dt
                deadline += dt
                try:
                    loop.call_soon_threadsafe(tick.set)
                except RuntimeError:
                    break

        thread = threading.Thread(target=pace, name="pymybot-sim-stream", daemon=True)
        thread.start()
        rig = last = None
        sent_revision = None
        try:
            while True:
                current = self.sim_rig()
                if current is not rig:
                    rig, last = current, None
                if rig is not self._displayed_rig:
                    self._scene_revision += 1
                    self._displayed_rig = rig
                state = rig.snapshot()
                revision = self._scene_revision
                state["scene_revision"] = revision
                # Subscription is observational; an idle world need not push time alone.
                key = (state["joints"], state["pose"], state["gimbal"], state["contact"],
                       state["velocity"], state["objects"], state["scene"],
                       state.get("instance_joints"), state.get("instance_world_poses"),
                       state.get("weather"), state.get("auras"), state.get("actors"),
                       state.get("monster_attacks"), state.get("strike"),
                       state["t"] if (state["scene"].get("timeAnimated") or
                                      (state.get("weather") or {}).get("rain_mm_h")) else None)
                if key != last:
                    last = key
                    payload = state
                    if compact:
                        if revision == sent_revision:
                            payload = {name: value for name, value in state.items() if name != "scene"}
                        else:
                            sent_revision = revision
                    try:
                        self.notify("sim.state", payload)
                    except Exception:
                        break
                await tick.wait()
                tick.clear()
        except asyncio.CancelledError:
            pass
        finally:
            stop.set()
            thread.join(timeout=1.0)

    # -- roles -------------------------------------------------------------
    async def m_roles_list(self, ident, params, cancel):
        from .roles import list_roles, roles_root
        roles = await asyncio.to_thread(list_roles)
        return {"root": str(roles_root()), "roles": roles}

    async def m_roles_create(self, ident, params, cancel):
        from .roles import create_role
        name = params.text("name", required=True, cap=64)
        description = params.text("description", "", cap=1024)
        skills_dir = params.text("skillsDir", cap=4096)
        mcp_config = params.text("mcpConfig", cap=4096)
        role = await asyncio.to_thread(create_role, name, description=description,
                                       skills_from=skills_dir or None, mcp_from=mcp_config or None)
        return role.info()

    async def m_roles_show(self, ident, params, cancel):
        from .roles import load_role
        name = params.text("name", required=True, cap=64)
        role = await asyncio.to_thread(load_role, name)
        return role.info()

    async def m_roles_clear_history(self, ident, params, cancel):
        from .roles import clear_role_history
        name = params.text("name", required=True, cap=64)
        if self.agent is not None and getattr(self.agent["session"], "role", None) is not None \
                and self.agent["session"].role.name == name:
            raise RpcError(WRONG_STATE, "Close this role's Agent conversation before clearing its history")
        return await asyncio.to_thread(clear_role_history, name)

    # -- agent -------------------------------------------------------------
    async def m_agent_ask(self, ident, params, cancel):
        if not self.enable_agent:
            raise RpcError(METHOD_NOT_FOUND, "Agent methods are disabled (--no-agent)")
        task = params.text("task", required=True, cap=16 * 1024)
        if not task.strip():
            raise RpcError(INVALID_PARAMS, "'task' must not be empty")
        is_dnfs = (params.text("source") or "filesystem") == "dnfs"
        key = {
            "role": params.text("role", cap=64),
            "robot": params.text("robot", required=True), "modulePaths": params.strings("modulePaths"),
            "cameraSrcDir": params.text("cameraSrcDir"), "scriptsDir": params.text("scriptsDir", required=not is_dnfs),
            "skillsDir": params.text("skillsDir"), "model": params.text("model", "", cap=1024),
            "baseUrl": params.text("baseUrl", cap=2048), "apiKeyEnv": params.text("apiKeyEnv", cap=256),
            "readVars": params.strings("readVars", ident=True), "cameraVars": params.strings("cameraVars", ident=True),
            "allowActions": params.flag("allowActions"), "allowHardware": params.flag("allowHardware"),
            "parallelDepth": params.choice("parallelDepth", "shared", "path"),
            "parallelYield": params.choice("parallelYield", "row", "action"),
            "parallelWait": params.choice("parallelWait", "blocking", "timer"),
            "vars": params.bindings("vars"),
            "timeout": params.seconds("timeout", 180), "maxRequests": params.integer("maxRequests", 1, 100, 8),
            "maxToolCalls": params.integer("maxToolCalls", 1, 1000, 16),
            "historyTurns": params.integer("historyTurns", 1, 20, 6),
            "maxHistoryBytes": params.integer("maxHistoryBytes", 64 * 1024, 64 * 1024 * 1024,
                                              4 * 1024 * 1024),
            "maxContextTokens": params.integer("maxContextTokens", 1024, 2 * 1024 * 1024),
            "contextReserveTokens": params.integer("contextReserveTokens", 0, 64 * 1024, 2048),
            # Managed in the GUI's 模型与预算 tab; AgentConfig rejects summarize without a context cap.
            "summarizeContext": params.flag("summarizeContext"),
            "summaryTargetTokens": params.integer("summaryTargetTokens", 128, 4096, 1024),
            "summaryKeepRecentTurns": params.integer("summaryKeepRecentTurns", 0, 10, 2),
            "promptFile": params.text("promptFile", cap=4096),
            "autoStats": params.flag("autoStats", default=True),
            "contextBytes": params.integer("contextBytes", 0, 64 * 1024, 4 * 1024),
            "intent": params.text("intent", cap=32),
            "sandbox": params.text("sandbox", cap=16),
            "enableWeb": params.flag("enableWeb"), "allowWeb": params.flag("allowWeb"),
            "searchEndpoint": params.text("searchEndpoint", cap=4096),
            "mcpConfig": params.text("mcpConfig", cap=4096), "allowMcpTools": params.flag("allowMcpTools"),
            "workspaceDir": params.text("workspaceDir", cap=4096),
            "enableShell": params.flag("enableShell"), "allowShell": params.flag("allowShell"),
            "allowFileWrites": params.flag("allowFileWrites"),
            "dnfsConfig": params.text("dnfsConfig", cap=4096),
            "dnfsPrompts": params.text_or_strings("dnfsPrompts", cap=4096),
            "world": params.text("world", cap=4096),
            "debugToolErrors": params.flag("debugToolErrors"),
        }
        if is_dnfs:
            structure, mods, scripts_dir, prompts, world, root, _bindings = _resolve_dnfs(
                params, key["robot"], key["modulePaths"])
            key["robot"] = structure
            key["modulePaths"] = mods
            key["scriptsDir"] = scripts_dir
            if prompts and not key.get("dnfsPrompts"):
                key["dnfsPrompts"] = prompts
            if world and not key.get("world"):
                key["world"] = world
                key["cachedWorld"] = True
            # A prompt path is relative to the robot root, so the agent needs it.
            key["dnfsRoot"] = root
        self.require_owner("agent")
        if params.flag("requireGuiRobot") and self.gui_executor is None:
            raise RpcError(WRONG_STATE, "GUI robot is inactive; reload the structure first")
        if self.gui_executor is not None and (self.gui_key != self._device_key(key)
                                              or self.gui_executor.stop_event.is_set()):
            raise RpcError(WRONG_STATE, "Robot settings changed or stopped; reload the structure first")
        if self.agent_lock.locked():
            raise RpcError(BUSY, "Another agent turn is running")
        async with self.agent_lock:
            self.owner = "agent"
            try:
                if self.agent is not None and self.agent_key != key:
                    await self.close_agent()
                if self.agent is None:
                    async def open_conversation():
                        self.agent = await self.open_agent(key)
                        self.active_rig = self.agent.get("rig")
                        self.agent_key = key
                    # Cancellation must not orphan resources created during initialization.
                    await self.finish(asyncio.create_task(open_conversation()),
                                      lambda: self.cancel({"id": ident}))
                    self.notify("session", self.status())
                session = self.agent["session"]
                session.on_event = lambda event: self.notify("agent.event", {"id": ident, "event": event})
                self.requests[ident]["hooks"].append(session.executor.cancel)
                if cancel.is_set():
                    session.executor.cancel()
                mark = len(session.events)
                try:
                    result = await session.ask(task)
                except BaseException as exc:
                    from .agent import AgentError, describe_failure, request_endpoint
                    events = session.events[mark:]
                    endpoint = request_endpoint(self.agent["client"])
                    if not isinstance(exc, (AgentError, AgentInterrupted, asyncio.CancelledError)):
                        # Keep the traceback in the session log. The message shown
                        # to the operator names the failure, and for anything but a
                        # model error that name is all it can safely carry.
                        self._log_exception(exc)
                        exc = AgentError(f"Agent failed ({describe_failure(exc, endpoint)}); check configuration or tool receipts. "
                                         "Already dispatched actions are not rolled back or automatically retried")
                    exc.tool_events = events
                    raise exc from None
                return {**result, "tool_events": session.events[mark:]}
            except BaseException:
                await self.close_agent()
                raise
            finally:
                if self.agent is None:
                    self.owner = None

    def _log_exception(self, exc):
        """Write a failure and its traceback to the session log, if there is one.

        A trailing ``check configuration`` line names the exception and nothing
        else, which is not enough to fix a bug in this program. The traceback
        goes to the log written next to the session instead of to the operator.
        """
        log = getattr((self.agent or {}).get("session"), "session_log", None)
        writer = getattr(log, "log", None)
        if writer is None:
            return
        try:
            writer(f"[agent] {type(exc).__name__}: {exc}\n"
                   + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        except Exception:
            pass

    async def open_agent(self, key):
        from .agent import AgentConfig, AgentConfigurationError, AgentSession, create_model
        from .agent_executor import RobotExecutor
        from .agent_skills import SkillsLibrary, default_skills_root
        from .session_log import create_session_log
        from .roles import load_role
        from .config import ConfigError, agent_fallbacks, load as load_config
        try:
            fallbacks = agent_fallbacks(load_config(self.config_path))
        except ConfigError as exc:
            raise AgentConfigurationError(f"Configuration error: {exc}; no model request was sent") from None
        try:
            role = load_role(key["role"]) if key.get("role") else None
        except (OSError, SecurityError) as exc:
            raise AgentConfigurationError(f"Cannot load role: {exc}; no model request was sent") from None
        mcp_config = (str(role.mcp_config) if role is not None and role.mcp_config.is_file()
                      else key["mcpConfig"] or None if role is None else None)
        workspace = Path(key["workspaceDir"]).absolute() if key["workspaceDir"] else None
        if key["enableShell"] and workspace is None:
            raise AgentConfigurationError("Shell tools require a workspace; no model request was sent")
        if key["allowShell"] and not key["enableShell"]:
            raise AgentConfigurationError("allowShell requires enableShell; no model request was sent")
        if key["allowFileWrites"] and workspace is None:
            raise AgentConfigurationError("File writes require a workspace; no model request was sent")
        config = AgentConfig(model=key["model"] or fallbacks["model"],
                             base_url=key["baseUrl"] or fallbacks["base_url"],
                             api_key_env=key["apiKeyEnv"] or fallbacks["api_key_env"],
                             api_key=fallbacks["api_key"], timeout=key["timeout"],
                             request_limit=key["maxRequests"], tool_calls_limit=key["maxToolCalls"],
                             history_turns=key["historyTurns"], history_bytes=key["maxHistoryBytes"],
                             max_context_tokens=key.get("maxContextTokens"),
                             context_reserve_tokens=key.get("contextReserveTokens", 2048),
                             context_summarize=key["summarizeContext"],
                             summary_target_tokens=key["summaryTargetTokens"],
                             summary_keep_recent_turns=key["summaryKeepRecentTurns"],
                             allow_actions=key["allowActions"],
                             allow_shell=key["allowShell"], allow_file_writes=key["allowFileWrites"],
                             mcp_config=mcp_config,
                             allow_mcp_tools=key["allowMcpTools"],
                             prompt_file=key.get("promptFile") or None,
                             auto_stats=key.get("autoStats", True),
                             context_bytes=key.get("contextBytes", 4 * 1024),
                             intent_mode=key.get("intent") or "auto",
                             sandbox_mode=key.get("sandbox") or "auto",
                             enable_web=key.get("enableWeb", False),
                             allow_web=key.get("allowWeb", False),
                             search_endpoint=key.get("searchEndpoint") or "",
                             dnfs_config=key.get("dnfsConfig") or None,
                             dnfs_prompts=key.get("dnfsPrompts") or None,
                             dnfs_root=key.get("dnfsRoot"),
                             debug_tool_errors=key.get("debugToolErrors", False))
        from .mcp_client import load_servers
        try:
            mcp_servers = load_servers(config.mcp_config)
        except Exception as exc:
            raise AgentConfigurationError(
                f"Cannot load MCP configuration: {exc}; no model request was sent") from None
        model, client = create_model(config)
        executor = None
        session_log = None
        try:
            session_log = create_session_log(enabled=self.enable_session_log, robot=key["robot"],
                                             model=config.model, mode="serve",
                                             role=role.name if role is not None else "")
            skills_dir = role.skills_dir if role is not None else (key["skillsDir"] or default_skills_root())
            skills = SkillsLibrary(skills_dir, required=role is not None or key["skillsDir"] is not None)
            if self.gui_executor is not None:
                sim = self.active_rig
            else:
                structure = await asyncio.to_thread(read_file, key["robot"]) if key.get("robot") else None
                sim = await asyncio.to_thread(_world_rig, key.get("world"), structure,
                                              cached_world=key.get("cachedWorld", False),
                                              structure_base=Path(key["robot"]).parent if key.get("robot") else None)
            executor = RobotExecutor(key["robot"], module_paths=key["modulePaths"] or None,
                                     camera_src_root=key["cameraSrcDir"], scripts_dir=key["scriptsDir"],
                                     structure_base=key["scriptsDir"] if "dnfsRoot" in key else None,
                                     allow_hardware=key["allowHardware"], read_vars=key["readVars"],
                                     camera_vars=key["cameraVars"], vars=key["vars"], skills=skills,
                                     sim=sim, shared_owner=self.gui_executor,
                                     parallel_depth=key.get("parallelDepth", "shared"),
                                     parallel_yield=key.get("parallelYield", "row"),
                                     parallel_wait=key.get("parallelWait", "blocking"),
                                     workspace_dir=workspace, enable_shell=key["enableShell"],
                                     sandbox=config.sandbox_mode, debug_tool_errors=config.debug_tool_errors)

            async def confirm(name, arguments):
                reply = await self.ask_client("confirm", {"tool": name, "arguments": arguments})
                return isinstance(reply, dict) and reply.get("approved") is True

            session = AgentSession(executor, model, config, confirm=confirm, read_vars=key["readVars"],
                                   camera_vars=key["cameraVars"], skills=skills, session_log=session_log,
                                   workspace=workspace is not None, enable_shell=key["enableShell"],
                                   mcp_servers=mcp_servers, role=role)
            return {"session": session, "client": client, "rig": sim}
        except BaseException as exc:
            try:
                if executor is not None:
                    await executor.close()
            finally:
                if session_log is not None:
                    session_log.close()
                await client.close()
            if isinstance(exc, SecurityError):
                raise AgentConfigurationError(f"Cannot load skills configuration: {exc}; no model request was sent") from None
            raise

    async def close_agent(self):
        # Retain ownership until both resources finish closing.
        agent = self.agent
        if agent is None:
            return

        async def close():
            try:
                for resource in (agent["session"], agent["client"]):
                    try:
                        await resource.close()
                    except BaseException as exc:
                        print(f"pymybot serve: agent cleanup: {type(exc).__name__}", file=sys.stderr)
            finally:
                self.agent = self.agent_key = None
                if self.gui_executor is None:
                    self.active_rig = None
                elif self.gui_executor.stop_event.is_set():
                    await self._close_gui()
                self.notify("session", self.status())
        cancelled = False
        while self.agent is agent:
            try:
                await self.finish(asyncio.create_task(close()))
                break
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def m_agent_reset(self, ident, params, cancel):
        clear_history = params.flag("clearHistory")
        role_name = params.text("role", cap=64)
        if self.agent_lock.locked():
            raise RpcError(BUSY, "Cancel the running agent turn first")
        async with self.agent_lock:
            try:
                active_role = getattr(self.agent["session"], "role", None) if self.agent is not None else None
                if active_role is not None:
                    role_name = active_role.name
                await self.close_agent()
                if clear_history and role_name:
                    from .roles import clear_role_history
                    await asyncio.to_thread(clear_role_history, role_name)
            finally:
                if self.owner == "agent":
                    self.owner = None
        return self.status()

    async def m_shutdown(self, ident, params, cancel):
        self.closing = True
        return {}

    async def shutdown(self):
        self.closing = True
        task, self._sim_task = self._sim_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for ident in list(self.requests):
            self.cancel({"id": ident})
        for call in list(self.client_calls.values()):
            if not call.future.done():
                call.future.set_result(None)
        current = asyncio.current_task()
        pending = [task for task in self.tasks if task is not current]
        if pending:
            await asyncio.wait(pending, timeout=35)
        try:
            await self.deactivate()
        finally:
            try:
                async with self.agent_lock:
                    try:
                        await self.close_agent()
                        await self._close_gui()
                    finally:
                        if self.owner == "agent":
                            self.owner = None
            finally:
                await asyncio.to_thread(self.worker.shutdown, wait=True)


def _reader(fd, queue, loop):
    """Read JSONL from a raw file descriptor without holding a buffered-I/O lock.

    ``sys.stdin.buffer.readline`` keeps the BufferedReader lock while it waits
    for the next line. The main thread may exit on ``shutdown`` while the parent
    still holds the pipe open; finalizing the interpreter then aborts with
    ``_enter_buffered_busy`` because a daemon thread owns that lock. Raw
    ``os.read`` lets the daemon block in the kernel instead, so interpreter
    shutdown stays quiet even when the client never closes stdin.
    """
    def put(item):
        loop.call_soon_threadsafe(queue.put_nowait, item)

    pending = b""
    discarding = False

    def emit(line):
        nonlocal discarding
        if discarding:
            discarding = False
            put(ValueError("Message exceeds the line limit"))
            return
        if len(line) > MAX_LINE:
            put(ValueError("Message exceeds the line limit"))
            return
        if not line.strip():
            return
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            # One bad byte must answer PARSE_ERROR, not end the reader thread
            # (which would shut the server down without any JSON-RPC reply).
            put(ValueError("Message is not valid UTF-8"))
            return
        put(text)

    try:
        while True:
            chunk = os.read(fd, 64 * 1024)
            if not chunk:
                if discarding:
                    put(ValueError("Message exceeds the line limit"))
                elif pending:
                    emit(pending)
                break
            pending += chunk
            while True:
                newline = pending.find(b"\n")
                if newline < 0:
                    break
                line, pending = pending[:newline], pending[newline + 1:]
                emit(line)
            if len(pending) > MAX_LINE:
                pending = b""
                discarding = True
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        print(f"pymybot serve: stdin: {exc}", file=sys.stderr)
    finally:
        try:
            put(None)
        except RuntimeError:
            pass


async def _main(out, stop, enable_agent, enable_session_log, config_path=None):
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    server = Server(out, stop, enable_agent=enable_agent, enable_session_log=enable_session_log,
                    config_path=config_path)
    threading.Thread(target=_reader, args=(sys.stdin.fileno(), queue, loop), name="serve-stdin", daemon=True).start()

    async def watch_stop():
        while not stop.is_set() and not server.closing:
            await asyncio.sleep(0.05)
        queue.put_nowait(None)

    watcher = loop.create_task(watch_stop())
    try:
        await server.serve(queue)
    finally:
        watcher.cancel()
    return {"stopped": stop.is_set()}


def run_server(stop, *, enable_agent=True, enable_session_log=True, config_path=None):
    """Serve on the original stdout; fd 1 points at stderr until return."""
    sys.stdout.flush()
    sys.__stdout__.flush()
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    out = open(os.dup(protocol_fd), "w", encoding="utf-8", newline="\n")
    try:
        return asyncio.run(_main(out, stop, enable_agent, enable_session_log, config_path))
    finally:
        out.close()
        os.dup2(protocol_fd, 1)
        os.close(protocol_fd)
