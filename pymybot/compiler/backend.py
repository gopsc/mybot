"""MT-CIR compilation, process-local JIT execution and edge artifact emission."""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from typing import NamedTuple

from ..errors import ScriptError
from ..include import expand_includes, public_definitions, with_public_reflexes
from ..matrix import parse_matrices
from .abi import ABI_VERSION
from .cache import CompilationCache, FileInputs, atomic_write, private_cache_dir, read_bitcode, store_bitcode

CACHE = CompilationCache()


class _ArtifactKey(NamedTuple):
    cir: str
    schema: str
    triple: str
    opt: int
    compat: bool
    fuse_tables: bool
    abi: int
    parallel_depth: str = "shared"
    parallel_yield: str = "row"
    parallel_wait: str = "blocking"


def llvm_available():
    try:
        from llvmlite import binding
        binding.check_jit_execution()
    except (ImportError, RuntimeError, OSError):
        return False
    return True


def _llvm():
    try:
        from llvmlite import binding
    except (ImportError, OSError) as exc:
        raise ScriptError("LLVM backend requires pymybot[compiler]") from exc
    return binding


def _digest(data):
    return sha256(json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def schema_digest(tables):
    schema = [(key, matrix.rows, getattr(matrix, "column_types", None)) for key, matrix in sorted(tables.items())]
    public = public_definitions(tables)
    if public:
        from dataclasses import asdict
        return _digest([schema, [asdict(matrix) for matrix in public.values()]])
    return _digest(schema)


@lru_cache(maxsize=1)
def _compiler_version():
    import llvmlite

    # Editable installs must also invalidate bitcode after lowering/ABI changes.
    root = Path(__file__).parent
    digest = sha256(llvmlite.__version__.encode())
    for path in sorted(root.glob("*.py")):
        digest.update(path.read_bytes())
    return digest.hexdigest()


@dataclass(frozen=True)
class Executable:
    program: object
    engine: object
    address: int
    evaluator: int
    strings: dict
    parallel_depth: str = "shared"
    parallel_yield: str = "row"
    parallel_wait: str = "blocking"

    @property
    def matrices(self):
        return self.program.matrices

    def run(self, runner):
        from .runtime_abi import execute
        if runner.parallel_depth != self.parallel_depth:
            raise ScriptError("Compiled parallel_depth does not match runner")
        if runner.parallel_wait != self.parallel_wait:
            raise ScriptError("Compiled parallel_wait does not match runner")
        if runner.parallel_yield != self.parallel_yield:
            raise ScriptError("Compiled parallel_yield does not match runner")
        return execute(self.program, self.address, runner, evaluator=self.evaluator, strings=self.strings)


def _jit(program, key, cache_dir):
    llvm = _llvm()
    from .llvm_ir import build_module, target_machine

    llvm.check_jit_execution()
    triple, opt = key.triple, key.opt
    path = None
    module = None
    if cache_dir:
        path = private_cache_dir(cache_dir) / (_digest([_compiler_version(), key]) + ".bc")
        data = read_bitcode(path)
        if data is not None:
            try:
                module = llvm.parse_bitcode(data)
                module.verify()
                module.get_function("mt_run")
                module.get_function("mt_eval_vars")
                module.get_global_variable("mt_string_table")
                if module.triple != triple:
                    module = None
            except (RuntimeError, NameError):
                module = None
    if module is None:
        module = build_module(program, target=triple, opt=opt, fuse_tables=key.fuse_tables,
                              path_depth=key.parallel_depth == "path", action_yield=key.parallel_yield == "action",
                              timer_wait=key.parallel_wait == "timer")
        if path is not None:
            store_bitcode(path, module.as_bitcode())
    engine = llvm.create_mcjit_compiler(module, target_machine(triple, opt=opt))
    engine.finalize_object()
    address = engine.get_function_address("mt_run")
    if not address:
        raise ScriptError("Compiled program has no mt_run entry")
    evaluator = engine.get_function_address("mt_eval_vars")
    if not evaluator:
        raise ScriptError("Compiled program has no mt_eval_vars entry")
    from .runtime_abi import read_strings
    string_table = engine.get_global_value_address("mt_string_table")
    if not string_table:
        raise ScriptError("Compiled program has no ABI string table")
    return Executable(program, engine, address, evaluator, read_strings(string_table),
                      key.parallel_depth, key.parallel_yield, key.parallel_wait)


def prepare(script, tables, base_dir=".", bindings=None, *, opt=2, compat=True, fuse_tables=True,
            cache=CACHE, cache_dir=None, parallel_depth="shared", parallel_yield="row", parallel_wait="blocking"):
    """Reuse a compiled image only while every expanded input still matches its digest."""
    from ..actions import check_parallel_depth, check_parallel_wait, check_parallel_yield
    check_parallel_wait(parallel_wait)
    check_parallel_depth(parallel_depth)
    check_parallel_yield(parallel_yield)
    llvm = _llvm()
    from .cir import lower

    if not 0 <= opt <= 3:
        raise ScriptError("Optimization level must be in 0..3")
    triple = llvm.get_process_triple()
    schema = schema_digest(tables)
    public = public_definitions(tables)
    source = (sha256(script.encode("utf-8")).hexdigest(), schema, triple, opt, compat, fuse_tables, ABI_VERSION, parallel_depth, parallel_yield, parallel_wait)
    with cache.lock:
        existing = cache.lookup(cache.aliases.get(source))
        if existing is not None:
            return existing
        # Bindings select dynamic Include/Merge paths. A standalone script may
        # receive arbitrary run bindings, independently of the compiled image.
        try:
            expanded_source = (source, _digest(sorted((bindings or {}).items())))
        except (TypeError, ValueError):
            expanded_source = None
        manifest = cache.aliases.get(expanded_source)
        if manifest is not None:
            key, files = manifest
            existing = cache.lookup(key)
            if existing is not None and FileInputs(Path(base_dir)).matches(files):
                return existing
        inputs = None

        def record(root, values):
            nonlocal inputs
            inputs = FileInputs(root, values)
            return inputs

        parsed = parse_matrices(script)
        matrices = expand_includes(parsed, Path(base_dir), bindings, expander=record)
        matrices = with_public_reflexes(matrices, public)
        program = lower(matrices, compat=compat)
        from .sema import check_matrices
        # Live execution must retain effects before a reached error. Strict
        # callers request admission up front. Fusion requires static admission.
        try:
            check_matrices(matrices, tables or None, compat=compat)
        except ScriptError:
            if not compat:
                raise
            fuse_tables = False
        key = _ArtifactKey(program.digest, schema, triple, opt, compat, fuse_tables, ABI_VERSION, parallel_depth, parallel_yield, parallel_wait)
        artifact = cache.lookup(key)
        if artifact is None:
            directory = os.environ.get("PYMYBOT_MT_CACHE") if cache_dir is None else cache_dir
            artifact = _jit(program, key, directory)
            cache.remember(key, artifact)
        if inputs is None:
            cache.alias(source, key)
        elif expanded_source is not None:
            cache.alias(expanded_source, (key, tuple(inputs.files)))
        return artifact


def _verify_z3(program):
    try:
        from formal.run_proofs import run_proofs
        from formal.verify_cir import verify_program
    except ImportError as exc:
        raise ScriptError("Z3 verification requires pymybot[formal]") from exc
    return [*run_proofs(), *verify_program(program)]


def _shared_object(module, machine, triple):
    llvm = _llvm()
    architecture = llvm.get_triple_parts(triple)
    if architecture.ObjectFormat != "ELF":
        raise ScriptError("Shared library output requires an ELF target")
    native = llvm.get_triple_parts(llvm.get_process_triple())
    if (architecture.Arch, architecture.OS, architecture.Env) == (native.Arch, native.OS, native.Env):
        compiler = shutil.which("cc")
    else:
        compiler = shutil.which(f"{architecture.Arch}-{architecture.OS}-{architecture.Env}-gcc")
    with TemporaryDirectory() as directory:
        obj = Path(directory) / "action.o"
        out = Path(directory) / "action.so"
        obj.write_bytes(machine.emit_object(module))
        if compiler:
            command = [compiler, "-shared", str(obj), "-lm", "-o", str(out)]
        else:
            linker = shutil.which("ld.lld")
            if linker is None:
                raise ScriptError(f"Linking {triple} requires its cross GCC or ld.lld; object output uses LLVM alone")
            command = [linker, "-shared", str(obj), "-o", str(out)]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode:
            raise ScriptError(f"Shared library link failed: {result.stderr[:1500]}")
        return out.read_bytes()


def _numeric_parameter_hints(program, tables, bindings):
    """Resolve bare column keys for the C host that has no runtime scalar registry.

    Only serialize keys actually mentioned by this program. The full runtime
    ignores these hints and resolves its live overlays on every matrix entry.
    """
    from ..expr import expr_body
    from ..hardware import Number

    used = {ins.args[2] for fn in program.functions for ins in fn.code
            if ins.op == "HEADER_RESOLVE" and expr_body(ins.args[2]) is None}
    numeric_formats = {}
    keys = {}
    for table in (tables or {}).values():
        if table.name not in {"Alias", "Vars"}:
            continue
        index = table.require_col("name")
        for row, source in enumerate(table.data, 1):
            name = source[index]
            if name not in used:
                continue
            if table.name == "Alias":
                keys[name] = table.inherited(row, table.require_col("alias"))
                continue
            formats = {k: table.inherited(row, table.header.index(k))
                       for k in ("precision", "round") if k in table.header}
            fmt = dict(precision=formats.get("precision"), round_to=formats.get("round"))
            numeric_formats[name] = fmt
            value = table.inherited(row, table.require_col("value"))
            if name not in (bindings or {}):
                variable = Number(name, value, **fmt)
                keys[name] = None if variable.expression is not None else variable.format()
    for name, raw in (bindings or {}).items():
        if name not in used:
            continue
        try:
            variable = Number(name, str(raw), **numeric_formats.get(name, {}))
        except ScriptError:
            keys[name] = str(raw)
        else:
            keys[name] = None if variable.expression is not None else variable.format()
    return tuple(sorted(keys.items()))


def _edge_registry(tables, bindings):
    from ..expr import parse_number
    from ..hardware import Number
    from .sema import _Checker

    # Use the same metadata/reserved-name analysis as the static checker.
    checker = _Checker([], tables, False)
    devices = [(name, sorted(checker.reserved.get(name, ()))) for name, binding in checker.base.items()
               if binding.kind == "device"]
    base, overrides = [], []
    formats = {}
    def numeric(name, raw):
        precision, rounded = formats.get(name, (None, None))
        var = Number(name, str(raw), precision=precision, round_to=rounded)
        if var.expression:
            return name, "lazy", var.expression.body, var.precision, var.round_to
        return name, "num", parse_number(var.value), var.precision, var.round_to
    for table in (tables or {}).values():
        if table.name not in {"Alias", "Vars"}:
            continue
        for index, row in enumerate(table.data, 1):
            name = row[table.require_col("name")]
            if table.name == "Alias":
                base.append((name, "text", str((bindings or {}).get(name, table.inherited(index, table.require_col("alias"))))))
                continue
            formats[name] = tuple(table.inherited(index, table.header.index(k)) if k in table.header else None
                                  for k in ("precision", "round"))
            base.append(numeric(name, (bindings or {}).get(name, table.inherited(index, table.require_col("value")))))
    for name, value in (bindings or {}).items():
        try:
            overrides.append(numeric(name, value))
        except ScriptError:
            overrides.append((name, "text", str(value)))
    return (tuple(devices) if tables is not None else None, tuple(sorted(checker.protected)),
            tuple(base), tuple(overrides))


def emit(matrices, tables, bindings, *, output, kind, target=None, opt=2, verify_z3=False, stats=False):
    """Compile without activating a robot, loading drivers or executing MT."""
    from .cir import lower
    from .sema import check_matrices

    matrices = with_public_reflexes(matrices, public_definitions(tables))
    check_matrices(matrices, tables, bindings)
    program = lower(matrices, compat=False)
    devices, protected, base, overrides = _edge_registry(tables, bindings)
    program = replace(program, numeric_parameters=_numeric_parameter_hints(program, tables, bindings),
                      edge_devices=devices, edge_protected=protected, edge_base=base, edge_overrides=overrides)
    proofs = _verify_z3(program) if verify_z3 else []
    path = Path(output)
    if kind == "cir":
        data = (program.to_json() + "\n").encode("utf-8")
    else:
        llvm = _llvm()
        from .llvm_ir import build_module, target_machine
        target = target or llvm.get_process_triple()
        module = build_module(program, target=target, opt=opt)
        if verify_z3:
            from formal.verify_llvm import verify_llvm
            proofs.extend(verify_llvm(program, module))
        if kind == "ll":
            data = str(module).encode("utf-8")
        elif kind == "bc":
            data = module.as_bitcode()
        elif kind in {"obj", "so"}:
            machine = target_machine(target, opt=opt)
            data = (machine.emit_object(module) if kind == "obj"
                    else _shared_object(module, machine, target))
        else:
            raise ScriptError(f"Unknown output format {kind!r}")
    shims = {}
    if kind != "cir":
        runtime_dir = Path(__file__).parent / "c_runtime"
        sources = sorted(p for p in runtime_dir.iterdir() if p.suffix in {".c", ".h"})
        for source in sources:
            destination = path.parent / source.name
            if path.resolve() == destination.resolve():
                raise ScriptError("Output path collides with the C runtime shim")
            shim = source.read_bytes()
            if destination.exists() and destination.read_bytes() != shim:
                raise ScriptError(f"Existing runtime file differs: {destination}")
            shims[destination] = shim
    result = {"output": str(path), "format": kind, "bytes": len(data), "cir_sha256": program.digest,
              "schema_sha256": schema_digest(tables), "target": target, "verified_z3": verify_z3,
              "proofs": {proof.name: proof.status for proof in proofs}, "runtime": [str(dest) for dest in shims]}
    if stats:
        from .native_ssa import stats as lowering_stats
        result["stats"] = {"abi_version": ABI_VERSION, **lowering_stats(program),
                           "lowering_stage": "planned" if kind == "cir" else "emitted",
                           "proofs_checked": [proof.name for proof in proofs]}
    for destination, shim in shims.items():
        if not destination.exists():
            atomic_write(destination, shim)
    atomic_write(path, data)
    return result
