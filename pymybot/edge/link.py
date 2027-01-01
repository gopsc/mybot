"""Target-specific code generation and ELF evidence for signed MT images."""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

from ..compiler.abi import ABI_VERSION, OPERATIONS
from ..errors import ScriptError
from . import MAX_IMAGE
from .build import MCU_BOARDS, ROOT, _digest, _record

# A successful subset cannot silently replace a required language, CIR or LLVM proof.
REQUIRED_PROOFS = frozenset("""
expression.preservation expression.frontend_table execution.strict_backend expression.boolean_literals
expression.comparator_hierarchy expression.hex_binary64 expression.plus_conversion resource.concat_bytes
expression.strict_unary resource.strict_unary float64.guard float64.divisor float64.division
float64.dispatch_sink float64.struct_sink fmod.truncating_remainder registry.protected_write
registry.protected_absorb scope.exact_restoration reflex.confinement parallel.active_noninterference
parallel.completion_visibility parallel.pc_refinement parallel.unique_next parallel.hole_scan
parallel.error_unwind_confinement merge.device_disjointness merge.negative_phase_seed
inheritance.desugaring merge.output_bounds resource.depth resource.output_budget
resource.fold_debit_induction resource.fold_debit_threshold merge.negative_phase_induction
inheritance.desugaring_induction merge.negative_phase_seed_scan lowering.fold_identity
lowering.capture_aware_load lowering.literal_cache_key lowering.static_header_cache
lowering.inplace_slot_update resource.compact_json_size edge.streaming_receipt_status_dfa
edge.streaming_receipt_equiv graph.complex_embed_homomorphism graph.quat_noncommutativity_right_kernel
graph.gain_balance_holonomy graph.sign_invariance_error graph.sign_invariance_markley
graph.finiteness_and_norm_guard graph.actuator_saturation graph.timestamp_monotonicity
graph.deadline_hop_budget cir.budget_cycles cir.row_atomicity cir.row_and_branch_refinement
cir.expression_graphs cir.constant_folds llvm.budget_cycles llvm.fp_guards llvm.effect_order
llvm.unwind_balance llvm.ssa_refinement
""".split())


def _layout(machine, triple):
    """Use LLVM's unoptimized types, as optimization can erase the named structs."""
    from ..compiler.cir import lower
    from ..compiler.llvm_ir import _Emitter
    from ..compiler.runtime_abi import Frame, NativeValue, Runtime

    emitter = _Emitter(lower([]), triple, machine, 2, True)
    data = machine.target_data
    ctx = emitter.module.context
    checks = [("MT_ABI_VERSION", ABI_VERSION), ("sizeof(void *)", 8 if triple.startswith("aarch64") else 4)]
    for ty, decl in ((emitter.frame, Frame), (emitter.rt, Runtime), (emitter.val, NativeValue)):
        checks.append((f"sizeof({ty.name})", ty.get_abi_size(data, context=ctx)))
        for idx, (field, _) in enumerate(decl._fields_):
            checks.append((f"offsetof({ty.name}, {field})", ty.get_element_offset(data, idx, context=ctx)))
    checks.extend((f"offsetof(mt_vtable, {name})", f"{i} * sizeof(mt_callback)") for i, name in enumerate(OPERATIONS))
    return '#include "mybot_rt.h"\n' + "".join(
        f'_Static_assert({field} == {value}, "ABI layout {field}");\n' for field, value in checks)


def emit_object(work, target, cir_digest):
    """Lower the exact archived optimized bitcode, independently of any JIT cache."""
    import llvmlite
    import z3
    from llvmlite import binding
    from formal.verify_llvm import _descriptor_bytes
    from ..compiler.llvm_ir import target_machine

    bitcode = (work / "action.bc").read_bytes()
    machine = target_machine(target, opt=2)
    with binding.create_context() as context, binding.parse_bitcode(bitcode, context=context) as module:
        module.verify()
        if module.triple != target or module.data_layout != str(machine.target_data):
            raise ScriptError("Verified bitcode target or layout mismatch")
        raw = _descriptor_bytes(module, "mt_program_json")
        if raw is None or _digest(raw) != cir_digest:
            raise ScriptError("Bitcode descriptor differs from the verified CIR")
        obj = machine.emit_object(module)
    (work / "action.o").write_bytes(obj)
    (work / "layout.h").write_text(_layout(machine, target), encoding="utf-8")
    _record(work / "object.json", {"module_sha256": _digest(bitcode), "object_sha256": _digest(obj),
                                  "target": target, "layout": str(machine.target_data), "opt": 2, "reloc": "pic",
                                  "llvmlite": llvmlite.__version__, "llvm": binding.llvm_version_info,
                                  "z3": z3.get_version_string()})
    return json.loads(raw)


def _run(*args, cwd=None):
    env = dict(os.environ, LC_ALL="C")
    try:
        return subprocess.run(args, cwd=cwd, check=True, env=env, capture_output=True, text=True).stdout.strip()
    except subprocess.CalledProcessError as exc:
        raise ScriptError(f"{args[0]} failed: {exc.stderr[-2500:]}") from exc


def _linux(work, port, fixture):
    if port == "linux-armv7hf":
        target, cpu = "arm-linux-gnueabihf", ["-march=armv7-a", "-mfpu=neon", "-mfloat-abi=hard"]
    else:
        target, cpu = "aarch64-linux-gnu", ["-march=armv8-a", "-mabi=lp64"]
    cc = target + "-gcc"
    if _run(cc, "-dumpmachine") != target:
        raise ScriptError("Cross compiler target mismatch")
    # Debian cross packages can be extracted to a private root. The libm linker
    # script references absolute paths under /usr/<target> inside that root.
    libc = Path(_run(cc, *cpu, "-print-file-name=libc.a")).resolve(strict=True)
    root = Path(_run(cc, "-print-sysroot") or "/")
    if libc.parts[-4:] == ("usr", target, "lib", "libc.a"):
        root = libc.parents[3]
    cpu.append(f"--sysroot={root}")
    archives = {}
    for name in ("libc.a", "libm.a", "libgcc.a"):
        archive = Path(_run(cc, *cpu, "-print-file-name=" + name)).resolve(strict=True)
        archives[str(archive)] = _digest(archive.read_bytes())
    command = [cc, *cpu, "-std=c11", "-O2", "-fno-fast-math", "-ffp-contract=off", "-static", "-no-pie",
               "-include", "layout.h", f"-DMT_EDGE_FIXTURE={int(fixture)}", "-Wl,-Map=image.map,--no-undefined",
               "host.c", "mybot_rt.c", "mybot_edge.c", "mt_json.c", "action.o", "-lm", "-o", "image.elf"]
    _run(*command, cwd=work)
    _record(work / "build.json", {"command": command, "version": _run(cc, "--version").splitlines()[0],
                                  "sysroot": str(root), "archives": archives})


def _inspect(path, port, *, linked):
    arm64 = port == "linux-aarch64"
    with path.open("rb") as stream:
        header = stream.read(64)
    if (len(header) < 64 or header[:7] != b"\x7fELF" + bytes((2 if arm64 else 1, 1, 1))
            or struct.unpack_from("<HH", header, 16) != (2 if linked else 1, 183 if arm64 else 40)):
        raise ScriptError(f"{path.name} has the wrong ELF class, encoding, type or machine")
    info = _run("readelf", "-WhAlsd", path)
    (path.parent / f"{path.name}.readelf.txt").write_text(info + "\n", encoding="utf-8")
    if port == "linux-armv7hf":
        needed = ("Tag_CPU_arch: v7\n", "Tag_ABI_VFP_args: VFP registers", "Tag_Advanced_SIMD_arch: NEON",
                  "Tag_FP_arch: VFPv3")
        if not all(item in info for item in needed) or (linked and "hard-float ABI" not in info):
            raise ScriptError("ARMv7 image must use hard-float VFPv3 and NEON")
    if port in MCU_BOARDS:
        arch = "v7E-M" if port == "bare-v7em" else "v8-M.mainline"
        if (f"Tag_CPU_arch: {arch}" not in info or "Tag_ABI_VFP_args: VFP registers" in info
                or "hard-float ABI" in info or "Tag_FP_arch:" in info):
            raise ScriptError("Expected Thumb microcontroller software float ABI")
    if not linked:
        return
    if re.search(r"^\s*(INTERP|DYNAMIC)\s|\(NEEDED\)|\bUND[ \t]+\S+.*$", info, re.MULTILINE | re.ASCII):
        raise ScriptError("Image has a dynamic loader, dependency or unresolved symbol")
    for symbol in ("mt_run_edge", "mt_run"):
        if not re.search(rf"\bFUNC\b.*\s{symbol}$", info, re.MULTILINE):
            raise ScriptError(f"Missing linked symbol {symbol}")
    loads = []
    for line in info.splitlines():
        fields = line.split()
        if fields and fields[0] == "LOAD":
            offset, address, physical, size, memory = (int(x, 16) for x in fields[1:6])
            if size > memory or offset + size > path.stat().st_size:
                raise ScriptError("Invalid load segment")
            loads.append({"offset": offset, "address": address, "physical": physical, "file": size,
                          "memory": memory, "flags": "".join(fields[6:-1])})
    entry = struct.unpack_from("<Q" if arm64 else "<I", header, 24)[0]
    if not any("E" in seg["flags"] and seg["address"] <= entry < seg["address"] + seg["file"] for seg in loads):
        raise ScriptError("Entry point outside executable image")
    if port in MCU_BOARDS:
        _mcu_segments(path, port, loads, entry)
    _record(path.parent / "segments.json", loads)


def _mcu_segments(path, port, loads, entry):
    # AN386 and AN521 have separate 4 MiB ROM and RAM regions.
    rom, ram = (0, 0x20000000) if port == "bare-v7em" else (0x10000000, 0x38000000)
    size = 4 << 20
    vector = None
    for seg in loads:
        addr, physical = seg["address"], seg["physical"]
        if seg["file"] and not rom <= physical <= rom + size - seg["file"]:
            raise ScriptError("Firmware data outside board flash")
        if addr == rom and physical == rom and seg["file"] >= 8:
            vector = seg["offset"]
        if not any(base <= addr <= base + size - seg["memory"] for base in (rom, ram)):
            raise ScriptError("Firmware segment outside board memory")
    if vector is None:
        raise ScriptError("Missing board vector table")
    with path.open("rb") as f:
        f.seek(vector)
        sp, reset = struct.unpack("<II", f.read(8))
    if not ram < sp <= ram + size or sp % 8 or reset != entry or not reset & 1:
        raise ScriptError("Invalid initial stack or Thumb reset vector")


def link(work, spec):
    port = spec["target"]["port"]
    fixture = spec["io"] == "fixture"
    _inspect(work / "action.o", port, linked=False)
    shutil.copyfile(ROOT / "edge/host.c", work / "host.c")
    image = work / "image.elf"
    if port in MCU_BOARDS:
        _run(sys.executable, ROOT / "edge/mcu/build.py", "--port", port, "--directory", work.resolve(),
             "--output", image.resolve(), *(["--fixture"] if fixture else []))
    else:
        _linux(work, port, fixture)
    report = json.loads((work / "build.json").read_bytes())
    symbols = (work / "image.map").read_text(encoding="utf-8").split()
    if not report["archives"] or not {"mt_run", "mt_run_edge"} <= set(symbols):
        raise ScriptError("Incomplete link evidence")
    if port in MCU_BOARDS and (report["board"] != spec["target"]["board"] or any(
            report[k] != spec["limits"][k] for k in ("heap_bytes", "stack_bytes"))):
        raise ScriptError("Firmware build differs from supplied profile")
    if image.stat().st_size > (4 << 20 if port in MCU_BOARDS else MAX_IMAGE):
        raise ScriptError("Image exceeds simulation slot limit")
    _inspect(image, port, linked=True)
