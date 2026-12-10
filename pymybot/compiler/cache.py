"""Small process cache and optional private cache of verified LLVM bitcode."""
from __future__ import annotations

import hashlib
import os
from collections import OrderedDict
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from threading import RLock

from ..errors import ScriptError
from ..include import _Expander

MAX_BITCODE = 64 * 1024 * 1024


class CompilationCache:
    """Source aliases hold keys only. Evicting a program can release its MCJIT engine."""

    def __init__(self, capacity=8):
        self.capacity = capacity
        self.lock = RLock()
        self.aliases = OrderedDict()
        self.artifacts = OrderedDict()

    def lookup(self, key):
        artifact = self.artifacts.get(key)
        if artifact is not None:
            self.artifacts.move_to_end(key)
        return artifact

    def remember(self, key, artifact):
        self.artifacts[key] = artifact
        self.artifacts.move_to_end(key)
        while len(self.artifacts) > self.capacity:
            self.artifacts.popitem(last=False)

    def alias(self, source, key):
        self.aliases[source] = key
        self.aliases.move_to_end(source)
        while len(self.aliases) > 8 * self.capacity:
            self.aliases.popitem(last=False)


class FileInputs(_Expander):
    """Record the exact bytes the sandboxed include parser consumed, in read order."""

    def __init__(self, root, bindings=None):
        super().__init__(root, bindings)
        self.files = []

    def read_bytes(self, path):
        data = super().read_bytes(path)
        self.files.append((path.relative_to(self.root), hashlib.sha256(data).digest()))
        return data

    def matches(self, files):
        for relative, expected in files:
            path = self.root / relative
            self.check_path(path)
            if hashlib.sha256(super().read_bytes(path)).digest() != expected:
                return False
        return True


def private_cache_dir(directory):
    path = Path(directory).expanduser()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or (os.name == "posix" and
            (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise ScriptError("The MT bitcode cache must be a private directory owned by the current user")
    return path


def read_bitcode(path):
    try:
        with path.open("rb") as stream:
            checksum = stream.read(32)
            data = stream.read(MAX_BITCODE + 1)
    except FileNotFoundError:
        return None
    if len(data) <= MAX_BITCODE and hashlib.sha256(path.name.encode() + data).digest() == checksum:
        return data
    return None


def atomic_write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def store_bitcode(path, data):
    if len(data) <= MAX_BITCODE:
        atomic_write(path, hashlib.sha256(path.name.encode() + data).digest() + data)
