"""Rebuild and kernel-check the QSBG Lean sources in a clean temporary directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

# This is the supplied Verification.txt. Its ordered inventory contains a
# SHA-256 for each module, including the executable axiom audit.
TRANSCRIPT = "c3e90dc43503e7b5d35da5cc3224ade0dae785a7c34b36b97d7779bdcf110df1"
TOOLCHAIN = "leanprover/lean4:v4.36.0"


def replay(archive):
    sources = archive / "lean"
    text = (sources / "Verification.txt").read_bytes()
    if hashlib.sha256(text).hexdigest() != TRANSCRIPT:
        raise ValueError("Expected the QSBG Lean 4.36.0 verification transcript")
    files = re.findall(r"^(\w+)\.lean SHA256 ([0-9A-F]{64})", text.decode(), re.M)
    if len(files) != 40 or {p.stem for p in sources.glob("*.lean")} != {name for name, _ in files}:
        raise ValueError("Unexpected Lean module inventory")
    env = {**os.environ, "ELAN_TOOLCHAIN": TOOLCHAIN}
    lean = Path(subprocess.check_output(["elan", "which", "lean"], text=True, env=env).strip())
    checker = lean.with_name("leanchecker" + lean.suffix)
    with TemporaryDirectory(prefix="mybot-qsbg-") as directory:
        env.update(LEAN_PATH=directory, LEAN_SYSROOT=str(lean.parent.parent))
        build = Path(directory)
        for name, digest in files:
            source = (sources / f"{name}.lean").read_bytes()
            if hashlib.sha256(source).hexdigest().upper() != digest:
                raise ValueError(f"Unexpected source hash for {name}")
            (build / f"{name}.lean").write_bytes(source)
        audit = None
        for name, _ in files:
            output = subprocess.check_output(
                [lean, "-DwarningAsError=true", "-o", f"{name}.olean", f"{name}.lean"],
                text=True, cwd=build, env=env)
            if name == "Audit":
                audit = re.search(r"AUDIT_PASS modules=.*?declarations=(\d+) theorems=(\d+) foundations=\[(.*?)\]",
                                  output, re.S)
        if not audit:
            raise ValueError("No Lean dependency audit result")
        for name, _ in files:
            subprocess.run([checker, name], cwd=build, env=env, check=True, stdout=sys.stderr)
    return {"toolchain": TOOLCHAIN, "transcript_sha256": TRANSCRIPT, "modules_replayed": len(files),
            "declarations": int(audit[1]), "theorems": int(audit[2]), "foundations": audit[3].split(", ")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="QuaternionConsensus-Artifact directory")
    try:
        print(json.dumps(replay(parser.parse_args().archive)))
    except subprocess.CalledProcessError as exc:
        if exc.output:
            print(exc.output, file=sys.stderr)
        raise SystemExit(str(exc)) from exc
