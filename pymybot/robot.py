from __future__ import annotations

import copy
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .actions import ActionRunner, check_parallel_depth, check_parallel_wait, check_parallel_yield
from .errors import BudgetExceeded, DriverError, ScriptError
from .expr import Expression, expr_body
from .hardware import Alias, Budget, DriverVariable, FLOW, Metadata, NativeStopEvent, Number, Registry, parse_digits, safe_ident
from .include import expand_includes, with_public_reflexes
from .matrix import Matrix, parse_matrices
from .paths import asset_path
from .security import read_file
from .sql import apply_statement, load_structure, parse_sql

MAX_SCRIPT_BYTES = 8 * 1024 * 1024
MAX_BINDING_BYTES = 64 * 1024


def check_script(text):
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_SCRIPT_BYTES or "\x00" in text:
        raise ScriptError("Script must be UTF-8 text without NUL and at most 8 MiB")
    return text


class _MonsterAnimation:
    """Drive a monster child robot's walk-script loop while its AI is moving.

    Monster steering lives in ``SimWorld`` and only commands the system motion
    hold, so the model's forward-key animation needs a companion worker. The
    worker cancels the loop when the AI stops and optionally runs the rule's
    ``final`` script (for example stand) once. It deliberately skips actors that
    already own a ``.mt`` Daemon, so legacy script-driven scenes keep their
    existing worker without competing writers.
    """

    def __init__(self, ident, child, walk_text, walk_base, final_text=None, final_base=None, vars=None):
        self.ident = ident
        self.child = child
        self.walk_text = walk_text
        self.walk_base = walk_base
        self.final_text = final_text
        self.final_base = final_base
        self.vars = dict(vars or {})
        world = getattr(child.sim, "world", None)
        self.rest_targets = list(world.targets) if world is not None and world.targets else []
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._monitor, name=f"pymybot-monster-{self.ident}",
                                        daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5.0)

    def _is_moving(self):
        world = self.child.sim.world
        if world is None:
            return False
        with world._lock:
            return (world.vx * world.vx + world.vz * world.vz > 1e-4
                    or abs(world.yaw_rate) > 0.02)

    def _reset_pose(self):
        world = getattr(self.child.sim, "world", None)
        if world is None or not self.rest_targets:
            return
        with world._lock:
            world.targets[:len(self.rest_targets)] = self.rest_targets

    def _run_walk(self, cancel):
        while not cancel.is_set() and not self._stop.is_set() and self.child.state == "Active":
            try:
                self.child.run(self.walk_text, base_dir=self.walk_base, vars=self.vars,
                               timeout=24 * 3600, cancel=cancel)
            except BudgetExceeded:
                break
            except Exception:
                # A broken animation must not spin the worker or stop the scene.
                self._stop.wait(0.2)
                break
            if cancel.is_set() or self._stop.is_set():
                break
            time.sleep(0.02)

    def _monitor(self):
        runner = cancel = None
        while not self._stop.is_set():
            if runner is not None and not runner.is_alive():
                runner = cancel = None
            moving = self.child.state == "Active" and self._is_moving()
            if moving and runner is None:
                cancel = threading.Event()
                runner = threading.Thread(target=self._run_walk, args=(cancel,),
                                          name=f"pymybot-monster-walk-{self.ident}", daemon=True)
                runner.start()
            elif not moving and runner is not None:
                cancel.set()
                runner.join(timeout=2.0)
                runner = cancel = None
                if not self._stop.is_set() and not self._is_moving():
                    if self.final_text and self.child.state == "Active":
                        try:
                            self.child.run(self.final_text, base_dir=self.final_base,
                                           timeout=10, cancel=self._stop)
                        except Exception:
                            self._reset_pose()
                    else:
                        self._reset_pose()
            self._stop.wait(0.03)
        if cancel is not None:
            cancel.set()
        if runner is not None:
            runner.join(timeout=2.0)


def check_bindings(values):
    """Validate structure overrides: name → text, applied to Alias/Vars rows."""
    if values is None:
        return {}
    if not isinstance(values, dict):
        raise ScriptError("Variable bindings must be a name→text mapping")
    result = {}
    for name, value in values.items():
        safe_ident(name)
        if not isinstance(value, str) or "\x00" in value:
            raise ScriptError(f"Binding for '{name}' must be text without NUL")
        if len(value.encode("utf-8")) > MAX_BINDING_BYTES:
            raise ScriptError(f"Binding for '{name}' exceeds {MAX_BINDING_BYTES} bytes")
        result[name] = value
    return result


def module_roots(paths=None):
    if paths is None:
        configured = os.environ.get("BOT4CJ_MODULE_PATH", "")
        paths = [p for p in configured.split(os.pathsep) if p]
        if not paths:
            paths = [asset_path("modules")]
    if isinstance(paths, (str, Path)):
        paths = [paths]
    roots = list(dict.fromkeys(Path(p).resolve() for p in paths))
    if not roots or any(not p.is_dir() for p in roots):
        raise ScriptError("Module roots must be existing directories")
    return roots


class Robot:
    def __init__(self, sql_text, *, module_paths=None, camera_src_root=None, stop_event=None, allow_hardware=False,
                 vars=None, sim=None, world_spec=None, base_dir=None, structure_expander=None,
                 _scene_child=False, _module_resolver=None, _instance_modules=None, _script_roots=None):
        self._base_dir = Path(base_dir).absolute() if base_dir is not None else None
        self._script_roots = tuple(dict.fromkeys(
            ([self._base_dir] if self._base_dir is not None else [])
            + [Path(path).absolute() for path in (_script_roots or ())]))
        self.tables = load_structure(check_script(sql_text), base_dir=base_dir, expander=structure_expander)
        self.bindings = check_bindings(vars)
        self.module_paths = module_roots(module_paths)
        self.registry = Registry()
        self.stop_event = stop_event if stop_event is not None else NativeStopEvent()
        self.camera_src_root = camera_src_root
        self.allow_hardware = allow_hardware
        if sim is None and world_spec is not None:
            # A world spec owns the space and the physics; the structure owns
            # the topology, so the two are merged into the rig here.
            from .sim import build_rig_from_spec
            sim = build_rig_from_spec(world_spec, structure=sql_text, instance_modules=_instance_modules,
                                      structure_base=self._base_dir)
        self.sim = sim
        self._scene_child = _scene_child
        self._module_resolver = _module_resolver
        self._instance_modules = dict(_instance_modules or {})
        self._instance_robots = {}
        for ident, (path, text, rig, modules) in getattr(sim, "instances", {}).items():
            try:
                child_modules = path.parent / "modules"
                roots = self.module_paths
                if modules is not None:
                    roots = [child_modules if child_modules.is_dir() else path.parent]
                child = Robot(text, module_paths=roots, sim=rig, base_dir=path.parent,
                              _scene_child=True, _module_resolver=self._module_resolver,
                              _instance_modules=modules, _script_roots=self._script_roots)
                child.structure_path = str(path)
                child._validate(child.tables)
            except Exception as exc:
                raise ScriptError(f"instance {ident!r}: {exc}") from exc
            self._instance_robots[ident] = child
        self._monster_animations = []
        for ident, child in self._instance_robots.items():
            animation = self._monster_animation_plan(ident, child)
            if animation is not None:
                self._monster_animations.append(animation)
        self._structure_sql = sql_text
        self.hal = self._make_hal()
        self.state = "Loaded"
        self.structure_path = ""
        self.deactivate_grace_ms = 30000
        # Abort is deliberately faster than ordinary deactivation: stop workers
        # promptly, give each driver a bounded safe() window, then release.
        self.abort_grace_ms = 2000
        self.safe_timeout_ms = 2000
        self.safe_budget_ms = 5000
        self.aborted = False
        self.abort_reason = ""
        self._abort_receipt = None
        self._lock = threading.RLock()
        self._targets = threading.Condition()
        self._target_ticks = 0
        self._targets_paused = True
        self._pending_teardown = None
        self._metas = {}

    def _make_hal(self):
        from .hal import HALManager
        from .sim import build_robot_rig

        return HALManager(camera_src_root=self.camera_src_root, sim=self.sim,
                          realtime_sim=not self._scene_child and not self._instance_robots,
                          simulation_only=self._scene_child,
                          sim_factory=lambda: build_robot_rig(self._structure_sql))

    @classmethod
    def from_file(cls, path, **kwargs):
        path = Path(path)
        with path.open("rb") as stream:
            data = stream.read(MAX_SCRIPT_BYTES + 1)
        if len(data) > MAX_SCRIPT_BYTES:
            raise ScriptError("Structure script exceeds 8 MiB")
        kwargs.setdefault("base_dir", path.absolute().parent)
        robot = cls(data.decode("utf-8"), **kwargs)
        robot.structure_path = str(path)
        return robot

    def _module(self, relative):
        part = Path(relative)
        if part.is_absolute() or ".." in part.parts or "\\" in relative or ":" in relative:
            raise ScriptError(f"Module path escapes root: {relative}")
        materialised = self._instance_modules.get(relative)
        if materialised is not None:
            return materialised
        if self._module_resolver is not None:
            # A remote materialiser returns a path inside its own cache; a child
            # robot must never reach a neighbouring robot's drivers.
            return self._module_resolver(relative)
        for root in self.module_paths:
            candidate = root / part
            if candidate.is_file():
                current = root
                for segment in part.parts:
                    current = current / segment
                    if current.is_symlink():
                        raise ScriptError(f"Symlink module rejected: {candidate}")
                return candidate
        raise ScriptError(f"Lua module not found: {relative}")

    def _driver(self, name):
        safe_ident(name)
        # Materialised scene instances keep their own driver copies under
        # ``modules/`` relative to the instance folder; consult that mapping
        # first so resolution does not depend on the folder layout on disk.
        for suffix in (".py", ".lua"):
            materialised = self._instance_modules.get(f"modules/{name}{suffix}")
            if materialised is not None and Path(materialised).is_file():
                return Path(materialised)
        for root in self.module_paths:
            for suffix in (".py", ".lua"):
                candidate = root / (name + suffix)
                if candidate.is_symlink():
                    raise ScriptError(f"Symlink module rejected: {candidate}")
                if candidate.is_file():
                    return candidate
        raise ScriptError(f"Driver module not found: {name}.py or {name}.lua")

    @staticmethod
    def _rows(tables):
        result = {}
        for table in tables.values():
            if table.name == "Action":
                continue
            if "name" not in table.header:
                raise ScriptError(f"Table '{table.name}' has no 'name' column")
            index = table.header.index("name")
            for row in range(1, len(table.rows)):
                name = safe_ident(table.rows[row][index])
                if name in result:
                    raise ScriptError(f"Duplicate hardware variable name '{name}'")
                result[name] = (table, row)
        return result

    def _bound(self, name, value):
        """Structure Alias/Vars rows may be overridden before build; other tables may not."""
        return self.bindings.get(name, value)

    def _validate(self, tables):
        rows = self._rows(tables)
        earlier = set()
        uart_paths = {}
        claims = {}
        paths = {}
        checked_python = set()
        for name, (table, row) in rows.items():
            values = {col: table.inherited(row, j) for j, col in enumerate(table.header)}
            if table.name in {"I2C", "SPI", "UART"}:
                paths[name] = values.get("path", "")
            elif table.name == "HTTP":
                paths[name] = values.get("base", "")
            if table.name not in {"Alias", "Vars", "Daemon"}:
                path = self._driver(table.name)
                if path.suffix == ".py" and path not in checked_python:
                    from .native import compile_driver
                    compile_driver(path)
                    checked_python.add(path)
            if table.name == "Daemon":
                from .daemon import validate_config
                config = validate_config({k: v for k, v in values.items() if v != "-"})
                if "chunk" not in config:
                    target = config["target"]
                    if target in rows:
                        if rows[target][0].name in {"Alias", "Vars", "Daemon"}:
                            raise ScriptError(f"Daemon target '{target}' must be a driver or public Reflex")
                    elif target in tables.reflexes:
                        pass
                    elif target.endswith(".mt"):
                        self._resolve_daemon_script(target)
                    else:
                        raise ScriptError(f"Unknown Daemon target '{target}': expected driver, public Reflex, or relative .mt script")
                    earlier.add(name)
                    continue
                self._module(config["chunk"])
                drivers = [config["driver"]] if "driver" in config else []
                drivers.extend(device.split("@", 1)[0] for device in config.get("devices", "").split("|") if device)
                for driver in drivers:
                    if self._driver(driver).suffix != ".lua":
                        raise ScriptError(f"Lua daemon requires a Lua driver, not Python: {driver}")
            if table.name == "Alias" and "alias" not in values:
                raise ScriptError("Alias matrix has no 'alias' column")
            if table.name == "Vars":
                if "value" not in values:
                    raise ScriptError("Vars matrix has no 'value' column")
                Number(name, self._bound(name, values["value"]), self.registry.resolve_number,
                       precision=parse_digits(values.get("precision"), name=name, column="precision"),
                       round_to=parse_digits(values.get("round"), name=name, column="round"))
            seen = {"controller": set(), "trigger": set()}
            for col, value in values.items():
                flow = FLOW.fullmatch(col)
                if flow and value != "-":
                    kind = flow.group(1)
                    if value in seen[kind]:
                        raise ScriptError(f"'{name}' declares {kind} '{value}' more than once")
                    if value not in earlier:
                        raise ScriptError(f"{kind} '{value}' must be defined before '{name}'")
                    if rows[value][0].name in {"Alias", "Vars"}:
                        raise ScriptError(f"Scalar '{value}' cannot be a {kind} target")
                    if kind == "trigger" and (value in {"mode", "result", "message"} or value in values):
                        raise ScriptError(f"Trigger name '{value}' collides with metadata")
                    seen[kind].add(value)
                elif col != "name" and not flow and table.name not in {"Alias", "Vars"}:
                    body = expr_body(value)
                    refs = Expression(body).identifiers if body is not None else ({value[1:]} if value.startswith("$") else set())
                    for target in refs:
                        if target not in rows:
                            raise ScriptError(f"'{name}' references undefined variable '{target}'")
            if table.name == "Daemon" and values.get("sources", "-") != "-":
                for source in re.split(r"[,|]", values["sources"]):
                    source = source.strip()
                    if source not in earlier or rows[source][0].name != "Daemon":
                        raise ScriptError(f"Daemon source '{source}' must name a previously declared daemon")
            proto = values.get("proto", "")
            path = values.get("path", "")
            if proto != "virt" and path and (table.name == "UART" or (table.name == "Daemon" and proto == "uart")):
                if path in uart_paths:
                    raise ScriptError(f"UART path '{path}' has multiple independent consumers: {uart_paths[path]}, {name}")
                uart_paths[path] = name
            consumers = []
            if table.name not in {"Alias", "Vars", "Daemon"}:
                bus = next((values[c][1:] for c in ("I2C", "SPI", "UART", "HTTP") if values.get(c, "").startswith("$")), None)
                if bus:
                    consumers.append((table.name, paths.get(bus, bus), values.get("address", ""), name))
            elif table.name == "Daemon" and proto != "virt" and values.get("sources", "-") == "-":
                if values.get("driver", "-") != "-":
                    consumers.append((values["driver"], path, values.get("addr", ""), name))
                for index, device in enumerate(config.get("devices", "").split("|")):
                    if device:
                        driver, address, *_ = device.split("@")
                        consumers.append((driver, path, address, f"{name}[{index}]"))
            for driver, bus_path, address, consumer in consumers:
                path = self._module(driver + ".lua") if table.name == "Daemon" else self._driver(driver)
                # Bounded read, matching native.compile_driver's 8 MiB ceiling.
                with path.open("rb") as stream:
                    raw = stream.read(MAX_SCRIPT_BYTES + 1)
                if len(raw) > MAX_SCRIPT_BYTES:
                    raise ScriptError(f"Driver source exceeds {MAX_SCRIPT_BYTES} bytes: {path}")
                source = raw.decode("utf-8")
                if not re.search(r"^[ \t]*SINGLE_CONSUMER\b", source, re.MULTILINE):
                    continue
                try:
                    address = str(int(address, 16 if address.lower().startswith("0x") else 10))
                except ValueError:
                    pass
                key = (bus_path, address)
                if key in claims:
                    raise ScriptError(f"Single-consumer conflict: '{consumer}' and '{claims[key]}'")
                claims[key] = consumer
            earlier.add(name)
        if getattr(tables, "reflexes", None):
            from .compiler.sema import check_matrices
            check_matrices(list(tables.reflexes.values()), tables, library=True)
        return rows

    def _new_runtime(self, **kwargs):
        from .runtime import LuaState
        return LuaState(self.module_paths, self.hal, self.stop_event, allow_hardware=self.allow_hardware, **kwargs)

    def _new_python_runtime(self):
        from .native import PythonState
        return PythonState(self.module_paths, self.hal, self.stop_event, allow_hardware=self.allow_hardware)

    def _assemble(self, rows, names):
        created = []
        for name, (table, row) in rows.items():
            if name not in names:
                continue
            values = {col: table.inherited(row, j) for j, col in enumerate(table.header)}
            if table.name == "Alias":
                var = Alias(name, self._bound(name, values["alias"]))
            elif table.name == "Vars":
                var = Number(name, self._bound(name, values["value"]), self.registry.resolve_number,
                             precision=parse_digits(values.get("precision"), name=name, column="precision"),
                             round_to=parse_digits(values.get("round"), name=name, column="round"))
            elif table.name == "Daemon":
                from .daemon import DaemonVariable
                var = DaemonVariable(name, {k: v for k, v in values.items() if v != "-"},
                                     self.registry, self._new_runtime, self.stop_event, dispatch=self._target_tick)
            else:
                meta = Metadata(table, row, self.registry)
                controllers, triggers = [], []
                for col, value in values.items():
                    flow = FLOW.fullmatch(col)
                    if flow and value != "-":
                        (controllers if flow.group(1) == "controller" else triggers).append(self.registry.require(value))
                        self.registry.flow_refs.add(value)
                path = self._driver(table.name)
                factory = self._new_python_runtime if path.suffix == ".py" else self._new_runtime
                var = DriverVariable(name, path, meta, controllers, triggers, factory)
                self._metas[name] = meta
            self.registry.add(var)
            created.append(name)
        for name in created:
            if name in self._metas:
                self._metas[name].seed()
        return created

    def _resume_targets(self):
        with self._targets:
            self._targets_paused = False
            self._targets.notify_all()

    def _resolve_daemon_script(self, relative):
        """Resolve a Daemon action-script target under the trusted script roots."""
        from .include import validate_include_path
        validate_include_path(relative)
        parts = tuple(relative.split("/"))
        roots = self._script_roots or ((self._base_dir,) if self._base_dir is not None else ())
        seen = set()
        for root in roots:
            base = Path(root)
            variants = [parts]
            if base.name != "scripts":
                variants.append(("scripts",) + parts)
            elif parts[0] == "scripts" and len(parts) > 1:
                variants.append(parts[1:])
            for variant in variants:
                current = base
                rejected = False
                for part in variant:
                    current = current / part
                    if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                        rejected = True
                        break
                if rejected or current in seen:
                    continue
                seen.add(current)
                try:
                    if current.is_file():
                        return current
                except OSError:
                    continue
        raise ScriptError(f"Daemon script not found in script roots: {relative!r}")

    def _run_daemon_script(self, relative, budget):
        path = self._resolve_daemon_script(relative)
        text = check_script(read_file(path, cap=MAX_SCRIPT_BYTES, check=budget.check))
        matrices = expand_includes(parse_matrices(text), path.parent, {})
        matrices = with_public_reflexes(matrices, self.tables.reflexes)
        runner = ActionRunner(self.registry, budget, echo=False)
        runner.declare_scalars(matrices)
        outputs = runner.run(matrices)
        last = outputs[-1] if outputs else None
        result = dict(last) if isinstance(last, dict) else {}
        result.setdefault("result", "OK")
        return result

    def _target_tick(self, daemon):
        # Robot.run holds the lifecycle lock for the entire foreground script.
        # Don't queue behind it: a script can itself be waiting on a sample.
        with self._targets:
            while self._targets_paused and not daemon.stopping:
                self._targets.wait(0.025)
            if daemon.stopping:
                raise BudgetExceeded("Daemon stopped")
            self._target_ticks += 1
        try:
            budget = Budget(self.stop_event, 30, daemon.cancel)
            drivers = [v for v in self.registry.values() if isinstance(v, DriverVariable)]
            for driver in drivers:
                driver.budget = budget
            try:
                with self.registry.session():
                    budget.check()
                    target = self.registry.get(daemon.target)
                    if isinstance(target, DriverVariable):
                        result = target.play({})
                    elif target is None and daemon.target in self.tables.reflexes:
                        runner = ActionRunner(self.registry, budget, echo=False)
                        result = runner.invoke_reflex(daemon.target, self.tables.reflexes)
                    elif target is None and daemon.target.endswith(".mt"):
                        result = self._run_daemon_script(daemon.target, budget)
                    else:
                        raise ScriptError(f"Invalid Daemon target '{daemon.target}'")
                    budget.check()
                    return result
            finally:
                for driver in drivers:
                    driver.budget = None
        finally:
            with self._targets:
                self._target_ticks -= 1
                self._targets.notify_all()

    def _monster_animation_plan(self, ident, child):
        """Resolve the forward-key walk/final scripts for an AI monster child."""
        world = getattr(self.sim, "world", None)
        agents = getattr(world, "_monster_agents", ())
        if not any(agent.ident == ident and agent.world is child.sim.world for agent in agents):
            return None
        # Legged monsters get their walk cycle directly from SimWorld's
        # presentation layer. Skipping the per-instance MT worker avoids a
        # background thread and Lua driver traffic for every monster, which
        # dominates CPU in crowded scenes. Non-legged monsters keep the script
        # animation path as a fallback.
        child_world = getattr(getattr(child, "sim", None), "world", None)
        shape = getattr(child_world, "shape", None)
        legs = getattr(shape, "legs", ())
        joint_ids = {joint.id for joint in getattr(shape, "joints", ())}
        if legs and all(len(leg.joints) >= 3 and all(joint_id in joint_ids
                                                       for joint_id in leg.joints[:3])
                        for leg in legs):
            return None
        # A legacy structure with its own `.mt` Daemon already animates this
        # actor; running a second script would fight for the same bus.
        for _name, (table, row) in child._rows(child.tables).items():
            if table.name != "Daemon" or "target" not in table.header:
                continue
            target = table.inherited(row, table.header.index("target"))
            if isinstance(target, str) and target.endswith(".mt"):
                return None
        rules = [rule for rule in getattr(child.sim, "event_rules", ())
                 if rule.event in ("key", "combo") and rule.mode == "keep"
                 and rule.script and rule.move.get("forward", 0) > 0]
        rule = next((item for item in rules
                     if item.event == "key" and item.key.lower() == "w"), None)
        if rule is None and rules:
            rule = rules[0]
        if rule is None:
            return None
        try:
            path = child._resolve_daemon_script(rule.script)
            walk_text = read_file(path, cap=MAX_SCRIPT_BYTES)
        except (OSError, ScriptError, ValueError):
            return None
        final_text = final_base = None
        if rule.final:
            try:
                final_path = child._resolve_daemon_script(rule.final)
                final_text = read_file(final_path, cap=MAX_SCRIPT_BYTES)
                final_base = str(final_path.parent)
            except (OSError, ScriptError, ValueError):
                pass
        return _MonsterAnimation(ident, child, walk_text, str(path.parent),
                                 final_text, final_base, rule.vars)

    def _start_monster_animations(self):
        for animation in getattr(self, "_monster_animations", ()):
            animation.start()

    def _stop_monster_animations(self):
        for animation in getattr(self, "_monster_animations", ()):
            animation.stop()

    def active(self):
        if not self._instance_robots:
            return self._activate()
        with self._lock:
            gate = threading.Event()
            self._activate(start_gate=gate)
            try:
                for ident, child in self._instance_robots.items():
                    Budget(self.stop_event).check()
                    try:
                        child._activate(start_gate=gate)
                    except Exception as exc:
                        raise DriverError(f"instance {ident!r}: {exc}") from exc
                Budget(self.stop_event).check()
                self.sim.start_clock(self)
                gate.set()
                self._start_monster_animations()
            except BaseException:
                self._stop_monster_animations()
                if self.stop_event.is_set():
                    self.abort("activation-stopped")
                else:
                    self.deactivate()
                raise
        return self

    def _activate(self, *, start_gate=None):
        with self._lock:
            if self.aborted or self.state == "Aborted":
                raise ScriptError("Robot was aborted; create a new Robot to resume control")
            if self.state in {"Active", "Deactivating", "Aborting"}:
                raise ScriptError(f"Cannot activate robot in state {self.state}")
            rows = self._validate(self.tables)
            if self.state == "Inactive":
                if ((self._pending_teardown is not None and self._pending_teardown.is_alive())
                        or any(var.kind == "daemon" and not var._done.is_set() for var in self.registry.values())):
                    raise DriverError("Cannot reactivate while a daemon worker is still exiting")
                self.hal = self._make_hal()
            self.registry = Registry()
            self._metas = {}
            self.state = "Active"
            try:
                self._assemble(rows, set(rows))
                for var in self.registry.values():
                    Budget(self.stop_event).check()
                    if start_gate is not None and var.kind == "daemon":
                        var.build(start_gate=start_gate)
                    else:
                        var.build()
                self._resume_targets()
            except BaseException:
                if self.stop_event.is_set():
                    self.abort("activation-stopped")
                else:
                    self.deactivate()
                raise
        return self

    def _shutdown(self, *, safe_reason=None, grace_ms=None):
        """Stop workers, optionally call safe(), then destroy every variable.

        The caller owns ``self._lock`` and sets the final state. ``safe`` runs
        before destroy so a driver can still use its open handles.
        """
        variables = list(self.registry.values())
        daemons = [var for var in reversed(variables) if var.kind == "daemon"]
        grace = self.deactivate_grace_ms if grace_ms is None else grace_ms
        deadline = time.monotonic() + grace / 1000
        with self._targets:
            self._targets_paused = True
            for var in daemons:
                var.request_stop(deadline)
            self._targets.notify_all()
        failures = []
        targets = [var for var in daemons if getattr(var, "target", None) is not None]
        for var in targets:
            try:
                var.destroy()
            except Exception as exc:
                failures.append(str(exc))
        if any(not var._done.is_set() for var in targets):
            # A non-cooperative native call cannot be killed. Never close its
            # driver concurrently, even when the caller's grace period expired.
            def finish():
                for worker in targets:
                    worker._done.wait()
                self._release_devices(variables, safe_reason, [])

            self._pending_teardown = threading.Thread(target=finish, name="daemon-cleanup", daemon=True)
            self._pending_teardown.start()
            return (["safe() deferred until target worker exits"] if safe_reason else []), failures
        return self._release_devices(variables, safe_reason, failures)

    def _release_devices(self, variables, safe_reason, failures):
        safe_failures = self._safe_all(variables, safe_reason) if safe_reason is not None else []
        chunks = [v for v in reversed(variables) if v.kind == "daemon" and getattr(v, "target", None) is None]
        for var in chunks + [var for var in reversed(variables) if var.kind != "daemon"]:
            try:
                var.destroy()
            except Exception as exc:
                failures.append(str(exc))
        self.hal.close()
        return safe_failures, failures

    def _safe_all(self, variables, reason):
        failures = []
        candidates = [var for var in reversed(variables)
                      if var.kind in {"python", "lua"} and var.has_safe()]
        # Give every driver its own bounded safe() window; a fixed 5s total
        # silently skipped most drivers on a robot with several devices.
        budget = max(self.safe_budget_ms / 1000,
                     len(candidates) * self.safe_timeout_ms / 1000)
        deadline = time.monotonic() + budget
        for var in candidates:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failures.append("safe() budget exhausted before all drivers ran")
                break
            try:
                var.safe(reason, timeout=min(self.safe_timeout_ms / 1000, remaining))
            except Exception as exc:
                message = str(exc).replace("\n", " ")[:512]
                failures.append(f"{var.name}: {message or type(exc).__name__}")
        return failures

    def _stop_instance_robots(self, reason=None):
        children = tuple(self._instance_robots.values())
        if not children:
            return [], []
        # Signal all workers before waiting for any one of them to exit.
        for robot in (self, *children):
            if reason is not None:
                robot.stop_event.set()
            for var in robot.registry.values():
                if var.kind == "daemon":
                    var.request_stop()
        safe_failures, destroy_failures = [], []
        for ident, child in reversed(tuple(self._instance_robots.items())):
            try:
                if reason is None:
                    child.deactivate()
                else:
                    receipt = child.abort(reason)
                    safe_failures.extend(f"{ident}: {error}" for error in receipt["safe_failures"])
                    destroy_failures.extend(f"{ident}: {error}" for error in receipt["destroy_failures"])
            except Exception as exc:
                destroy_failures.append(f"{ident}: {type(exc).__name__}: {str(exc)[:512]}")
        return safe_failures, destroy_failures

    def deactivate(self):
        with self._lock:
            if self.state in {"Loaded", "Inactive", "Aborted"}:
                return
            self.state = "Deactivating"
            try:
                self._stop_monster_animations()
                _, failures = self._stop_instance_robots()
                _, own_failures = self._shutdown()
                failures.extend(own_failures)
            finally:
                if self._instance_robots:
                    self.sim.stop_clock(self)
                self.state = "Inactive"
            if failures:
                print("Deactivate warnings: " + "; ".join(failures), file=sys.stderr)

    def abort(self, reason="operator"):
        """Best-effort stop: latch, call optional driver safe() hooks, then release.

        This is not a hardware emergency stop. It sets ``stop_event`` before
        taking the robot lock so a running cooperative action can unwind, then
        calls ``safe(data)`` on each active Python/Lua driver using a fresh,
        bounded budget. A blocking native call or uncooperative Python loop can
        still delay this method indefinitely.
        """
        # Set the flag before waiting for a running action to release the lock.
        self.stop_event.set()
        with self._lock:
            if self.state == "Aborted":
                return dict(self._abort_receipt or {"state": "Aborted", "aborted": True})
            if self.state == "Aborting":
                return dict(self._abort_receipt or {"state": "Aborting", "aborted": True})
            self.aborted = True
            self.abort_reason = str(reason)[:256]
            if self.state in {"Loaded", "Inactive"}:
                self.state = "Aborted"
                receipt = {"state": "Aborted", "aborted": True, "reason": self.abort_reason,
                           "safe_failures": [], "destroy_failures": []}
                self._abort_receipt = receipt
                return dict(receipt)
            self.state = "Aborting"
            safe_failures, destroy_failures = [], []
            try:
                self._stop_monster_animations()
                safe_failures, destroy_failures = self._stop_instance_robots(self.abort_reason)
                own_safe, own_destroy = self._shutdown(safe_reason=self.abort_reason, grace_ms=self.abort_grace_ms)
                safe_failures.extend(own_safe)
                destroy_failures.extend(own_destroy)
            except Exception as exc:
                destroy_failures.append(f"{type(exc).__name__}: {str(exc)[:512]}")
            finally:
                if self._instance_robots:
                    self.sim.stop_clock(self)
                self.state = "Aborted"
            receipt = {"state": "Aborted", "aborted": True, "reason": self.abort_reason,
                       "safe_failures": safe_failures, "destroy_failures": destroy_failures}
            self._abort_receipt = receipt
            return dict(receipt)

    def __enter__(self):
        return self.active()

    def __exit__(self, *exc):
        self.deactivate()

    def inject_driver(self, table, name):
        if self.state != "Loaded":
            raise ScriptError("Drivers must be injected before activation")
        safe_ident(table)
        safe_ident(name)
        if name in self._rows(self.tables):
            return
        if table in self.tables:
            target = self.tables[table]
            target.rows.append([name if col == "name" else "-" for col in target.header])
        else:
            self.tables[table] = Matrix(table, [["name"], [name]])

    def scene_robot(self, ident):
        """Return the already-activated robot for a non-primary scene instance."""
        child = self._instance_robots.get(ident)
        if child is None or child.state != "Active":
            raise ScriptError(f"Scene instance {ident!r} has no active robot")
        return child

    def run(self, script_text, *, base_dir=".", vars=None, timeout=180, cancel=None, backend="auto",
            parallel_depth="shared", parallel_yield="row", parallel_wait="blocking"):
        """Run MT. Opt in to parallel_wait='timer' only for pure Lua Timer drivers.

        Their HAL sleeps defer receipt delivery, not arbitrary Lua code. Use
        parallel_yield='action' to skip redundant pure Reflex return turns.
        """
        with self._lock:
            if self.state != "Active":
                raise ScriptError("Robot is not active")
            check_script(script_text)
            if backend not in {"auto", "interpreter", "llvm"}:
                raise ScriptError(f"Unknown execution backend {backend!r}")
            check_parallel_depth(parallel_depth)
            check_parallel_yield(parallel_yield)
            check_parallel_wait(parallel_wait)
            executable = None
            budget = Budget(self.stop_event, timeout, cancel)
            budget.check()
            if backend != "interpreter":
                from .compiler.backend import llvm_available, prepare
                if llvm_available():
                    executable = prepare(script_text, self.tables, base_dir, vars,
                                         parallel_depth=parallel_depth, parallel_yield=parallel_yield, parallel_wait=parallel_wait)
                elif backend == "llvm":
                    raise ScriptError("LLVM execution requires pymybot[compiler] and executable memory")
            matrices = (executable.matrices if executable is not None else
                        expand_includes(parse_matrices(script_text), Path(base_dir), vars))
            if executable is None:
                matrices = with_public_reflexes(matrices, self.tables.reflexes)
            with self.registry.session():
                runner = ActionRunner(self.registry, budget, parallel_depth=parallel_depth, parallel_yield=parallel_yield, parallel_wait=parallel_wait)
                runner.declare_scalars(matrices)
                for name, value in (vars or {}).items():
                    existing = self.registry.get(name)
                    scalar = existing is not None and existing.kind == "vars"
                    try:
                        var = Number(name, str(value), self.registry.resolve_number,
                                     precision=existing.precision if scalar else None,
                                     round_to=existing.round_to if scalar else None)
                    except ScriptError:
                        var = Alias(name, value)
                    self.registry.override(name, var)
                driver_vars = [var for var in self.registry.values() if isinstance(var, DriverVariable)]
                for var in driver_vars:
                    var.budget = budget
                try:
                    return runner.run(matrices) if executable is None else executable.run(runner)
                finally:
                    for var in driver_vars:
                        var.budget = None

    def query_sql(self, sql):
        statements = parse_sql(check_script(sql))
        if any(stmt.kind not in {"SELECT", "SHOW"} for stmt in statements):
            raise ScriptError("query_sql accepts only SELECT * and SHOW TABLES")
        output = []
        for stmt in statements:
            if stmt.kind == "SHOW":
                output.append(f"SHOW TABLES ({len(self.tables)}):")
                output.extend(f"  {name} ({len(table.rows) - 1} 行)" for name, table in self.tables.items())
                continue
            if stmt.table not in self.tables:
                raise ScriptError(f"Table '{stmt.table}' is not defined")
            table = self.tables[stmt.table]
            for column, value in stmt.where:
                if column not in table.header:
                    raise ScriptError(f"Table '{stmt.table}' has no '{column}' column")
            output.append("\t".join(table.header))
            count = 0
            for i in range(1, len(table.rows)):
                if all(table.inherited(i, table.header.index(c)) == v for c, v in stmt.where):
                    output.append("\t".join(table.inherited(i, j) for j in range(len(table.header))))
                    count += 1
            if not count:
                output.append("（0 行匹配）")
        return "\n".join(output)

    @staticmethod
    def _references(table, row):
        refs = set()
        for j, col in enumerate(table.header):
            if col == "name":
                continue
            value = table.inherited(row, j)
            if FLOW.fullmatch(col) and value != "-":
                refs.add(value)
            elif (table.name == "Daemon" and col == "target" and value != "-"
                  and ("chunk" not in table.header or table.inherited(row, table.header.index("chunk")) in {"-", ""})):
                refs.add(value)
            elif table.name == "Daemon" and col == "sources" and value != "-":
                refs.update(s.strip() for s in re.split(r"[,|]", value))
            elif value.startswith("$"):
                body = expr_body(value)
                refs.update(Expression(body).identifiers if body is not None else [value[1:]])
        return refs

    def _remove_variables(self, names, budget):
        removed = []
        rows = self._rows(self.tables)
        dependents = {name: set() for name in names}
        for name in names:
            for target in self._references(*rows[name]) & names:
                dependents[target].add(name)
        deadline = time.monotonic() + self.deactivate_grace_ms / 1000
        for name in names:
            budget.check()
            var = self.registry.require(name)
            if var.kind == "daemon":
                var.request_stop(deadline)
        order = [name for name in reversed(list(self.registry)) if name in names]
        pending = set(names)
        while pending:
            budget.check()
            ready = next((name for name in order if name in pending and not dependents[name] & pending), None)
            # Cyclic dependencies must finish teardown together before cancellation.
            batch = [ready] if ready is not None else [name for name in order if name in pending]
            for name in batch:
                var = self.registry.require(name)
                failure = None
                try:
                    var.destroy()
                except Exception as exc:
                    if var.kind == "daemon" and not var._done.is_set():
                        raise DriverError(f"Hot deletion failed at '{name}'; worker retained until exit: {exc}") from exc
                    failure = exc
                self.registry.remove(name)
                self._metas.pop(name, None)
                removed.append(name)
                pending.remove(name)
                for table in self.tables.values():
                    if "name" in table.header:
                        index = table.header.index("name")
                        table.rows[1:] = [[table.inherited(i, j) for j in range(len(table.header))]
                                          for i in range(1, len(table.rows)) if table.rows[i][index] != name]
                self._refresh_flow_refs()
                if failure is not None:
                    raise DriverError(f"Hot deletion failed at '{name}'; removed {removed}: {failure}") from failure
        return removed

    def _refresh_flow_refs(self):
        self.registry.flow_refs = {target.name for var in self.registry.values() if isinstance(var, DriverVariable) for target in var.controllers + var.triggers}

    @contextmanager
    def _pause_targets(self, cancel):
        # No target may observe staged rows or an in-progress rollback. A
        # newly inserted worker also waits here until the transaction commits.
        if self.state != "Active":
            raise ScriptError("Hot SQL requires an active robot")
        budget = Budget(self.stop_event, 2, cancel)
        try:
            with self._targets:
                self._targets_paused = True
                while self._target_ticks:
                    budget.check()
                    self._targets.wait(0.025)
            yield
        finally:
            if self.state == "Active":
                self._resume_targets()

    def apply_sql(self, sql, *, cancel=None):
        with self._lock, self._pause_targets(cancel):
            budget = Budget(self.stop_event, cancel=cancel)
            budget.check()
            statements = parse_sql(check_script(sql))
            candidate = copy.deepcopy(self.tables)
            old_rows = self._rows(self.tables)
            old_config = {name: (table.name, {col: table.inherited(row, j) for j, col in enumerate(table.header)})
                          for name, (table, row) in old_rows.items()}
            updates, deleted = set(), set()
            for stmt in statements:
                if stmt.kind in {"SELECT", "SHOW"}:
                    raise ScriptError("apply_sql does not accept read-only statements")
                previous = []
                if stmt.kind in {"UPDATE", "DELETE", "DROP"} and stmt.table in candidate and stmt.table != "Action":
                    table = candidate[stmt.table]
                    if "name" in table.header:
                        previous = [{col: table.inherited(row, j) for j, col in enumerate(table.header)}
                                    for row in range(1, len(table.rows))]
                apply_statement(candidate, stmt, allow_mutations=True)
                for values in previous:
                    if all(values[c] == v for c, v in stmt.where):
                        name = values["name"]
                        if stmt.kind == "UPDATE":
                            updates.add(name)
                        elif old_config.get(name) == (stmt.table, values):
                            deleted.add(name)
            new_rows = self._validate(candidate)
            updates |= deleted & new_rows.keys()
            updates &= old_rows.keys()
            for name in old_rows.keys() & new_rows.keys():
                table, row = new_rows[name]
                values = {col: table.inherited(row, j) for j, col in enumerate(table.header)}
                if old_config[name] != (table.name, values):
                    updates.add(name)
            removed = (old_rows.keys() - new_rows.keys()) | updates
            added = (new_rows.keys() - old_rows.keys()) | (updates & new_rows.keys())
            for name, (table, row) in new_rows.items():
                if name not in added and table.name == "Daemon":
                    target = self.registry.require(name).target
                    if target in self.tables.reflexes and target not in old_rows and target in added:
                        raise ScriptError(f"Cannot shadow active Daemon target '{target}' with a new device")
                overlap = self._references(table, row) & removed
                if overlap:
                    raise ScriptError(f"Cannot delete/update {sorted(overlap)}: still referenced by '{name}'")
            budget.check()
            # Retiring daemons retain device ownership until their workers exit.
            delete_first = bool(updates) or any(self.registry.require(name).kind == "daemon" for name in removed)
            if delete_first:
                self._remove_variables(removed, budget)
            before = set(self.registry)
            try:
                budget.check()
                self._assemble(new_rows, added)
                for name in self.registry:
                    if name not in before:
                        budget.check()
                        self.registry.require(name).build()
                budget.check()
                action = candidate.get("Action")
                if action and len(action.rows) > 1:
                    action_budget = Budget(self.stop_event, 180, cancel)
                    driver_vars = [var for var in self.registry.values() if isinstance(var, DriverVariable)]
                    for var in driver_vars:
                        var.budget = action_budget
                    try:
                        with self.registry.session():
                            ActionRunner(self.registry, action_budget, reflexes=candidate.reflexes).dispatch(action)
                    finally:
                        for var in driver_vars:
                            var.budget = None
                if not delete_first:
                    self._remove_variables(removed, budget)
                budget.check()
            except BaseException as exc:
                if self.stop_event.is_set():
                    self.abort("hot-sql-stopped")
                    raise
                for name in reversed(list(self.registry)):
                    if name not in before:
                        variable = self.registry.require(name)
                        try:
                            variable.destroy()
                        except Exception as cleanup_error:
                            print(f"Rollback warning: {cleanup_error}", file=sys.stderr)
                            if variable.kind == "daemon" and not variable._done.is_set():
                                self.state = "Deactivating"
                                continue
                        self.registry.remove(name)
                        self._metas.pop(name, None)
                self._refresh_flow_refs()
                if delete_first:
                    raise DriverError(f"Hot update failed; old variables {sorted(removed)} remain deactivated: {exc}") from exc
                raise
            if "Action" in candidate:
                candidate["Action"].rows[1:] = []
            self.tables = candidate
            self._refresh_flow_refs()
            return f"已生效：新增 {len(added)} 个变量，删除 {len(removed)} 个变量，热更新 {len(updates)} 行（断电重建）"
