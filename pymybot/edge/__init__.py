"""Workstation helpers for signed MT simulation images. No driver activation."""

from hashlib import sha256
import json
from pathlib import Path
import re

MAX_IMAGE = 32 << 20


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return sha256(canonical(value)).hexdigest()


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def public_key(path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    key = load_pem_public_key(Path(path).read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("expected Ed25519 release public key")
    return key


def package_bytes(path):
    """Read exactly one bounded package, with no symlinks or trailing files."""
    path = Path(path)
    sizes = {"manifest.json": 4096, "manifest.sig": 64, "image": MAX_IMAGE}
    if path.is_symlink() or {f.name for f in path.iterdir()} != sizes.keys():
        raise ValueError("expected a package directory with exactly three files")
    data = []
    for name, limit in sizes.items():
        f = path / name
        if f.is_symlink() or not f.is_file() or not 0 < f.stat().st_size <= limit:
            raise ValueError(f"invalid package file {name}")
        with f.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError(f"oversize package file {name}")
        data.append(raw)
    return data


def verify_package(path, *, key, profile, hal):
    """Verify against independent local pins before running a simulator directly.

    The management supervisor independently repeats admission on the target.
    """
    from cryptography.exceptions import InvalidSignature
    from jsonschema import Draft202012Validator
    from .build import ROOT, load_profile

    profile = load_profile(profile)
    raw, signature, image = package_bytes(path)
    try:
        public_key(key).verify(signature, raw)
    except InvalidSignature as exc:
        raise ValueError("invalid release signature") from exc
    m = json.loads(raw.decode(), object_pairs_hook=unique)
    schema = json.loads((ROOT / "docs/mt-edge/manifest.schema.json").read_bytes())
    if not Draft202012Validator(schema).is_valid(m):
        raise ValueError("invalid manifest")
    if any(v == "0" * 64 for k, v in m.items() if k.endswith("_sha256")):
        raise ValueError("placeholder digest")
    expected = {**profile, "profile_sha256": digest(profile), "hal_sha256": digest(hal),
                "schema_sha256": hal["schema_sha256"]}
    if any(m[k] != v for k, v in expected.items()):
        raise ValueError("device policy mismatch")
    if m["payload"]["bytes"] != len(image) or m["payload"]["sha256"] != sha256(image).hexdigest():
        raise ValueError("image mismatch")
    return m


def provision(root, *, device, key, profile, hal, runner=()):
    """Create a new private supervisor directory on a trusted host, once."""
    from .build import load_profile

    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", device):
        raise ValueError("invalid device ID")
    profile = load_profile(profile)
    if not isinstance(runner, (list, tuple)) or not all(isinstance(v, str) for v in runner):
        raise ValueError("runner must be an argv array")
    if runner and not Path(runner[0]).is_absolute():
        raise ValueError("runner must be an absolute path")
    policy = {"device": device, "key": public_key(key).public_bytes_raw().hex(),
              "profile": profile, "hal": digest(hal), "schema": hal["schema_sha256"],
              "runner": list(map(str, runner))}
    root = Path(root)
    root.mkdir(mode=0o700)
    (root / "policy.json").write_bytes(canonical(policy))
    state = canonical({"boot": 1, "next": 1, "system": "initial"})
    (root / "state.json").write_bytes(state + b"\n" + sha256(state).hexdigest().encode())
    return {"device": device, "root": str(root), "profile_sha256": digest(profile), "hal_sha256": digest(hal)}
