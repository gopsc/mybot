# Native MT Action Runtime ABI

[简体中文](mt-runtime-abi.zh-CN.md) · [Formal Specification](mt-formal-spec.md) · [Formal Verification](../formal/README.md) · [Benchmarks](benchmarks/mt-compiler.md) · [ARM deployment proposal](mt-edge/README.md)

A compiled `.mt` action object is a self-contained native module compiled by LLVM. It cleanly separates **control flow and checked math** (owned by the compiled code) from **variable storage, receipts, budgets, and hardware I/O** (owned by the host):

```mermaid
flowchart LR
    HOST["Host Runtime<br/>(Python JIT or C11 Edge)"] -->|"mt_run(mt_rt*)"| OBJ["Compiled Action Object<br/>(LLVM IR → .o / .so / JIT)"]
    OBJ -->|"mt_vtable callbacks +<br/>inline atomic stop/step checks"| HOST
    HOST -->|"play(device, params, &receipt)"| HAL["Hardware HAL<br/>(I2C · SPI · UART · Sim)"]
```

Every verified module exports five C symbols declared in [`pymybot/compiler/c_runtime/mybot_rt.h`](../pymybot/compiler/c_runtime/mybot_rt.h):

| Exported Symbol | Purpose |
| --- | --- |
| `int32_t mt_run(mt_rt *)` | Main entry point; checks `abi_version == MT_ABI_VERSION` and runs the root coroutine to completion. |
| `int32_t mt_eval_vars(mt_rt *, mt_frame *, int32_t id)` | Evaluates a compiled lazy `@Vars` initializer using the caller's operand stack, numeric resolver, and step budget. |
| `const char *mt_program_json(void)` | Full UTF-8 JSON program descriptor (symbols, register graphs, declaration blocks, Reflex IDs, CIR, trajectories). |
| `const char *mt_edge_schema(void)` | Compact UTF-8 schema for standalone C hosts (SQL scalar defaults, protected device names, Reflex IDs, overrides). |
| `mt_string_table` | NULL-terminated table of constant module string pointers for one-time host decoding at load time. |

> Always compile the host runtime and the action object for the **same target triple and C ABI**.

---

## 1. Quick Start: Standalone C11 Edge Controller (`mt_run_edge`)

`mt_run_edge` executes the **full `.mt` language** natively in C11 without Python—supporting scoped `@Vars` (with decimal `ROUND_HALF_UP` and `precision`), `@Alias`, immutable copy-on-write `@Struct` JSON, captures (`$var=field.path`), `@while`/`@if`, `@Reflex` calls, and `@Parallel` cooperative branches.

### Compile & Link

```sh
# 1. Emit the compiled action object (plus runtime C sources beside it)
pymybot compile --robot robot.sql --input action.mt --emit obj --verify-z3 -o action.o

# 2. Link your C controller with the three runtime sources
cc -std=c11 -O2 -Wall -Wextra -Werror \
  controller.c mybot_rt.c mybot_edge.c mt_json.c action.o -lm -o controller
```

### Example: JSON Receipt HAL

```c
#include "mybot_rt.h"
#include <stdio.h>

static int32_t play(void *user, const char *device, size_t count,
                    const mt_edge_param *params, mt_receipt *r) {
    (void)user; (void)device; (void)count; (void)params;
    static const char measured[] = "{\"result\":\"OK\",\"sensor\":{\"position\":42}}";
    r->json = measured;
    r->size = sizeof(measured) - 1;
    return 0;
}

static void observe(void *user, const char *json, size_t size, int echo) {
    (void)user;
    if (echo) {
        fwrite(json, 1, size, stdout);
        putchar('\n');
    }
}

int main(void) {
    mt_edge_host host = {.play = play, .output = observe};
    int status = mt_run_edge(&host);
    if (status) fprintf(stderr, "%s\n", host.error);
    return status;
}
```

### Example: Zero-Formatting Typed HAL

To avoid formatting JSON strings on hot sensor/actuator loops, `play()` can return native typed fields directly instead of `r->json`:

```c
typedef struct {
    mt_edge_param fields[2];
} sensor_hal;

static int32_t sample(void *context, const char *device, size_t argc,
                      const mt_edge_param *args, mt_receipt *r) {
    sensor_hal *sensor = context;
    (void)device; (void)argc; (void)args;
    sensor->fields[0] = (mt_edge_param){
        .name = "position", .name_size = 8,
        .value = {.tag = MT_EDGE_NUM, .number = 27.5}
    };
    sensor->fields[1] = (mt_edge_param){
        .name = "count", .name_size = 5,
        .value = {.tag = MT_EDGE_INT, .signed_integer = 3}
    };
    r->fields = sensor->fields;
    r->count = 2;
    return 0;
}
```

### Key `mt_run_edge` Contracts

- **Parameter borrowing:** `play()` runs once per resolved device in header order. Parameters carry `name`, `name_size`, and either `MT_EDGE_NUM` (binary64) or `MT_EDGE_TEXT` (UTF-8 + byte length, allowing embedded NULs). All pointers are borrowed until `play()` returns.
- **Receipts (choose one encoding):**
  - **JSON bytes (`r->json`, `r->size`):** Must be a nonempty UTF-8 JSON object kept alive until the next host callback. Validated in a single zero-DOM streaming pass when no captures need traversal; noncanonical JSON (e.g. `{ "x": 1e2 }`) is normalized (`{"x":100.0}`) before reaching `host.output`.
  - **Typed fields (`r->fields`, `r->count`):** Supports `MT_EDGE_INT`/`MT_EDGE_UINT` (exact 64-bit decimal), `MT_EDGE_NUM`, `MT_EDGE_BOOL`, `MT_EDGE_NULL`, `MT_EDGE_TEXT`, nested `MT_EDGE_OBJECT`, and `MT_EDGE_ARRAY`. Install `host.output_fields` to receive typed receipts without JSON serialization; otherwise `host.output` receives their compact JSON.
- **Status check & limits:** If a `"result"` key is present, it must be a string that trims to `"OK"`. The host always enforces **10,000 receipts** and **8 MiB** of compact UTF-8 output (even with no observer), plus depth **32** and finite numbers.
- **Accessing fields from C (`mt_receipt_get`):** `mt_receipt_get(r, "sensor.position", &value)` traverses dot-separated case-sensitive keys (empty path returns the whole receipt). Zero-initialize standalone receipts and release them with `mt_receipt_clear`.
- **Runtime bindings (`host.bindings`):** Optional run-specific overrides applied after SQL defaults, hoisted script declarations, and compile-time overrides. Numbers inherit existing `@Vars` `precision` and `round` settings.
- **Immutable `@Struct`:** Reference-counted JSON nodes with copy-on-write path updates, locale-independent decimal formatting, and 28-digit decimal `ROUND_HALF_UP` matching Python.

### Edge Memory Tuning (Raspberry Pi Zero & Tight-RAM Targets)

The streaming JSON scanner in [`mt_json.c`](../pymybot/compiler/c_runtime/mt_json.c) keeps the first **8** keys of each open object inline. For wider objects, it reserves a shared **16 MiB** zero-initialized static `.bss` hash index (`MT_RECEIPT_KEY_SLOTS = 1 << 21`). On demand-paged Linux, untouched `.bss` pages use zero physical RAM—but on `mlockall()` real-time daemons or tight-RAM targets, compile `mt_json.c` with one of:

| Compile Flag (on `mt_json.c`) | Effect |
| --- | --- |
| `-DMT_RECEIPT_KEY_SLOTS=1024` | Shrinks static index to **8 KiB** (falls back to linear span scan if >1,024 keys without allocating or weakening validation). |
| `-DMT_RECEIPT_LAZY_KEYS` | Removes the static `.bss` table entirely and allocates per wide receipt based on wire size. |

---

## 2. Minimal Numeric Controller (`mt_run_numeric`)

For pure numeric trajectories, constant expressions, `@if`/`@while`, and `@Parallel` without `@Vars`/`@Struct`/captures, link only `mybot_rt.c` (~6.6 KiB `.text`):

```sh
cc -std=c11 -O2 controller.c mybot_rt.c gait.o -lm -o controller
```

```c
#include "mybot_rt.h"
#include <stdio.h>

static int32_t play(void *user, const char *device, size_t n, const mt_param *params) {
    (void)user;
    for (size_t i = 0; i < n; ++i)
        printf("%s.%s = %.17g\n", device, params[i].name, params[i].value);
    return 0;
}

int main(void) {
    return mt_run_numeric(NULL, NULL, play);
}
```

- Resolves SQL `Alias` / literal `Vars` / compile-time bound bare parameter keys automatically via embedded hints.
- Treats every zero return from `play()` as `{"result":"OK"}` and rejects unsupported dynamic features cleanly with status `1` (never silently mis-dispatching).

---

## 3. Return & Error Codes

Every vtable callback uses the uniform signature:

```c
typedef int32_t (*mt_callback)(mt_rt *rt, mt_frame *frame,
                               int32_t a, int32_t b,
                               const char *s, const char *t,
                               double x, double *out);
```

- Module strings `s`/`t` are NUL-terminated and prefixed with a 4-byte little-endian UTF-8 byte length readable via `mt_string_size(s)` (supporting embedded NULs).
- Callbacks must never `longjmp` or throw C++ exceptions across the ABI boundary; store diagnostics in host state and return a negative code so LLVM runs its `unwind` cleanup pad.

| Callback Return | `mt_run()` Return | Meaning |
| :---: | :---: | --- |
| `0` | `0` | Success (positive values `1` / `2` are documented boolean or fallback results) |
| `-1` | `1` | Script / receipt / validation error |
| `-2` | `2` | Hardware driver / HAL error |
| `-3` | `3` | Budget / timeout / stop-signal cancellation |
| `-4` | `4` | Host / ABI version / allocation error |

---

## 4. Runtime Structs, Capabilities & Fast Paths

Initialize `mt_rt` with `mt_rt_init()` (sets `abi_version = MT_ABI_VERSION`, `custom_budget = 1`, `native_values = 0`, `planned_rows = 0`, and fail-closed default callbacks). Advanced hosts—such as the in-process Python JIT host—enable native fast paths via capability flags:

| Field / Flag | Role |
| --- | --- |
| `abi_version` | Must equal `MT_ABI_VERSION`; checked at `mt_run` entry before any callback. |
| `stop_flag`, `deadline_ns`, `countdown`, `custom_budget` | When `custom_budget == 0`, LLVM atomically polls `*stop_flag` inline and polls host deadlines every ≤ 32 pure checkpoints (plus at driver boundaries). `custom_budget == 1` routes every checkpoint through `budget_check` / `eval_step`. |
| `eval_steps`, `eval_limit` | Native expression step counter (set to `eval_limit = 100000` inside an expression, `-1` outside). Folded constants debit their exact step count in O(1). |
| `exec_depth`, `reflex_depth` | Run-wide nesting counters across active and suspended `@Parallel` branches (capped at 32). |
| `native_values`, `operand_stack`, `top` | When `native_values == 1`, LLVM uses a 514-slot native `mt_val` stack (`tag = 1` Float64, `tag = 2` Bool) and frame-local `slots` / `row_values` buffers to run statically-typed `mt_ssa_*` evaluators directly in LLVM `double`/`i1` registers. |
| `generation`, `frame->slots` | Epoch-stamped scalar cache for names in `scalar_slots`. Mismatched epochs call `slot_probe(a)` (side-effect-free). Plain numeric captures update slots in place; scope/session/fork/nonnumeric changes advance `generation` (clearing all frames on rollover). |
| `frame->row_values` | Per-frame numeric argument staging buffer cleared inline in LLVM IR for the exact active header width (`width * sizeof(mt_val)`). |
| `planned_rows`, `frame->prebound`, `frame->header_ready` | Enables fused static-header (`static_header`), fused dispatch+capture (`row_dispatch`), and pre-bound declaration-free `@Reflex` fast paths (`prebound=1`, `header_ready=block_id+1`) when `native_values == 1` and `custom_budget == 0`. |

---

## 5. Vtable Operation Reference

### Frames, Scopes & Scheduling

| Operation | Contract |
| --- | --- |
| `run_enter(s, b)` | Initializes root session with JSON array `s` of top-level declaration block IDs and `b` local targets (Reflex, GainGraph and GraphControl). |
| `depth_enter` / `depth_leave` | Tracks run-wide active sequence frames (root + at most 32 nested/suspended levels). |
| `budget_check(a)` | Checks stop/cancel/timeout. `a == 0` always checks; `a > 0` checks only if column `a - 1` is its device's first column. |
| `scope_push(s, t)` / `declare(a)` / `scope_pop` | Validates declarations in `s` across body `t`, snapshots exact declared names, installs block `a`, and restores only declared names on exit. |
| `session_push(a, s)` / `reflex_bind` / `session_pop` / `reflex_return(a, b)` | Enters Reflex call at block `a` (checking Reflex depth and protecting drivers/flow refs), snapshots entire store, installs defaults + case-sensitive args, restores store on exit, and delivers `sink.last` (or `{"result":"OK"}`) to caller. |
| `fork_push(a, s)` / `fork_absorb(a)` / `fork_close` | Spawns `a` isolated branch overlays for function IDs `s`, merges finished branch `a` immediately into parent and decrements `alive`, and frees the child array on close. |
| `unwind` | Idempotent error cleanup: recursively unwinds active child/branches, closes expression guards, pops scopes/sessions, releases depth, and discards uncommitted branch writes. |

### Matrix Headers, Rows & Captures

| Operation | Contract |
| --- | --- |
| `header_begin(a)` / `resolve_device(a, b, s, t, x)` / `resolve_header(a, b, s, t)` | Opens header at block `a`, resolves device & parameter (literal symbol index or dynamic expression), checks scalar misuse and duplicates, computes per-device `active` OR-mask. |
| `static_header(a)` | Planned-mode fast path resolving/validating a cached literal header plan for block `a`. |
| `param_begin_row` / `param_set_f64(a, x)` / `param_set_value(a, s)` / `param_inherit(a)` | Clears row buffers; writes numeric/typed arguments (excluding bool/null, applying JSON serialization and `precision` for drivers, keeping graph inputs typed); handles `-` skip vs. all-dash `0.0`. |
| `capture_key(a, s)` / `capture_freeze(a, s, t)` / `mark_echo(a)` | Accumulates field (`a=0`) or evaluated index (`a=1`) selectors, freezes capture target `s` + receipt path `t` for column `a`, or marks `?` echo. |
| `dispatch_device(a)` / `capture_apply(a)` | At the first column of each resolved target, validate it and call the driver, graph, controller or Reflex. Apply frozen captures in order, append visible receipts, echo if requested and check the budget. |
| `row_dispatch(a, b)` | Planned-mode fused dispatch + static capture for first column `a` at CIR dispatch PC `b`. |
| `numeric_row(a, b, s, t, x)` | Optional single-row numeric trajectory fast path (`a`=table ID, `b`=width, `s`=`double*`, `x`=first value, `t!=NULL` means prefix budget checked). Return `0` on completion or `+2` before side effects to fall back. |
| `numeric_table(a, b, s, t, x)` | Optional whole-table fast path offered once at root `TABLE_BEGIN` (`x`=row count). Preserves per-row budget checks, receipts, and exact failing `frame->row`; return `0` on completion or `+2` to fall back to `numeric_row`. |

### Expressions & Lazy `@Vars`

| Operation | Contract |
| --- | --- |
| `expr_begin(a)` / `eval_step(a)` / `expr_end` | Opens/closes 100,000-step evaluation guard (`a=0` checks budget on entry; `a=1` for capture selectors). `eval_step` debits `a or 1` steps. |
| `push_f64(x)` / `push_bool(a)` / `push_text(a, s)` / `var_read(s)` / `slot_probe(a)` | Pushes typed operands or reads live bindings / probes scalar cache slots. |
| `select_field(s)` / `select_index` | Traverses JSON object key `s` or validates nonnegative integral array index. |
| `number_pair` / `binary_value(s)` / `negate_value(a)` / `logical_value(a, s)` / `drop_value` / `condition` / `set_error(s)` | Pops numeric pair for native LLVM ops (`+1`) or delegates mixed/text/bool ops to host; enforces strict boolean conditions and records error diagnostics. |

For lazy `@Vars` declarations, the host invokes `mt_eval_vars(rt, frame, id)` from `var_read` using the binding's declaration-time numeric resolver (`@Vars` and `@Struct` only), numeric recursion guard, and shared step budget, then checks finiteness and applies decimal `ROUND_HALF_UP`.

## 6. Local gain graphs and controllers

The [graph and control declarations](mt-formal-spec.md#7-gain-graphs-and-sampled-control) use ABI version 1. The six expression tags, 16-byte `mt_val` and vtable layout stay unchanged. Complex values are JSON arrays [re, im]. Quaternion values use [w, x, y, z]. A graph call consumes typed JSON arguments, with no display rounding or container-to-text conversion. SQL hardware drivers retain their existing text boundary.

A program containing either declaration includes three name-indexed objects in both `mt_program_json()` and `mt_edge_schema()`.

| Object | Contents |
| --- | --- |
| `gain_graphs` | Source graph specifications, preserving declaration and node order |
| `graph_controls` | Controller settings and references to named graphs |
| `graph_analysis` | Checked node IDs and signatures, readout index, weights, edges in packet order, partitions, matrix P, synchronous power, Boolean support, method, round count and trace policy |

These fields contribute to `cir_sha256`. Programs without these declarations omit all three. The optimized descriptor check follows the two exported constant pointers and compares their length prefixes, byte offsets, payloads and terminators. It runs before object emission with `--verify-z3`.

The interpreter and JIT use [the Python kernel](../pymybot/gain_graph.py). In `mt_run_edge`, [mybot_edge.c](../pymybot/compiler/c_runtime/mybot_edge.c) privately includes [mt_gain_graph.c](../pymybot/compiler/c_runtime/mt_gain_graph.c) and its header. Keep both files with the emitted runtime. The link command in §1 still applies. Use ordinary IEEE floating-point compilation without fast-math. The numeric-only adapter refuses programs with local targets at run entry.

The full host resolves a graph name before HAL dispatch. Provide a valid `play` callback for external devices. The callback never needs to implement graph math. A graph call uses the normal row buffer, capture plan and budget. Do not publish hidden receipts to the observer. Preserve the last result for Reflex return even when hidden. A failed readout stops the row before its captures or any subsequent driver. Cancellation during a scheduled update or prediction also unwinds the activation.

Each invocation of `mt_run_edge` owns a graph session. Branches use copy-on-write state, and a completed branch transfers only the engines it called. No session state is stored in the object file. Packet history is bounded by 256 rounds, 64 nodes and 256 links. Each wrist stores up to 1,024 rate samples. The simulator's coordinate convention is a separate setting. Use Z-up and ZYX hinges for the polishing rig, and Y-up for the planar demo.
