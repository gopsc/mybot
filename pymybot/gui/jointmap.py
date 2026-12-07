"""Qt-free mapping from sampled robot variables to 3D joint angles (P2 groundwork).

The 3D bridge consumes values from ``serve`` sampling; this module turns a raw
servo/register value into a bounded, render-safe degree value and maps an ordered
variable list into the four leg rotations the quadruped scene expects. Kept free
of Qt so it is unit-testable headless.
"""
from __future__ import annotations

import math

DEFAULT_LIMIT = 60.0
LEG_COUNT = 4


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def servo_degrees(raw, *, minimum=0.0, maximum=1023.0, span=180.0, invert=False):
    """Map a raw servo value in ``[minimum, maximum]`` to a centred degree angle."""
    low, high = _number(minimum), _number(maximum)
    value, span = _number(raw), _number(span)
    if value is None or low is None or high is None or span is None or high == low:
        return 0.0
    fraction = (value - low) / (high - low)
    fraction = max(0.0, min(1.0, fraction))
    if invert:
        fraction = 1.0 - fraction
    return (fraction - 0.5) * span


def joint_angles(values, order, *, limit=DEFAULT_LIMIT):
    """Map ``values[name]`` into a bounded degree list following ``order``.

    Missing or malformed entries become ``0.0``; every angle is clamped to
    ``[-limit, limit]`` so a bad sample cannot spin or detach a scene leg.
    Order length is preserved (the scene pads/uses the first eight).
    """
    cap = abs(_number(limit) or DEFAULT_LIMIT)
    angles = []
    for name in order:
        number = _number(values.get(name)) if isinstance(values, dict) else None
        angles.append(0.0 if number is None else max(-cap, min(cap, number)))
    return angles


def leg_angles(values, order, *, minimum=0.0, maximum=1023.0, span=180.0, invert=False,
               limit=DEFAULT_LIMIT):
    """Convenience for raw servo registers: map each ordered name to leg degrees."""
    cap = abs(_number(limit) or DEFAULT_LIMIT)
    angles = []
    for name in order:
        raw = values.get(name) if isinstance(values, dict) else None
        degree = servo_degrees(raw, minimum=minimum, maximum=maximum, span=span, invert=invert)
        angles.append(max(-cap, min(cap, degree)))
    return angles