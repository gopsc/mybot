"""Local preservation lemmas and finite refinements of the DSL transition rules.

See formal/README.md for the interpretation of values, bounds and assumptions.
"""
from __future__ import annotations

import sys

import z3 as z

from pymybot.actions import MAX_OUTPUTS, MAX_OUTPUT_BYTES
from pymybot.include import MAX_MERGED_CELLS, MAX_MERGED_ROWS, MAX_PHASE
from pymybot.matrix import MAX_BLOCK_DEPTH

from .model import I, MASK, STORE, among, finite, guarded_store, overlay, prove


# Abstract dynamic tags and primitive instructions. NUM_ADD and CONCAT are
# distinct selections of the surface '+' overload.
NUM, TXT, BOOL, OBJ, ARR, NULL, ERR = range(7)
ADD, SUB, MUL, DIV, MOD, ORDER, EQUAL, LOGICAL, NEG, NOT, PARAM, COND, REFARG = range(13)


def expression_types():
    op, a, b = z.Ints("operator lhs_type rhs_type")
    numbers = z.And(a == NUM, b == NUM)
    scalar = among(a, [NUM, TXT, BOOL])
    concat = z.And(scalar, among(b, [NUM, TXT, BOOL]), z.Or(a == TXT, b == TXT))

    # Typing judgments state operand premises for each possible result.
    numeric_judgment = z.Or(z.And(among(op, [ADD, SUB, MUL, DIV, MOD]), numbers),
                            z.And(op == NEG, a == NUM),
                            z.And(among(op, [PARAM, REFARG]), a == NUM))
    text_judgment = z.Or(z.And(op == ADD, concat),
                         z.And(op == PARAM, among(a, [TXT, OBJ, ARR])),
                         z.And(op == REFARG, a == TXT))
    bool_judgment = z.Or(z.And(op == ORDER, numbers), z.And(op == EQUAL, scalar, a == b),
                         z.And(op == LOGICAL, a == BOOL, b == BOOL),
                         z.And(among(op, [COND, NOT]), a == BOOL))
    expected = z.If(numeric_judgment, NUM, z.If(text_judgment, TXT, z.If(bool_judgment, BOOL, ERR)))

    # Checked evaluator dispatch, organized by operation rather than by result.
    entries = [
        (ADD, z.If(numbers, NUM, z.If(z.Or(z.And(a == TXT, b <= BOOL), z.And(b == TXT, a <= BOOL)), TXT, ERR))),
        (SUB, z.If(numbers, NUM, ERR)), (MUL, z.If(numbers, NUM, ERR)),
        (DIV, z.If(numbers, NUM, ERR)), (MOD, z.If(numbers, NUM, ERR)),
        (ORDER, z.If(numbers, BOOL, ERR)), (EQUAL, z.If(z.And(scalar, a == b), BOOL, ERR)),
        (LOGICAL, z.If(z.And(a == BOOL, b == BOOL), BOOL, ERR)),
        (NEG, z.If(a == NUM, NUM, ERR)), (NOT, z.If(a == BOOL, BOOL, ERR)),
        (PARAM, z.If(among(a, [OBJ, ARR]), TXT, z.If(among(a, [NUM, TXT]), a, ERR))),
        (COND, z.If(a == BOOL, BOOL, ERR)), (REFARG, z.If(among(a, [NUM, TXT]), a, ERR)),
    ]
    outcome = z.IntVal(ERR)
    for tag, result in entries:
        outcome = z.If(op == tag, result, outcome)
    yield prove("expression.preservation", [a >= NUM, a <= NULL, b >= NUM, b <= NULL,
                                           op >= ADD, op <= REFARG], outcome == expected,
                "All primitive operand tags; successful evaluated operands and sink conversions")


    # Materialize the production front end's *complete* finite operator-type
    # table. An implementation/table mismatch gives op/operand counterexamples.
    from pymybot.compiler.types import operator_type

    kinds = ("number", "text", "boolean", "object", "array", "null")
    surface = [("+", ADD), ("-", SUB), ("*", MUL), ("/", DIV), ("%", MOD),
               ("<", ORDER), ("<=", ORDER), (">", ORDER), (">=", ORDER),
               ("==", EQUAL), ("!=", EQUAL), ("&&", LOGICAL), ("||", LOGICAL),
               ("positive", NEG), ("negate", NEG), ("not", NOT)]
    spelling = z.Int("spelling")
    claims = []
    for idx, (token, tag) in enumerate(surface):
        unary = tag in {NEG, NOT}
        result_for_tags = z.IntVal(ERR)
        for left, lt in enumerate(kinds):
            for right, rt in enumerate((None,) if unary else kinds):
                impl = operator_type(token, lt, rt)
                result = ERR if impl is None else kinds.index(impl)
                if result != ERR:
                    key = (a == left) if unary else z.And(a == left, b == right)
                    result_for_tags = z.If(key, result, result_for_tags)
        claims.append(z.Implies(z.And(spelling == idx, op == tag), result_for_tags == expected))
    yield prove("expression.frontend_table", [a >= NUM, a <= NULL, b >= NUM, b <= NULL], z.And(*claims),
                "Production operator_type versus the type judgment for all concrete tags and spellings")


def floating_point():
    fp = z.FPSort(11, 53)
    x, y, candidate = z.FPs("x y candidate", fp)
    maximum = z.FPVal(sys.float_info.max, fp)
    zero = z.FPVal(0, fp)

    # These are the ordered lower/upper LLVM comparisons emitted by binary().
    def admitted(value):
        return z.And(z.fpGEQ(value, z.fpNeg(maximum)), z.fpLEQ(value, maximum))

    yield prove("float64.guard", [], admitted(candidate) == finite(candidate),
                "All binary64 encodings at numeric dispatch and JSON-leaf validation boundaries")
    divisor_ok = z.Not(z.fpEQ(y, zero))
    yield prove("float64.divisor", [finite(y)], divisor_ok == z.Not(z.fpIsZero(y)),
                "Both signed zeros are forbidden for division and fmod")
    quotient = z.fpDiv(z.RNE(), x, y)
    yield prove("float64.division", [finite(x), finite(y), divisor_ok, admitted(quotient)],
                finite(quotient), "IEEE-754 binary64 round-to-nearest-even with post-op overflow check")

    # An unconstrained libm/frem result must pass precisely the same guard.
    # Parameter buffer and path-copied Struct have different old values.
    slot, dest = z.Ints("slot dest")
    params, leaves = z.Array("params", I, fp), z.Array("leaves", I, fp)
    for sink, prior in (("dispatch", params), ("struct", leaves)):
        written = z.If(z.And(divisor_ok, admitted(candidate)), z.Store(prior, dest, candidate), prior)
        yield prove("float64." + sink + "_sink",
                    [finite(prior[slot]), finite(x), finite(y)],
                    finite(written[slot]),
                    "Pointwise preservation for an arbitrary candidate result and numeric leaf")

    # fmod is truncating remainder. SMT fp.rem rounds the quotient to nearest;
    # using that operator here would silently prove a different operation.
    # Work in nonnegative magnitudes; restoring dividend sign preserves |r|.
    magnitude, modulus, quotient_magnitude = z.Reals("magnitude modulus quotient_magnitude")
    truncated = z.ToInt(quotient_magnitude)
    remainder = (quotient_magnitude - truncated) * modulus
    yield prove("fmod.truncating_remainder",
                [magnitude >= 0, modulus > 0, quotient_magnitude == magnitude / modulus],
                z.And(remainder == magnitude - truncated * modulus, remainder >= 0, remainder < modulus),
                "Exact real refinement for finite operands; restore dividend sign incl. negative zero")


def store_properties():
    before, working, local, sibling = z.Consts("before working local sibling", STORE)
    flow, hardware, declared, dirty, sibling_dirty = z.Consts("flow hardware declared dirty sibling_dirty", MASK)
    probe, key, value = z.Ints("probe written_key value")
    protected = z.Lambda([probe], z.Or(flow[probe], hardware[probe]))
    after = guarded_store(before, protected, key, value)
    yield prove("registry.protected_write", [protected[probe]], after[probe] == before[probe],
                "Single declaration, capture or Reflex argument write, universally over names")
    new_dirty = z.If(protected[key], dirty, z.Store(dirty, key, True))
    yield prove("registry.protected_absorb",
                [protected[probe], z.Not(dirty[probe])],
                z.And(z.Not(new_dirty[probe]),
                      overlay(before, new_dirty, local)[probe] == before[probe]),
                "Inductive dirty-mask invariant, initially empty; bulk completion absorb")

    # Pointwise restoration also applies when the old binding is absent.
    saved = overlay(z.K(I, -1), declared, before)
    restored = overlay(working, declared, saved)
    yield prove("scope.exact_restoration", [],
                z.And(z.Implies(declared[probe], restored[probe] == before[probe]),
                      z.Implies(z.Not(declared[probe]), restored[probe] == working[probe])),
                "Arbitrary protected or missing bindings, explicit names only")

    # Stack push, body overwrite with arbitrary result, pop; no restriction on
    # body writes, including path-copy replacement of a complete JSON tree.
    frames = z.Array("frames", I, STORE)
    depth = z.Int("frame_depth")
    stack = z.Store(frames, depth, before)
    # Body is allowed to open and change its own nested frame.
    stack = z.Store(stack, depth + 1, working)
    popped = stack[depth]
    success, has_capture = z.Bools("success caller_capture")
    receipt_field = z.Function("receipt_field", I, I)
    last = z.Int("sink_last")
    exited = z.If(z.And(success, has_capture), guarded_store(popped, protected, key, receipt_field(last)), popped)
    yield prove("reflex.confinement", [], z.And(popped == before,
                z.If(z.And(success, has_capture, key == probe, z.Not(protected[key])),
                     exited[probe] == receipt_field(last), exited[probe] == before[probe])),
                "Restore caller on success/error; only explicit caller capture can write sink.last")

    # Represent sibling branches as two slots in a vector. This catches e.g.
    # accidentally addressing the active sibling's overlay in the store step.
    spaces = z.Array("overlays", I, STORE)
    masks = z.Array("written", I, MASK)
    a, b = z.Ints("branch_a branch_b")
    masks2 = z.Store(masks, a, z.Store(masks[a], key, True))
    spaces2 = z.Store(spaces, a, z.Store(spaces[a], key, value))
    yield prove("parallel.active_noninterference", [a != b],
                overlay(before, masks[b], spaces[b])[probe] ==
                overlay(before, masks2[b], spaces2[b])[probe],
                "Two active forks, shared parent fixed until a branch completes")
    merged = overlay(before, dirty, local)
    read = overlay(merged, sibling_dirty, sibling)[probe]
    yield prove("parallel.completion_visibility", [],
                read == z.If(sibling_dirty[probe], sibling[probe], z.If(dirty[probe], local[probe], before[probe])),
                "Sibling private entries win; completed branch writes visible on fall-through")


def merge_properties():
    # Pairwise source-header identifiers. Compare the pair actually selected
    # for the merged columns even if either source repeats a device internally.
    left = z.IntVector("left_device", 3)
    right = z.IntVector("right_device", 3)
    combined = left + right
    i, j = z.Ints("left_column right_column")
    joined = z.Array("joined_headers", I, I)
    for col, device in enumerate(combined):
        joined = z.Store(joined, col, device)
    yield prove("merge.device_disjointness", [z.And(*[x != y for x in left for y in right]),
                                              i >= 0, i < 3, j >= 3, j < 6],
                joined[i] != joined[j], "3 columns per side; source header identifiers before dynamic resolution")

    # -1 is raw dash, nonnegative tags denote arbitrary raw source cells.
    raw = z.IntVector("raw", 6)
    resolved = []
    previous = z.IntVal(-1)
    for item in raw:
        previous = z.If(item == -1, previous, item)
        resolved.append(previous)
    seed_claims = []
    for cut in range(1, len(raw)):
        source = resolved[cut]
        for n in range(cut, len(raw)):
            if n == cut:
                # Independent definition of first retained input, scan backwards.
                retained = raw[n]
                for k in range(n - 1, -1, -1):
                    retained = z.If(retained == -1, raw[k], retained)
            else:
                retained = z.If(raw[n] == -1, retained, raw[n])
            seed_claims.append(retained == (source if n == cut else resolved[n]))
    yield prove("merge.negative_phase_seed", [v >= -1 for v in raw], z.And(*seed_claims),
                "6 input rows; all 5 negative phases retaining at least one row")
    # Another column of the same resolved device can activate the device.
    other = z.IntVector("other_column", len(raw))
    active = z.Or(*[v != -1 for v in list(raw) + list(other)])
    # -2 denotes skip, -3 denotes synthetic numeric zero, distinct from source tokens.
    claims = []
    for idx, inherited in enumerate(resolved):
        latest = z.IntVal(-1)
        for pos in range(idx + 1):
            latest = z.If(raw[pos] >= 0, pos, latest)
        # Source language independently identifies the last non-dash position.
        selected = z.IntVal(-1)
        for pos in range(idx + 1):
            selected = z.If(latest == pos, raw[pos], selected)
        canonical = z.If(inherited == -1, z.If(active, -2, -3), inherited)
        reference = z.If(latest < 0, z.If(active, -2, -3), selected)
        claims.append(canonical == reference)
    yield prove("inheritance.desugaring", [v >= -1 for v in list(raw) + list(other)], z.And(*claims),
                "6 rows, 2 columns of one resolved device; expressions, echo and captures remain raw tokens")

    a, b, phase, lw, rw, row, col = z.Ints("rows_a rows_b phase left_width right_width row column")
    rows = z.If(a >= b + phase, a, b + phase)
    width = lw + rw
    size = rows * width
    yield prove("merge.output_bounds",
                [a >= 0, b >= 0, phase >= -MAX_PHASE, phase <= MAX_PHASE, lw >= 0, rw >= 0,
                 rows <= MAX_MERGED_ROWS, size <= MAX_MERGED_CELLS,
                 row >= 0, row < rows, col >= 0, col < width],
                z.And(row < MAX_MERGED_ROWS, row * width + col >= 0, row * width + col < MAX_MERGED_CELLS),
                "Every emitted row and flattened cell index under the production allocation guards")


def resources():
    depth, suspended, other = z.Ints("depth suspended other")
    enter = z.Bool("enter")
    # Keep the accounting of this branch independent of suspended siblings.
    total = depth + suspended
    next_depth = z.If(enter, depth + 1, depth - 1)
    yield prove("resource.depth", [depth >= 0, suspended >= 0, total <= MAX_BLOCK_DEPTH,
                                  z.If(enter, total < MAX_BLOCK_DEPTH, depth > 0)],
                z.And(next_depth >= 0, next_depth + suspended <= MAX_BLOCK_DEPTH),
                "Induction step for simultaneous open guards; the top-level run frame is depth zero")
    count, size = z.Ints("output_count output_size")
    yield prove("resource.output_budget", [count >= 0, count < MAX_OUTPUTS, size >= 0,
                                          other >= 0, other <= MAX_OUTPUT_BYTES - size],
                z.And(count + 1 <= MAX_OUTPUTS, size + other <= MAX_OUTPUT_BYTES),
                "Successful collector append preserves both limits")


def optimization_lemmas():
    fp = z.Float64()
    x = z.FP("constant_fold_operand", fp)
    one = z.FPVal(1.0, fp)
    # Multiplication by +1 is exact, including preservation of -0.0.
    product = z.fpMul(z.RNE(), x, one)
    yield prove("lowering.fold_identity", [finite(x)],
                z.fpToIEEEBV(product) == z.fpToIEEEBV(x),
                "Pure finite multiplication by +1, bit-exact including signed zero")

    before = z.Array("row_entry", I, I)
    target, read, value, device, echo = z.Ints("capture_target read_key receipt device echo")
    # The candidate may forward only a successful pure load. Both versions
    # retain the budget/error check. An intervening capture must invalidate a
    # potentially aliasing read.
    after = z.Store(before, target, value)
    reloaded = after[read]
    forwarded = z.If(target == read, after[read], before[read])
    dispatch = z.Function("dispatch_observation", I, I, I, I)
    receipt = z.Function("driver_receipt", I, I)
    obs = dispatch(device, reloaded, echo)
    optimized = dispatch(device, forwarded, echo)
    yield prove("lowering.capture_aware_load", [], z.And(obs == optimized,
                z.Store(after, target, receipt(obs)) == z.Store(after, target, receipt(optimized))),
                "Successful pure binding loads with a retained check and one intervening capture")


    # Forwarding keys are injective triples. A cached successful literal
    # calculation is a function of that binding, its source, and its rounding.
    binding, literal, digits, new_binding, new_literal, new_digits = z.Ints(
        "binding literal digits new_binding new_literal new_digits")
    key_sort, cache_key, _ = z.TupleSort("literal_cache_key", [I, I, I])
    original_key = cache_key(binding, literal, digits)
    current_key = cache_key(new_binding, new_literal, new_digits)
    successful_value = z.Function("literal_value", key_sort, I)
    hit_mask = z.Store(z.K(key_sort, False), original_key, True)
    cached = z.Store(z.Array("cached_literals", key_sort, I), original_key, successful_value(original_key))
    invalidated = z.Bool("capture_or_scope_barrier")
    candidate = z.If(z.And(hit_mask[current_key], z.Not(invalidated)),
                     cached[current_key], successful_value(current_key))
    yield prove("lowering.literal_cache_key", [], candidate == successful_value(current_key),
                "Production key fields, successful literal bindings, arbitrary edits and invalidation")


def inductive_resources_and_merge():
    remaining, cost, k = z.Ints("remaining fold_cost unit_prefix")
    stopped = z.Bool("stop_observed")
    domain = [remaining >= 0, cost > 0]
    # The state after k successful unit-decrements is remaining-k. Check
    # initialization, single-step preservation, and the first failing prefix.
    count = z.Int("sequential_count")
    yield prove("resource.fold_debit_induction", [*domain, k >= 0, k < cost, k < remaining,
                                                count == remaining - k],
                count - 1 == remaining - (k + 1),
                "Arbitrary finite fold length; unit-debit induction from k=0")
    can_finish = z.ForAll(k, z.Implies(z.And(k >= 0, k < cost), remaining - k > 0))
    yield prove("resource.fold_debit_threshold", domain, z.And(
        z.And(z.Not(stopped), can_finish) == z.And(z.Not(stopped), remaining - cost >= 0),
        z.Implies(remaining < cost, z.And(remaining - remaining == 0,
                   z.ForAll(k, z.Implies(z.And(k >= 0, k < remaining), remaining - k > 0))))),
        "Fixed stop flag, stock runtime; exhaustion on attempt remaining+1; custom budgets keep unit checks")

    r, cut, height, src, compiled, raw = z.Ints("row cut height source_prefix retained_prefix next_raw")
    until = [height > 0, height <= MAX_MERGED_ROWS, cut >= 0, cut < height, r >= cut, r < height - 1,
             src >= -1, raw >= -1]
    # The source prefix register represents the last non-dash raw token. A
    # negative cut starts with that register at the first retained row.
    reference_next = z.If(raw < 0, src, raw)
    retained_next = z.If(raw == -1, compiled, raw)
    yield prove("merge.negative_phase_induction", [*until, compiled == src], retained_next == reference_next,
                "Seed at cut is the original inherited cell; maintained to every subsequent row up to 20000")
    active = z.Bool("resolved_device_has_active_column")
    source_cell = z.If(reference_next >= 0, reference_next, z.If(active, -2, -3))
    compiled_cell = z.If(retained_next == -1, z.If(active, -2, -3), retained_next)
    yield prove("inheritance.desugaring_induction", [*until, compiled == src],
                z.And(reference_next == retained_next, source_cell == compiled_cell),
                "Empty prefix starts at dash; arbitrary raw token including echo/capture/expr; skip versus zero")

    # Source expansion scans backward from the first retained row. A
    # decreasing cursor finds exactly the most recent non-dash token.
    tokens = z.Array("column_tokens", I, I)
    cursor, last, probe = z.Ints("seed_cursor last_non_dash seed_probe")
    prefix = [
        height > 0, height <= MAX_MERGED_ROWS, cut >= 0, cut < height,
        last >= -1, last <= cut, cursor >= 0, cursor >= last, cursor <= cut,
        z.Implies(last >= 0, tokens[last] != -1),
        z.ForAll(probe, z.Implies(z.And(probe > last, probe <= cut, probe >= 0),
                                 tokens[probe] == -1)),
    ]
    step = z.And(cursor > 0, tokens[cursor] == -1)
    yield prove("merge.negative_phase_seed_scan", prefix,
                z.And(z.Implies(step, z.And(cursor - 1 >= last, cursor - 1 >= 0,
                                            cursor - 1 < cursor)),
                      z.Implies(z.Not(step), tokens[cursor] == z.If(last >= 0, tokens[last], -1))),
                "Backward scan finds the most recent non-dash or an all-dash prefix, up to 20000 rows")


def header_and_slot_refinement():
    """One-step inductions under a fixed registry identity and tracked writes."""
    watched = z.Array("header_dependencies", I, z.BoolSort())
    saved, live = z.Consts("header_snapshot header_live", STORE)
    key, write, new, old_epoch, epoch = z.Ints("header_key header_write new_binding saved_epoch live_epoch")
    same_context, barrier = z.Bools("same_header_context header_barrier")
    previously_dirty = z.Bool("previous_dependency_write")
    touched = z.Or(barrier, watched[write])
    advanced = z.If(touched, epoch + 1, epoch)
    reusable = z.And(same_context, advanced == old_epoch)
    live_next = z.Store(live, write, new)
    # A resolver observation includes success/error, resolved driver or Reflex
    # identity, and parameter value. Equal input bindings give equal results.
    signature = z.Function("literal_header_binding_signature", I, I, I)
    observe = z.Function("literal_header_observation", I, I, I)
    def resolve(name, binding):
        return observe(name, signature(name, binding))
    premise = [
        old_epoch >= 0, epoch >= old_epoch,
        (epoch != old_epoch) == previously_dirty,
        z.Implies(z.And(same_context, z.Not(previously_dirty), watched[key]), saved[key] == live[key]),
    ]
    yield prove(
        "lowering.static_header_cache", premise,
        z.And(reusable == z.And(same_context, z.Not(z.Or(previously_dirty, touched))),
              z.Implies(z.And(reusable, watched[key]),
                        resolve(key, saved[key]) == resolve(key, live_next[key])),
              z.Implies(z.And(same_context, watched[key],
                              signature(key, saved[key]) == signature(key, live_next[key])),
                        resolve(key, saved[key]) == resolve(key, live_next[key])),
              # A write of the same binding still dirties the plan. Equality
              # of freshly computed results cannot imply absence of writes.
              z.Implies(z.And(same_context, epoch == old_epoch, watched[key], write == key, new == live[key]),
                        z.And(z.Not(reusable), resolve(key, live_next[key]) == resolve(key, saved[key])))),
        "Arbitrary header dependency and mutation prefix; scope identity, conservative barriers and idempotent writes",
    )

    # Store opaque binary64 bits, retaining the sign of zero. A successful
    # rounded scalar read uses the same decimal rounder as Number.numeric().
    bits = z.BitVecSort(64)
    frame_epoch = z.Int("slot_epoch")
    stamp = z.Array("slot_source", I, I)
    tag = z.Array("numeric_slot", I, z.BoolSort())
    cached = z.Array("slot_payload", I, bits)
    bindings = z.Array("registry_before", I, bits)
    replacement = z.Array("scope_or_fork_bindings", I, bits)
    private = z.Array("fork_updates", I, z.BoolSort())
    q, target, digits, event = z.Ints("slot_read slot_write round_to store_event")
    raw = z.BitVec("captured_binary64", 64)
    round_value = z.Function("binding_round_half_up", bits, I, bits)
    number = z.If(digits < 0, raw, round_value(raw, digits))
    # Events 0 and 1 are a tracked capture and a local prefilled argument.
    # An epoch barrier protects other frames during a rebind. Fork completion
    # applies the private overlay, while restoration may expose any old store.
    capture, bind, restore, fork, absorb, unknown_write = range(6)
    direct = z.Or(event == capture, event == bind)
    scope_change = event != capture
    rollover = z.And(scope_change, frame_epoch == (1 << 31) - 1)
    new_epoch = z.If(rollover, 1, z.If(scope_change, frame_epoch + 1, frame_epoch))
    updated_registry = z.If(
        direct, z.Store(z.If(event == bind, replacement, bindings), target, number),
        z.If(event == absorb, overlay(bindings, private, replacement), replacement),
    )
    is_target = z.And(direct, target == q)
    slot = z.If(is_target, number, cached[q])
    valid = z.Or(is_target, z.And(z.Not(rollover), tag[q], stamp[q] == new_epoch))
    resolved = updated_registry[q]
    observed = z.If(valid, slot, resolved)
    yield prove(
        "lowering.inplace_slot_update",
        [frame_epoch >= 1, frame_epoch <= (1 << 31) - 1, stamp[q] <= frame_epoch, digits >= -1,
         among(event, [capture, bind, restore, fork, absorb, unknown_write]),
         z.Implies(z.And(tag[q], stamp[q] == frame_epoch), cached[q] == bindings[q])],
        z.And(observed == resolved,
              z.Implies(z.And(event == capture, target != q), resolved == bindings[q]),
              z.Implies(rollover, new_epoch != 0),
              z.Implies(z.And(scope_change, z.Not(is_target)), z.Not(valid))),
        "Registry/slot coherence by induction; fresh epochs, bit-preserving plain/rounded writes, fork overlay and rebind",
    )


def _ascii_bytes(text):
    """A literal sequence of bytes, so SMT lengths measure encoded bytes."""
    units = [z.Unit(z.BitVecVal(c, 8)) for c in text.encode("ascii")]
    return units[0] if len(units) == 1 else z.Concat(*units)


def json_accounting():
    from pymybot import receipt_size
    from pymybot.security import dumps
    seq = z.SeqSort(z.BitVecSort(8))
    text, digits, fallback, prefix, key, value = z.Consts("utf8 digits encoded prefix key value", seq)
    primitive, boolean = z.Int("primitive_tag"), z.Bool("json_boolean")
    quote = _ascii_bytes('"')
    scalar = z.If(primitive == 0, _ascii_bytes("null"),
                  z.If(primitive == 1, z.If(boolean, _ascii_bytes("true"), _ascii_bytes("false")),
                       z.If(primitive == 2, z.Concat(quote, text, quote),
                            z.If(primitive == 3, digits, fallback))))
    scalar_bytes = z.If(primitive == 0, 4, z.If(primitive == 1, z.If(boolean, 4, 5),
                        z.If(primitive == 2, z.Length(text) + 2,
                             z.If(primitive == 3, z.Length(digits), z.Length(fallback)))))
    is_object, first = z.Bools("json_object first_member")
    opening = z.If(is_object, _ascii_bytes("{"), _ascii_bytes("["))
    closing = z.If(is_object, _ascii_bytes("}"), _ascii_bytes("]"))
    delimiter = z.If(first, z.Empty(seq), _ascii_bytes(","))
    entry = z.If(is_object, z.Concat(key, _ascii_bytes(":"), value), value)
    encoded = z.Concat(opening, prefix, delimiter, entry, closing)
    charge = z.Int("prefix_charge")
    next_charge = charge + z.If(first, 0, 1) + z.If(is_object, z.Length(key) + 1, 0) + z.Length(value)
    total, count = z.Ints("collector_bytes collector_items")
    accept = z.And(count < MAX_OUTPUTS, next_charge <= MAX_OUTPUT_BYTES - total)
    # Anchor every scalar tag, both container base cases, a UTF-8 key and
    # the escape fallback to the actual optional accelerator and Python host.
    implementation_checks = []
    for sample in (None, True, False, -0.0, 1e20, -123, "中", [], {}, [1, 2],
                   {"é": "中"}, {"escape": "\n"}):
        reference_bytes = len(dumps(sample).encode("utf-8"))
        implementation_checks.append(receipt_size.compact_json_size(sample) == reference_bytes)
        flat = receipt_size._flat_size(sample)
        if flat is not None:
            implementation_checks.append(flat == reference_bytes)
    yield prove(
        "resource.compact_json_size",
        [primitive >= 0, primitive <= 4, charge == z.Length(z.Concat(opening, prefix, closing)),
         z.Implies(first, z.Length(prefix) == 0), total >= 0, total <= MAX_OUTPUT_BYTES, count >= 0],
        z.And(*implementation_checks, z.Length(scalar) == scalar_bytes, z.Length(encoded) == next_charge,
              z.Implies(first, charge == 2),
              accept == z.And(count < MAX_OUTPUTS, total + z.Length(encoded) <= MAX_OUTPUT_BYTES),
              z.If(accept, total + next_charge, total) <= MAX_OUTPUT_BYTES),
        "UTF-8 token bytes, exact primitive charges and arbitrary array/object prefix with an already encoded child",
    )

    # On the DOM side, strip leaves the substring between the first and last
    # non-whitespace characters. Whitespace at the end only joins that
    # substring if a subsequent non-whitespace character arrives. Represent
    # Unicode strip-whitespace by W and the other non-OK characters by X.
    trimmed, gap, ch = z.Strings("trimmed_status trailing_whitespace character_class")
    def classify(body, trailing):
        return z.If(body == "", 0, z.If(z.And(body == "O", z.Length(trailing) == 0), 1,
                                       z.If(body == "OK", 2, 3)))

    phase = classify(trimmed, gap)
    next_phase = z.If(z.And(phase == 0, ch == "W"), 0,
                      z.If(z.And(phase == 0, ch == "O"), 1,
                           z.If(z.Or(z.And(phase == 1, ch == "K"), z.And(phase == 2, ch == "W")), 2, 3)))
    next_trimmed = z.If(ch == "W", trimmed, z.If(trimmed == "", ch, z.Concat(trimmed, gap, ch)))
    next_gap = z.If(ch == "W", z.Concat(gap, ch), "")
    yield prove(
        "edge.streaming_receipt_status_dfa",
        [z.Or(ch == "W", ch == "O", ch == "K", ch == "X")],
        z.And(classify(z.StringVal(""), z.StringVal("")) == 0,
              next_phase == classify(next_trimmed, next_gap)),
        "Strip-status DFA base case and induction over character classes",
    )

    # A duplicate-free object has at most one decoded 'result' member. All
    # prior members can be summarized by this optional status and their bytes.
    valid_json, obj, has_status, good, new_status, is_text = z.Bools(
        "valid_document object_document previous_result previous_ok result_key string_value")
    members, bytes_used, count, charged = z.Ints("receipt_members bytes_used output_count compact_charge")
    appended = z.Bool("append_member")
    root_count = members + z.If(appended, 1, 0)
    saw_result = z.Or(has_status, z.And(appended, new_status))
    # The DFA theorem above proves that next_phase == 2 iff the next
    # trimmed string is OK. Use their shared truth value in the policy VC.
    next_ok = z.Bool("next_status_ok")
    status_ok = z.If(z.And(appended, new_status), z.And(is_text, next_ok), good)
    stream = z.And(valid_json, obj, root_count != 0, z.Or(z.Not(saw_result), status_ok),
                   count < MAX_OUTPUTS, charged <= MAX_OUTPUT_BYTES - bytes_used)
    # The DOM policy queries the object by key after the member arrives.
    lookup_ok = z.And(z.Implies(has_status, good),
                      z.Implies(z.And(appended, new_status), z.And(is_text, next_ok)))
    dom = z.And(valid_json, obj, root_count > 0, lookup_ok,
                count + 1 <= MAX_OUTPUTS, bytes_used + charged <= MAX_OUTPUT_BYTES)
    # An envelope hit fixes every byte outside a validated integer VALUE span.
    # The root status and keys survive replacement with another canonical
    # integer token. Its byte delta can be charged without decoding again.
    left, right, old_token, new_token = z.Consts("before_integer after_integer old_integer new_integer", seq)
    old_charge = z.Length(z.Concat(left, old_token, right))
    fresh_charge = z.Length(z.Concat(left, new_token, right))
    patched_charge = old_charge - z.Length(old_token) + z.Length(new_token)
    yield prove(
        "edge.streaming_receipt_equiv",
        [z.Or(ch == "W", ch == "O", ch == "K", ch == "X"), members >= 0,
         z.Implies(has_status, members > 0), z.Not(z.And(has_status, appended, new_status)),
         bytes_used >= 0, bytes_used <= MAX_OUTPUT_BYTES, charged >= 0, count >= 0],
        z.And(patched_charge == fresh_charge,
              (patched_charge <= MAX_OUTPUT_BYTES - bytes_used) == (bytes_used + fresh_charge <= MAX_OUTPUT_BYTES),
              stream == dom, z.If(stream, bytes_used + charged, bytes_used) == z.If(dom, bytes_used + charged, bytes_used)),
        "Decoded unique keys, strip-status DFA induction, nonempty root and exact normalized compact-byte admission",
    )
