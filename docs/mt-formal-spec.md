# Matrix Action Language (`.mt`) — Formal Specification

[简体中文](mt-formal-spec.zh-CN.md) · [Native Runtime ABI](mt-runtime-abi.md) · [Formal Verification](../formal/README.md) · [Operator Scripting Guide](../skills/pymybot-scripting/references/action-mt.md)

This document defines the grammar, static typing rules, expansion model, operational semantics, and resource bounds of the `.mt` Matrix Action DSL. For operator-facing tutorials and usage examples, see the [scripting reference](../skills/pymybot-scripting/references/action-mt.md).

---

## 1. Overview

An `.mt` program expands a finite sequence of blocks into an ordered tree of hardware actions and scoped declarations. Executing a program consumes:

- a **registry** $\sigma$ (hardware devices, daemons, static SQL declarations, and session overlays), and
- a **cooperative budget** $\beta$ (stop signal, cancellation token, deadline, and depth/step counters).

The observable outputs $O$ of a run are:
1. the ordered sequence of driver calls and their concrete arguments,
2. live echoed receipts (`?` cells),
3. the bounded output receipt list,
4. variable writes visible in the enclosing scope, and
5. the first error encountered (if any).

> **Non-transactional side effects:** A driver may already have acted on physical hardware before returning an error. Failures unwind variable scopes cleanly but never claim to roll back completed hardware calls.

---

## 2. Lexical Structure & Source Positions

- **Encoding & size:** UTF-8 text without NUL bytes, at most **8 MiB**.
- **Line endings:** `CRLF` and `LF` have identical meaning.
- **Spans:** The fine-granularity lexer ([`pymybot/compiler/lexer.py`](../pymybot/compiler/lexer.py)) reports half-open byte ranges in the original input, with 1-based line numbers and Unicode code-point columns.
- **Whitespace and comments**  Space, tab, CR and LF separate cells outside quotes and balanced `$(...)`, `@if(...)` and `@while(...)`. A newline does not end a row. Unquoted `#` starts a comment running to LF or EOF.
- **Quoted segments:** Double quotes (`"..."`) protect delimiters (`;`, whitespace, `@`, `#`) inside a single cell. Inside quotes, `\` escapes the next character. A literal newline inside quotes is an error. Tokenization preserves quotes and escapes for the expression parser.
- **Blocks & rows:**
  - At the start of input, or after a block marker, `;`, or comment, `@` opens a block header (`@Name`), whose name runs until the next whitespace outside strings and conditions, comment, or EOF.
  - A lone `@` closes the innermost open block.
  - Each nonempty row ends with an unquoted `;` before any block boundary; empty `;` rows are ignored.
  - At most **32** source blocks may be open simultaneously.
  - Outside a block, only whitespace and comments are permitted; any stray token is rejected.

### Grammar (EBNF)

In the grammar below, `{ ... }` denotes zero or more repetitions, `[ ... ]` denotes optional syntax, and `|` denotes alternatives. Cell scanning applies before `action-cell`, `ref`, and `expr` parsing. Whitespace may separate tokens within grouped expressions.

```ebnf
program       = { top } ;
top           = executable | declaration | reflex | gain | control | include | merge | replay ;
gain          = "@GainGraph(" , device-id , ")" , header-tail , json-ws , json-object , json-ws , struct-end ;
control       = "@GraphControl(" , device-id , ")" , header-tail , json-ws , json-object , json-ws , struct-end ;
executable    = action | guard | loop | parallel ;
declaration   = alias | vars | struct ;

action        = "@Action" , { row | inner } , close ;
guard         = "@if(" , expr , ")" , { row | inner } , close ;
loop          = "@while(" , expr , ")" , { row | inner } , close ;
parallel      = ("@Parallel" | "@parallel") , branch , { branch } , close ;
branch        = executable | declaration ;
inner         = branch | merge ;
reflex        = "@Reflex(" , device-id , ")" , { row | inner } , close ;

alias         = "@Alias" , row , { row } , close ;
vars          = "@Vars" , row , { row } , close ;
struct        = "@Struct(" , binding-id , ")" , header-tail , json-value , struct-end ;
include       = "@Include" , { row } , close ;
merge         = "@Merge" , { row } , close ;
replay        = "@Replay" , { row } , close ;
close         = "@" ;

header-tail   = { space | tab | cr } , [ comment ] , lf ;
struct-end    = line-prefix , "@" , { space | tab } , [ comment ] , (eol | eof) ;

row           = source-cell , { source-cell } , ";" ;
source-cell   = segment , { segment } ;
segment       = wrapped | quoted | unquoted-nondelimiter ;
quoted        = '"' , { nonquote-nonbackslash-nonlf | "\" , nonlf } , '"' ;

action-header = name-part , "." , name-part ;
name-part     = literal-name | wrapped ;
action-cell   = "-" | "?" | wrapped | capture | matrix-number ;
wrapped       = "$(" , expr , ")" ;
capture       = "$" , ref , "=" , receipt-key , { "." , receipt-key } ;
ref           = binding-id , { selector } ;
selector      = "." , id | "[" , expr , "]" ;

expr          = disjunction ;
disjunction   = conjunction , { "||" , conjunction } ;
conjunction   = equality , { "&&" , equality } ;
equality      = ordering , { ("==" | "!=") , ordering } ;
ordering      = sum , { ("<" | "<=" | ">" | ">=") , sum } ;
sum           = product , { ("+" | "-") , product } ;
product       = unary , { ("*" | "/" | "%") , unary } ;
unary         = { "+" | "-" | "!" } , primary , { selector } ;
primary       = decimal | hexadecimal | boolean | string | binding-id | "(" , expr , ")" ;
boolean       = "true" | "false" ;

binding-id    = id - boolean ;
id            = letter-or-underscore , { letter-or-underscore | digit } ;
device-id     = letter-or-underscore , { letter-or-underscore | digit | "-" } ;
matrix-number = [ "+" | "-" ] , ( decimal | hexadecimal ) ;
decimal       = (digits , [ "." , { digit } ] | "." , digits) ,
                [ ("e" | "E") , [ "+" | "-" ] , digits ] ;
hexadecimal   = ("0x" | "0X") , (hex-digits , [ "." , { hex-digit } ] | "." , hex-digits) ,
                [ ("p" | "P") , [ "+" | "-" ] , digits ] ;
string        = '"' , { plain-string-char | '\\' | '\"' | '\n' | '\t' | '\r' } , '"' ;
digits        = digit , { digit } ;
hex-digits    = hex-digit , { hex-digit } ;
letter-or-underscore = "A"…"Z" | "a"…"z" | "_" ;
digit         = "0"…"9" ;
hex-digit     = digit | "A"…"F" | "a"…"f" ;
eol           = lf | cr , lf ;
comment       = "#" , { nonlf } ;

json-value    = json-ws , json-item , json-ws ;
json-item     = json-object | json-array | json-string | json-number | "true" | "false" | "null" ;
json-object   = "{" , json-ws , [ json-pair , { json-ws , "," , json-ws , json-pair } ] , json-ws , "}" ;
json-pair     = json-string , json-ws , ":" , json-value ;
json-array    = "[" , json-ws , [ json-value , { "," , json-value } ] , json-ws , "]" ;
json-string   = '"' , { json-plain | "\" , json-escape } , '"' ;
json-escape   = '"' | "\" | "/" | "b" | "f" | "n" | "r" | "t"
              | "u" , hex-digit , hex-digit , hex-digit , hex-digit ;
json-number   = [ "-" ] , ( "0" | "1"…"9" , { digit } ) , [ "." , digits ] ,
                [ ("e" | "E") , [ "+" | "-" ] , digits ] ;
json-ws       = { space | tab | cr | lf } ;
```

### Structural Rules

- **Matrix tables & implicit actions:** Contiguous rows inside an executable block form a rectangular table (header row + zero or more data rows). A plain `@Action` keeps these rows directly. Rows interleaved with child blocks, or written inside `@if`, `@while`, or `@Reflex`, are lowered to implicit `@Action` children in source order.
- **`@Parallel` children:** Every `@Parallel` branch must be an explicit block; raw rows anywhere inside `@Parallel` are rejected.
- **Top-level-only blocks:** `@GainGraph(name)`, `@GraphControl(name)`, `@Reflex(name)` and `@Include` are only valid at the top level. A local `@Merge` must immediately precede its target plain table (or another pending `@Merge`). `@Replay` is valid at the top level and inside any executable body, but not as a direct child of `@Parallel` (wrap it in `@Action`).
- **Declaration schemas:**
  - `@Alias`: requires `name` and `alias` columns. Stores literal cell text verbatim (including quotes).
  - `@Vars`: requires `name` and `value` columns, plus optional `round` and `precision` (0..15) in any order. `value` accepts a `matrix-number` or `$(expr)`. `value`, `round`, and `precision` inherit `-` vertically; `name` does not.
  - `@Struct(name)`: consumes raw JSON starting on the next line until a line-leading `@`. Keys must be unique, numbers must be finite IEEE-754 binary64, strings must be valid UTF-8 (surrogate pairs decoded to scalar code points), nesting depth is at most 32, compact ASCII serialization fits 8 MiB, and object key order is preserved.
  - `@Include` and `@Replay`: `path` column only. `@Merge`: `path` and optional integer `phase`. Empty directives have no effect.
  - `@Replay` targets may contain executable blocks (`@Action`, `@if`, `@while`, `@Parallel`) and declarations (`@Alias`, `@Vars`, `@Struct`) at every nesting level: `@Reflex` definitions and file directives (`@Include`, `@Merge`, `@Replay`) are rejected; an empty target is an error. Top-level declarations of a replayed file live in a file-local lexical scope (an implicit `@Action` scope): they shadow outer names while the replayed file runs and are restored on exit without changing the caller's scope.
- **Action headers:** `literal-name` is nonempty cell text with exactly one `.` outside balanced parentheses and quotes. `receipt-key` is any nonempty dot-separated segment.

---

## 3. Type System & Expression Semantics

Let $\Gamma$ map variable names to binding kinds and possible JSON value tags. The six dynamic value tags are:

| Tag | Meaning | Examples |
| --- | --- | --- |
| `N` | Finite IEEE-754 binary64 number | `42`, `-2.5`, `1e3` |
| `T` | UTF-8 text string | `"servo0"`, `"a b"` |
| `B` | Boolean | `true`, `false`, `a < b`, `state.enabled` |
| `O` | JSON object (`@Struct` member or root) | `{"x": 1}` |
| `A` | JSON array (`@Struct` member or root) | `[10, 20]` |
| `Z` | JSON null | `null` |

### Sink Contexts

| Context | Accepted Tags | Notes |
| --- | --- | --- |
| `@if(...)` / `@while(...)` condition | `B` | No implicit truthiness (`@if(1)` is an error) |
| Dynamic `<device>` or `<param>` header `$(...)` | `N`, `T` | Rendered to text (`O`/`A`/`B`/`Z` rejected) |
| Driver action parameter `$(...)` | `N`, `T`, `O`, `A` | `O`/`A` serialize as compact JSON; `B`/`Z` rejected |
| Graph and controller argument `$(...)` | `N`, `T`, `O`, `A` | Typed containers and unformatted numbers, see §7 |
| `@Reflex` argument `$(...)` | `N`, `T` | Scalar only (`O`/`A`/`B`/`Z` rejected) |
| `@Vars` initializer `$(...)` | `N` | Resolver sees `@Vars` and `@Struct` only (not `@Alias`) |

### Typing Rules

- **Literals**  Decimal and hexadecimal numbers denote finite binary64 values, rounded to nearest with ties to even. A `p` or `P` exponent scales by a power of two. For example, `$(0x1.8p+2)` evaluates to 6. Overflow is an error. Strings have tag `T`. The lowercase keywords `true` and `false` have tag `B`. They cannot name variables, capture roots or Reflex arguments. Fields such as `cfg.true` remain valid.
- **Identifiers:** A variable takes the tag of its current binding. Drivers and daemons cannot be read directly inside expressions.
- **Operators** (left-associative, evaluated left-to-right):

| Operator(s) | Operand Signature(s) | Result | Runtime Notes |
| --- | --- | :---: | --- |
| `+`, `-`, `*`, `/`, `%` | `(N, N)` | `N` | `/` and `%` reject `+0.0` and `-0.0`; `%` is C-style truncating `fmod`; result must be finite |
| `+` (concatenation) | `(T,T)`, `(N,T)`, `(T,N)`, `(B,T)`, `(T,B)` | `T` | Numbers render with `.15g` and booleans as lowercase `true` or `false`. The result may contain up to 8 MiB of UTF-8 text. |
| `<`, `<=`, `>`, `>=` | `(N, N)` | `B` | Numeric ordering only |
| `==`, `!=` | `(X, X)` for $X \in \{\text{N}, \text{T}, \text{B}\}$ | `B` | Cross-type equality is an error |
| `&&`, `\|\|` | `(B, B)` | `B` | Short-circuiting after verifying the left operand has tag `B` |
| Unary `+`, `-` | `(N)` | `N` | Strict mode checks every prefix operator right-to-left |
| Unary `!` | `(B)` | `B` | Logical negation |
| `v.k` | `v : O` | tag of `v[k]` | Reads JSON object key `k` only; missing key fails |
| `v[i]` | `v : A`, `i : N` | tag of `v[i]` | `i` must be finite, integral, nonnegative, and in bounds |

**Precedence and conversion**  `a < b == c > d` means `(a < b) == (c > d)`. Ordering requires numbers, so `1 < x < 3` fails. Write `1 < x && x < 3` for an interval test. Addition groups to the left. `1 + 2 + "kg"` gives `"3kg"` and `"kg" + 1 + 2` gives `"kg12"`. Only concatenation with text converts a boolean. Both `true + 1` and `false + true` fail.

**Execution mode**  `Robot.run` and `pymybot run` default to strict LLVM compilation. They check the whole expanded script before dispatch, including unreachable branches and uncalled Reflexes. This requires `pymybot[compiler]` and permission to run JIT code. Select `auto` to permit fallback when LLVM is unavailable or `interpreter` to check expressions as they execute. Each mode validates prefixes right to left and counts each toward the 512-operator budget. `!!1`, `+"abc"` and `--"abc"` fail. The low-level parser retains `compat=True` for legacy analysis.

### Rounding vs. Display Precision (`@Vars`)

- **`round=d` (`0..15`):** Changes the **numeric value** on every read using decimal `ROUND_HALF_UP` of the shortest binary64 representation (affecting arithmetic, comparisons, Reflex arguments, and drivers).
- **`precision=d` (`0..15`):** Changes **only text rendering** when a directly referenced `@Vars` variable is passed as a driver parameter or returned by `Number.play()`. Numeric Reflex arguments keep their unformatted float value.

### Static Checking on Unknown Inputs

For values whose runtime tag cannot be known statically (such as driver receipts or mutable `@Struct` fields), [`pymybot/compiler/sema.py`](../pymybot/compiler/sema.py) tracks the set of possible tags and reports an error when the intersection with the required sink type is empty. It checks uncalled `@Reflex` bodies and statically false branches; runtime checks still guard dynamic values on every executed operation.

---

## 4. File Expansion (`@Include`, `@Merge` & `@Replay`)

1. **`@Include` (top-level textual splicing):**
   - Copies a relative `.mt` file's top-level blocks in row order at the directive site.
   - Repeated non-recursive copies are allowed; cycles are rejected.
   - `$(...)` path expressions evaluate once during expansion using top-level `@Alias` literals of the referring file and session bindings (`--var`), then pass through the include sandbox (no absolute paths, `..`, backslashes, colons, symlinks, or junctions).
   - Shared limits: at most **32** include/merge entries, nesting depth **32**, and **8 MiB** cumulative bytes read.
2. **Top-level `@Merge`:**
   - Combines `@Alias` and `@Vars` with closer-to-main definitions winning (sibling duplicates without a parent override fail).
   - Collects `@Struct(name)` declarations in order (duplicates fail at registration).
   - Retains only the first `@Action` per input file (warning if later `@Action` blocks are dropped).
   - Duplicate fragment paths fail unless named `*.once.mt` (which merges once).
3. **Local `@Merge`:** Appears immediately before a plain table inside an executable body and merges only plain matrix fragments into that table.
4. **Horizontal matrix merge (`phase` $p \in [-100\,000, +100\,000]$):**
   - Source header device spellings must be disjoint across operands (runtime resolution still catches dynamically colliding `(device, param)` pairs).
   - Given operands of $m$ and $n$ data rows and widths $u$ and $v$, the merged table has $\max(m, n + p)$ data rows and width $u + v$.
   - Output row $r \ge 1$ takes left row $r$ and right row $r - p$, padding missing rows with raw `-`.
   - If $p < 0$ and $n > 0$: reject $-p \ge n$; otherwise seed the first retained right row by scanning backwards to each column's latest non-`-` source before dropping the first $-p$ rows.
   - Enforces **20,000 rows** and **200,000 cells** before allocating.
5. **`@Replay` (scoped inlining):**
   - Reads each relative `.mt` path once at expansion time and splices its blocks in place. Rewritten blocks share the caller's lexical scope and captures; no call session is created.
   - The target is validated recursively and may contain executable blocks and declarations anywhere. `@Reflex` definitions and `@Include`/`@Merge`/`@Replay` directives anywhere in the target are rejected; empty targets are rejected.
   - Top-level declarations in the target belong to that file's own scope: when present, the target blocks are wrapped in an implicit `@Action` body so the declarations are installed on entry, shadow outer names inside the replayed file, and are restored on exit. Declarations only affect the replayed file's lexical scope; captures to names not declared by that file keep ordinary lexical behavior. A declaration-free target splices its blocks directly.
   - `@Replay` may appear at top level or inside any executable body (`@Action`, `@if`, `@while`, `@Reflex` body and `@Parallel` branches' bodies), but not directly as a `@Parallel` child.
   - Path expressions, sandbox checks, relative-to-declaring-file resolution, shared include limits and dependency tracking match `@Include`; repeated targets are copied repeatedly (no `once` semantics).

---

## 5. Operational Semantics

Write $\langle C, \sigma, \beta, O \rangle \to \langle C', \sigma', \beta', O' \rangle$ for one machine step:
- $C$: current instruction and continuation stack (pending row plans, suspended `@Parallel` PCs, active `@Reflex` return sinks).
- $\sigma$: immutable structure base, mutable overlays, and lexical save frames.
- $\beta$: stop flag, cancellation token, deadline, and depth/step counters.
- $O$: ordered driver calls, receipts, and echoes.

| Stage | Transition Behavior |
| --- | --- |
| **1. Run entry** | Push a session saving current overrides. Collect top-level Reflex, graph and control definitions (reject duplicates). Hoist top-level scalar/`@Struct` declarations, then apply caller `--var` bindings. Require at least one executable top-level block. Pop session on normal return or error. |
| **2. Sequence & lexical scope** | Check $\beta$. For a scoped body with direct declarations $S$: validate all declarations first, snapshot $\sigma|_S$ (including absent names), then install them. On exit (success or error), restore $\sigma'[k] = \text{saved}[k]$ for $k \in S$ and keep $\sigma_{\text{body}}[k]$ for $k \notin S$. Drivers, daemons, and SQL `controller`/`trigger` targets (`flow_refs`) can never be overwritten or shadowed. |
| **3. Matrix entry** | Resolve headers once left-to-right. Literal `<device>` selects a registry variable, graph, controller or `@Reflex` (registry takes precedence; bare scalars fail—write `$(alias)`). Literal `<param>` renders scalars for drivers but stays literal for graph, controller and Reflex calls. Reject duplicate resolved `(device, param)` pairs. Record first-appearance device order, compute `active(d)` (true iff any cell for `d` is neither `-` nor empty), and initialize per-column remembered raw sources to `-`. |
| **4. Row planning (atomic)** | Evaluate every column left-to-right under the row-entry store **before calling any device**. Replace `-` with the column's remembered raw source and update memory. A surviving `-` skips if `active(d)` is true, otherwise emits `0.0`. `?` sets echo. `$ref=path` freezes `ref`'s array index expressions now. Ordinary cells evaluate parameters. Any error here causes **zero** device calls from this row. |
| **5. Dispatch & capture** | In first-appearance device order, invoke each device that has parameters, captures, or `?`. Drivers must return a nonempty mapping whose optional `result` trims to `"OK"`. Apply frozen captures in column order (`Number` requires numeric and retains precision/rounding; `Alias` renders scalar/container; `Struct` replaces an existing selected location via copy-on-write; fresh names infer `Number` or `Alias`). Append visible receipts to the output sink (§7), emit `?` echo if flagged, then yield the row. |
| **6. `@if` / `@while`** | `@if` evaluates its condition once and runs its scoped body if true. `@while` checks $\beta$, evaluates its condition, runs a fresh scoped body if true, and loops back to the header. Re-entering a matrix re-resolves headers and clears remembered `-` cells. |
| **7. `@Reflex` call** | After caller row evaluation, push a full session and a private call sink. Install local defaults, then overlay case-sensitive call arguments. Inner driver receipts stream into the outer sink while updating `sink.last`. On return or error, restore the **entire** caller store (including any `@Struct` changes). The call returns `sink.last` (or `{"result":"OK"}` if empty) without duplicating it in `outputs`; only caller-side captures can write back to the caller. |
| **8. `@Parallel`** | Fork each child branch into an empty overlay $F_i$ over live parent $\sigma$ (reads hit $F_i$ then $\sigma$; writes stay in $F_i$). Each round visits active branches in source order, advancing each until it yields one row, terminates, or fails (inner `@Reflex` rows also yield). A `@while` iteration that did not suspend yields once before retesting its condition, without emitting a receipt. Python `Robot.run(..., parallel_yield="row")` yields per row by default. With `parallel_yield="action"` (interpreter and LLVM JIT), if all resolved header targets are Reflexes and the row already suspended internally, continue after capture, echo and budget checks without another caller yield. Unsuspended empty calls and mixed driver headers retain the row yield. This option is independent of `parallel_depth`, may advance branch commit timing and does not apply to standalone exports. Upon termination, merge $F_i$ into $\sigma$ immediately (right-biased), drop the branch, and continue. Two active branches never see each other's uncommitted writes; an unfinished branch reading an unshadowed key can see a finished sibling's committed writes. On any error, close all suspended frames and discard uncommitted overlays. |

---

## 6. Resource Bounds & Canonical Form

### Hard Limits

| Resource | Limit |
| --- | --- |
| Script / Struct JSON / cumulative Include/Replay / output budget | 8 MiB |
| Output receipt count | 10,000 driver and visible graph/control receipts |
| `Robot.run(..., parallel_wait="timer")` (interpreter / LLVM JIT, default `blocking`) | Pure software Lua `Timer` only. For direct dispatch inside Parallel with no triggers, controllers or metadata references, accumulate HAL `sleep_ms` and delay receipt, capture and subsequent devices in that row. The Lua function returns synchronously; do not use for custom timers with post-sleep side effects. When all leaves wait, park until the nearest deadline or cancellation. Other drivers, calls outside Parallel and standalone exports remain synchronous. |
| Source block / execution / Reflex / Struct JSON / Include/Replay depth | 32; default `parallel_depth="shared"` counts suspended branches toward execution and Reflex depth |
| `Robot.run(..., parallel_depth="path")` (opt-in interpreter / LLVM JIT, not standalone exports) | Execution and Reflex nesting inherit the parent path without counting siblings. Per run: at most 64 live branches and 256 live execution blocks (including suspended blocks and root). Check branch capacity before creating each group and block capacity on entry. Errors do not undo prior dispatches. Row rotation and merge order are unchanged. |
| Expression operators + selectors | 512 (strict mode includes unary ops) |
| Expression parentheses / selector chain depth | 128 |
| Guarded expression evaluation steps | 100,000 steps |
| Merged matrix output | 20,000 rows, 200,000 cells, `phase` $\in [-100\,000, +100\,000]$ |

### Canonical Representation & Digest

- **Source freezing (`freeze_matrices`):** Serializes the expanded tree, enforces the 8 MiB UTF-8 limit, reparses it, and requires structural equality (used by the agent executor to prevent TOCTOU swaps between approval and execution).
- **Executable canonical digest (`cir_sha256`):** SHA-256 of the versioned MT-CIR serialization of an expanded program. Comments, outside-token whitespace, and equivalent `@Include`/`@Replay` layouts normalize to the same digest; quoted whitespace, JSON object key order, device order, and row boundaries remain significant.

Related implementation files: [`lexer.py`](../pymybot/compiler/lexer.py), [`sema.py`](../pymybot/compiler/sema.py), [`cir.py`](../pymybot/compiler/cir.py), [`canonical.py`](../pymybot/compiler/canonical.py), [`actions.py`](../pymybot/actions.py).

## 7. Gain graphs and sampled control

New to gain graphs? Start with [How robots agree and move](gain-graph-introduction.md) for two worked examples.

A graph declaration describes a fixed network. Each call processes one frame. This two-node example averages the readings after removing the phase of each sensor. The common value is 1.5, so the two local states are [1.5, 0] and [-1.5, 0]. The controller reads the captured array on the next row and limits the eastward speed to 0.4.

```mt
@GainGraph(pair)
{
  "algebra":"complex", "root":"east",
  "nodes":[{"id":"east","signature":[1,0],"self_weight":0.5},
           {"id":"west","signature":[-1,0],"self_weight":0.5}],
  "edges":[{"from":"east","to":"west","weight":1},
           {"from":"west","to":"east","weight":1}]
}
@
@GraphControl(move)
{
  "mode":"planar_formation","graph":"pair","dt":0.05,"max_age_ticks":1,
  "kp_pos":2,"kp_yaw":3,"max_speed":0.4,"max_yaw_rate":1.5,"trace":true
}
@
@Struct(sample)
{"obs":[[1,0],[-2,0]],"pose":[0,0,0],"goals":[]}
@
@Action
pair.obs pair.out;
$(sample.obs) $sample.goals=states;
@
@Action
move.states move.pose move.node;
$(sample.goals) $(sample.pose) 0;
@
```

### Declarations and effects

- Use the raw JSON rules of `@Struct` from §2, with an object at the root. An `@Include` or SQL `INCLUDE 'library.mt'` can supply the definitions. SQL imports no actions. Definitions in Merge and Replay targets are errors. Graph and controller names must be unique across both kinds and Reflexes, and cannot replace any device, daemon, flow target or scalar.
- Headers take the form `name.param`. Bare parameter names stay literal even when a scalar has the same name. A capture or echo column can have any distinct safe identifier. The usual whole-row evaluation, first-appearance order, inheritance and frozen capture rules apply. Declare a capture target as `@Struct` to keep a returned array or object usable as structured input. A new undeclared container capture becomes an Alias containing JSON text.
- Every successful call returns the full result to captures and the enclosing Reflex. Only `?` or `"trace":true` adds the receipt to `outputs`, once per call, within the shared 10,000-item and 8 MiB budgets. Both declarations default to silent. An engine error returns `{"result":"ERR"}` and stops action dispatch before its captures. Previous hardware effects remain.
- A run owns the engines. A Reflex shares those engines. Each parallel branch reads the live parent until its first call to an engine, then works on a private copy. Completion publishes only touched engines, in completion order. Failure discards unfinished copies. Run exit clears the state, including sign anchors, tick history and force offsets.

### Graph admission and readout

Each graph has 1–64 distinct named `nodes`, up to 256 unique directed `edges`, a readout `root`, and 1–256 `rounds` (default 12). The positive `weight` on an edge from j to i contributes to receiver i. A node specifies either `self_weight` in [0,1] or positive `step` with step × incoming weight sum in (0,1]. The latter leaves one minus that product locally. Normalize incoming weights to the remaining mass. An isolated input row must retain 1.

| Algebra | Node signature and optional edge gain | Method | Additional receipt fields |
| --- | --- | --- | --- |
| `complex` | `phase_deg`, `phase_rad` or `signature:[re,im]`. An edge accepts either phase key or `gain:[re,im]`. | `linear` (default) or `unit_phase` for normalized readout | `root`, `re`, `im`, `mag`, `phase_rad`, local `states`, switched-frame `spread`, zero-based `partitions` |
| `quaternion` | Unit `frame` or `signature` in scalar-first order [w,x,y,z]. An edge accepts `gain` in the same order. | `aligned` (default) or `markley` | World attitude `q`, `w`, `x`, `y`, `z`, physical `spread_deg` and either `min_dot` or `eig_gap` |

Signatures and gains have unit norm within 1e-9. A gain acts on the **left** and defaults to sᵢ conjugate(sⱼ). Check explicit gains against this expression and check tree transport against every weak cycle within 1e-9. In the real stochastic matrix P, row i reads column j. Every node must reach the communication root along this update direction. That root defaults to `root`. Its recurrent component must have return-length gcd 1. A positive root diagonal suffices. A saturated two-node swap fails even when both gains equal −1. The analyzer computes stationary weights π and the synchronous power Pᴰ. For complex linear consensus the limit at i is sᵢ Σⱼ πⱼ conjugate(sⱼ) xⱼ(0).

An optional three-node `preset` supplies self-weights in declaration order (r, a, b).

| Preset | Self-weights |
| --- | --- |
| `saturated` | 0, 0, 0 |
| `retained_half` | 0.5, 0.5, 0.5 |
| `maximin_4link` | 0.7820381119, 0.7386186461, 0.9999999999 |
| `maximin_endpoint` | 0.7820381118555065, 0.7386186460966713, 1 |

On the polishing topology a→r, r→a, b→a, r→b with equal raw weights, the endpoint removes the last link. To observe r at the deadline, set `"root":"r","communication_root":"b"`. Only b can then influence every node asymptotically.

- Supply `obs` in node order or as a node-ID map. Set `in_world=1` for already switched measurements. The default 0 removes each local signature by left multiplication with its conjugate. Optional `frame` overrides the counter starting at 0. `reset=1` clears the sign anchor and restarts the counter. Aligned readout uses a common lift for pairwise acute samples and otherwise transports signs at each receiver. Markley readout mixes ten moment entries and uses a symmetric Jacobi eigensolver. A required readout norm below 1e-12 or eigengap below 1e-9 fails closed.
- Without `packets` the call uses Pᴰ. To model asynchronous delivery, pass a D-by-edge matrix of freshest selected send slots, optionally under `selected_round`, or an object with `latency_slots` and optional `dropped` matrices. Row t is the update ending at boundary t+1. Send slots start at 0. Selected stamps must be nondecreasing per edge and at most t. Before the first arrival use −1, which retains the receiver's own preceding value. The receive cache is local to the frame.
- Common fields are `result`, `frame`, root `weights`, `participants`, `all_participated` and `min_weight`. Participation follows the exact support of the selected predecessors back to boundary 0, including paths whose floating-point coefficient underflows.
- An optional `deadline` declares `slots` D (takes precedence over `rounds`), positive `slot_ms`, `max_latency` L ≥ 1, `max_burst_drop` B ≥ 0, optional `strict` (default true) and optional `min_guaranteed_share`. With positive retention, strict admission requires a positive physical path from each source **to the readout**, with longest shortest distance d satisfying d(B+L) ≤ D. With zero retention, strict admission needs synchronous delivery (L=1, B=0) and full support at D. Static guarantees assume the supplied packet history respects the declared envelope. Always inspect participation when replaying arbitrary histories.
- The minimum-share test uses rational arithmetic. With D=12, L=4, B=2 on the polishing topology the sharp floors are 3/4096 and approximately 0.06506609774347884 for the half and four-link designs. For synchronous delivery, compute the exact root row of Pᴰ when D times the bit length of the common denominator is at most 8,192. The fallback for larger denominators and other retained networks is the smallest positive mixing weight raised to D. A threshold above the certified floor can be refused even when individual schedules exceed it.

### Controllers

All modes require positive `dt` in seconds and `max_age_ticks` in 1–1024. Optional `up_axis` is `y` (default) or `z`. The world and driver must supply matching coordinates. The attitude math does not convert axes implicitly. A named `graph` must have the mode's algebra.

| Mode | Configuration and inputs | Returned command |
| --- | --- | --- |
| `attitude_force` (quaternion) | Choose `kinematics` as `zyx_hinge` or `so3_body`, nonnegative `attitude_kp` and `rate_kd`, positive `torque_limit`, and boolean `predict`. Pass desired `q_d`, measured `q` with optional `source_tick`, or `packets` of {q, source_tick}. Optional `tick`, `rate`, `rate_d`, `force_n`, `phase` and `reset` control each update. | `torque`, `t0`, `t1`, `t2`, `q_pred`, `error_deg`, `z_offset_m`, `age_ticks`, `source_tick`, `saturated` |
| `planar_formation` (complex) | Set nonnegative `kp_pos`, `kp_yaw`, positive `max_speed`, `max_yaw_rate`, optional `radius` and `target:[x,y]`. Pass `pose:[x,y,yaw]`, `states` or `root`, and optional zero-based `node`. Yaw uses radians. | Radially limited `vx`, `vy`, clipped `yaw_rate`, `formation_err`, wrapped `phase_err_rad`, `saturated` |
| `lti_consensus` (complex) | Requires `graph` and finite real matrices `A` (n×n), `B` (n×m), `K` (m×n), 1 ≤ n,m ≤ 8. Pass `states[node][component]` as real numbers or complex pairs. | Complex arrays `u`, `x_next` and `max_norm`. With raw edge weights, uᵢ = −K Σⱼ cᵢⱼ(xᵢ − gᵢⱼxⱼ), xᵢ′ = Axᵢ + Buᵢ. Matrix admission does not certify closed-loop stability. |

The wrist keeps the freshest nonfuture observation. Prediction integrates stored rates over [source_tick, tick) using the principal ZYX solution (zero roll at a pole) or body-frame exponential increments. Missing, stale or incomplete prediction history stops the call. The shortest rotation from the estimate to the target drives the transposed angular Jacobian and rate feedback. At exactly π the first nonzero vector coordinate breaks the sign tie. Optional `force_loop` specifies `target_n`, `ki`, `offset_limit_m`, `active_phase`. During that phase integrate ki × dt × (force_n − target_n) and clip symmetrically. Outside it, clear the offset.

See the [formation demo](../demos/sim_formation/README.md), [polishing demo](../demos/sim_polishing/README.md), and [SQL driver example](../demos/graph_drivers/README.md).
