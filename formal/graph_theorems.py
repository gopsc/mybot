"""Local algebraic, controller and deadline obligations for gain-graph blocks.

Use the production Hamilton product on symbolic coordinates. Proofs of the
global finite graph and packet-history theorems live in the QSBG Lean artifact.
"""
from __future__ import annotations

import sys

import z3 as z

from pymybot.gain_graph import MIN_NORM, conjugate, multiply
from .model import finite, prove


def _equal(a, b):
    return z.And(*(x == y for x, y in zip(a, b, strict=True)))


def _norm2(q):
    return sum(x*x for x in q)


def _negative(v):
    return [-x for x in v]


def _unit_identity(lhs, rhs, norm2, factors):
    """Check a polynomial certificate for each coordinate modulo norm² = 1.

    Reduce the residual with Z3's sum-of-monomials normalizer before nonlinear
    search. The identity holds for arbitrary coordinates, and the remaining
    factor vanishes by the unit assumption. This avoids variable-order-sensitive
    cylindrical algebraic decomposition of the expanded Hamilton products.
    """
    residuals = [z.simplify(a-b-(norm2-1)*k, som=True) for a, b, k in zip(lhs, rhs, factors, strict=True)]
    return z.And(norm2-1 == 0, *(r == 0 for r in residuals))


def algebra():
    a, b, c, d, i, j, k = z.Reals("a b c d i j k")

    def embed(x, y):
        return [x, y*i, y*j, y*k]

    yield prove("graph.complex_embed_homomorphism", [_norm2([i, j, k]) == 1],
                _unit_identity(embed(a*c-b*d, a*d+b*c), multiply(embed(a, b), embed(c, d)),
                               _norm2([i, j, k]), [b*d, 0, 0, 0]),
                "Complex multiplication for every pure unit Hamilton axis over the reals")

    s, t, q = (z.RealVector(name, 4) for name in ("s", "t", "q"))
    gain = multiply(t, conjugate(s))
    right = multiply(gain, multiply(s, q))
    # s = 1, t = I, left multiplier J. The row residual is exactly 2K.
    x, y = [0, 1, 0, 0], [0, 0, 1, 0]
    residual = [u-v for u, v in zip(multiply(x, y), multiply(y, x))]
    yield prove("graph.quat_noncommutativity_right_kernel", [_norm2(s) == 1],
                z.And(_unit_identity(right, multiply(t, q), _norm2(s), multiply(t, q)),
                      _equal(residual, [0, 0, 0, 2])),
                "One arbitrary balanced edge preserves right multiples, J on the left fails on gain I")

    # An arbitrary ordered path prefix s continued by an edge g must give
    # prefix t. With root prefix 1, these two inverse laws prove the induction
    # step in both directions, including a closing edge with t = 1.
    g = z.RealVector("g", 4)
    extended = multiply(g, s)
    yield prove("graph.gain_balance_holonomy", [_norm2(s) == 1],
                z.And(_unit_identity(multiply(gain, s), t, _norm2(s), t),
                      _unit_identity(multiply(extended, conjugate(s)), g, _norm2(s), g),
                      _equal(multiply([1, 0, 0, 0], s), s)),
                "Unit prefix transport and inverse factorization for a finite walk, with identity base case")


def sign_invariance(*, canonicalize=True):
    q = z.RealVector("relative", 4)

    def orient(v):
        if not canonicalize:
            return v
        # The first nonzero component decides at a half turn (real part zero).
        flip = z.BoolVal(False)
        for x in reversed(v):
            flip = z.If(x == 0, flip, x < 0)
        return [z.If(flip, -x, x) for x in v]

    # Negating either input negates q_d * conjugate(q_hat). Equality of the
    # canonical arguments implies equality under any deterministic readout.
    target, estimate = (z.RealVector(name, 4) for name in ("target", "estimate"))
    product = multiply(target, conjugate(estimate))
    yield prove("graph.sign_invariance_error", [],
                z.And(_equal(multiply(_negative(target), conjugate(estimate)), _negative(product)),
                      _equal(multiply(target, conjugate(_negative(estimate))), _negative(product)),
                      _equal(orient(q), orient(_negative(q))), orient(q)[0] >= 0),
                "Antipodes give identical shortest-arc inputs, including the exact pi tie")
    yield prove("graph.sign_invariance_markley", [],
                z.And(*(q[i]*q[j] == (-q[i])*(-q[j]) for i in range(4) for j in range(i, 4))),
                "Ten upper-triangular moment entries under an arbitrary sample sign flip")


def controller(*, clamp=True):
    fp = z.FPSort(11, 53)
    length, component, command, old = z.FPs("length component command old", fp)
    limit = z.FPVal(sys.float_info.max, fp)

    def ordered(v):
        return z.And(z.fpGEQ(v, -limit), z.fpLEQ(v, limit))

    quotient = z.fpDiv(z.RNE(), component, length)
    valid = z.And(ordered(length), z.fpGEQ(length, z.FPVal(MIN_NORM, fp)),
                  ordered(component), ordered(quotient), ordered(command))
    yield prove("graph.finiteness_and_norm_guard", [finite(old)],
                z.And(finite(z.If(valid, command, old)),
                      z.Implies(valid, z.And(finite(quotient), finite(length), z.Not(z.fpIsZero(length))))),
                "Binary64 norm threshold, normalized value and final command guards preserve finite sinks")

    raw, bound = z.Reals("command limit")
    clipped = z.If(raw < -bound, -bound, z.If(raw > bound, bound, raw)) if clamp else raw
    # Velocity is bounded radially, whereas torque, yaw and offset are scalar.
    vx, vy, speed = z.Reals("vx vy speed")
    scale = z.If(speed > bound, bound/speed, 1)
    yield prove("graph.actuator_saturation", [bound > 0, speed >= 0, speed*speed == vx*vx + vy*vy],
                z.And(-bound <= clipped, clipped <= bound, (vx*scale)**2 + (vy*scale)**2 <= bound**2),
                "Real component clamps and radial velocity clipping, for all finite magnitudes")

    old, packet, tick = z.Ints("previous packet tick")
    fresh = z.If(z.And(packet > old, packet <= tick), packet, old)
    yield prove("graph.timestamp_monotonicity", [0 <= old, old <= tick],
                z.And(0 <= old, old <= fresh, fresh <= tick, tick-fresh >= 0,
                      z.Implies(packet <= tick, packet <= fresh)),
                "Freshest nonfuture packet fold and nonnegative prediction age")


def deadline():
    h, t, arrival, d, burst, latency, slots = z.Ints("hop time arrival distance burst latency slots")
    step = burst + latency
    yield prove("graph.deadline_hop_budget",
                [burst >= 0, latency >= 1, 0 <= h, h < d, 0 <= t, t <= h*step,
                 t <= arrival, arrival <= t+step, d*step <= slots],
                z.And(0 <= 0*step, arrival <= (h+1)*step, (h+1)*step <= d*step, arrival <= slots),
                "Base and arbitrary retained hop under the assumed per-link arrival bound")


def graph_theorems():
    yield from algebra()
    yield from sign_invariance()
    yield from controller()
    yield from deadline()
