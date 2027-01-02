/* Standalone C11 host for compiled Matrix actions. HAL receipts are parsed
 * once and shared by captures, call sinks and branch-local bindings. */
#include "mt_json.h"
#include <ctype.h>
#include <limits.h>
#include <math.h>
#include <locale.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MT_GAIN_GRAPH_IMPLEMENTATION
#include "mt_gain_graph.c"

typedef struct Env Env;
typedef struct {
    char *name;
    int lazy, precision, rounded, kind;
    MJ *value;
    Env *resolver;
} Binding;
struct Env {
    Binding *items;
    size_t n, capacity;
    Env *parent;
};
enum { NUMBER, ALIAS, STRUCT, ABSENT };
typedef struct Scope {
    Env saved;
    struct Scope *previous;
} Scope;
typedef struct {
    MJ *device, *param, *value;
    GraphSlot *graph;
    size_t first;
    int reflex, active, echo, device_index, reserved;
    const char *target, *path;
    MJ **keys;
    size_t nkeys;
} Column;
typedef struct State State;
typedef struct Saved {
    size_t refs, size;
    char json[];
} Saved;
typedef struct {
    char sample[160];
    size_t prefix, suffix, key_start, key_size;
    int active, direct;
} ReceiptPattern;
typedef struct {
    const char *name;
    MJ *reserved;
    ReceiptPattern pattern;
} Device;
struct State {
    GraphSession graphs;
    Env env;
    Scope *scopes;
    State *parent;
    size_t branch_count;
    MJ *last, *result, *pending;
    int is_call, pending_reflex, pending_index;
    State *sink;
    Saved *raw_last, *raw_result;
    mt_receipt wire;
    MJReceipt receipt;
    ReceiptPattern *pattern;
    Env args;
    Column *columns;
    size_t ncols, capacity;
    mt_edge_param *params;
    MJ **stack, **keys;
    size_t used, stack_cap, nkeys, keys_cap;
    Env *resolver;
};
typedef struct {
    mt_frame frame;
    State state;
} Child;
typedef struct {
    mt_edge_host *host;
    MJ *schema;
    mt_frame *root;
    State state;
    size_t receipts, bytes, device_count;
    Device *devices;
    int schema_bound;
    ReceiptPattern pattern;
    int depth, reflex_depth, number_depth, steps, status;
} Edge;

static int fail(Edge *e, int code, const char *message) {
    if (!e->status) {
        snprintf(e->host->error, sizeof(e->host->error), "%s", message);
        e->status = code;
    }
    return code;
}
static int check(Edge *e) {
    return e->host->budget && e->host->budget(e->host->userdata) ? fail(e, -3, "Action budget exceeded") : 0;
}
static int reserve(void **ptr, size_t *capacity, size_t need, size_t width) {
    if (need <= *capacity) {
        return 1;
    }
    size_t n = *capacity ? *capacity : 8;
    while (n < need) {
        if (n > SIZE_MAX / 2) {
            return 0;
        }
        n *= 2;
    }
    if (n > SIZE_MAX / width) {
        return 0;
    }
    void *p = realloc(*ptr, n * width);
    if (!p) {
        return 0;
    }
    *ptr = p;
    *capacity = n;
    return 1;
}
static Binding *local(Env *env, const char *name) {
    for (size_t i = 0; i < env->n; i++) {
        if (!strcmp(env->items[i].name, name)) {
            return &env->items[i];
        }
    }
    return NULL;
}
static Binding *lookup(Env *env, const char *name) {
    for (; env; env = env->parent) {
        Binding *v = local(env, name);
        if (v) {
            return v;
        }
    }
    return NULL;
}
static void release_binding(Binding *v) {
    free(v->name);
    mj_drop(v->value);
}
static void clear_env(Env *env) {
    for (size_t i = 0; i < env->n; i++) {
        release_binding(&env->items[i]);
    }
    free(env->items);
    env->items = NULL;
    env->n = env->capacity = 0;
}
static int bind(Env *env, const char *name, Binding value) {
    Binding *v = local(env, name);
    value.name = mj_copy(name, strlen(name));
    if (!value.name) {
        return 0;
    }
    value.value = mj_retain(value.value);
    if (v) {
        release_binding(v);
    } else {
        if (!reserve((void **)&env->items, &env->capacity, env->n + 1, sizeof(*v))) {
            release_binding(&value);
            return 0;
        }
        v = &env->items[env->n++];
    }
    *v = value;
    return 1;
}
static void forget(Env *env, const char *name) {
    Binding *v = local(env, name);
    if (v) {
        release_binding(v);
        *v = env->items[--env->n];
    }
}
static State *state(Edge *e, mt_frame *f) {
    return !e->root || f == e->root ? &e->state : &((Child *)f)->state;
}
static GraphSession *session(State *f) {
    while (f->is_call) {
        f = f->parent;
    }
    return &f->graphs;
}
static int push(State *f, MJ *v) {
    if (!v || !reserve((void **)&f->stack, &f->stack_cap, f->used + 1, sizeof(v))) {
        mj_drop(v);
        return -4;
    }
    f->stack[f->used++] = v;
    return 0;
}
static MJ *pop(State *f) { return f->used ? f->stack[--f->used] : NULL; }
static void clear_keys(MJ **keys, size_t n) {
    for (size_t i = 0; i < n; i++) {
        mj_drop(keys[i]);
    }
    free(keys);
}
static void release_saved(Saved *saved) {
    if (saved && !--saved->refs) {
        free(saved);
    }
}
static void clear_result(State *f) {
    mj_drop(f->result);
    release_saved(f->raw_result);
    f->raw_result = NULL;
    f->pattern = NULL;
    f->result = NULL;
    f->wire = (mt_receipt){0};
}
static void clear_row(State *f) {
    clear_result(f);
    for (size_t i = 0; i < f->ncols; i++) {
        Column *c = &f->columns[i];
        mj_drop(c->value);
        c->value = NULL;
        clear_keys(c->keys, c->nkeys);
        c->keys = NULL;
        c->nkeys = 0;
        c->target = NULL;
        c->echo = 0;
    }
}
static void clear_header(State *f) {
    clear_row(f);
    for (size_t i = 0; i < f->ncols; i++) {
        mj_drop(f->columns[i].device);
        mj_drop(f->columns[i].param);
    }
    f->ncols = 0;
}
static void destroy(Edge *e, mt_frame *frame) {
    State *f = state(e, frame);
    if (frame->child) {
        destroy(e, frame->child);
        free(frame->child);
    }
    for (size_t i = 0; i < f->branch_count; i++) {
        if (frame->children[i]) {
            destroy(e, frame->children[i]);
            free(frame->children[i]);
        }
    }
    free(frame->children);
    frame->children = NULL;
    frame->child = NULL;
    clear_header(f);
    graph_close(&f->graphs);
    free(f->columns);
    free(f->params);
    clear_keys(f->keys, f->nkeys);
    clear_keys(f->stack, f->used);
    clear_env(&f->env);
    clear_env(&f->args);
    while (f->scopes) {
        Scope *p = f->scopes;
        f->scopes = p->previous;
        clear_env(&p->saved);
        free(p);
    }
    mj_drop(f->last);
    release_saved(f->raw_last);
    mj_drop(f->pending);
}
static mt_frame *child(State *parent, int id, int is_call) {
    Child *c = calloc(1, sizeof(*c));
    if (c) {
        c->frame.function = id;
        c->state.parent = parent;
        c->state.env.parent = &parent->env;
        c->state.is_call = is_call;
        c->state.sink = parent->sink;
    }
    return (mt_frame *)c;
}
static MJ *path_get(MJ *v, const char *path) {
    if (!path || !*path) {
        return v;
    }
    for (;;) {
        const char *p = strchr(path, '.');
        size_t n = p ? (size_t)(p - path) : strlen(path);
        if (!n || !(v = mj_field(v, path, n))) {
            return NULL;
        }
        if (!p) {
            return v;
        }
        path = p + 1;
    }
}
static mt_edge_value view(const MJ *v) {
    mt_edge_value result = {.tag = v->tag, .number = v->num};
    if (v->tag == MT_EDGE_TEXT) {
        result.text = v->str;
        result.size = v->n;
    }
    return result;
}
int32_t mt_receipt_get(mt_receipt *r, const char *path, mt_edge_value *out) {
    if (!r || !out) {
        return 1;
    }
    if (!r->parsed && r->fields) {
        r->parsed = mj_fields_dom(r->fields, r->count);
    }
    if (!r->parsed && r->json) {
        r->parsed = mj_parse(r->json, r->size, 32);
    }
    MJ *v = path_get(r->parsed, path);
    if (!v) {
        return 1;
    }
    *out = view(v);
    if (v->tag == MT_EDGE_ARRAY || v->tag == MT_EDGE_OBJECT) {
        free(r->scratch);
        r->scratch = mj_dump(v, 0, &out->size);
        if (!r->scratch) {
            return 1;
        }
        out->text = r->scratch;
    }
    return 0;
}
void mt_receipt_clear(mt_receipt *r) {
    if (r) {
        mj_drop(r->parsed);
        free(r->scratch);
        r->parsed = NULL;
        r->scratch = NULL;
    }
}

static MJ *render(MJ *v, int precision) {
    if (!v) {
        return NULL;
    }
    if (v->tag == MT_EDGE_TEXT) {
        return mj_retain(v);
    }
    if (v->tag == MT_EDGE_NUM) {
        char text[400];
        int n = precision < 0 ? snprintf(text, sizeof(text), "%.15g", v->num)
                              : snprintf(text, sizeof(text), "%.*f", precision, v->num);
        if (n < 0 || (size_t)n >= sizeof(text)) {
            return NULL;
        }
        const char *separator = localeconv()->decimal_point;
        char *dot = strcmp(separator, ".") ? strstr(text, separator) : NULL;
        if (dot) {
            size_t width = strlen(separator);
            memmove(dot + 1, dot + width, strlen(dot + width) + 1);
            *dot = '.';
            n -= (int)width - 1;
        }
        if (precision >= 0 && text[0] == '-' && strspn(text + 1, ".0") == strlen(text + 1)) {
            return mj_text(text + 1, (size_t)n - 1);
        }
        return mj_text(text, (size_t)n);
    }
    size_t n = 0;
    char *s = mj_dump(v, 0, &n);
    MJ *text = s ? mj_text(s, n) : NULL;
    free(s);
    return text;
}
static double rounded(double x, int places) {
    if (places < 0 || x == 0) {
        return x;
    }
    char digits[20], decimal[64];
    int exp = 0;
    int n = mj_digits(fabs(x), digits, &exp), cut = exp + 1 + places;
    /* Decimal.quantize rejects a coefficient longer than the Python default
     * decimal context (28 digits). Preserve Number's binary64 fallback at
     * that boundary, including the one-ulp change possible after rescaling. */
    if (cut > 28) {
        double scale = pow(10.0, places);
        double scaled = x * scale;
        if (!isfinite(scaled)) {
            return x;
        }
        return copysign(floor(fabs(scaled) + 0.5), x) / scale;
    }
    if (cut >= n || n < 1) {
        return x;
    }
    if (cut < 0) {
        return copysign(0.0, x);
    }
    int carry = digits[cut] >= '5';
    digits[cut] = '\0';
    for (int i = cut - 1; i >= 0 && carry; i--) {
        carry = digits[i] == '9';
        digits[i] = carry ? '0' : (char)(digits[i] + 1);
    }
    snprintf(decimal, sizeof(decimal), "%s%s%se-%d", signbit(x) ? "-" : "", carry ? "1" : "",
             cut ? digits : (carry ? "" : "0"), places);
    return strtod(decimal, NULL);
}
static MJ *read_value(Edge *e, mt_rt *rt, mt_frame *frame, Binding *var) {
    State *f = state(e, frame);
    if (!var) {
        fail(e, -1, "Unresolved expression variable");
        return NULL;
    }
    if (var->kind != NUMBER) {
        if (f->resolver && var->kind == ALIAS) {
            fail(e, -1, "Vars dependency must be numeric or Struct");
            return NULL;
        }
        return mj_retain(var->value);
    }
    double x;
    if (e->number_depth >= 32) {
        fail(e, -1, "Numeric dependency depth exceeded");
        return NULL;
    }
    if (var->lazy >= 0) {
        size_t base = f->used;
        Env *saved = f->resolver;
        f->resolver = var->resolver;
        /* A Reflex session temporarily overlays its own registry. A fork
         * changes registry identity, retaining the original lazy resolver. */
        for (State *p = f; p; p = p->is_call ? p->parent : NULL) {
            if (&p->env == var->resolver) {
                f->resolver = &f->env;
                break;
            }
        }
        e->number_depth++;
        int code = mt_eval_vars(rt, frame, var->lazy);
        e->number_depth--;
        f->resolver = saved;
        MJ *num = f->used > base ? pop(f) : NULL;
        while (f->used > base) {
            mj_drop(pop(f));
        }
        if (code || !num || num->tag != MT_EDGE_NUM) {
            mj_drop(num);
            fail(e, e->status ? e->status : -1, "Invalid lazy numeric expression");
            return NULL;
        }
        x = num->num;
        mj_drop(num);
    } else {
        x = var->value->num;
    }
    return mj_num(rounded(x, var->rounded));
}
static int device_order(const void *left, const void *right) {
    return strcmp(((const Device *)left)->name, ((const Device *)right)->name);
}
static int index_devices(Edge *e) {
    MJ *items = mj_get(e->schema, "devices");
    e->schema_bound = items->tag != MT_EDGE_NULL;
    if (!items->n) {
        return 1;
    }
    e->devices = calloc(items->n, sizeof(*e->devices));
    if (!e->devices) {
        return 0;
    }
    e->device_count = items->n;
    for (size_t i = 0; i < items->n; ++i) {
        e->devices[i].name = mj_at(items->values[i], 0)->str;
        e->devices[i].reserved = mj_at(items->values[i], 1);
    }
    qsort(e->devices, items->n, sizeof(*e->devices), device_order);
    return 1;
}
static int device_index(Edge *e, const char *name) {
    if (!e->device_count) {
        return -1;
    }
    Device key = {.name = name};
    Device *d = bsearch(&key, e->devices, e->device_count, sizeof(key), device_order);
    return d ? (int)(d - e->devices) : -1;
}
static int is_reserved(Edge *e, int idx, MJ *param) {
    if (idx < 0) {
        return 0;
    }
    MJ *names = e->devices[idx].reserved;
    for (size_t i = 0; i < names->n; ++i) {
        if (param->n == names->values[i]->n && !memcmp(param->str, names->values[i]->str, param->n)) {
            return 1;
        }
    }
    return 0;
}
static int protected(Edge *e, const char *name) {
    if (graph_lookup(&e->state.graphs, name)) {
        return 1;
    }
    MJ *list = mj_get(e->schema, "protected");
    for (size_t i = 0; i < list->n; i++) {
        if (mj_equal_text(list->values[i], name)) {
            return 1;
        }
    }
    return 0;
}
static int function_id(Edge *e, const char *name) {
    MJ *list = mj_get(e->schema, "reflexes");
    for (size_t i = 0; i < list->n; i++) {
        if (mj_equal_text(mj_at(list->values[i], 0), name)) {
            return (int)mj_at(list->values[i], 1)->num;
        }
    }
    return -1;
}
static Binding literal(MJ *v, int kind) {
    return (Binding){.kind = kind, .value = v, .lazy = -1, .precision = -1, .rounded = -1};
}
static int boolean_literal(const char *name) {
    return !strcmp(name, "true") || !strcmp(name, "false");
}
static int records(Edge *e, State *f, MJ *rows, Scope *snapshot, int prepare, int budget) {
    if (!rows) {
        return 0;
    }
    for (size_t i = 0; i < rows->n; i++) {
        MJ *r = rows->values[i], *key = mj_at(r, 0), *kind = mj_at(r, 1), *value = mj_at(r, 2);
        if (!key || !kind || !value || key->tag != MT_EDGE_TEXT || boolean_literal(key->str)) {
            return fail(e, -1, "Malformed edge declaration");
        }
        int isstruct = mj_equal_text(kind, "struct");
        if (budget && (!prepare || !isstruct) && check(e)) {
            return -3;
        }
        if (rows != mj_get(e->schema, "base") && protected(e, key->str)) {
            return fail(e, -1, "Declaration shadows a device");
        }
        if (snapshot) {
            Binding *old = local(&f->env, key->str);
            if (!bind(&snapshot->saved, key->str, old ? *old : literal(NULL, ABSENT))) {
                return -4;
            }
        }
        if (prepare) {
            continue;
        }
        Binding v = literal(value, mj_equal_text(kind, "text") ? ALIAS : isstruct ? STRUCT : NUMBER);
        v.resolver = &f->env;
        if (mj_equal_text(kind, "lazy")) {
            v.lazy = (int)value->num;
        }
        MJ *p = mj_at(r, 3), *d = mj_at(r, 4);
        if (p && p->tag == MT_EDGE_NUM) {
            v.precision = (int)p->num;
        }
        if (d && d->tag == MT_EDGE_NUM) {
            v.rounded = (int)d->num;
        }
        if (rows == mj_get(e->schema, "overrides")) {
            Binding *old = lookup(&f->env, key->str);
            if (old && old->kind == STRUCT) {
                return fail(e, -1, "Cannot override a Struct");
            }
            if (old && old->kind == NUMBER && v.kind == NUMBER) {
                v.precision = old->precision;
                v.rounded = old->rounded;
            }
        }
        if (isstruct && !(v.value = mj_parse(value->str, value->n, 32))) {
            return fail(e, -1, "Invalid Struct value");
        }
        int ok = bind(&f->env, key->str, v);
        if (isstruct) {
            mj_drop(v.value);
        }
        if (!ok) {
            return -4;
        }
    }
    return 0;
}
static MJ *decl(Edge *e, int id) {
    char key[32];
    snprintf(key, sizeof(key), "%d", id);
    return mj_get(mj_get(e->schema, "declarations"), key);
}
static int install_list(Edge *e, State *f, const char *s, Scope *scope, int prepare, int budget) {
    MJ *ids = mj_parse(s, strlen(s), 4);
    if (!ids) {
        return -4;
    }
    int status = 0;
    for (size_t i = 0; i < ids->n && !status; i++) {
        if (prepare && budget) {
            status = check(e);
        }
        if (!status) {
            status = records(e, f, decl(e, (int)ids->values[i]->num), scope, prepare, budget);
        }
    }
    mj_drop(ids);
    return status;
}

static int identifier(const char *s, int allow_hyphen);

#define ARGS                                                                                                 \
    mt_rt *rt, mt_frame *frame, int32_t a, int32_t b, const char *s, const char *t, double x, double *out
#define CTX                                                                                                  \
    Edge *e = rt->userdata;                                                                                  \
    State *f = state(e, frame);                                                                              \
    (void)e;                                                                                                 \
    (void)f;                                                                                                 \
    (void)a;                                                                                                 \
    (void)b;                                                                                                 \
    (void)s;                                                                                                 \
    (void)t;                                                                                                 \
    (void)x;                                                                                                 \
    (void)out
static int32_t noop(ARGS) {
    CTX;
    return 0;
}
static int32_t budget_check(ARGS) {
    CTX;
    return a > 0 && f->columns[a - 1].first != (size_t)a - 1 ? 0 : check(e);
}
static int32_t run_enter(ARGS) {
    CTX;
    e->root = frame;
    int status = records(e, f, mj_get(e->schema, "base"), NULL, 0, 0);
    MJ *roots = mj_get(e->schema, "roots");
    for (size_t i = 0; i < roots->n && !status; i++) {
        status = check(e);
        if (!status) {
            status = records(e, f, decl(e, (int)roots->values[i]->num), NULL, 1, 1);
        }
    }
    if (!status) {
        status = install_list(e, f, s, NULL, 0, 1);
    }
    if (!status) {
        status = records(e, f, mj_get(e->schema, "overrides"), NULL, 0, 0);
    }
    for (size_t i = 0; i < e->host->binding_count && !status; i++) {
        const mt_edge_param *p = &e->host->bindings[i];
        if (!p->name || !identifier(p->name, 1) || boolean_literal(p->name) || protected(e, p->name)) {
            return fail(e, -1, "Invalid runtime binding");
        }
        MJ *v = NULL;
        if (p->value.tag == MT_EDGE_NUM) {
            v = mj_num(p->value.number);
        } else if (p->value.tag == MT_EDGE_TEXT && p->value.text && p->value.size <= MJ_LIMIT &&
                   mj_valid_utf8(p->value.text, p->value.size)) {
            v = mj_text(p->value.text, p->value.size);
        }
        if (!v) {
            return fail(e, -1, "Runtime binding must be finite number or text");
        }
        Binding *old = lookup(&f->env, p->name), var = literal(v, v->tag == MT_EDGE_NUM ? NUMBER : ALIAS);
        if (old && old->kind == STRUCT) {
            mj_drop(v);
            return fail(e, -1, "Cannot override a Struct");
        }
        if (old && old->kind == NUMBER && var.kind == NUMBER) {
            var.precision = old->precision;
            var.rounded = old->rounded;
        }
        status = bind(&f->env, p->name, var) ? 0 : -4;
        mj_drop(v);
    }
    return status;
}
static int32_t depth_enter(ARGS) {
    CTX;
    return e->depth++ > 32 ? fail(e, -1, "Execution depth exceeded") : 0;
}
static int32_t depth_leave(ARGS) {
    CTX;
    e->depth--;
    return 0;
}
static int32_t scope_push(ARGS) {
    CTX;
    Scope *p = calloc(1, sizeof(*p));
    if (!p) {
        return -4;
    }
    p->previous = f->scopes;
    f->scopes = p;
    return install_list(e, f, t, p, 1, 1);
}
static int32_t scope_pop(ARGS) {
    CTX;
    Scope *p = f->scopes;
    if (!p) {
        return -1;
    }
    for (size_t i = 0; i < p->saved.n; i++) {
        Binding *v = &p->saved.items[i];
        if (v->kind == ABSENT) {
            forget(&f->env, v->name);
        } else if (!bind(&f->env, v->name, *v)) {
            return -4;
        }
    }
    f->scopes = p->previous;
    clear_env(&p->saved);
    free(p);
    return 0;
}
static int32_t session_push(ARGS) {
    CTX;
    if (e->reflex_depth++ >= 32) {
        return fail(e, -1, "Reflex depth exceeded");
    }
    for (size_t i = 0; i < f->args.n; i++) {
        if (check(e)) {
            return -3;
        }
        if (boolean_literal(f->args.items[i].name)) {
            return fail(e, -1, "Reflex argument is a reserved boolean literal");
        }
        if (protected(e, f->args.items[i].name)) {
            return fail(e, -1, "Reflex argument shadows a device");
        }
    }
    char id[32];
    snprintf(id, sizeof(id), "%d", a);
    MJ *bodies = mj_get(e->schema, "bodies"), *body = mj_get(bodies, id);
    if (!body) {
        return install_list(e, f, s, NULL, 1, 1);
    }
    for (size_t i = 0; i < body->n; i++) {
        if (check(e)) {
            return -3;
        }
        int code = records(e, f, decl(e, (int)body->values[i]->num), NULL, 1, 1);
        if (code) {
            return code;
        }
    }
    return 0;
}
static int32_t declare(ARGS) {
    CTX;
    return records(e, f, decl(e, a), NULL, 0, 1);
}
static int32_t reflex_bind(ARGS) {
    CTX;
    for (size_t i = 0; i < f->args.n; i++) {
        if (!bind(&f->env, f->args.items[i].name, f->args.items[i])) {
            return -4;
        }
    }
    return 0;
}
static int32_t session_pop(ARGS) {
    CTX;
    e->reflex_depth--;
    return 0;
}
static int32_t expr_begin(ARGS) {
    CTX;
    while (f->used) {
        mj_drop(pop(f));
    }
    rt->eval_steps = e->steps = rt->eval_limit;
    return a ? 0 : check(e);
}
static int32_t expr_end(ARGS) {
    CTX;
    rt->eval_steps = e->steps = -1;
    return 0;
}
static int32_t eval_step(ARGS) {
    CTX;
    for (int i = 0; i < (a ? a : 1) && e->steps >= 0; i++) {
        if (!e->steps--) {
            return fail(e, -1, "Expression evaluation exceeded step budget");
        }
        if (check(e)) {
            return -3;
        }
    }
    return 0;
}
static int32_t push_f64(ARGS) {
    CTX;
    return push(f, mj_num(x));
}
static int32_t push_bool(ARGS) {
    CTX;
    return push(f, mj_bool(a));
}
static int32_t push_text(ARGS) {
    CTX;
    return push(f, mj_text(s, (size_t)a));
}
static int32_t var_read(ARGS) {
    CTX;
    MJ *v = read_value(e, rt, frame, lookup(f->resolver ? f->resolver : &f->env, s));
    return v ? push(f, v) : e->status;
}
static int32_t select_field(ARGS) {
    CTX;
    MJ *base = pop(f), *v = mj_retain(mj_field(base, s, mt_string_size(s)));
    mj_drop(base);
    return v ? push(f, v) : fail(e, -1, "Object field missing");
}
static int index_value(MJ *v) {
    return v && v->tag == MT_EDGE_NUM && v->num >= 0 && v->num <= INT_MAX && trunc(v->num) == v->num;
}
static int32_t select_index(ARGS) {
    CTX;
    MJ *key = pop(f), *base = pop(f), *v = index_value(key) ? mj_retain(mj_at(base, (size_t)key->num)) : NULL;
    mj_drop(base);
    mj_drop(key);
    return v ? push(f, v) : fail(e, -1, "Invalid array index");
}
static int32_t number_pair(ARGS) {
    CTX;
    if (f->used < 2) {
        return -1;
    }
    MJ *l = f->stack[f->used - 2], *r = f->stack[f->used - 1];
    if (l->tag != MT_EDGE_NUM || r->tag != MT_EDGE_NUM) {
        return 0;
    }
    out[0] = l->num;
    out[1] = r->num;
    mj_drop(pop(f));
    mj_drop(pop(f));
    return 1;
}
static int32_t binary_value(ARGS) {
    CTX;
    MJ *r = pop(f), *l = pop(f), *v = NULL;
    if (!r || !l) {
        mj_drop(r);
        mj_drop(l);
        return -1;
    }
    if ((!strcmp(s, "==") || !strcmp(s, "!=")) && l->tag == r->tag &&
        (l->tag == MT_EDGE_TEXT || l->tag == MT_EDGE_BOOL)) {
        int same = l->tag == MT_EDGE_BOOL ? l->num == r->num : l->n == r->n && !memcmp(l->str, r->str, l->n);
        v = mj_bool(!strcmp(s, "==") ? same : !same);
    } else if (!strcmp(s, "+") && (l->tag == MT_EDGE_TEXT || r->tag == MT_EDGE_TEXT) &&
               (l->tag == MT_EDGE_TEXT || l->tag == MT_EDGE_NUM || l->tag == MT_EDGE_BOOL) &&
               (r->tag == MT_EDGE_TEXT || r->tag == MT_EDGE_NUM || r->tag == MT_EDGE_BOOL)) {
        MJ *one = render(l, -1), *two = render(r, -1);
        if (one && two && two->n <= MJ_LIMIT && one->n <= MJ_LIMIT - two->n) {
            size_t n = one->n + two->n;
            char *both = malloc(n + 1);
            if (both) {
                memcpy(both, one->str, one->n);
                memcpy(both + one->n, two->str, two->n);
                v = mj_text(both, n);
                free(both);
            }
        }
        mj_drop(one);
        mj_drop(two);
    }
    mj_drop(l);
    mj_drop(r);
    return v ? push(f, v) : fail(e, -1, "Invalid binary operands");
}
static int32_t negate_value(ARGS) {
    CTX;
    MJ *v = pop(f), *r = v && v->tag == MT_EDGE_NUM ? mj_num(a ? v->num : -v->num) : NULL;
    mj_drop(v);
    return r ? push(f, r) : fail(e, -1, "Invalid numeric operand");
}
static int32_t logical_value(ARGS) {
    CTX;
    MJ *v = f->used ? f->stack[f->used - 1] : NULL;
    if (!v || v->tag != MT_EDGE_BOOL) {
        return fail(e, -1, "Logical operand required");
    }
    int truth = (int)v->num;
    if (a) {
        mj_drop(pop(f));
        if (push(f, mj_bool(!truth))) {
            return -4;
        }
    }
    return truth;
}
static int32_t drop_value(ARGS) {
    CTX;
    mj_drop(pop(f));
    return 0;
}
static int32_t condition(ARGS) {
    CTX;
    MJ *v = pop(f);
    int result = v && v->tag == MT_EDGE_BOOL ? (int)v->num : fail(e, -1, "Logical condition required");
    mj_drop(v);
    return result;
}

static int32_t header_begin(ARGS) {
    CTX;
    clear_header(f);
    return 0;
}
static MJ *pop_name(State *f) {
    MJ *v = pop(f), *name = v && (v->tag == MT_EDGE_TEXT || v->tag == MT_EDGE_NUM) ? render(v, -1) : NULL;
    mj_drop(v);
    return name;
}
static int32_t resolve_device(ARGS) {
    CTX;
    mj_drop(f->pending);
    f->pending = b < 0 ? pop_name(f) : mj_text(s, mt_string_size(s));
    if (!f->pending || strlen(f->pending->str) != f->pending->n) {
        return fail(e, -1, "Invalid device name");
    }
    if (lookup(&f->env, f->pending->str)) {
        return fail(e, -1, "Action device resolves to a scalar");
    }
    f->pending_index = device_index(e, f->pending->str);
    f->pending_reflex = f->pending_index >= 0 ? -1 : function_id(e, f->pending->str);
    return 0;
}
static int identifier(const char *s, int allow_hyphen) {
    if (!*s) {
        return 0;
    }
    for (size_t i = 0; s[i]; ++i) {
        char c = s[i];
        int suffix = i && ((c >= '0' && c <= '9') || (allow_hyphen && c == '-'));
        if (!(c == '_' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || suffix)) {
            return 0;
        }
    }
    return 1;
}
static int32_t resolve_header(ARGS) {
    CTX;
    MJ *param = NULL;
    GraphSlot *graph = graph_lookup(session(f), f->pending->str);
    if (b >> 1) {
        Binding *var = f->pending_reflex < 0 && !graph ? lookup(&f->env, t) : NULL;
        if (var) {
            MJ *v = read_value(e, rt, frame, var);
            param = render(v, var->kind == NUMBER ? var->precision : -1);
            mj_drop(v);
        } else {
            param = mj_text(t, mt_string_size(t));
        }
    } else {
        param = pop_name(f);
    }
    if (!param ||
        ((f->pending_reflex >= 0 || graph) && (strlen(param->str) != param->n || !identifier(param->str, 0)))) {
        mj_drop(param);
        return fail(e, -1, "Invalid parameter name");
    }
    if (!reserve((void **)&f->columns, &f->capacity, f->ncols + 1, sizeof(Column))) {
        mj_drop(param);
        return -4;
    }
    mt_edge_param *params = realloc(f->params, f->capacity * sizeof(*params));
    if (!params) {
        mj_drop(param);
        return -4;
    }
    f->params = params;
    size_t first = f->ncols;
    for (size_t i = 0; i < f->ncols; i++) {
        if (mj_equal_text(f->columns[i].device, f->pending->str)) {
            if (f->columns[i].param->n == param->n &&
                !memcmp(f->columns[i].param->str, param->str, param->n)) {
                mj_drop(param);
                return fail(e, -1, "Duplicate resolved action column");
            }
            first = f->columns[i].first;
        }
    }
    f->columns[f->ncols++] = (Column){.device = mj_retain(f->pending),
                                      .param = param,
                                      .graph = graph,
                                      .first = first,
                                      .device_index = f->pending_index,
                                      .reserved = is_reserved(e, f->pending_index, param),
                                      .reflex = f->pending_reflex,
                                      .active = b & 1};
    f->columns[first].active |= b & 1;
    return 0;
}
static int32_t param_begin_row(ARGS) {
    CTX;
    clear_row(f);
    return 0;
}
static int32_t param_set_f64(ARGS) {
    CTX;
    f->columns[a].value = mj_num(x);
    return f->columns[a].value ? 0 : -4;
}
static Binding *direct_name(State *f, const char *s) {
    if (!s) {
        return NULL;
    }
    while (isspace((unsigned char)*s)) {
        s++;
    }
    size_t n = strlen(s);
    while (n && isspace((unsigned char)s[n - 1])) {
        n--;
    }
    for (Env *env = &f->env; env; env = env->parent) {
        for (size_t i = 0; i < env->n; i++) {
            if (strlen(env->items[i].name) == n && !memcmp(env->items[i].name, s, n)) {
                return &env->items[i];
            }
        }
    }
    return NULL;
}
static int32_t param_set_value(ARGS) {
    CTX;
    Column *c = &f->columns[a];
    MJ *v = pop(f);
    if (!v || v->tag == MT_EDGE_BOOL || v->tag == MT_EDGE_NULL) {
        mj_drop(v);
        return fail(e, -1, "Invalid action cell value");
    }
    if (c->graph) {
        c->value = v;
    } else if (v->tag == MT_EDGE_OBJECT || v->tag == MT_EDGE_ARRAY) {
        if (c->reflex >= 0) {
            mj_drop(v);
            return fail(e, -1, "Reflex arguments must be scalar");
        }
        c->value = render(v, -1);
        mj_drop(v);
    } else {
        Binding *var = v->tag == MT_EDGE_NUM && c->reflex < 0 ? direct_name(f, s) : NULL;
        if (var && var->kind == NUMBER && var->precision >= 0) {
            c->value = render(v, var->precision);
            mj_drop(v);
        } else {
            c->value = v;
        }
    }
    return c->value ? 0 : -4;
}
static int32_t param_inherit(ARGS) {
    CTX;
    Column *c = &f->columns[a];
    if (!f->columns[c->first].active) {
        c->value = mj_num(0);
        if (!c->value) {
            return -4;
        }
    }
    return 0;
}
static int32_t capture_key(ARGS) {
    CTX;
    MJ *key = a ? pop(f) : mj_text(s, mt_string_size(s));
    if (!key || (a && !index_value(key))) {
        mj_drop(key);
        return fail(e, -1, "Invalid capture index");
    }
    if (!reserve((void **)&f->keys, &f->keys_cap, f->nkeys + 1, sizeof(key))) {
        mj_drop(key);
        return -4;
    }
    f->keys[f->nkeys++] = key;
    return 0;
}
static int32_t capture_freeze(ARGS) {
    CTX;
    Column *c = &f->columns[a];
    c->target = s;
    c->path = t;
    c->keys = f->keys;
    c->nkeys = f->nkeys;
    f->keys = NULL;
    f->nkeys = f->keys_cap = 0;
    return 0;
}
static int32_t mark_echo(ARGS) {
    CTX;
    f->columns[f->columns[a].first].echo = 1;
    return 0;
}
/* Reuse the validated envelope when the only changed token is a short
 * JSON integer. Object keys, structure, escapes, status and UTF-8 outside
 * that token must match exactly. No driver memory survives this call. */
static void pattern_key(ReceiptPattern *p) {
    /* Find the key of a direct numeric member in a validated envelope.
     * Quoted punctuation and escaped keys cannot create a field match. */
    int depth = 0;
    p->direct = 0;
    for (size_t i = 0; i < p->prefix;) {
        char c = p->sample[i++];
        if (c == '{' || c == '[') {
            ++depth;
            continue;
        }
        if (c == '}' || c == ']') {
            --depth;
            continue;
        }
        if (c != '"') {
            continue;
        }
        size_t start = i;
        int escaped = 0;
        while (i < p->prefix && p->sample[i] != '"') {
            if (p->sample[i++] == '\\') {
                ++i;
                escaped = 1;
            }
        }
        size_t end = i++;
        if (!escaped && depth == 1 && i + 1 == p->prefix && p->sample[i] == ':') {
            p->direct = 1;
            p->key_start = start;
            p->key_size = end - start;
        }
    }
}
static int scan_wire(ReceiptPattern *p, const char *json, size_t n, MJReceipt *r) {
    if (!json || n > MJ_LIMIT) {
        return 0;
    }
    size_t fixed = p->prefix + p->suffix;
    if (p->active && n > fixed && n - fixed <= 16 && !memcmp(json, p->sample, p->prefix) &&
        !memcmp(json + n - p->suffix, p->sample + p->prefix, p->suffix)) {
        size_t i = p->prefix, end = n - p->suffix;
        if (json[i] == '-') {
            ++i;
        }
        if (i < end && (json[i] != '0' || (end - i == 1 && i == p->prefix))) {
            while (i < end && json[i] >= '0' && json[i] <= '9') {
                ++i;
            }
            if (i == end) {
                *r = (MJReceipt){
                    .bytes = n, .number_start = p->prefix, .number_end = end, .canonical = 1, .result_ok = 1};
                return 1;
            }
        }
    }
    p->active = 0;
    if (!mj_scan_receipt(json, n, r, NULL, 0)) {
        return 0;
    }
    if (r->canonical && r->result_ok && r->number_end && n <= sizeof(p->sample)) {
        p->prefix = r->number_start;
        p->suffix = n - r->number_end;
        memcpy(p->sample, json, p->prefix);
        memcpy(p->sample + p->prefix, json + r->number_end, p->suffix);
        pattern_key(p);
        p->active = 1;
    }
    return 1;
}
static int hardware(Edge *e, State *f, Column *c, size_t count, int captures) {
    if (c->device_index < 0 && e->schema_bound) {
        return fail(e, -1, "Undefined hardware device");
    }
    mt_receipt r = {0};
    if (e->host->play(e->host->userdata, c->device->str, count, f->params, &r)) {
        mt_receipt_clear(&r);
        return fail(e, -2, "Hardware callback failed");
    }
    if (r.fields && r.json) {
        mt_receipt_clear(&r);
        return fail(e, -1, "Expected one hardware receipt encoding");
    }
    if (r.fields && !mj_field_receipt(r.fields, r.count, &f->receipt, NULL, 0)) {
        mt_receipt_clear(&r);
        return fail(e, -1, "Invalid typed receipt");
    }
    if (r.fields && captures && !r.parsed) {
        r.parsed = mj_fields_dom(r.fields, r.count);
    }
    if (r.parsed) {
        MJ *v = r.parsed;
        if (v->tag != MT_EDGE_OBJECT || !v->n) {
            mt_receipt_clear(&r);
            return fail(e, -1, "Invalid hardware receipt");
        }
        MJ *status = mj_get(v, "result");
        if (status && !mj_success_status(status)) {
            mt_receipt_clear(&r);
            return fail(e, -1, "Hardware returned failure receipt");
        }
        f->result = v;
        if (!r.fields) {
            r.json = NULL;
        }
    } else if (!r.fields) {
        ReceiptPattern *p = c->device_index >= 0 ? &e->devices[c->device_index].pattern : &e->pattern;
        if (!scan_wire(p, r.json, r.size, &f->receipt)) {
            mt_receipt_clear(&r);
            return fail(e, -1, "Invalid hardware receipt");
        }
        if (p->active) {
            f->pattern = p;
        }
    }
    if (!r.parsed && !f->receipt.result_ok) {
        return fail(e, -1, "Hardware returned failure receipt");
    }
    free(r.scratch);
    f->wire = (mt_receipt){.json = r.json, .size = r.size, .fields = r.fields, .count = r.count};
    return 0;
}
static int32_t dispatch_device(ARGS) {
    CTX;
    Column *c = &f->columns[a];
    clear_result(f);
    if (c->first != (size_t)a) {
        return 0;
    }
    if (!c->graph && c->reflex < 0 && e->schema_bound && c->device_index < 0) {
        return fail(e, -1, "Undefined hardware device");
    }
    size_t count = 0;
    int has_target = 0;
    for (size_t i = c->first; i < f->ncols; i++) {
        if (f->columns[i].first == c->first) {
            Column *col = &f->columns[i];
            has_target |= col->target != NULL;
            if (col->value) {
                if (col->reserved) {
                    return fail(e, -1, "Reserved hardware parameter");
                }
                f->params[count++] = (mt_edge_param){col->param->str, view(col->value), col->param->n};
            }
        }
    }
    if (!count && !has_target && !c->echo) {
        return 0;
    }
    if (c->graph) {
        /* Input DOMs are borrowed until the next row. The largest controller
         * currently has ten parameters, independent of the capture count. */
        MJ *keys[10], *values[10];
        MJ args = {.tag = MT_EDGE_OBJECT, .keys = keys, .values = values};
        for (size_t i = c->first; i < f->ncols; i++) {
            Column *col = &f->columns[i];
            if (col->first == c->first && col->value) {
                if (args.n >= sizeof(keys) / sizeof(*keys)) {
                    return fail(e, -1, "Invalid graph parameters");
                }
                keys[args.n] = col->param;
                values[args.n++] = col->value;
            }
        }
        int status = graph_run(session(f), c->graph, &args, &f->result, e->host);
        if (status == -3) {
            return fail(e, -3, "Action budget exceeded");
        }
        return status ? fail(e, status, "Graph returned failure receipt") : 0;
    }
    if (c->reflex < 0) {
        return hardware(e, f, c, count, has_target);
    }
    frame->child = child(f, c->reflex, 1);
    if (!frame->child) {
        return -4;
    }
    State *sub = state(e, frame->child);
    if (has_target || c->echo) {
        sub->sink = sub;
    }
    for (size_t i = c->first; i < f->ncols; i++) {
        Column *col = &f->columns[i];
        if (col->first == c->first && col->value &&
            !bind(&sub->args, col->param->str,
                  literal(col->value, col->value->tag == MT_EDGE_NUM ? NUMBER : ALIAS))) {
            return -4;
        }
    }
    return 0;
}
static int32_t reflex_return(ARGS) {
    CTX;
    State *sub = state(e, frame->child);
    if (sub->last) {
        f->result = mj_retain(sub->last);
    } else if (sub->raw_last) {
        f->raw_result = sub->raw_last;
        sub->raw_last = NULL;
        f->wire = (mt_receipt){.json = f->raw_result->json, .size = f->raw_result->size};
        f->receipt = (MJReceipt){.bytes = f->wire.size, .canonical = 1, .result_ok = 1};
    } else {
        static const char empty[] = "{\"result\":\"OK\"}";
        f->wire = (mt_receipt){.json = empty, .size = sizeof(empty) - 1};
        f->receipt = (MJReceipt){.bytes = sizeof(empty) - 1, .canonical = 1, .result_ok = 1};
    }
    destroy(e, frame->child);
    free(frame->child);
    frame->child = NULL;
    return 0;
}
static int apply(Edge *e, State *f, Column *c) {
    MJ direct = {.tag = MT_EDGE_NUM};
    MJ *v = NULL;
    ReceiptPattern *p = f->pattern;
    Binding *target = lookup(&f->env, c->target);
    if (p && p->direct && p->key_size == strlen(c->path) &&
        !memcmp(p->sample + p->key_start, c->path, p->key_size) && !strchr(c->path, '.') &&
        (!target || target->kind == NUMBER) && f->receipt.number_end - f->receipt.number_start <= 16) {
        const char *token = f->wire.json + f->receipt.number_start;
        size_t i = *token == '-', n = f->receipt.number_end - f->receipt.number_start;
        uint64_t value = 0;
        for (; i < n; ++i) {
            value = value * 10 + (unsigned)(token[i] - '0');
        }
        direct.num = *token == '-' ? -(double)value : (double)value;
        v = &direct;
    } else {
        if (!f->result) {
            f->result = mj_parse(f->wire.json, f->wire.size, 32);
        }
        v = path_get(f->result, c->path);
    }
    if (!v) {
        return fail(e, -1, "Receipt capture field absent");
    }
    Binding *old = target, var = old ? *old : literal(NULL, ABSENT);
    if (protected(e, c->target)) {
        return fail(e, -1, "Capture shadows a device");
    }
    if (c->nkeys && var.kind != STRUCT) {
        return fail(e, -1, "Capture member requires Struct");
    }
    if (var.kind == STRUCT) {
        var.value = mj_replace(old->value, c->keys, c->nkeys, v);
        size_t n = 0;
        char *encoded = var.value ? mj_dump(var.value, 1, &n) : NULL;
        if (!encoded) {
            mj_drop(var.value);
            return fail(e, -1, "Invalid Struct update");
        }
        free(encoded);
    } else if (var.kind == NUMBER || (var.kind == ABSENT && v->tag == MT_EDGE_NUM)) {
        if (v->tag != MT_EDGE_NUM) {
            return fail(e, -1, "Vars capture requires number");
        }
        var.kind = NUMBER;
        var.lazy = -1;
        var.value = mj_num(v->num);
        var.resolver = NULL;
    } else {
        if (v->tag == MT_EDGE_NULL || (var.kind == ABSENT && v->tag == MT_EDGE_BOOL)) {
            return fail(e, -1, "Invalid capture type");
        }
        var.kind = ALIAS;
        var.value = render(v, -1);
    }
    if (!var.value) {
        return -4;
    }
    int ok = bind(&f->env, c->target, var);
    mj_drop(var.value);
    return ok ? 0 : -4;
}
static int publish(Edge *e, State *f, int driver, int echo) {
    if (!driver && !echo) {
        return 0;
    }
    const mt_receipt *r = &f->wire;
    int typed = r->fields != NULL;
    int text_observer = e->host->output && (echo || (driver && !(typed && e->host->output_fields)));
    size_t n = f->receipt.bytes;
    const char *text = NULL;
    char *owned = NULL;
    if (r->json || typed) {
        if (n > MJ_LIMIT) {
            return fail(e, -1, "Receipt exceeds output limits");
        }
        if (r->json && f->receipt.canonical) {
            text = r->json;
        } else if (text_observer || (driver && f->sink && !f->result)) {
            owned = malloc(n + 1);
            if (!owned) {
                return fail(e, -4, "Receipt allocation failed");
            }
            MJReceipt info;
            if (!(typed ? mj_field_receipt(r->fields, r->count, &info, owned, n)
                        : mj_scan_receipt(r->json, r->size, &info, owned, n))) {
                free(owned);
                return fail(e, -1, "Invalid compact receipt");
            }
            owned[n] = 0;
            text = owned;
        }
    } else {
        owned = mj_dump(f->result, 0, &n);
        text = owned;
        if (!owned) {
            return fail(e, -1, "Receipt exceeds output limits");
        }
    }
    if (driver) {
        if (e->receipts >= 10000 || n > MJ_LIMIT - e->bytes) {
            free(owned);
            return fail(e, -1, "Action output budget exceeded");
        }
        ++e->receipts;
        e->bytes += n;
        Saved *saved = NULL;
        if (f->sink && !f->result) {
            saved = malloc(sizeof(*saved) + n);
            if (!saved) {
                free(owned);
                return fail(e, -4, "Receipt allocation failed");
            }
            saved->refs = 0;
            saved->size = n;
            memcpy(saved->json, text, n);
        }
        for (State *p = f->sink; p; p = p->parent->sink) {
            mj_drop(p->last);
            p->last = mj_retain(f->result);
            release_saved(p->raw_last);
            p->raw_last = saved;
            if (saved) {
                ++saved->refs;
            }
        }
        /* A second observer cannot rely on bytes borrowed from the HAL
         * across the first callback. Preserve any echoed text beforehand. */
        if (echo && e->host->output && text == r->json) {
            owned = mj_copy(text, n);
            if (!owned) {
                return fail(e, -4, "Receipt allocation failed");
            }
            text = owned;
        }
        if (typed && e->host->output_fields) {
            e->host->output_fields(e->host->userdata, r->fields, r->count);
        } else if (e->host->output) {
            e->host->output(e->host->userdata, text, n, 0);
        }
    }
    if (echo && e->host->output) {
        e->host->output(e->host->userdata, text, n, 1);
    }
    free(owned);
    return 0;
}
static int32_t capture_apply(ARGS) {
    CTX;
    if (!f->result && !f->wire.json && !f->wire.fields) {
        return 0;
    }
    for (size_t i = (size_t)a; i < f->ncols; i++) {
        if (f->columns[i].first == (size_t)a && f->columns[i].target) {
            int code = apply(e, f, &f->columns[i]);
            if (code) {
                return code;
            }
        }
    }
    Column *c = &f->columns[a];
    if (c->graph && !c->echo) {
        const MJ *trace = mj_get(c->graph->spec, "trace");
        if (!trace || !trace->num) {
            /* Keep silent receipts available to enclosing Reflex calls. */
            for (State *p = f->sink; p; p = p->parent->sink) {
                mj_drop(p->last);
                p->last = mj_retain(f->result);
                release_saved(p->raw_last);
                p->raw_last = NULL;
            }
            return check(e);
        }
    }
    int code = publish(e, f, c->reflex < 0, c->echo);
    return code ? code : check(e);
}
static int32_t fork_push(ARGS) {
    CTX;
    MJ *ids = mj_parse(s, strlen(s), 4);
    if (!ids || ids->n != (size_t)a) {
        mj_drop(ids);
        return -1;
    }
    frame->children = calloc((size_t)a, sizeof(mt_frame *));
    if (a && !frame->children) {
        mj_drop(ids);
        return -4;
    }
    f->branch_count = (size_t)a;
    frame->cursor = 0;
    frame->alive = a;
    for (int i = 0; i < a; i++) {
        if (!(frame->children[i] = child(f, (int)ids->values[i]->num, 0)) ||
            !graph_fork(&state(e, frame->children[i])->graphs, session(f))) {
            mj_drop(ids);
            return -4;
        }
    }
    mj_drop(ids);
    return 0;
}
static int32_t fork_absorb(ARGS) {
    CTX;
    mt_frame *branch = frame->children[a];
    State *sub = state(e, branch);
    for (size_t i = 0; i < sub->env.n; i++) {
        Binding v = sub->env.items[i];
        if (v.resolver == &sub->env) {
            v.resolver = &f->env;
        }
        if (!bind(&f->env, v.name, v)) {
            return -4;
        }
    }
    graph_absorb(session(f), &sub->graphs);
    destroy(e, branch);
    free(branch);
    frame->children[a] = NULL;
    frame->alive--;
    return 0;
}
static int32_t fork_close(ARGS) {
    CTX;
    free(frame->children);
    frame->children = NULL;
    f->branch_count = 0;
    return 0;
}
static int32_t unwind(ARGS) {
    CTX;
    if (frame == e->root) {
        destroy(e, frame);
        memset(f, 0, sizeof(*f));
    }
    return 0;
}
static int32_t set_error(ARGS) {
    CTX;
    return fail(e, -1, s ? s : "Action evaluation failed");
}
static int32_t numeric_row(ARGS) {
    CTX;
    for (size_t i = 0; i < f->ncols; i++) {
        if (f->columns[i].reflex >= 0 || f->columns[i].graph) {
            return 2;
        }
    }
    if (check(e)) {
        return -3;
    }
    for (int i = 0; i < b; i++) {
        if (check(e)) {
            return -3;
        }
    }
    for (size_t i = 0; i < f->ncols; i++) {
        Column *c = &f->columns[i];
        if (c->first != i) {
            continue;
        }
        size_t count = 0;
        int reserved_parameter = 0;
        for (size_t j = i; j < f->ncols; j++) {
            if (f->columns[j].first == i) {
                reserved_parameter |= f->columns[j].reserved;
                double number = b == 1 ? x : ((const double *)(const void *)s)[j];
                f->params[count++] = (mt_edge_param){
                    f->columns[j].param->str, {.tag = MT_EDGE_NUM, .number = number}, f->columns[j].param->n};
            }
        }
        if (check(e)) {
            return -3;
        }
        if (reserved_parameter) {
            return fail(e, -1, "Reserved hardware parameter");
        }
        clear_result(f);
        int code = hardware(e, f, c, count, 0);
        if (!code) {
            code = publish(e, f, 1, 0);
        }
        if (!code) {
            code = check(e);
        }
        if (code) {
            return code;
        }
    }
    return 0;
}
int32_t mt_run_edge(mt_edge_host *host) {
    if (!host || !host->play || (host->binding_count && !host->bindings)) {
        return 4;
    }
    Edge edge = {.host = host, .steps = -1};
    host->error[0] = '\0';
    const char *schema = mt_edge_schema();
    if (!schema) {
        return 4;
    }
    edge.schema = mj_parse_schema(schema, mt_string_size(schema));
    if (!edge.schema) {
        fail(&edge, -4, "Invalid compiled edge descriptor");
        return 4;
    }
    if (!index_devices(&edge)) {
        mj_drop(edge.schema);
        fail(&edge, -4, "Device index unavailable");
        return 4;
    }
    if (!graph_open(&edge.state.graphs, edge.schema)) {
        graph_close(&edge.state.graphs);
        free(edge.devices);
        mj_drop(edge.schema);
        fail(&edge, -4, "Invalid compiled graph descriptor");
        return 4;
    }
    mt_vtable ops = {.budget_check = budget_check,
                     .run_enter = run_enter,
                     .depth_enter = depth_enter,
                     .depth_leave = depth_leave,
                     .scope_push = scope_push,
                     .scope_pop = scope_pop,
                     .session_push = session_push,
                     .session_pop = session_pop,
                     .declare = declare,
                     .reflex_bind = reflex_bind,
                     .header_begin = header_begin,
                     .resolve_device = resolve_device,
                     .resolve_header = resolve_header,
                     .param_begin_row = param_begin_row,
                     .param_set_f64 = param_set_f64,
                     .param_set_value = param_set_value,
                     .param_inherit = param_inherit,
                     .capture_key = capture_key,
                     .capture_freeze = capture_freeze,
                     .mark_echo = mark_echo,
                     .dispatch_device = dispatch_device,
                     .capture_apply = capture_apply,
                     .reflex_return = reflex_return,
                     .fork_push = fork_push,
                     .fork_absorb = fork_absorb,
                     .fork_close = fork_close,
                     .unwind = unwind,
                     .set_error = set_error,
                     .expr_begin = expr_begin,
                     .expr_end = expr_end,
                     .eval_step = eval_step,
                     .push_f64 = push_f64,
                     .push_bool = push_bool,
                     .push_text = push_text,
                     .var_read = var_read,
                     .select_field = select_field,
                     .select_index = select_index,
                     .number_pair = number_pair,
                     .binary_value = binary_value,
                     .negate_value = negate_value,
                     .logical_value = logical_value,
                     .drop_value = drop_value,
                     .condition = condition,
                     .numeric_row = numeric_row,
                     .slot_probe = noop};
    mt_rt rt;
    mt_rt_init(&rt, &edge, &ops);
    uint32_t stop = 0;
    rt.stop_flag = &stop;
    rt.custom_budget = host->budget != NULL;
    rt.countdown = 32;
    int32_t status = mt_run(&rt);
    /* The root frame's ABI storage belonged to mt_run. Both normal completion
     * and the root unwind hook have already retired all of its child handles. */
    mt_frame complete = {0};
    edge.root = &complete;
    destroy(&edge, &complete);
    mj_drop(edge.schema);
    free(edge.devices);
    if (status && !host->error[0]) {
        fail(&edge, -status, "Edge runtime failure");
    }
    return status;
}
