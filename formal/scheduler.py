"""Reference round/branch semantics and a bounded refinement by resumable PCs."""
from __future__ import annotations

from typing import NamedTuple

import z3 as z

from .model import I, prove


class State(NamedTuple):
    base: object
    local: tuple
    dirty: tuple
    trace: object
    count: object


def scheduling(*, reverse=False):
    n = z.IntVector("branch_rows", 2)
    receipts = z.Array("fixed_receipts", I, I)
    initial = z.Int("initial_binding")
    device = z.Function("device_at", I, I, I)
    echo = z.Function("echo_at", I, I, z.BoolSort())
    params = z.Function("params_at", I, I, I, I)
    event_sort, event, _ = z.TupleSort("dispatch_event", [I, I, z.BoolSort(), I])
    empty = z.Empty(z.SeqSort(event_sort))
    start = State(initial, (initial, initial), (False, False), empty, z.IntVal(0))

    # Each row may observe the shared binding and writes its fixed receipt to
    # its fork. This makes publication order observable by the next reader.
    def visit(s, b, row, yields, finishes):
        current = z.If(s.dirty[b], s.local[b], s.base)
        receipt = receipts[s.count]
        emitted = event(device(b, row), params(b, row, current), echo(b, row), receipt)
        local = list(s.local)
        dirty = list(s.dirty)
        local[b] = z.If(yields, receipt, local[b])
        dirty[b] = z.Or(dirty[b], yields)
        return State(z.If(z.And(finishes, s.dirty[b]), s.local[b], s.base),
                     tuple(local), tuple(dirty), z.If(yields, z.Concat(s.trace, z.Unit(emitted)), s.trace),
                     z.If(yields, s.count + 1, s.count))

    # Reference generator iteration visits branch b at round r iff it has
    # yielded at least r times. Completion takes one extra end-of-body step.
    ref = start
    for r in range(3):
        for b in range(2):
            ref = visit(ref, b, r, r < n[b], r == n[b])

    # The state machine owns a PC and a runnable bit per branch. Repeated
    # turns advance a circular cursor and skip already-absorbed branches.
    actual = start
    pc = [z.IntVal(0), z.IntVal(0)]
    runnable = [z.BoolVal(True), z.BoolVal(True)]
    for turn in range(6):
        b = (turn + int(reverse)) % 2
        done = z.And(runnable[b], pc[b] == n[b])
        running = z.And(runnable[b], pc[b] != n[b])
        actual = visit(actual, b, pc[b], running, done)
        pc[b] = z.If(running, pc[b] + 1, pc[b])
        runnable[b] = z.And(runnable[b], z.Not(done))
    bounds = [z.And(length >= 0, length <= 2) for length in n]
    yield prove("parallel.pc_refinement", bounds, z.And(ref.trace == actual.trace, ref.base == actual.base,
                                                        ref.count == actual.count, z.Not(z.Or(*runnable))),
                "2 branches, each 0..2 yields; arbitrary fixed receipts, dispatch parameters and echo flags")

    # Independent of row count and number of branches. Given a round snapshot
    # and a cursor, any two choices satisfying 'first still runnable' agree.
    alive = z.Array("alive", I, z.BoolSort())
    cursor, a, b, i, length = z.Ints("cursor chosen_a chosen_b index branch_count")
    def first(k):
        return z.And(k >= cursor, k < length, alive[k],
                     z.ForAll(i, z.Implies(z.And(i >= cursor, i < k), z.Not(alive[i]))))
    yield prove("parallel.unique_next", [cursor >= 0, first(a), first(b)], a == b,
                "Arbitrary finite round snapshot; fixed step/receipt implies unique next trace prefix")


    # The native cursor may pass completed slots without calling the budget
    # hook. Between checks it visits strictly fewer than branch_count holes.
    rank = length - cursor
    following = z.If(cursor + 1 == length, 0, cursor + 1)
    yield prove("parallel.hole_scan", [length > 0, cursor > 0, cursor < length],
                z.Or(following == 0, z.And(length - following >= 0, length - following < rank)),
                "Unchecked skips reach a checked round boundary or a live visit; arbitrary branch count")

    # A failing round may already have completed and published earlier
    # branches. Save that parent as the unwind baseline. Frame destruction
    # discards overlays; it may run in any sibling order.
    from .model import MASK, STORE, overlay
    prior, committed, private = z.Consts("before_round finished_values local_values", STORE)
    written = z.Const("finished_writes", MASK)
    parent = overlay(prior, written, committed)
    stores = z.Array("branch_frame_stores", I, STORE)
    parent_id, failing, sibling, key = z.Ints("parent_id failing_id sibling_id key")
    stack = z.Store(stores, parent_id, parent)
    stack = z.Store(stack, failing, private)
    empty_store = z.K(I, -1)
    unwind_ab = z.Store(z.Store(stack, failing, empty_store), sibling, empty_store)
    unwind_ba = z.Store(z.Store(stack, sibling, empty_store), failing, empty_store)
    yield prove("parallel.error_unwind_confinement", [z.Distinct(parent_id, failing, sibling)], z.And(
        unwind_ab == unwind_ba, unwind_ab[parent_id][key] == parent[key],
        unwind_ab[failing] == empty_store, unwind_ab[sibling] == empty_store),
        "Arbitrary committed parent, two distinct failing/live frames discarded; induction over remaining siblings")
