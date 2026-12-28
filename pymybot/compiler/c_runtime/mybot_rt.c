/* Reference vtable and allocation-bounded, standalone C11 trajectory host. */
#include "mybot_rt.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

#define HOOK_ARGS mt_rt *rt, mt_frame *frame, int32_t a, int32_t b, \
                  const char *s, const char *t, double x, double *out
#define UNUSED_ARGS (void)rt; (void)frame; (void)a; (void)b; (void)s; (void)t; (void)x; (void)out

static int32_t unsupported(HOOK_ARGS) { UNUSED_ARGS; return -1; }
static int32_t ok(HOOK_ARGS) { UNUSED_ARGS; return 0; }

void mt_rt_init(mt_rt *rt, void *userdata, const mt_vtable *ops) {
    memset(rt, 0, sizeof(*rt));
    rt->abi_version = MT_ABI_VERSION;
    rt->custom_budget = 1;
    rt->eval_steps = -1;
    rt->eval_limit = 100000;
    rt->userdata = userdata;
#define MT_INIT(name) rt->ops.name = ops && ops->name ? ops->name : unsupported;
    MT_OPERATIONS(MT_INIT)
#undef MT_INIT
    rt->ops.numeric_table = ops ? ops->numeric_table : NULL;
    rt->ops.numeric_row = ops ? ops->numeric_row : NULL;
}

typedef struct {
    const char *device, *param;
    size_t first;
    int phase, present;
    double value;
} Column;

typedef struct {
    Column *cols;
    const char *parameter_hint;
    mt_param *batch;
    size_t length, capacity;
} RowState;

typedef struct {
    mt_frame frame;
    RowState rows;
} Branch;

typedef struct { double value; int logical; } Operand;

typedef struct {
    void *user;
    mt_play_fn play;
    mt_budget_fn budget;
    mt_frame *root;
    RowState rows;
    unsigned receipts;
    int depth;
    /* Expressions cannot suspend between visits. One bounded operand stack
     * serves all coroutine frames, even in nested parallel groups. */
    Operand operands[513];
    size_t used;
    int steps;
} Numeric;

static RowState *row_state(Numeric *ctx, mt_frame *frame) {
    return frame == ctx->root ? &ctx->rows : &((Branch *)frame)->rows;
}

static int32_t budget_check(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (a > 0) {
        RowState *rows = row_state(ctx, frame);
        if ((size_t)a > rows->length) return -1;
        if (rows->cols[a-1].first != (size_t)a-1) return 0;
    }
    return ctx->budget && ctx->budget(ctx->user) ? -3 : 0;
}

static int32_t run_enter(HOOK_ARGS) {
    UNUSED_ARGS;
    ((Numeric *)rt->userdata)->root = frame;
    /* b counts Reflex, gain graph and control targets. Only mt_run_edge handles those. */
    return b == 0 && s && strcmp(s, "[]") == 0 ? 0 : -1;
}

static int32_t depth_enter(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (ctx->depth > 32) return -1;
    ++ctx->depth;
    return 0;
}

static int32_t depth_leave(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    --ctx->depth;
    return 0;
}

static int32_t header_begin(HOOK_ARGS) {
    UNUSED_ARGS;
    RowState *ctx = row_state(rt->userdata, frame);
    ctx->length = 0;
    return 0;
}

static int32_t resolve_device(HOOK_ARGS) {
    UNUSED_ARGS;
    RowState *ctx = row_state(rt->userdata, frame);
    ctx->parameter_hint = t;
    /* A known scalar key whose value depends on runtime data needs a full host. */
    return x != 0.0 && !t ? -1 : 0;
}

static int32_t resolve_header(HOOK_ARGS) {
    UNUSED_ARGS;
    RowState *ctx = row_state(rt->userdata, frame);
    size_t n = ctx->length;
    if (a < 0 || (size_t)a != n || !s || !t || strstr(s, "$(") || strstr(t, "$(")) return -1;
    if (ctx->parameter_hint) t = ctx->parameter_hint;
    if (strlen(s) != mt_string_size(s) || strlen(t) != mt_string_size(t)) return -1;
    if (ctx->capacity == n) {
        size_t cap = n ? n * 2 : 8;
        if (cap < n || cap > SIZE_MAX / sizeof(Column) || cap > SIZE_MAX / sizeof(mt_param)) return -4;
        Column *cols = realloc(ctx->cols, cap * sizeof(Column));
        if (!cols) return -4;
        ctx->cols = cols;
        mt_param *batch = realloc(ctx->batch, cap * sizeof(mt_param));
        if (!batch) return -4;
        ctx->batch = batch;
        ctx->capacity = cap;
    }
    size_t first = n;
    for (size_t i = 0; i < n; ++i) {
        if (strcmp(ctx->cols[i].device, s) == 0) {
            if (strcmp(ctx->cols[i].param, t) == 0) return -1;
            first = ctx->cols[i].first;
        }
    }
    ctx->cols[n] = (Column){s, t, first, b & 1, 0, 0.0};
    ctx->cols[first].phase |= b & 1;
    ++ctx->length;
    return 0;
}

static int32_t begin_row(HOOK_ARGS) {
    UNUSED_ARGS;
    RowState *ctx = row_state(rt->userdata, frame);
    for (size_t i = 0; i < ctx->length; ++i) ctx->cols[i].present = 0;
    return 0;
}

static int32_t set_f64(HOOK_ARGS) {
    UNUSED_ARGS;
    RowState *ctx = row_state(rt->userdata, frame);
    if (a < 0 || (size_t)a >= ctx->length) return -1;
    ctx->cols[a].value = x;
    ctx->cols[a].present = 1;
    return 0;
}

static int32_t inherit(HOOK_ARGS) {
    UNUSED_ARGS;
    RowState *ctx = row_state(rt->userdata, frame);
    if (a < 0 || (size_t)a >= ctx->length) return -1;
    Column *c = &ctx->cols[a];
    if (!ctx->cols[c->first].phase) {
        c->value = 0.0;
        c->present = 1;
    }
    return 0;
}

static int32_t dispatch(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    RowState *rows = row_state(ctx, frame);
    if (a < 0 || (size_t)a >= rows->length) return -1;
    const Column *column = &rows->cols[a];
    if (column->first != (size_t)a) return 0;
    size_t count = 0;
    for (size_t i = (size_t)a; i < rows->length; ++i) {
        const Column *c = &rows->cols[i];
        if (c->first == (size_t)a && c->present) rows->batch[count++] = (mt_param){c->param, c->value};
    }
    if (!count) return 0;
    if (ctx->play(ctx->user, column->device, count, rows->batch)) return -2;
    /* Each success is an implicit {"result":"OK"} receipt. */
    if (++ctx->receipts > 10000) return -1;
    return ctx->budget && ctx->budget(ctx->user) ? -3 : 0;
}

static int32_t expr_begin(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    ctx->used = 0;
    ctx->steps = 100000;
    return !a && ctx->budget && ctx->budget(ctx->user) ? -3 : 0;
}

static int32_t eval_step(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    for (int32_t i = 0; i < (a ? a : 1); ++i) {
        if (ctx->steps-- <= 0) return -1;
        if (ctx->budget && ctx->budget(ctx->user)) return -3;
    }
    return 0;
}

static int32_t push(Numeric *ctx, double n, int logical) {
    if (ctx->used >= sizeof(ctx->operands)/sizeof(*ctx->operands) || !isfinite(n)) return -1;
    ctx->operands[ctx->used++] = (Operand){n, logical};
    return 0;
}

static int32_t push_f64(HOOK_ARGS) { UNUSED_ARGS; return push(rt->userdata, x, 0); }
static int32_t push_bool(HOOK_ARGS) { UNUSED_ARGS; return push(rt->userdata, a != 0, 1); }

static int32_t number_pair(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (ctx->used < 2) return -1;
    Operand *left = &ctx->operands[ctx->used-2], *right = left + 1;
    if (left->logical || right->logical) return 0;
    out[0] = left->value;
    out[1] = right->value;
    ctx->used -= 2;
    return 1;
}

static int32_t binary_value(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (ctx->used < 2 || !s) return -1;
    Operand right = ctx->operands[--ctx->used], left = ctx->operands[--ctx->used];
    if (!left.logical || !right.logical || (strcmp(s, "==") && strcmp(s, "!="))) return -1;
    return push(ctx, (left.value == right.value) == (strcmp(s, "==") == 0), 1);
}

static int32_t negate_value(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (!ctx->used || ctx->operands[ctx->used-1].logical) return -1;
    if (!a) ctx->operands[ctx->used-1].value = -ctx->operands[ctx->used-1].value;
    return 0;
}

static int32_t logical_value(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (!ctx->used || !ctx->operands[ctx->used-1].logical) return -1;
    int truth = ctx->operands[ctx->used-1].value != 0.0;
    if (a) ctx->operands[ctx->used-1].value = !truth;
    return truth;
}

static int32_t drop_value(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (!ctx->used) return -1;
    --ctx->used;
    return 0;
}

static int32_t condition(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (!ctx->used || !ctx->operands[ctx->used-1].logical) return -1;
    return ctx->operands[--ctx->used].value != 0.0;
}

static int32_t set_value(HOOK_ARGS) {
    UNUSED_ARGS;
    Numeric *ctx = rt->userdata;
    if (!ctx->used || ctx->operands[ctx->used-1].logical) return -1;
    return set_f64(rt, frame, a, b, s, t, ctx->operands[--ctx->used].value, out);
}

typedef struct {
    size_t count;
    mt_frame *slots[];
} BranchGroup;

static BranchGroup *group_of(mt_frame *frame) {
    return (BranchGroup *)((char *)frame->children - offsetof(BranchGroup, slots));
}

static void release_children(mt_frame *frame) {
    if (!frame->children) return;
    /* Interior null slots belong to branches already absorbed by the scheduler. */
    mt_frame **slots = frame->children;
    BranchGroup *group = group_of(frame);
    for (size_t i = 0; i < group->count; ++i) {
        if (slots[i]) {
            Branch *branch = (Branch *)slots[i];
            release_children(slots[i]);
            free(branch->rows.cols);
            free(branch->rows.batch);
            free(branch);
        }
    }
    free(group);
    frame->children = NULL;
}

static int32_t fork_push(HOOK_ARGS) {
    UNUSED_ARGS;
    if (a <= 0 || !s || *s != '[' || frame->children) return -1;
    if ((size_t)a > (SIZE_MAX-sizeof(BranchGroup))/sizeof(mt_frame *)) return -4;
    BranchGroup *group = calloc(1, sizeof(*group) + (size_t)a * sizeof(mt_frame *));
    if (!group) return -4;
    group->count = (size_t)a;
    frame->children = group->slots;
    frame->cursor = 0;
    frame->alive = a;
    const char *next = s + 1;
    for (int32_t i = 0; i < a; ++i) {
        char *end;
        long id = strtol(next, &end, 10);
        if (end == next || id <= 0 || id > INT32_MAX ||
            (i+1 == a ? *end != ']' : *end != ',')) return -1;
        Branch *branch = calloc(1, sizeof(*branch));
        if (!branch) return -4;
        branch->frame.function = (int32_t)id;
        frame->children[i] = &branch->frame;
        next = end + 1;
    }
    return 0;
}

static int32_t fork_absorb(HOOK_ARGS) {
    UNUSED_ARGS;
    if (a < 0 || !frame->children || (size_t)a >= group_of(frame)->count || !frame->children[a]) return -1;
    Branch *branch = (Branch *)frame->children[a];
    free(branch->rows.cols);
    free(branch->rows.batch);
    free(branch);
    frame->children[a] = NULL;
    --frame->alive;
    return 0;
}

static int32_t close_group(HOOK_ARGS) {
    UNUSED_ARGS;
    release_children(frame);
    return 0;
}

int32_t mt_run_numeric(void *userdata, mt_budget_fn budget, mt_play_fn play) {
    if (!play) return 4;
    Numeric ctx = {.user = userdata, .play = play, .budget = budget};
    mt_vtable ops = {
        .budget_check = budget_check, .run_enter = run_enter, .depth_enter = depth_enter,
        .depth_leave = depth_leave, .resolve_device = resolve_device, .header_begin = header_begin, .resolve_header = resolve_header,
        .param_begin_row = begin_row, .param_set_f64 = set_f64, .param_inherit = inherit,
        .dispatch_device = dispatch, .capture_apply = ok, .set_error = unsupported, .unwind = close_group,
        .expr_begin = expr_begin, .expr_end = ok, .eval_step = eval_step, .push_f64 = push_f64,
        .push_bool = push_bool, .number_pair = number_pair, .binary_value = binary_value,
        .negate_value = negate_value, .logical_value = logical_value, .drop_value = drop_value,
        .condition = condition, .param_set_value = set_value,
        .fork_push = fork_push, .fork_absorb = fork_absorb, .fork_close = close_group,
    };
    mt_rt rt;
    mt_rt_init(&rt, &ctx, &ops);
    int32_t result = mt_run(&rt);
    free(ctx.rows.cols);
    free(ctx.rows.batch);
    return result;
}
