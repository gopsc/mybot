# Formal Verification of Matrix Action Programs (Z3)

[简体中文](README.zh-CN.md) · [Formal Specification](../docs/mt-formal-spec.md) · [Native Runtime ABI](../docs/mt-runtime-abi.md)

The `formal/` package uses **Z3** (`z3-solver`) to verify two layers of correctness:
1. **36 language-level safety obligations** that hold across the `.mt` language semantics and optimization passes.
2. **Per-compilation translation validation** (`pymybot compile --verify-z3`) that verifies both the emitted **MT-CIR** and the **post-`-O2` optimized LLVM IR** for a specific robot action script.

---

## Quick Start

```sh
python -m pip install -e ".[compiler,formal]"

# Run all 36 language-level Z3 proofs
python -m formal.run_proofs

# Run positive + negative mutation tests
python -m pytest -q tests/test_formal_z3.py

# Compile and Z3-verify a concrete script (language + CIR + post-O2 LLVM IR)
pymybot compile --robot robot.sql --input action.mt --emit ll --opt 2 --verify-z3 -o action.ll
```

### How Each Proof Works ([`model.py`](model.py))

Every verification condition runs a **two-stage refutation check** with a 30-second solver timeout:
1. **Domain consistency (`sat`):** Solve the assumptions alone and require `sat` so contradictory premises can never yield a vacuous proof.
2. **Safety refutation (`unsat`):** Assert `Not(conclusion)` and require `unsat`—proving no counterexample exists in the modeled domain. Any `sat` (with counterexample model) or `unknown` fails closed with `VerificationError`.

---

## 1. Language-Level Obligations (`36` Proofs)

Implemented in [`theorems.py`](theorems.py) and [`scheduler.py`](scheduler.py):

| Category | Proof Names | What Is Proven |
| --- | --- | --- |
| **Expression Types (2)** | `expression.preservation`, `expression.frontend_table` | Checked primitive dispatch matches the typing judgment across all 6 tags (`N/T/B/O/A/Z`) and sink contexts; directly verifies production [`operator_type()`](../pymybot/compiler/types.py) across every concrete spelling and operand tag pair. |
| **IEEE-754 Binary64 & `fmod` (6)** | `float64.guard`, `float64.divisor`, `float64.division`, `float64.dispatch_sink`, `float64.struct_sink`, `fmod.truncating_remainder` | Using Z3 `FPSort(11, 53)` (round-to-nearest-even): ordered bounds `[-DBL_MAX, +DBL_MAX]` accept *all and only* finite floats; divisor checks reject both `±0.0`; guarded writes preserve finite leaves at dispatch and `@Struct` sinks; exact Real refinement of truncating `fmod`. |
| **Registry, Scope & `@Reflex` (4)** | `registry.protected_write`, `registry.protected_absorb`, `scope.exact_restoration`, `reflex.confinement` | Protected `flow_refs` and non-scalar hardware/daemons cannot be overwritten or shadowed; block exit restores *exact* declared names while preserving outer captures; `@Reflex` exit pops the entire caller store (even after `@Struct` mutations) with only explicit outer capture able to write `sink.last`. |
| **`@Parallel` Concurrency (6)** | `parallel.active_noninterference`, `parallel.completion_visibility`, `parallel.pc_refinement`, `parallel.unique_next`, `parallel.hole_scan`, `parallel.error_unwind_confinement` | Active sibling forks never see each other's uncommitted writes; completed branches publish immediately on fall-through; resumable PC cursor matches the reference round iterator (bounded 2 branches × 0..2 yields) and has unique next runnable selection + bounded unchecked hole scan; branch failure discards all uncommitted overlays while preserving earlier committed parent writes. |
| **`@Merge` & Inheritance (7)** | `merge.device_disjointness`, `merge.negative_phase_seed`, `inheritance.desugaring`, `merge.output_bounds`, `merge.negative_phase_induction`, `inheritance.desugaring_induction`, `merge.negative_phase_seed_scan` | Disjoint source headers, flattened `(row, col)` index safety under `MAX_MERGED_ROWS` / `MAX_MERGED_CELLS`, plus both concrete and **unbounded inductive proofs** (up to 20,000 rows) for backward negative-phase seeding and `-` inheritance (`skip` vs. `0.0`). |
| **Resource & Budget Limits (4)** | `resource.depth`, `resource.output_budget`, `resource.fold_debit_induction`, `resource.fold_debit_threshold` | Simultaneous open + suspended guards stay $\le 32$; collector appends stay within 10,000 items / 8 MiB; O(1) folded-step deduction matches sequential unit decrements and exhausts at the exact same threshold. |
| **Compiler Fast Paths & Receipts (7)** | `lowering.fold_identity`, `lowering.capture_aware_load`, `lowering.literal_cache_key`, `lowering.static_header_cache`, `lowering.inplace_slot_update`, `resource.compact_json_size`, `edge.streaming_receipt_equiv` | Bit-exact `x * +1.0`; capture-disjoint load forwarding; `ScalarLoads` cache key; literal header cache invalidation; epoch-stamped in-place binary64 slot updates (with rollover & rounding); exact UTF-8 compact JSON byte-length accounting; streaming receipt DFA equivalence to trimmed `"OK"` and normalized compact byte admission. |

---

## 2. Per-Compilation Verification (`pymybot compile --verify-z3`)

### Stage A: Source → MT-CIR ([`verify_cir.py`](verify_cir.py))

| Proof Name | What Is Checked on the Compiled Program |
| --- | --- |
| `cir.budget_cycles` | Removes checked vertices from the CIR CFG (including `@while`, table loops, `@Parallel`, and overapproximated `@Reflex` calls) and proves no cycle remains. |
| `cir.row_atomicity` | Proves every `EVAL_*` / `PARAM_SET` / capture-index freeze in every row strictly precedes every `DISPATCH_DEVICE` / `CAPTURE_APPLY`. |
| `cir.row_and_branch_refinement` | Reconstructs structural control flow, headers, activation bits, inherited cell producers, binary64 trajectory tables (including `-0.0`), capture plans, and fork/Reflex order directly from the expanded source tree. |
| `cir.expression_graphs` | Verifies every emitted register graph (cells, dynamic headers, capture indices, and lazy `@Vars` initializers) matches the source AST and literal bit patterns. |
| `cir.constant_folds` | Independently recomputes every folded subtree from production `fold_constants()` in Z3 binary64 and verifies exact IEEE-754 bits, finiteness, and exact interpreter step count. |

### Stage B: Post-`-O2` Optimized LLVM IR ([`verify_llvm.py`](verify_llvm.py), [`llvm_ssa.py`](llvm_ssa.py))

Inspects the **actual verified, optimized LLVM module** after LLVM's pass pipeline (identifying ABI effects by actual target layout and loaded vtable slot, not merely metadata comments):

| Proof Name | What Is Checked on the Optimized LLVM Module |
| --- | --- |
| `llvm.budget_cycles` | Verifies that `-O2` preserved a dominating budget/atomic-stop check on every CFG cycle, `@Parallel` modulo cursor wrap, and resumable entry/suspend PC. |
| `llvm.fp_guards` | Verifies every surviving `fdiv` and `frem` is dominated by a `±0.0` divisor guard and followed by the `[-DBL_MAX, +DBL_MAX]` finiteness guard before any sink or branch. |
| `llvm.effect_order` | Specializes the CFG across boxed, native, and planned ABI modes; verifies exact inline `row_values` zero-clear byte width, row evaluation-before-dispatch order, fused `row_dispatch`/`reflex_return` capture PCs, prebound Reflex markers, and `numeric_table` eligibility, table bits, and fallback edges. |
| `llvm.unwind_balance` | Traces every negative callback result in step, expression, capture, and specialized functions to the `unwind` cleanup call, rejecting cleanup-free error exits. |
| `llvm.ssa_refinement` | Symbolically compares each specialized `mt_ssa_*` helper's final result against its CIR numeric/boolean register graph, accounting for short-circuit phis, IEEE-754 rounding, signed zero, exact dyadic-scale division/multiply rewrites, and finite commutation. |

---

## 3. Trust Boundary & Mutation Testing

| Layer | Assurance Method |
| --- | --- |
| Language type rules, binary64 guards, scope/Reflex/Parallel models, merge/inheritance inductions, cache & receipt accounting | **Z3 proved (`unsat`)** |
| Source → MT-CIR lowering & constant folding | **Z3 proved per compilation (`verify_cir.py`)** |
| Optimized LLVM IR control flow, FP guards, effect order, unwind balance, SSA arithmetic | **Z3 proved per compilation (`verify_llvm.py`, `llvm_ssa.py`)** |
| Parser tree, C runtime (`mybot_edge.c`, `mt_json.c`), `_native_fastpaths.c`, LLVM backend machine codegen, C compiler, hardware drivers | **Trusted / tested** via differential replay (`tests/test_compiler_diff.py`, `tests/compiler_oracle.py`), 800-case JSON receipt fuzzing (`tests/test_compiler_edge_receipts.py`), C11 `-Werror` + ASan/UBSan (`tests/test_compiler_edge_runtime.py`) |

**Negative mutation tests ([`tests/test_formal_z3.py`](../tests/test_formal_z3.py)):** Deliberately inject faults—relaxing `operator_type`, deleting loop checkpoints (pre- and post-`-O2`), moving captures before evals, reversing `@Parallel` visits, flipping trajectory `0.0` to `-0.0`, corrupting fold bits or step counts, swapping operands, shortening inline row clears, breaking divisor/finite guards, removing unwind cleanup, and undercounting UTF-8 receipts—and assert Z3 returns `sat` with a counterexample on every single one.
