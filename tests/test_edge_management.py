"""Real supervisor processes, durable state and a synthetic signed fixture."""
import json
from hashlib import sha256
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time

import pytest

from pymybot.edge import canonical, digest, provision
from pymybot.edge.build import profile
from pymybot.edge.client import Client, frame

pytest.importorskip("cryptography")
pytestmark = pytest.mark.skipif(sys.platform != "linux" or not shutil.which("go"), reason="Linux and Go required")
ROOT = Path(__file__).resolve().parents[1]

# This signed test double lets us inject failures independently of the ARM compiler.
FIXTURE = b"""
import sys, time
if sys.stdin.buffer.readline() == b'SELFTEST\\n':
    print('OK')
    sys.exit()
ticket = sys.stdin.buffer.read(64)
with open('effects', 'ab') as out:
    out.write(ticket)
time.sleep(0)
sys.stdout.buffer.write((70).to_bytes(4, 'big') + b'T' + ticket + bytes(5))
"""


@pytest.fixture(scope="module")
def supervisor(tmp_path_factory):
    exe = tmp_path_factory.mktemp("supervisor") / "mt-edge"
    subprocess.run(["go", "build", "-o", exe, "."], check=True, cwd=ROOT / "edge/supervisor")
    return exe


@pytest.fixture
def device(supervisor, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    public = tmp_path / "release.pem"
    public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo))
    cfg = profile("linux-armv7hf", "fixture")
    cfg["limits"].update(play_ms=100, lease_ms=500, run_ms=3000)
    hal = {"schema_sha256": "1" * 64}
    root = tmp_path / "lab"
    provision(root, device="lab", key=public, profile=cfg, hal=hal, runner=[sys.executable])
    pkg = tmp_path / "package"
    pkg.mkdir()

    def sign(image=FIXTURE, **overrides):
        manifest = dict(cfg, format="mybot.edge/1", abi=1, program="test", profile_sha256=digest(cfg),
                        schema_sha256=hal["schema_sha256"], hal_sha256=digest(hal), cir_sha256="a"*64,
                        inputs_sha256="b"*64, evidence_sha256="c"*64,
                        payload={"bytes": len(image), "kind": "elf", "sha256": sha256(image).hexdigest()})
        raw = canonical({**manifest, **overrides})
        (pkg / "manifest.json").write_bytes(raw)
        (pkg / "manifest.sig").write_bytes(key.sign(raw))
        (pkg / "image").write_bytes(image)
        return pkg

    client = Client("lab", [supervisor, "--root", root, "serve"])
    return root, sign, client


def fresh(desc):
    return dict(boot=desc["boot"], seq=desc["next"], run=secrets.token_hex(16))


def test_install_start_duplicate_and_rollback(device):
    root, sign, client = device
    d = client.install(sign())
    ticket = fresh(d)
    fields = dict(ticket, package=d["package"], allow_hardware=False)
    assert client.call("start", **fields)["state"] == "succeeded"
    assert client.call("start", **fields)["duplicate"]
    assert client.call("events", **ticket, after="0")["gap"]
    assert client.call("stop", **ticket)["state"] == "succeeded"
    assert (root / "effects").stat().st_size == 64
    with pytest.raises(RuntimeError, match="stale_start"):
        client.call("start", **dict(fields, run="5"*32))
    with pytest.raises(RuntimeError, match="confirmation_failed"):
        client.install(sign(b"print('broken')"))
    assert client.call("describe")["package"] == d["package"]
    assert client.call("status", **ticket)["state"] == "succeeded"
    (root / "state.json").write_bytes(b"{}")
    with pytest.raises(RuntimeError, match="invalid_state"):
        client.call("describe")


@pytest.mark.parametrize("field", ["signature", "image", "abi", "hal_sha256", "target", "truncated", "manifest"])
def test_reject_before_effect(device, field):
    root, sign, client = device
    pkg = sign()
    if field in ("signature", "image", "manifest"):
        name = {"signature": "manifest.sig", "image": "image", "manifest": "manifest.json"}[field]
        (pkg / name).write_bytes(b"x" * (4097 if field == "manifest" else 64))
    elif field == "truncated":
        raw = (pkg / "manifest.json").read_bytes()
        req = canonical(dict(v=1, op="stage", device="lab", request_id="1"*32, package=sha256(raw).hexdigest()))
        result = subprocess.run(client.command, input=frame(req) + frame(raw) + frame((pkg / "manifest.sig").read_bytes())
                                + frame(b"x"), capture_output=True, timeout=5)
        assert json.loads(result.stdout[4:])["error"] == "truncated"
        assert client.call("describe")["package"] == ""
        return
    else:
        sign(**{field: {"abi": 2, "hal_sha256": "4"*64, "target": profile("linux-aarch64")["target"]}[field]})
    with pytest.raises((ValueError, RuntimeError)):
        client.install(pkg)
    assert not (root / "effects").exists() and not (root / "A").exists()


@pytest.mark.parametrize("cause", ["stop", "lease", "reset"])
def test_active_run_recovery_and_no_replay(device, cause):
    root, sign, local = device
    d = local.install(sign(FIXTURE.replace(b"sleep(0)", b"sleep(30)")))
    ticket = fresh(d)
    fields = dict(ticket, package=d["package"], allow_hardware=False)
    client = Client("lab", [*local.command[:-1], "--remote", "--owner", "lab-key", "serve"], remote=True)
    raw = canonical(dict(fields, op="start", request_id="2"*32, v=1, device="lab"))
    with subprocess.Popen(client.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        proc.stdin.write(frame(raw))
        proc.stdin.flush()
        for _ in range(200):
            if (root / "effects").exists():
                break
            time.sleep(.005)
        assert (root / "effects").exists()
        assert client.call("start", **fields)["duplicate"]
        with pytest.raises(RuntimeError, match="busy"):
            local.install(sign())
        if cause == "stop":
            client.call("renew", **ticket, counter="1")
            with pytest.raises(RuntimeError, match="invalid_renewal"):
                client.call("renew", **ticket, counter="1")
            local.call("stop", **ticket)
        elif cause == "reset":
            proc.kill()
        proc.wait(timeout=5)
    result = client.call("status", **ticket)
    assert result["reason"] == {"lease": "lease_expired", "reset": "owner_lost", "stop": "operator"}[cause]
    assert client.call("start", **fields)["duplicate"]
    assert os.stat(root / "effects").st_size == 64


def test_closed_protocol_and_permissions(device):
    _, _, client = device
    cmd = [*client.command[:-1], "--roles", "stop", "serve"]
    with pytest.raises(RuntimeError, match="forbidden"):
        Client("lab", cmd).call("describe")
    req = canonical(dict(v=1, op="describe", device="lab", request_id="1"*32))
    for extra in (b',"v":1}', b',"path":"foreign"}', b',"op":"describe"}'):
        p = subprocess.run(client.command, input=frame(req[:-1] + extra), capture_output=True, timeout=5)
        assert not json.loads(p.stdout[4:])["ok"]
