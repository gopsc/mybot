"""Target-specific proof inventory, frozen provenance and signed ARM packages."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import subprocess

import pytest

from pymybot.edge import verify_package
from pymybot.edge import build as builder
from pymybot.edge import link
from pymybot.errors import ScriptError


@pytest.fixture
def inputs(tmp_path):
    sql, entry = tmp_path / "robot.sql", tmp_path / "lift.mt"
    sql.write_text("INCLUDE 'schema.sql'; INCLUDE 'public.mt';")
    (tmp_path / "schema.sql").write_text("CREATE TABLE Probe(name String); INSERT INTO Probe(name) VALUES('arm');")
    (tmp_path / "public.mt").write_text("@Reflex(move)\narm.x; $(n);\n@\n")
    entry.write_text("@Include\npath; run.mt;\n@\n")
    (tmp_path / "run.mt").write_text("@Replay\npath; sample.mt;\n@\n")
    (tmp_path / "sample.mt").write_text("@Action\nmove.n; $(0x1.8p1);\n@\n")
    return sql, entry


@pytest.fixture
def keys(tmp_path):
    pytest.importorskip("jsonschema")
    pytest.importorskip("z3")
    pytest.importorskip("llvmlite.binding")
    ed = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    from cryptography.hazmat.primitives import serialization as fmt

    key = ed.Ed25519PrivateKey.generate()
    sk, pk = tmp_path / "release.pem", tmp_path / "public.pem"
    sk.write_bytes(key.private_bytes(fmt.Encoding.PEM, fmt.PrivateFormat.PKCS8, fmt.NoEncryption()))
    pk.write_bytes(key.public_key().public_bytes(fmt.Encoding.PEM, fmt.PublicFormat.SubjectPublicKeyInfo))
    return sk, pk


def test_independent_deployment_proofs_and_negative_controls():
    z = pytest.importorskip("z3")
    from formal.edge_deployment import _obligations, deployment_proofs
    from formal.model import VerificationError, prove

    proofs = deployment_proofs()
    assert {p.name for p in proofs} == {
        "edge.target_admission", "edge.single_owner", "edge.consumed_sequence", "edge.stop_latch"}
    assert len(proofs) == 4 and all(p.status == "unsat" for p in proofs)
    for name, assumptions, conclusion, scope in _obligations(mutant=True):
        with pytest.raises(VerificationError, match="sat; counterexample"):
            prove(name, assumptions, conclusion, scope)
    with pytest.raises(VerificationError, match="inconsistent"):
        prove("invalid-domain", [z.BoolVal(False)], z.BoolVal(True), "")


def test_proof_inventory_rejects_silent_subsets_and_unknown():
    cir = {"functions": [["task", [["ROW_YIELD"]]]], "expressions": {"1": [["F64", 1.0]]},
           "captures": {}, "graph_controls": {"head": {}}}
    required = link.REQUIRED_PROOFS | {"cir.graph_contracts", "llvm.graph_descriptor_integrity"}
    reply = {"verified_z3": True, "proofs": dict.fromkeys(required, "unsat"),
             "stats": {"proofs_checked": sorted(required)}}
    builder._proofs(reply, cir)
    for name in required:
        subset = deepcopy(reply)
        del subset["proofs"][name]
        subset["stats"]["proofs_checked"].remove(name)
        with pytest.raises(ScriptError, match="proof inventory"):
            builder._proofs(subset, cir)
    for bad in ("unknown", "sat"):
        reply["proofs"]["llvm.effect_order"] = bad
        with pytest.raises(ScriptError, match="proof inventory"):
            builder._proofs(reply, cir)


def test_profile_admission_and_frozen_hal(tmp_path, inputs):
    robot, entry = inputs
    snap = tmp_path / "frozen"
    tables, _, inventory = builder._freeze(robot, entry, {"step": "3"}, snap)
    assert set(tables.reflexes) == {"move"}
    assert inventory["bindings"] == {"step": "3"}
    assert set(inventory["files"]) == {"sql/robot.sql", "sql/schema.sql", "sql/public.mt",
                                       "mt/lift.mt", "mt/run.mt", "mt/sample.mt"}
    (tmp_path / "sample.mt").write_text("different")
    for path, digest in inventory["files"].items():
        assert sha256((snap / path).read_bytes()).hexdigest() == digest
        assert not (snap / path).stat().st_mode & 0o222
    assert builder.hal_contract(robot)["devices"][0]["name"] == "arm"
    entry.write_text("@Include\npath; ../outside.mt;\n@\n")
    with pytest.raises(ScriptError, match="outside"):
        builder._freeze(robot, entry, {}, tmp_path / "bad")
    robot.write_text("CREATE TABLE Probe(name String, trigger1 String);")
    with pytest.raises(ScriptError, match="triggers"):
        builder.hal_contract(robot)
    path = tmp_path / "profile.json"
    path.write_text('{"io":"fixture","io":"bridge"}')
    with pytest.raises(ValueError, match="duplicate"):
        builder.load_profile(path)
    for port in builder.TRIPLES:
        spec = builder.profile(port)
        assert builder.load_profile(spec) == spec
        for group, key, bad in (("limits", "receipts", 10001), ("limits", "play_ms", True),
                                ("limits", "play_ms", 15000), ("limits", "run_ms", 1 << 32),
                                ("target", "board", "../escape"), ("target", "triple", "x86_64-linux-gnu")):
            other = deepcopy(spec)
            other[group][key] = bad
            with pytest.raises(ScriptError):
                builder.load_profile(other)
        for extra in ({"bindings": {}}, {"io": "hardware"}, {"parallel_depth": "path"}):
            with pytest.raises(ScriptError):
                builder.load_profile({**spec, **extra})


def test_graph_workspace_and_board_memory_rejection(tmp_path):
    graph = {"ids": list(range(64)), "edges": [None] * 256, "rounds": 256, "method": "linear"}
    cir = {"graph_analysis": {"fleet": graph}}
    with pytest.raises(ScriptError, match="scratch"):
        builder._graph_memory(cir, 2 << 20)
    assert builder._graph_memory(cir, 32 << 20)["workspace_bytes"]["fleet"] > 257 * 64 * 64 * 8
    binary = tmp_path / "board.elf"
    binary.write_bytes(struct.pack("<II", 0x20400000, 0x101))
    seg = {"address": 0, "physical": 0, "file": 8, "memory": 8, "offset": 0}
    link._mcu_segments(binary, "bare-v7em", [seg], 0x101)
    with pytest.raises(ScriptError, match="reset"):
        link._mcu_segments(binary, "bare-v7em", [seg], 0x103)
    with pytest.raises(ScriptError, match="flash"):
        link._mcu_segments(binary, "rtos-v8m", [seg], 0x101)
    with pytest.raises(ScriptError, match="outside board memory"):
        link._mcu_segments(binary, "bare-v7em", [{**seg, "memory": 0x400001}], 0x101)
    with pytest.raises(ScriptError, match="wrong ELF"):
        link._inspect(binary, "linux-aarch64", linked=True)


def test_never_publish_a_partial_set(tmp_path, keys, inputs, monkeypatch):
    robot, entry = inputs
    out = tmp_path / "packages"
    calls = []

    def compile_one(work, spec, matrices, tables, bindings):
        calls.append(spec["target"]["port"])
        return {"cir_sha256": "a" * 64, "schema_sha256": builder.schema_digest(tables)}

    def link_one(work, spec):
        if len(calls) == 2:
            raise ScriptError("injected linker failure")
        (work / "image.elf").write_bytes(b"unpublished")

    monkeypatch.setattr(builder, "_compile", compile_one)
    monkeypatch.setattr(link, "link", link_one)
    with pytest.raises(ScriptError, match="injected linker failure"):
        builder.build(robot=robot, input=entry, profiles=["linux-armv7hf", "linux-aarch64"], out=out, key=keys[0])
    assert len(calls) == 2 and not out.exists() and not list(tmp_path.glob(".edge-*"))


@pytest.mark.parametrize("port,cc,qemu", [
    ("linux-armv7hf", "arm-linux-gnueabihf-gcc", "qemu-arm"),
    ("linux-aarch64", "aarch64-linux-gnu-gcc", "qemu-aarch64"),
])
def test_signed_static_image_and_archived_evidence(tmp_path, inputs, keys, port, cc, qemu):
    if not all(shutil.which(tool) for tool in (cc, "readelf", qemu)):
        pytest.skip("requires Linux cross compiler, readelf and QEMU")
    from pymybot.edge.bridge import run_bridge

    robot, entry = inputs
    fixture = [("arm", {"x": 3.0}, {"result": "OK", "measured": 3.0})]
    spec = builder.profile(port, io="fixture")
    out = tmp_path / "out"
    result = builder.build(robot=robot, input=entry, profiles=[spec], out=out, key=keys[0], fixture=fixture)
    package = result["packages"][port]
    work, dest = Path(package["evidence"]), Path(package["path"])
    raw = (dest / "manifest.json").read_bytes()
    assert package["id"] == sha256(raw).hexdigest()
    manifest = verify_package(dest, key=keys[1], profile=spec, hal=builder.hal_contract(robot))
    for name in ("inputs", "profile", "hal", "evidence"):
        assert sha256((work / f"{name}.json").read_bytes()).hexdigest() == manifest[f"{name}_sha256"]
    evidence = json.loads((work / "evidence.json").read_bytes())
    assert evidence["image_sha256"] == manifest["payload"]["sha256"]
    assert {"compile.json", "deployment-proofs.json", "action.bc", "action.o", "image.map", "image.elf",
            "layout.h", "segments.json", "fixture.h"} <= evidence["files"].keys()
    for name, digest in evidence["files"].items():
        assert digest == sha256((work / name).read_bytes()).hexdigest()
    compile_data = json.loads((work / "compile.json").read_bytes())
    assert compile_data["target"] == spec["target"]["triple"]
    assert compile_data["proofs"]["cir.hex_literals"] == "unsat"
    command = [qemu, dest / "image"]
    startup = subprocess.check_output(command, input=b"SELFTEST\n", timeout=15)
    assert startup == b"OK\n"
    trace = run_bridge(command, fixture=True, timeout=15)
    assert trace["requests"] == fixture and trace["status"] == 0
