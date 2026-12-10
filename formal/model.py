"""The finite tags, persistent stores and proof driver shared by the SMT models."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import z3 as z

from pymybot.errors import ScriptError


class VerificationError(ScriptError):
    """A verification condition has a counterexample or could not be decided."""


@dataclass(frozen=True)
class ProofResult:
    name: str
    status: str
    scope: str


def prove(name: str, assumptions: Iterable, conclusion, scope: str) -> ProofResult:
    """A sat or unknown result fails closed. Include the model for a failed VC."""
    solver = z.Solver()
    solver.set(timeout=30_000)
    solver.add(*assumptions)
    domain = solver.check()
    if domain != z.sat:
        reason = "inconsistent" if domain == z.unsat else solver.reason_unknown()
        raise VerificationError(f"{name}: invalid proof domain ({reason})")
    solver.add(z.Not(conclusion))
    result = solver.check()
    if result == z.sat:
        raise VerificationError(f"{name}: sat; counterexample: {solver.model()}")
    if result == z.unknown:
        raise VerificationError(f"{name}: unknown ({solver.reason_unknown()})")
    return ProofResult(name, str(result), scope)


def among(expr, values):
    return z.Or(*[expr == value for value in values])


def finite(value):
    return z.And(z.Not(z.fpIsNaN(value)), z.Not(z.fpIsInf(value)))


I = z.IntSort()
STORE = z.ArraySort(I, I)
MASK = z.ArraySort(I, z.BoolSort())
# Opaque value IDs include absent bindings and immutable, validated JSON trees.
# Masks distinguish a fork-local absent value from a fall-through read.
def overlay(base, mask, values):
    key = z.FreshInt("key")
    return z.Lambda([key], z.If(mask[key], values[key], base[key]))


def guarded_store(store, protected, key, value):
    return z.If(protected[key], store, z.Store(store, key, value))
