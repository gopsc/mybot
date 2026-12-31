# Formal Verification of Matrix Action Programs (Z3)

[简体中文](README.zh-CN.md) · [Formal Specification](../docs/mt-formal-spec.md) · [Native Runtime ABI](../docs/mt-runtime-abi.md)

The `formal/` package uses **Z3** (`z3-solver`) to verify two layers of correctness:
1. **54 language-level safety obligations** that hold across the `.mt` language semantics and optimization passes.
2. **Per-compilation translation validation** (`pymybot compile --verify-z3`) that verifies both the emitted **MT-CIR** and the **post-`-O2` optimized LLVM IR** for a specific robot action script.

---

## Quick Start

```sh
python -m pip install -e ".[compiler,formal]"

# Run all 54 language-level Z3 proofs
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

## 1. Language-Level Obligations (`54` Proofs)

The proofs live in [`theorems.py`](theorems.py), [`strict_expressions.py`](strict_expressions.py), [`scheduler.py`](scheduler.py) and [`graph_theorems.py`](graph_theorems.py).

| Category | Proof Names | What Is Proven |
| --- | --- | --- |
| **Backend selection (1)** | `execution.strict_backend` | Uses the `Robot.run` signature and production selection function. With LLVM unavailable, the default and explicit `llvm` fail. Only `auto` falls back. A test repeats the proof at the live entry point with instrumented compiler and interpreter exits and checks that `compat=False` reaches the compiler. |
| **Boolean literals and precedence (2)** | `expression.boolean_literals`, `expression.comparator_hierarchy` | Checks both literal values, the CIR `BOOL` tag, and all short-circuit read traces for a literal on the left. Symbolically evaluates all 32 combinations of ordering, equality and ordering in parsed guards, with and without spaces, for any four finite binary64 inputs. |
| **Hexadecimal conversion (1)** | `expression.hex_binary64` | Compares matrix and expression parsing against independently specified dyadic values rounded by Z3. The 33 signed cases include ties, subnormals, negative zero, maximum finite magnitude and overflow. Each compilation also checks its own expression tokens below. |
| **Addition and concatenation (2)** | `expression.plus_conversion`, `resource.concat_bytes` | Checks 100 ordered pairs spanning all six tags, including numeric overflow, `.15g`, lowercase Boolean text and rejected operands. Proves the production guard matches the 8 MiB limit for arbitrary nonnegative UTF-8 byte lengths. |
| **Strict unary operators (2)** | `expression.strict_unary`, `resource.strict_unary` | Checks strict expression and reference defaults, right-to-left opcode order and tag requirements for each single and paired prefix. Checks a parser step for each prefix at every incoming operator count from 0 through 512. |
| **Expression Types (2)** | `expression.preservation`, `expression.frontend_table` | Checked primitive dispatch matches the typing judgment across all 6 tags (`N/T/B/O/A/Z`) and sink contexts; directly verifies production [`operator_type()`](../pymybot/compiler/types.py) across every concrete spelling and operand tag pair. |
| **IEEE-754 Binary64 & `fmod` (6)** | `float64.guard`, `float64.divisor`, `float64.division`, `float64.dispatch_sink`, `float64.struct_sink`, `fmod.truncating_remainder` | Using Z3 `FPSort(11, 53)` (round-to-nearest-even): ordered bounds `[-DBL_MAX, +DBL_MAX]` accept *all and only* finite floats; divisor checks reject both `±0.0`; guarded writes preserve finite leaves at dispatch and `@Struct` sinks; exact Real refinement of truncating `fmod`. |
| **Registry, Scope & `@Reflex` (4)** | `registry.protected_write`, `registry.protected_absorb`, `scope.exact_restoration`, `reflex.confinement` | Protected `flow_refs` and non-scalar hardware/daemons cannot be overwritten or shadowed; block exit restores *exact* declared names while preserving outer captures; `@Reflex` exit pops the entire caller store (even after `@Struct` mutations) with only explicit outer capture able to write `sink.last`. |
| **`@Parallel` Concurrency (6)** | `parallel.active_noninterference`, `parallel.completion_visibility`, `parallel.pc_refinement`, `parallel.unique_next`, `parallel.hole_scan`, `parallel.error_unwind_confinement` | Active sibling forks never see each other's uncommitted writes; completed branches publish immediately on fall-through; resumable PC cursor matches the reference round iterator (bounded 2 branches × 0..2 yields) and has unique next runnable selection + bounded unchecked hole scan; branch failure discards all uncommitted overlays while preserving earlier committed parent writes. |
| **`@Merge` & Inheritance (7)** | `merge.device_disjointness`, `merge.negative_phase_seed`, `inheritance.desugaring`, `merge.output_bounds`, `merge.negative_phase_induction`, `inheritance.desugaring_induction`, `merge.negative_phase_seed_scan` | Disjoint source headers, flattened `(row, col)` index safety under `MAX_MERGED_ROWS` / `MAX_MERGED_CELLS`, plus both concrete and **unbounded inductive proofs** (up to 20,000 rows) for backward negative-phase seeding and `-` inheritance (`skip` vs. `0.0`). |
| **Resource & Budget Limits (4)** | `resource.depth`, `resource.output_budget`, `resource.fold_debit_induction`, `resource.fold_debit_threshold` | Simultaneous open + suspended guards stay $\le 32$; collector appends stay within 10,000 items / 8 MiB; O(1) folded-step deduction matches sequential unit decrements and exhausts at the exact same threshold. |
| **Compiler Fast Paths & Receipts (8)** | `lowering.fold_identity`, `lowering.capture_aware_load`, `lowering.literal_cache_key`, `lowering.static_header_cache`, `lowering.inplace_slot_update`, `resource.compact_json_size`, `edge.streaming_receipt_status_dfa`, `edge.streaming_receipt_equiv` | Bit-exact `x * +1.0`; capture-disjoint load forwarding; `ScalarLoads` cache key; literal header cache invalidation; epoch-stamped in-place binary64 slot updates (with rollover & rounding); exact UTF-8 compact JSON byte-length accounting; streaming receipt DFA equivalence to trimmed `"OK"` and normalized compact byte admission. |
| **Gain graphs and controllers (9)** | `graph.*` | Section 4 lists each obligation and the corresponding Lean result. |

---

## 2. Per-Compilation Verification (`pymybot compile --verify-z3`)

### Stage A: Source → MT-CIR ([`verify_cir.py`](verify_cir.py))

| Proof Name | What Is Checked on the Compiled Program |
| --- | --- |
| `cir.graph_contracts` | For graph or control declarations, compare source, CIR and edge descriptors, check controller configuration and reconstruct mixing rows, root, period and deadline constraints. |
| `cir.budget_cycles` | Removes checked vertices from the CIR CFG (including `@while`, table loops, `@Parallel`, and overapproximated `@Reflex` calls) and proves no cycle remains. |
| `cir.row_atomicity` | Proves every `EVAL_*` / `PARAM_SET` / capture-index freeze in every row strictly precedes every `DISPATCH_DEVICE` / `CAPTURE_APPLY`. |
| `cir.row_and_branch_refinement` | Reconstructs structural control flow, headers, activation bits, inherited cell producers, binary64 trajectory tables (including `-0.0`), capture plans, and fork/Reflex order directly from the expanded source tree. |
| `cir.expression_graphs` | Checks every emitted register graph against the source AST, including exact literal types and bits. A Boolean cannot stand in for a numeric payload or vice versa. |
| `cir.hex_literals` | For hexadecimal literals in expressions, reconstructs the magnitude from each source span independently of `float.fromhex`. Checks the binary64 bits after Z3 nearest-even rounding, including dynamic headers, capture indices and lazy initializers. Prefix signs are separate CIR operations. |
| `cir.constant_folds` | Independently recomputes every folded subtree from production `fold_constants()` in Z3 binary64 and verifies exact IEEE-754 bits, finiteness, and exact interpreter step count. |

### Stage B: Post-`-O2` Optimized LLVM IR ([`verify_llvm.py`](verify_llvm.py), [`llvm_ssa.py`](llvm_ssa.py))

Inspects the **actual verified, optimized LLVM module** after LLVM's pass pipeline (identifying ABI effects by actual target layout and loaded vtable slot, not merely metadata comments):

| Proof Name | What Is Checked on the Optimized LLVM Module |
| --- | --- |
| `llvm.graph_descriptor_integrity` | For graph or control declarations, follow both optimized return pointers and compare the returned descriptors byte for byte. |
| `llvm.budget_cycles` | Verifies that `-O2` preserved a dominating budget/atomic-stop check on every CFG cycle, `@Parallel` modulo cursor wrap, and resumable entry/suspend PC. |
| `llvm.fp_guards` | Verifies every surviving `fdiv` and `frem` is dominated by a `±0.0` divisor guard and followed by the `[-DBL_MAX, +DBL_MAX]` finiteness guard before any sink or branch. |
| `llvm.effect_order` | Specializes the CFG across boxed, native, and planned ABI modes; verifies exact inline `row_values` zero-clear byte width, row evaluation-before-dispatch order, fused `row_dispatch`/`reflex_return` capture PCs, prebound Reflex markers, and `numeric_table` eligibility, table bits, and fallback edges. |
| `llvm.unwind_balance` | Traces every negative callback result in step, expression, capture, and specialized functions to the `unwind` cleanup call, rejecting cleanup-free error exits. |
| `llvm.ssa_refinement` | Symbolically compares each specialized `mt_ssa_*` helper's final result against its CIR numeric/boolean register graph, accounting for short-circuit phis, IEEE-754 rounding, signed zero, exact dyadic-scale division/multiply rewrites, and finite commutation. |

---

## 3. Trust Boundary & Mutation Testing

The expression checks use the production scanner and parser. The finite cases exercise their documented inputs. Parser recognition, source spans, decimal formatting and the independent conversion of hex digits into a bounded significand remain trusted. The hex check keeps the first 15 significant hexadecimal digits and one bit indicating any nonzero tail, enough to distinguish a binary64 tie from a value above it.

| Layer | Assurance Method |
| --- | --- |
| Language type rules, binary64 guards, scope/Reflex/Parallel models, merge/inheritance inductions, cache & receipt accounting | **Z3 proved (`unsat`)** |
| Source → MT-CIR lowering & constant folding | **Z3 proved per compilation (`verify_cir.py`)** |
| Optimized LLVM IR control flow, FP guards, effect order, unwind balance, SSA arithmetic | **Z3 proved per compilation (`verify_llvm.py`, `llvm_ssa.py`)** |
| Parser tree, C runtime (`mybot_edge.c`, `mt_json.c`), `_native_fastpaths.c`, LLVM backend machine codegen, C compiler, hardware drivers | **Trusted / tested** via differential replay (`tests/test_compiler_diff.py`, `tests/compiler_oracle.py`), 800-case JSON receipt fuzzing (`tests/test_compiler_edge_receipts.py`), C11 `-Werror` + ASan/UBSan (`tests/test_compiler_edge_runtime.py`) |

**Negative mutation tests ([`tests/test_formal_z3.py`](../tests/test_formal_z3.py)):** Deliberately inject faults—relaxing `operator_type`, deleting loop checkpoints (pre- and post-`-O2`), moving captures before evals, reversing `@Parallel` visits, flipping trajectory `0.0` to `-0.0`, corrupting fold bits or step counts, swapping operands, shortening inline row clears, breaking divisor/finite guards, removing unwind cleanup, and undercounting UTF-8 receipts—and assert Z3 returns `sat` with a counterexample on every single one.

## 4. Lean 4 and Z3 provenance for gain graphs

[graph_theorems.py](graph_theorems.py) contributes nine obligations. The underlying results come from Wu et al., *Structural Balance of Complex Weighted Graphs and Multi-partite Consensus*, and *Consensus on Quaternion Gain Graphs: Strict Steps and the Aperiodicity Boundary*. In particular, the discrete endpoint needs an aperiodicity check even when the graph is balanced and rooted.

Lean identifiers below are relative to `QSBG` in the supplied `QuaternionConsensus-Artifact/lean` directory. The Lean development treats arbitrary finite networks and the specified polishing network. The Z3 obligations cover local identities and compilation-specific conditions. Each verifier runs independently.

| Reference proof or experiment | Z3 obligation or executable check | Scope |
| --- | --- | --- |
| `ComplexTransfer.lean` · `ComplexTransfer.embed_mul` | `graph.complex_embed_homomorphism` | Real polynomial identity for any pure unit axis |
| `ComplexTransfer.right_multiples`, `ComplexTransfer.left_not_kernel` | `graph.quat_noncommutativity_right_kernel` | Transport of a right multiple on an arbitrary edge and the 2k left-multiple residual |
| `QuaternionHolonomy.lean` · `Holonomy.flat_iff_factorization`, `flat_iff_fundamental_tests` | `graph.gain_balance_holonomy` | Identity base and both directions of the unit-prefix transport step. The analyzer checks the actual spanning forest and closing edges with tolerance 1e-9. |
| `CorrectedCorollary.lean` · `Corollary.rooted_endpoint_iff_consecutive`, `SaturatedExample.signed_swap_failure`, `ConsensusLimit.limiting_weights` | `cir.graph_contracts` and core tests | Reconstruct the rational row sums, compare binary64 rows, check root reachability and exclude any common return divisor from 2 to the component size. Tests check stationary and finite-round readouts. |
| `DeadlineParticipation.lean` · `Deadline.coefficient_pos_iff`, `DeadlineExample.no_drops_at_twelve` | Core tests and [archive replay](../tools/replay_qsbg_sensors.py) | Exact support by backward reachability. Includes the zero-drop two-slot failure. |
| `Retained.along_path`, `RetainedSharp.twelve_slots_iff` | `graph.deadline_hop_budget`, `cir.graph_contracts` | Inductive step assuming delivery in B+L slots and a per-graph test of the declared deadline |
| `WeightDesign.half_sharp`, `WeightDesign.implemented_sharp`, `WeightSupremum.exact_supremum`, `WeightEndpoint.closed_maximum` | Rational evaluator and `cir.graph_contracts` | Compare the certified lower bound with the requested share. Lean establishes the sharp designs and real supremum. The endpoint preset uses rounded coordinates. |
| Orientation and polishing experiments, sections VII–XII | `graph.sign_invariance_error`, `graph.sign_invariance_markley`, `graph.timestamp_monotonicity` | Identical canonical arguments under sign flips, ten invariant moment entries and a freshest-packet update |
| Controller guards and command limits | `graph.finiteness_and_norm_guard`, `graph.actuator_saturation` | Binary64 guarded writes with an explicit finite-output check, real scalar clamps and radial speed bound |

The algebra checks use Z3 polynomial reduction modulo the unit-norm equation. [graph_contracts.py](graph_contracts.py) uses exact decimal rationals for the declared mixing law. It trusts the source parser, trigonometric functions, static graph analysis and rational floor implementation. The Python and C numerical kernels, eigensolver, the HAL and MuJoCo are tested by replay. The proofs give no physical safety guarantee or general stability guarantee for user-supplied LTI matrices. Negative tests alter holonomy, return period, mixing rows, deadline, sign selection, clamps and both LLVM descriptor globals.

### Reproduce the independent checks

Run from the repository root. The Lean check requires Elan with Lean 4.36.0 installed. It verifies the pinned transcript and all 40 source hashes, rebuilds in a fresh temporary directory, runs the artifact's axiom audit, and invokes `leanchecker` for every module. The audit reports 2,560 declarations and 1,926 theorems using `propext`, `Classical.choice` and `Quot.sound`. The archive tools require NumPy, and the closed-loop replay also needs MuJoCo.

```sh
artifact=/path/to/QSBG_AI/QuaternionConsensus-Artifact
python tools/replay_qsbg_lean.py "$artifact"
python -m tools.replay_qsbg_sensors "$artifact"
PYTHONPATH=. python demos/sim_polishing/replay_trials.py "$artifact"
```

The sensor check covers 352,000 schedules across four archives. The closed-loop check uses 32 trials × 2 estimators × 2 retained designs under the sign-flipped, predicted `burst_cap2` cascade. Separately, [polishing](../tests/test_quat_polishing_parity.py) and [formation](../tests/test_complex_formation_sim.py) compare fresh interpreter, LLVM JIT and standalone C11 runs. The test HAL communicates with a Python simulator while the standalone object and C host execute the graph and control laws.

### Reference replay results

These observations use the supplied archives, Python 3.12, NumPy 2.5.5 and MuJoCo 4.2.0. The closed-loop comparison starts a fresh simulated plant for each interpreter run. The separate three-backend tests use trial 0 and absolute tolerance 1e-10.

| Check | Observed result |
| --- | --- |
| Selected send slots and source participation in four archives | All 352,000 schedules matched. Maximum absolute mixing coefficient difference was 7.78 × 10⁻¹⁶ or less. |
| Participation at D=12, L=4 for each of the half, four-link and endpoint designs | 16,000/16,000 frames at B=2. At B=3, outside the guarantee, 15,997/16,000 frames had full participation. |
| Predicted polishing under the bounded burst profile | All 64,000 frames across 128 runs contained three sources. All 44,800 scheduled polishing samples exceeded 0.1 N. Every acquisition index matched. Maximum absolute differences were below 1.73 × 10⁻¹³ degrees in attitude error and 1.66 × 10⁻¹² N in normal force. |
| Three-agent planar formation | After 100 ticks, the largest absolute difference between the reported radius and the target of 0.6 m was 2.20 mm or less. |
