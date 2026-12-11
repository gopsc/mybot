/* pymybot native MT action ABI. Compile this header with the same target
 * triple and ABI as the generated object. The compiled program owns its PCs.
 * A host owns frame children, variables, parameter buffers and driver receipts.
 */
#ifndef MYBOT_RT_H
#define MYBOT_RT_H
#include <stddef.h>
#include <stdint.h>

#define MT_ABI_VERSION 1

#ifdef __cplusplus
extern "C" {
#endif

/* Length of a non-null module-owned string, including embedded NUL bytes
 * and excluding the trailing terminator. The prefix uses little endian on
 * every target. Use only on strings supplied by a compiled action. */
static inline uint32_t mt_string_size(const char *s) {
    const unsigned char *p = (const unsigned char *)s - 4;
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

typedef struct mt_rt mt_rt;
typedef struct mt_frame mt_frame;
typedef struct mt_val { int32_t tag, source; double number; } mt_val;
struct mt_frame {
    int32_t pc, function, cursor, alive, row;
    mt_frame *child;
    mt_frame **children;
    int32_t frame_id;
    mt_val *slots, *row_values;
    int32_t prebound, header_ready;
};

/* Each success result is zero unless the operation returns a boolean test.
 * Errors are negative (-1 script, -2 driver, -3 budget, -4 host). mt_run
 * returns the corresponding POSITIVE code. Store the diagnostic in userdata.
 * String arguments point into constant module storage; unused arguments are 0.
 * push_text supplies UTF-8 byte length in a. out has space for two doubles.
 */
typedef int32_t (*mt_callback)(mt_rt *, mt_frame *, int32_t a, int32_t b,
                               const char *s, const char *t, double x, double *out);

#define MT_OPERATIONS(X) \
    X(budget_check) X(run_enter) X(depth_enter) X(depth_leave) \
    X(scope_push) X(scope_pop) X(session_push) X(session_pop) X(declare) X(reflex_bind) \
    X(header_begin) X(resolve_header) X(param_begin_row) X(param_set_f64) X(param_set_value) \
    X(param_inherit) X(capture_freeze) X(mark_echo) X(dispatch_device) X(capture_apply) \
    X(reflex_return) X(fork_push) X(fork_absorb) X(fork_close) X(unwind) X(set_error) \
    X(expr_begin) X(expr_end) X(eval_step) X(push_f64) X(push_bool) X(push_text) X(var_read) \
    X(select_field) X(select_index) X(number_pair) X(binary_value) X(negate_value) \
    X(logical_value) X(drop_value) X(condition) X(numeric_row) X(resolve_device) X(capture_key) X(slot_probe) \
    X(numeric_table) X(static_header) X(row_dispatch)

#define MT_FIELD(name) mt_callback name;
typedef struct mt_vtable { MT_OPERATIONS(MT_FIELD) } mt_vtable;
#undef MT_FIELD

struct mt_rt {
    int32_t abi_version;
    void *userdata;
    mt_vtable ops;
    volatile uint32_t *stop_flag;
    int64_t deadline_ns;
    int32_t eval_steps, exec_depth, reflex_depth, countdown;
    uint8_t custom_budget, native_values;
    int32_t eval_limit, generation;
    mt_val *operand_stack;
    int32_t top;
    uint8_t planned_rows;
};

/* Provided by the compiled action object. The UTF-8 JSON descriptor includes
 * declarations keyed by block index, Reflex function IDs, CIR and trajectories.
 */
int32_t mt_run(mt_rt *);
/* Evaluate a declared lazy numeric body using the caller's operand stack,
 * numeric resolver and evaluation budget. See vars_evaluators in the descriptor. */
int32_t mt_eval_vars(mt_rt *, mt_frame *, int32_t evaluator);
const char *mt_program_json(void);

/* Reference shim: initialize all callbacks to fail closed, then install the
 * supplied operations. For a full host see the operation contract in docs/mt-runtime-abi.md.
 */
void mt_rt_init(mt_rt *, void *userdata, const mt_vtable *);

/* Ready-to-use numeric action host. Rows group parameters by the resolved
 * device in header order. The callback borrows its buffers until it returns.
 * budget and play return zero on success; any nonzero result stops the run.
 * The numeric host supports constant arithmetic, conditions and parallel blocks.
 * The full ABI supports registry-dependent expressions, captures and sessions
 * through custom host callbacks. This shim returns a script error for a feature
 * outside its numeric subset; it never forwards it as a different action.
 */
typedef struct mt_param { const char *name; double value; } mt_param;
typedef int32_t (*mt_budget_fn)(void *);
typedef int32_t (*mt_play_fn)(void *, const char *device, size_t count, const mt_param *);
int32_t mt_run_numeric(void *userdata, mt_budget_fn budget, mt_play_fn play);

/* Standalone edge host. Text/JSON is UTF-8 with explicit byte lengths.
 * Parameter values and strings are borrowed for the duration of play().
 * The returned receipt bytes must survive until the next host callback.
 */
enum mt_edge_tag { MT_EDGE_NULL, MT_EDGE_BOOL, MT_EDGE_NUM, MT_EDGE_TEXT, MT_EDGE_ARRAY, MT_EDGE_OBJECT,
                   MT_EDGE_INT, MT_EDGE_UINT };
typedef struct mt_edge_value {
    enum mt_edge_tag tag;
    double number;
    const char *text;
    size_t size; /* Bytes for text; member or element count for containers. */
    const struct mt_edge_param *members;
    const struct mt_edge_value *elements;
    union { int64_t signed_integer; uint64_t unsigned_integer; };
} mt_edge_value;
typedef struct mt_edge_param {
    const char *name;
    mt_edge_value value;
    size_t name_size; /* Play arguments provide a UTF-8 byte length, including embedded NUL. */
} mt_edge_param;
typedef struct mt_receipt {
    const char *json;
    size_t size;
    void *parsed;
    char *scratch;
    const mt_edge_param *fields; /* Borrowed ordered scalar fields in lieu of JSON. */
    size_t count;
} mt_receipt;
typedef struct mt_edge_host {
    void *userdata;
    mt_budget_fn budget;
    int32_t (*play)(void *, const char *, size_t, const mt_edge_param *, mt_receipt *);
    void (*output)(void *, const char *json, size_t bytes, int echo);
    const mt_edge_param *bindings;
    size_t binding_count;
    char error[256];
    /* Receives typed hardware receipts in lieu of output(..., echo=0).
     * Text echoes and receipts from JSON drivers still go to output. */
    void (*output_fields)(void *, const mt_edge_param *, size_t);
} mt_edge_host;
int32_t mt_run_edge(mt_edge_host *);
const char *mt_edge_schema(void);
int32_t mt_receipt_get(mt_receipt *, const char *path, mt_edge_value *);
void mt_receipt_clear(mt_receipt *);

#ifdef __cplusplus
}
#endif
#endif
