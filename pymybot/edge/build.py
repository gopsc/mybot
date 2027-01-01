"""Build one signed, independently inspectable simulation package per target."""
from __future__ import annotations

import json
import os
import re
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from . import canonical as _encode, unique as _unique
from ..compiler.abi import ABI_VERSION
from ..compiler.backend import _edge_registry, schema_digest
from ..errors import ScriptError
from ..hardware import FLOW
from ..include import _Expander, expand_includes
from ..robot import check_bindings
from ..security import read_file
from ..sql import load_structure

TRIPLES = {
    "linux-armv7hf": "armv7-unknown-linux-gnueabihf",
    "linux-aarch64": "aarch64-unknown-linux-gnu",
    "bare-v7em": "thumbv7em-none-eabi",
    "rtos-v8m": "thumbv8m.main-none-eabi",
}
MCU_BOARDS = {"bare-v7em": "mps2-an386", "rtos-v8m": "mps2-an521"}
ROOT = Path(__file__).resolve().parents[2]

if not (ROOT / "edge/host.c").is_file() or not (ROOT / "docs/mt-edge").is_dir():
    ROOT = Path(__file__).resolve().parents[1] / "assets"


def _digest(blob):
    return sha256(blob).hexdigest()


def _record(path, obj):
    data = _encode(obj)
    path.write_bytes(data)
    return _digest(data)


def profile(port, io="bridge", board=None):
    """Simulation defaults. Linux labels may identify separate lab slots."""
    if port not in TRIPLES:
        raise ScriptError(f"Unsupported port {port!r}")
    mcu = port in MCU_BOARDS
    return {"target": {"port": port, "triple": TRIPLES[port],
                       "board": MCU_BOARDS.get(port, port) if board is None else board},
            "io": io, "limits": {"run_ms": 120000, "play_ms": 5000, "lease_ms": 15000,
                                "stack_bytes": 524288 if mcu else 1048576,
                                "heap_bytes": 2097152 if mcu else 33554432,
                                "output_bytes": 8388608, "receipts": 10000}}


def load_profile(value):
    """Read a closed JSON board profile and reject unsupported runtime limits."""
    if isinstance(value, dict):
        value = json.loads(_encode(value))
    elif str(value) in TRIPLES:
        value = profile(str(value))
    else:
        value = json.loads(read_file(value, cap=4096), object_pairs_hook=_unique)
    if not isinstance(value, dict) or set(value) != {"target", "limits", "io"}:
        raise ScriptError("Expected target, limits and io in board profile")
    target = value["target"]
    if not isinstance(target, dict) or not isinstance(target.get("port"), str):
        raise ScriptError("Missing board port")
    port, board = target["port"], target.get("board")
    if (not isinstance(board, str) or not re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", board)
            or board in {"evidence", "sources"}):
        raise ScriptError("Invalid board slug")
    expected = profile(port, value["io"], board)
    if target != expected["target"] or board != MCU_BOARDS.get(port, board):
        raise ScriptError("Board, port and target triple do not match")
    if value["io"] not in ("fixture", "bridge"):
        raise ScriptError("Only simulation fixture and bridge profiles are supported")
    limits = value["limits"]
    if (not isinstance(limits, dict) or limits.keys() != expected["limits"].keys()
            or not all(type(n) is int and 1 <= n <= 0xffffffff for n in limits.values())
            or not limits["play_ms"] < limits["lease_ms"] <= limits["run_ms"]):
        raise ScriptError("Invalid resource limits or timeout ordering")
    for field in ("output_bytes", "receipts", "stack_bytes", "heap_bytes"):
        if limits[field] != expected["limits"][field]:
            raise ScriptError(f"Unsupported simulation limit {field}")
    return value


def _hal(tables):
    for table in tables.values():
        if table.name in {"Action", "Daemon"} or any(FLOW.fullmatch(k) for k in table.header):
            raise ScriptError("Simulation HAL cannot execute SQL actions, daemons, triggers or controllers")
    devices, *_ = _edge_registry(tables, {})
    return {"format": "mybot.simulation-hal/1", "schema_sha256": schema_digest(tables),
            "devices": [{"name": name, "reserved": reserved} for name, reserved in devices],
            "arguments": "ordered-f64-or-utf8", "receipt": "json-object", "on_failure": "abort-no-retry"}


def hal_contract(robot):
    """Compute the local simulation HAL policy without importing a driver."""
    return _hal(load_structure(read_file(robot), base_dir=Path(robot).parent))


def _freeze(robot, source, bindings, folder):
    """Archive exactly the bytes consumed by both sandboxed expanders."""
    from ..compiler.ast import parse_source

    files = {}

    def save(path, data):
        rel = path.as_posix()
        digest = _digest(data)
        if rel in files:
            if files[rel] != digest:
                raise ScriptError(f"Input changed during expansion: {rel}")
        else:
            dest = folder / path
            dest.parent.mkdir(exist_ok=True, parents=True)
            dest.write_bytes(data)
            dest.chmod(0o400)
            files[rel] = digest

    class Snapshot(_Expander):
        def __init__(self, root, values=None, *, role="mt"):
            super().__init__(root, values)
            self.role = role

        def read_bytes(self, path):
            data = super().read_bytes(path)
            save(Path(self.role) / path.relative_to(self.root), data)
            return data

    sql = read_file(robot)
    mt = read_file(source)
    save(Path("sql") / robot.name, sql.encode())
    save(Path("mt") / source.name, mt.encode())
    tables = load_structure(sql, base_dir=robot.parent, expander=lambda: Snapshot(robot.parent, role="sql"))
    matrices = expand_includes(parse_source(mt).to_matrices(), source.parent, bindings, expander=Snapshot)
    inventory = {"robot": f"sql/{robot.name}", "input": f"mt/{source.name}", "files": files,
                 "bindings": bindings}
    return tables, matrices, inventory


def _proofs(response, cir):
    from .link import REQUIRED_PROOFS

    required = REQUIRED_PROOFS
    if not any(row[0] == "ROW_YIELD" for _, code in cir["functions"] for row in code):
        required = required - {"cir.row_atomicity"}
    expressions, captures = cir["expressions"], cir["captures"]
    if not expressions and not captures:
        required = required - {"cir.expression_graphs"}
    indices = [graph for _, _, selectors, _ in captures.values() for op, graph in selectors if op == "INDEX"]
    if not any(op[0] == "F64" for block in [*expressions.values(), *indices] for op in block):
        required = required - {"cir.constant_folds"}
    if cir.get("gain_graphs") or cir.get("graph_controls"):
        required = required | {"cir.graph_contracts", "llvm.graph_descriptor_integrity"}
    proofs = response.get("proofs", {})
    if (response.get("verified_z3") is not True or not required <= proofs.keys()
            or set(proofs.values()) != {"unsat"}
            or sorted(response["stats"]["proofs_checked"]) != sorted(proofs)):
        raise ScriptError("Incomplete or failed target proof inventory")


def _compile(work, spec, matrices, tables, bindings):
    from ..compiler.backend import emit
    from .link import emit_object

    target = spec["target"]["triple"]
    result = emit(matrices, tables, bindings, output=work / "action.bc", kind="bc", target=target,
                  opt=2, verify_z3=True, stats=True)
    if (result["target"] != target or result["stats"]["abi_version"] != ABI_VERSION
            or result["schema_sha256"] != schema_digest(tables)):
        raise ScriptError("Compiler target, ABI or SQL schema mismatch")
    result["output"] = "action.bc"
    result["runtime"] = [Path(path).name for path in result["runtime"]]
    _record(work / "compile.json", result)
    cir = emit_object(work, target, result["cir_sha256"])
    _proofs(result, cir)
    _record(work / "graph-memory.json", _graph_memory(cir, spec["limits"]["heap_bytes"]))
    return {k: result[k] for k in ("cir_sha256", "schema_sha256")}


def _graph_memory(cir, heap):
    """Screen packet scratch and one session of graph state, excluding the JSON DOM."""
    workspaces = {}
    for name, graph in cir.get("graph_analysis", {}).items():
        n, edges, rounds = len(graph["ids"]), len(graph["edges"]), graph["rounds"]
        # mt_gain_graph.c Estimate, calendar slots and the widest propagation.
        estimate = (64 * 64 + 2 * 64 * 4 + 3) * 8
        width = max(n, 4) if graph["method"] == "aligned" else n
        workspaces[name] = estimate + (rounds * edges + 1) * 4 + (rounds + 1) * n * width * 8
    states = [48] * len(workspaces)
    for ctrl in cir.get("graph_controls", {}).values():
        states.append(48 + 32 * ctrl.get("max_age_ticks", 0))
    # A successful update replaces the prior instance only after its computation.
    reserved = sum(states) + max(states, default=0) + max(workspaces.values(), default=0)
    if reserved > heap:
        raise ScriptError("Declared graph scratch and retained state exceed simulation heap")
    return {"workspace_bytes": workspaces, "session_and_scratch_bytes": reserved, "heap_bytes": heap}


def _signer(key):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    private = load_pem_private_key(read_file(key, cap=16384).encode(), password=None)
    if not isinstance(private, Ed25519PrivateKey):
        raise ScriptError("Expected an Ed25519 private key")
    return private


def _package(work, dest, spec, manifest, signer, validator):
    board = spec["target"]["board"]
    image = (work / "image.elf").read_bytes()
    kind = "firmware" if spec["target"]["port"] in MCU_BOARDS else "elf"
    payload = {"kind": kind, "bytes": len(image), "sha256": _digest(image)}
    evidence = {p.relative_to(work).as_posix(): _digest(p.read_bytes())
                for p in sorted(work.rglob("*")) if p.is_file()}
    index = _record(work / "evidence.json", {"files": evidence, "image_sha256": payload["sha256"]})
    manifest = dict(manifest, **spec, payload=payload, evidence_sha256=index)
    encoded = _encode(manifest)
    if (len(encoded) > 4096 or not validator.is_valid(manifest)
            or "0" * 64 in [payload["sha256"], *(v for k, v in manifest.items() if k.endswith("_sha256"))]):
        raise ScriptError("Invalid or oversized signed manifest")
    sig = signer.sign(encoded)
    signer.public_key().verify(sig, encoded)
    package = dest / board
    package.mkdir()
    (package / "manifest.json").write_bytes(encoded)
    (package / "manifest.sig").write_bytes(sig)
    (package / "image").write_bytes(image)
    (package / "image").chmod(0o500)
    return {"id": _digest(encoded), "manifest": manifest}


def build(*, robot, input, profiles, out, key, bindings=None, fixture=None):
    """Build and atomically publish a new directory containing the requested set."""
    from jsonschema import Draft202012Validator
    from formal.edge_deployment import deployment_proofs
    from .link import link

    specs = [load_profile(p) for p in profiles]
    boards = [p["target"]["board"] for p in specs]
    if not specs or len(set(boards)) != len(specs):
        raise ScriptError("Specify one or more distinct target boards")
    if any(p["io"] == "fixture" for p in specs) != (fixture is not None):
        raise ScriptError("Fixture data is required exactly for builds containing fixture profiles")
    robot, source, out = Path(robot), Path(input), Path(out)
    if os.path.lexists(out):
        raise ScriptError("Edge build output already exists")
    signer = _signer(key)
    bindings = check_bindings(bindings)
    validator = Draft202012Validator(json.loads((ROOT / "docs/mt-edge/manifest.schema.json").read_bytes()))
    out.parent.mkdir(parents=True, exist_ok=True)
    packages, identity = {}, None
    with TemporaryDirectory(prefix=".edge-", dir=out.parent) as tmp:
        stage = Path(tmp)
        frozen = stage / "evidence" / "sources"
        tables, matrices, inventory = _freeze(robot, source, bindings, frozen)
        hal = _hal(tables)
        program = "/".join(filter(None, (source.absolute().parent.name, source.stem)))
        proofs = {p.name: p.status for p in deployment_proofs()}
        if (set(proofs) != {"edge.target_admission", "edge.single_owner", "edge.consumed_sequence",
                            "edge.stop_latch"} or set(proofs.values()) != {"unsat"}):
            raise ScriptError("Incomplete or failed deployment proof inventory")
        if fixture is not None:
            allowed = {device["name"] for device in hal["devices"]}
            if not isinstance(fixture, list) or any(device not in allowed for device, _, _ in fixture):
                raise ScriptError("Fixture uses a device outside the SQL HAL")
        for spec, board in zip(specs, boards):
            work = stage / "evidence" / board
            work.mkdir()
            manifest = {"format": "mybot.edge/1", "abi": ABI_VERSION, "program": program,
                        "inputs_sha256": _record(work / "inputs.json", inventory),
                        "profile_sha256": _record(work / "profile.json", spec),
                        "hal_sha256": _record(work / "hal.json", hal)}
            _record(work / "deployment-proofs.json", proofs)
            result = _compile(work, spec, matrices, tables, bindings)
            if identity is not None and identity != result:
                raise ScriptError("CIR or SQL digests differ across targets")
            identity = result
            if spec["io"] == "fixture":
                from .bridge import write_fixture
                write_fixture(work / "fixture.h", fixture)
            link(work, spec)
            package = _package(work, stage, spec, {**manifest, **result}, signer, validator)
            packages[board] = dict(package, path=str(out / board), evidence=str(out / "evidence" / board))
        stage.rename(out)
    return {"packages": packages, **identity}
