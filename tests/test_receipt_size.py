"""Output budgets must equal the reference JSON encoder, including its failures."""
import math
import random
import struct

import pytest

from pymybot import receipt_size
from pymybot.actions import _OutputCollector
from pymybot.errors import ScriptError
from pymybot.hardware import Number
from pymybot.security import dumps


def reference(value):
    return len(dumps(value).encode("utf-8"))


@pytest.fixture(params=["portable", "installed"])
def size(request, monkeypatch):
    if request.param == "portable":
        monkeypatch.setattr(receipt_size, "_accelerated_size", receipt_size._flat_size)
    return receipt_size.compact_json_size


def equal_result(size, value):
    try:
        expected = reference(value)
    except (TypeError, ValueError, UnicodeError) as exc:
        with pytest.raises(type(exc)) as got:
            size(value)
        assert got.value.args == exc.args
    else:
        assert size(value) == expected


def test_json_strings_and_structure(size):
    samples = ["", "a", "🦾", "日本語", "αβ", "\udfff", "\ud800", "a" * 8192]
    samples.extend(chr(i) for i in range(257))
    for s in samples:
        for value in (s, [s], {s: 1}, {"a": s}, {"a": [s, {}]}):
            equal_result(size, value)


def test_json_numerical_boundaries(size):
    rng = random.Random(99601)
    values = [None, True, False, -0.0, 1e20, 1e16, 1e-5, 2**1024, -2**200,
              float("inf"), float("-inf"), float("nan")]
    for n in range(-320, 309):
        f = 10.0 ** n
        values.extend((f, -f, math.nextafter(f, 0.0), math.nextafter(f, math.inf)))
    values.extend(struct.unpack(">d", rng.randbytes(8))[0] for _ in range(6000))
    for value in values:
        equal_result(size, {"position": value})


def test_json_compound_and_error_order(size):
    class Integer(int):
        def __repr__(self):
            return "1000000000"
    cycle = []
    cycle.append(cycle)
    for v in ([], {}, (), (1, 2), [{}, False, "é", None, -2**63], {1: True, None: False},
              {"bad": b"x"}, [object()], {b"x": 7}, [Integer(2)], cycle,
              ["\ud800", math.nan], {"\ud800": object()}, [1e19, "\n", {7: 10}]):
        equal_result(size, v)


def test_collector_budget_order_and_mutable_receipts():
    v = {"x": 1.0, "name": "hé"}
    original = reference(v)
    sink = _OutputCollector(original, 1)
    sink.add(v)
    v["name"] = '"'
    assert sink.size == original
    with pytest.raises(ValueError):
        sink.add({"x": math.nan})
    with pytest.raises(ScriptError, match="more than 1"):
        sink.add(v)
    sink = _OutputCollector(reference(v) - 1, 1)
    with pytest.raises(ScriptError, match="bytes"):
        sink.add(v)


def test_number_direct_literal_reuse_and_mutation(monkeypatch):
    from pymybot import hardware
    calls = []
    parse = hardware.parse_number

    def track(text):
        calls.append(text)
        return parse(text)
    monkeypatch.setattr(hardware, "parse_number", track)
    n = Number("n", -2.675)
    assert n.value == "-2.675" and n.numeric() == -2.675
    n.round_to = 2
    assert n.numeric() == -2.68 and not calls
    n.value = "0x1.3p1"
    assert n.numeric() == 2.38 and calls == ["0x1.3p1"]
    n.round_to = 1
    assert n.numeric() == 2.4 and len(calls) == 1
    for v in (-0.0, 7, 10**20):
        n = Number("n", v)
        assert n.value == str(v) and math.copysign(1, n.numeric()) == math.copysign(1, v)
    for v in (True, math.nan, math.inf):
        with pytest.raises(ScriptError):
            Number("n", v)
