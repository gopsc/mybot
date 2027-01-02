"""Inductive obligations for the edge protocol, separate from the DSL proof set.

Signatures, measured images, authenticated owner IDs and durable atomic state
transitions are premises. The model does not verify crypto or OS primitives.
"""
from __future__ import annotations

import z3 as z

from .model import VerificationError, prove

MAX_COUNTER = 2**64 - 1


def _obligations(mutant=False):
    from pymybot.edge.contract import TRIPLES, profile

    # Build the implementation relation from the workstation's profile table.
    # Compare it with the independently specified set of legal package shapes.
    port, triple, firmware = z.Strings("port triple payload_kind")
    board, policy_board, hal, policy_hal = z.Ints("board policy_board hal policy_hal")
    run_ms, play_ms, lease_ms = z.Ints("run_ms play_ms lease_ms")
    trusted, measured, policy_ok = z.Bools("trusted measured policy_ok")
    profiles = [profile(p)["target"] for p in TRIPLES]
    valid = z.Or(*(z.And(port == p["port"], triple == p["triple"],
                         firmware == ("elf" if p["port"].startswith("linux-") else "firmware"))
                   for p in profiles))
    admission = z.And(valid, trusted, measured, policy_ok, board == policy_board,
                      True if mutant else hal == policy_hal, play_ms > 0, play_ms < lease_ms, lease_ms <= run_ms)
    expected = z.Or(z.And(port == "linux-armv7hf", triple == "armv7-unknown-linux-gnueabihf", firmware == "elf"),
                    z.And(port == "linux-aarch64", triple == "aarch64-unknown-linux-gnu", firmware == "elf"),
                    z.And(port == "bare-v7em", triple == "thumbv7em-none-eabi", firmware == "firmware"),
                    z.And(port == "rtos-v8m", triple == "thumbv8m.main-none-eabi", firmware == "firmware"))
    yield ("edge.target_admission", [admission],
           z.And(expected, trusted, measured, policy_ok, board == policy_board, hal == policy_hal,
                 0 < play_ms, play_ms < run_ms, lease_ms <= run_ms),
           "Every admitted simulation target has a legal ABI, local policy and deadline ordering.")

    # Sequentialization at durable acceptance, before any application dispatch.
    busy, authorized, fresh, same_ticket = z.Bools("busy authorized fresh same_ticket")
    owner, requester = z.Ints("owner requester")
    accept = z.And(authorized, fresh, z.Not(same_ticket), True if mutant else z.Not(busy))
    next_owner = z.If(accept, requester, owner)
    yield ("edge.single_owner", [owner >= 0, requester >= 0],
           z.And(z.Implies(busy, z.And(z.Not(accept), next_owner == owner)),
                 z.Implies(same_ticket, z.Not(accept)), z.Implies(accept, next_owner == requester)),
           "A serialized start cannot steal an active owner or re-execute the owner's duplicate.")

    boot, seq, persisted, future, new_boot = z.Ints("boot seq persisted future new_boot")
    reset = z.Bool("reset")
    after = z.If(reset, 1, persisted + (0 if mutant else 1))
    constraints = [boot >= 1, boot <= MAX_COUNTER, seq == persisted, seq >= 1, seq < MAX_COUNTER,
                   new_boot == z.If(reset, boot + 1, boot), new_boot <= MAX_COUNTER,
                   future >= after, future <= MAX_COUNTER]
    yield ("edge.consumed_sequence", constraints,
           z.And(after >= 1, after <= MAX_COUNTER, z.Or(new_boot != boot, seq < future)),
           "A committed ticket stays spent through monotone progress and a nonwrapping reboot.")

    latched, stop, expired, failed, remote, renew, wants = z.Bools(
        "latched stop expired failed remote renew wants")
    now, lease, deadline = z.Ints("now lease deadline")
    cause = z.Or(stop, expired, failed, now >= deadline, z.And(remote, now >= lease))
    blocked = z.Or(z.And(latched, z.Not(renew)) if mutant else latched, cause)
    dispatch = z.And(wants, busy, z.Not(blocked))
    yield ("edge.stop_latch", [now >= 0, lease > 0, deadline >= lease],
           z.Implies(z.Or(latched, cause), z.And(blocked, z.Not(dispatch))),
           "Once stopped, failed or expired, no renewal enables another dispatch in that run.")


def deployment_proofs():
    """Check both the invariant and one faulty transition per property."""
    results = [prove(*obligation) for obligation in _obligations()]
    for name, assumptions, conclusion, _ in _obligations(mutant=True):
        solver = z.Solver()
        solver.set(timeout=30000)
        solver.add(*assumptions, z.Not(conclusion))
        if solver.check() != z.sat:
            raise VerificationError(f"{name} negative control did not produce a counterexample")
    return results
