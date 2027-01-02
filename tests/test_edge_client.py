"""Deployment clients can transfer fixtures without any compiler or ARM toolchain."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from pymybot.edge import bridge
from pymybot.edge.client import ssh_command


def test_ssh_single_pinned_file_with_spaces(tmp_path):
    pin = tmp_path / "operator keys" / "lab hosts"
    identity = tmp_path / "operator keys" / "identity"
    argv = ssh_command("operator@lab.example", pin, identity, 2222)
    assert f'-oUserKnownHostsFile="{pin.resolve().as_posix()}"' in argv
    assert "-oStrictHostKeyChecking=yes" in argv
    assert argv[argv.index("-i") + 1] == str(identity)
    assert argv[-3:] == ["-p", "2222", "operator@lab.example"]
    with pytest.raises(ValueError):
        ssh_command("operator@lab.example", Path('a" "b'), identity)


def test_bridge_timeout_without_posix_process_groups(monkeypatch):
    # Exercise the Windows cleanup path even on POSIX CI workers.
    monkeypatch.setattr(bridge, "os", SimpleNamespace(name="nt"))
    with pytest.raises(subprocess.TimeoutExpired):
        bridge.run_bridge([sys.executable, "-c", "import time; time.sleep(5)"], fixture=True, timeout=.2)
