"""Pytest plugin for replaying tests/test_dsl.py with every ActionRunner.run routed to MCJIT."""
from __future__ import annotations

import os

import pytest

from pymybot.actions import ActionRunner
from pymybot.compiler.abi import ABI_VERSION
from pymybot.compiler.backend import _ArtifactKey, _jit
from pymybot.compiler.cir import lower

INVOCATIONS = pytest.StashKey[int]()


@pytest.fixture(autouse=True)
def native_runner(monkeypatch, pytestconfig):
    from llvmlite import binding

    def run(self, matrices):
        program = lower(matrices)
        key = _ArtifactKey(program.digest, "", binding.get_process_triple(),
                           int(os.environ.get("MT_ORACLE_OPT", "2")), program.compat, True, ABI_VERSION)
        artifact = _jit(program, key, None)
        pytestconfig.stash[INVOCATIONS] = pytestconfig.stash.get(INVOCATIONS, 0) + 1
        return artifact.run(self)

    monkeypatch.setattr(ActionRunner, "run", run)


def pytest_terminal_summary(terminalreporter):
    total = terminalreporter.config.stash.get(INVOCATIONS, 0)
    terminalreporter.write_line(f"Native ActionRunner.run invocations: {total}")
