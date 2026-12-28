/* Compiled privately by mybot_edge.c, keeping the existing three-file host
 * link command valid. Building all emitted *.c files is also supported. */
#include "mt_gain_graph.h"
#ifdef MT_GAIN_GRAPH_IMPLEMENTATION
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { GRAPH_NODES = 64, GRAPH_EDGES = 256, GRAPH_ROUNDS = 256, GRAPH_AGE = 1024 };
static const double radians_to_degrees = 57.29577951308232;

typedef struct {
    int tick;
    double xyz[3];
} GraphRate;
struct GraphState {
    int tick, source;
    double q[4], offset;
    GraphRate rates[];
};

static void graph_close(GraphSession *s) {
    for (size_t i = 0; i < s->count; i++)
        free(s->slots[i].state);
    free(s->slots);
    *s = (GraphSession){0};
}
static GraphSlot *graph_lookup(GraphSession *s, const char *name) {
    for (size_t i = 0; i < s->count; i++)
        if (mj_equal_text(s->slots[i].name, name))
            return &s->slots[i];
    return NULL;
}
static int graph_open(GraphSession *s, MJ *schema) {
    MJ *list[] = {mj_get(schema, "gain_graphs"), mj_get(schema, "graph_controls")};
    MJ *analysis = mj_get(schema, "graph_analysis");
    size_t n = (list[0] ? list[0]->n : 0) + (list[1] ? list[1]->n : 0);
    if (!n)
        return 1;
    if (!(s->slots = calloc(n, sizeof(GraphSlot))))
        return 0;
    for (int control = 0; control <= 1; control++) {
        MJ *items = list[control];
        if (!items)
            continue;
        if (items->tag != MT_EDGE_OBJECT)
            return 0;
        for (size_t i = 0; i < items->n; i++) {
            MJ *spec = items->values[i], *name = items->keys[i];
            MJ *ref = control ? mj_get(spec, "graph") : name;
            MJ *g = ref && ref->tag == MT_EDGE_TEXT ? mj_field(analysis, ref->str, ref->n) : NULL;
            if (spec->tag != MT_EDGE_OBJECT || (ref && !g))
                return 0;
            s->slots[s->count++] = (GraphSlot){.name = name, .spec = spec, .control = control, .analysis = g};
        }
    }
    return 1;
}
/* Branches read through to the parent until their first successful call.
 * Only touched names are committed, in cooperative completion order. */
static int graph_fork(GraphSession *to, GraphSession *from) {
    if (!from->count)
        return 1;
    if (!(to->slots = calloc(from->count, sizeof(GraphSlot))))
        return 0;
    to->count = from->count;
    to->parent = from;
    for (size_t i = 0; i < to->count; ++i) {
        to->slots[i] = from->slots[i];
        to->slots[i].state = NULL;
    }
    return 1;
}
static GraphState *graph_current(GraphSession *s, GraphSlot *v) {
    size_t index = (size_t)(v - s->slots);
    for (; s; s = s->parent)
        if (s->slots[index].state)
            return s->slots[index].state;
    return NULL;
}
static void graph_absorb(GraphSession *parent, GraphSession *branch) {
    for (size_t i = 0; i < branch->count; ++i) {
        GraphSlot *v = &branch->slots[i];
        if (v->state) {
            free(parent->slots[i].state);
            parent->slots[i].state = v->state;
            v->state = NULL;
        }
    }
}

/* Keep the receipt as a DOM, so silent captures and Reflex returns need no
 * round trip through text. add_field takes ownership even on allocation failure. */
static MJ *container(enum mt_edge_tag tag, size_t capacity) {
    MJ *v = calloc(1, sizeof(*v));
    if (!v)
        return NULL;
    v->refs = 1;
    v->tag = tag;
    v->capacity = capacity;
    if (!(v->values = calloc(capacity, sizeof(MJ *))) ||
        (tag == MT_EDGE_OBJECT && !(v->keys = calloc(capacity, sizeof(MJ *))))) {
        mj_drop(v);
        return NULL;
    }
    return v;
}
static int add_field(MJ *v, const char *name, MJ *value) {
    if (!v || !value || v->n >= v->capacity || (name && !(v->keys[v->n] = mj_text(name, strlen(name))))) {
        mj_drop(value);
        return 0;
    }
    v->values[v->n++] = value;
    return 1;
}
static MJ *numbers(const double *data, int n) {
    MJ *v = container(MT_EDGE_ARRAY, n);
    for (int i = 0; i < n; ++i) {
        if (!add_field(v, NULL, mj_num(data[i]))) {
            mj_drop(v);
            return NULL;
        }
    }
    return v;
}
static MJ *integer_field(int value) {
    char digits[32];
    int n = snprintf(digits, sizeof(digits), "%d", value);
    return mj_parse(digits, (size_t)n, 1);
}
static int array_size(const MJ *v, int n) { return v && v->tag == MT_EDGE_ARRAY && v->n == (size_t)n; }
static int finite_num(const MJ *v) { return v && v->tag == MT_EDGE_NUM && isfinite(v->num); }
static double scalar(const MJ *v, const char *name, double fallback) {
    const MJ *field = mj_get(v, name);
    return field ? (finite_num(field) ? field->num : NAN) : fallback;
}
static int bounded_int(const MJ *v, int least, int most, int *out) {
    if (!finite_num(v) || v->num < least || v->num > most || v->num != trunc(v->num))
        return 0;
    *out = (int)v->num;
    return 1;
}
static int flag(const MJ *v, int *out) {
    if (!v || v->tag == MT_EDGE_BOOL) {
        *out = v && v->num != 0;
        return 1;
    }
    return bounded_int(v, 0, 1, out);
}
static int vector(const MJ *v, int n, double *out) {
    if (!array_size(v, n))
        return 0;
    for (int i = 0; i < n; ++i) {
        if (!finite_num(v->values[i]))
            return 0;
        out[i] = v->values[i]->num;
    }
    return 1;
}
static double dot(const double *a, const double *b, int n) {
    double r = 0;
    for (int i = 0; i < n; ++i)
        r += a[i] * b[i];
    return r;
}
static double norm(const double *v, int n) { return sqrt(dot(v, v, n)); }
/* Match _decision_norm in gain_graph.py, including the two rounded products.
 * A one-ulp difference in hypot can change saturation or ZYX pole selection. */
static double decision_norm(double x, double y) {
    if (!isfinite(x) || !isfinite(y))
        return NAN;
    int exponent;
    frexp(fmax(fabs(x), fabs(y)), &exponent);
    double a = ldexp(x, -exponent), b = ldexp(y, -exponent);
    volatile double aa = a * a, bb = b * b;
    return ldexp(sqrt(aa + bb), exponent);
}
static int normalize(double *v, int n, int require_unit) {
    double len = norm(v, n);
    if (!isfinite(len) || len < 1e-12 || (require_unit && fabs(len - 1) > 1e-9))
        return 0;
    for (int i = 0; i < n; ++i)
        v[i] /= len;
    return 1;
}
static void orient(double *q, const double *ref) {
    double d = ref ? dot(q, ref, 4) : 0;
    if (!d) {
        for (int i = 0; i < 4 && !d; ++i)
            d = q[i];
    }
    if (d < 0)
        for (int i = 0; i < 4; ++i)
            q[i] = -q[i];
}
static void product(const double *a, const double *b, double *out, int n, int inverse_a, int inverse_b) {
    double x = inverse_a ? -a[1] : a[1], u = inverse_b ? -b[1] : b[1];
    double real = a[0] * b[0] - x * u, imag = a[0] * u + x * b[0];
    if (n == 2) {
        out[0] = real;
        out[1] = imag;
        return;
    }
    double y = inverse_a ? -a[2] : a[2], z = inverse_a ? -a[3] : a[3];
    double v = inverse_b ? -b[2] : b[2], w = inverse_b ? -b[3] : b[3];
    double q[] = {real - y * v - z * w, imag + y * w - z * v, a[0] * v - x * w + y * b[0] + z * u,
                  a[0] * w + x * v - y * u + z * b[0]};
    memcpy(out, q, sizeof q);
}

typedef struct {
    int from, to;
    double weight, raw;
} GraphEdge;
typedef struct {
    int n, root, rounds, edges;
    double signature[GRAPH_NODES][4], local[GRAPH_NODES];
    GraphEdge edge[GRAPH_EDGES];
} Graph;
static int load_graph(const MJ *g, Graph *data, int width) {
    MJ *ids = mj_get(g, "ids"), *edges = mj_get(g, "edges"), *sig = mj_get(g, "signatures");
    if (!ids || ids->tag != MT_EDGE_ARRAY || !ids->n || ids->n > GRAPH_NODES || !edges ||
        edges->tag != MT_EDGE_ARRAY || edges->n > GRAPH_EDGES)
        return 0;
    data->n = (int)ids->n;
    data->edges = (int)edges->n;
    if (!bounded_int(mj_get(g, "root"), 0, data->n - 1, &data->root) ||
        !bounded_int(mj_get(g, "rounds"), 1, GRAPH_ROUNDS, &data->rounds) ||
        !vector(mj_get(g, "self_weights"), data->n, data->local))
        return 0;
    for (int i = 0; i < data->n; i++)
        if (!vector(mj_at(sig, i), width, data->signature[i]))
            return 0;
    for (int i = 0; i < data->edges; i++) {
        GraphEdge *e = &data->edge[i];
        MJ *wire = edges->values[i];
        if (!bounded_int(mj_at(wire, 0), 0, data->n - 1, &e->from) ||
            !bounded_int(mj_at(wire, 1), 0, data->n - 1, &e->to) || !finite_num(mj_at(wire, 2)) ||
            !finite_num(mj_at(wire, 3)))
            return 0;
        e->weight = mj_at(wire, 2)->num;
        e->raw = mj_at(wire, 3)->num;
    }
    return 1;
}
static int cancelled(mt_edge_host *host) { return host->budget && host->budget(host->userdata); }

/* Calendar indexed by receive boundary minus one, then wire. A negative
 * timestamp means "retain own previous value" until first delivery. */
static int calendar(const Graph *g, const MJ *packets, int *selected, mt_edge_host *host) {
    MJ *latency = mj_get(packets, "latency_slots"), *drop = mj_get(packets, "dropped");
    const MJ *given = packets && packets->tag == MT_EDGE_OBJECT ? mj_get(packets, "selected_round") : packets;
    if (packets && packets->tag == MT_EDGE_OBJECT && packets->n != (size_t)(1 + (drop != NULL)))
        return 0;
    if (packets && (!array_size(given ? given : latency, g->rounds) ||
                    (drop && (given || !array_size(drop, g->rounds)))))
        return 0;
    for (int t = 0; t < g->rounds; ++t) {
        if (packets && cancelled(host))
            return -3;
        MJ *row = mj_at(given ? given : latency, t);
        MJ *flags = mj_at(drop, t);
        if ((packets && !array_size(row, g->edges)) || (drop && !array_size(flags, g->edges)))
            return 0;
        for (int k = 0; k < g->edges; ++k) {
            int j = t * g->edges + k;
            if (given) {
                if (!bounded_int(mj_at(row, k), -1, t, &selected[j]) ||
                    (t && selected[j] < selected[j - g->edges]))
                    return 0;
            } else if (latency) {
                int delay, lost;
                if (!bounded_int(mj_at(row, k), 1, INT_MAX, &delay) || !flag(mj_at(flags, k), &lost))
                    return 0;
                if (!lost && delay <= g->rounds - t)
                    selected[j + (delay - 1) * g->edges] = t;
                if (t && selected[j] < selected[j - g->edges])
                    selected[j] = selected[j - g->edges];
            } else
                selected[j] = t;
        }
    }
    return 1;
}
typedef double Quat[4];
typedef struct {
    double weights[GRAPH_NODES][GRAPH_NODES];
    Quat obs[GRAPH_NODES], readout[GRAPH_NODES];
    double min_dot, gap;
    int participants;
} Estimate;

/* Walk the actual receive dependencies back to boundary zero. A bitset
 * keeps support exact even when a positive scalar coefficient underflows. */
static int ancestors(const Graph *g, const int *selected, Estimate *fit, mt_edge_host *host) {
    uint64_t active[GRAPH_ROUNDS + 1] = {0};
    active[g->rounds] = UINT64_C(1) << g->root;
    for (int t = g->rounds - 1; t >= 0; t--) {
        if (cancelled(host))
            return -3;
        uint64_t receivers = active[t + 1];
        for (int i = 0; i < g->n; i++)
            if (g->local[i] > 0)
                active[t] |= receivers & (UINT64_C(1) << i);
        for (int k = 0; k < g->edges; k++) {
            const GraphEdge *e = &g->edge[k];
            if (e->weight > 0 && (receivers & (UINT64_C(1) << e->to))) {
                int stamp = selected[t * g->edges + k];
                if (stamp < 0)
                    active[t] |= UINT64_C(1) << e->to;
                else
                    active[stamp] |= UINT64_C(1) << e->from;
            }
        }
    }
    for (int i = 0; i < g->n; i++)
        fit->participants += (int)((active[0] >> i) & 1);
    return 1;
}

/* Propagate either source weights or nonacute aligned quaternion messages.
 * For the latter, select signs against each receiver's previous state. */
static int propagate(const Graph *g, const int *selected, Estimate *fit, int direct, mt_edge_host *host) {
    int n = g->n, width = direct ? 4 : n, rows = (g->rounds + 1) * n;
    double *data = calloc((size_t)rows * width, sizeof(double));
    if (!data)
        return 0;
    for (int i = 0; i < n; i++) {
        if (direct)
            memcpy(&data[i * width], fit->obs[i], sizeof(Quat));
        else
            data[i * width + i] = 1;
    }
    for (int t = 0; t < g->rounds; t++) {
        if (cancelled(host)) {
            free(data);
            return -3;
        }
        int now = t * n, next = now + n;
        for (int i = 0; i < n; i++)
            for (int j = 0; j < width; j++)
                data[(next + i) * width + j] = g->local[i] * data[(now + i) * width + j];
        for (int k = 0; k < g->edges; k++) {
            const GraphEdge *e = &g->edge[k];
            if (!e->weight)
                continue;
            int stamp = selected[t * g->edges + k];
            int src = stamp < 0 ? now + e->to : stamp * n + e->from;
            double *sender = &data[src * width], *receiver = &data[(next + e->to) * width];
            Quat packet;
            if (direct) {
                memcpy(packet, sender, sizeof(Quat));
                orient(packet, &data[(now + e->to) * width]);
                sender = packet;
            }
            for (int j = 0; j < width; j++)
                receiver[j] += e->weight * sender[j];
        }
    }
    for (int i = 0; i < n; i++)
        memcpy(direct ? fit->readout[i] : fit->weights[i], &data[(rows - n + i) * width],
               width * sizeof(double));
    free(data);
    return 1;
}
static int history(const Graph *g, const MJ *packets, Estimate *fit, int direct, mt_edge_host *host) {
    size_t entries = (size_t)g->rounds * g->edges;
    int *selected = malloc((entries + 1) * sizeof(int));
    if (!selected)
        return 0;
    for (size_t j = 0; j < entries; j++)
        selected[j] = -1;
    int ok = calendar(g, packets, selected, host);
    if (ok == 1 && packets)
        ok = propagate(g, selected, fit, 0, host);
    if (ok == 1 && packets)
        ok = ancestors(g, selected, fit, host);
    if (ok == 1 && direct)
        ok = propagate(g, selected, fit, 1, host);
    free(selected);
    return ok;
}

/* Ten distinct symmetric entries. Jacobi visits pairs lexicographically and
 * updates both triangles explicitly so the eigenvector sign is reproducible. */
static int markley(Estimate *fit, int row, int n, int root) {
    double a[4][4] = {{0}}, v[4][4] = {{0}};
    for (int p = 0; p < 4; p++) {
        v[p][p] = 1;
        for (int q = p; q < 4; q++) {
            for (int j = 0; j < n; j++)
                a[p][q] += fit->weights[row][j] * (fit->obs[j][p] * fit->obs[j][q]);
            a[q][p] = a[p][q];
        }
    }
    for (int sweep = 0; sweep < 32; sweep++) {
        int changed = 0;
        for (int p = 0; p < 3; p++)
            for (int q = p + 1; q < 4; q++) {
                double off = a[p][q];
                if (fabs(off) <= 1e-16)
                    continue;
                changed = 1;
                double tau = (a[q][q] - a[p][p]) / (2 * off);
                double t = copysign(1, tau) / (fabs(tau) + sqrt(1 + tau * tau));
                double c = 1 / sqrt(1 + t * t), s = t * c;
                a[p][p] -= t * off;
                a[q][q] += t * off;
                a[p][q] = a[q][p] = 0;
                for (int k = 0; k < 4; k++) {
                    if (k != p && k != q) {
                        double ap = a[k][p], aq = a[k][q];
                        a[p][k] = a[k][p] = c * ap - s * aq;
                        a[q][k] = a[k][q] = s * ap + c * aq;
                    }
                    double vp = v[k][p], vq = v[k][q];
                    v[k][p] = c * vp - s * vq;
                    v[k][q] = s * vp + c * vq;
                }
            }
        if (!changed)
            break;
    }
    int first = 0;
    for (int i = 1; i < 4; i++)
        if (a[i][i] > a[first][first])
            first = i;
    double second = -INFINITY;
    for (int i = 0; i < 4; i++) {
        if (i != first && a[i][i] > second)
            second = a[i][i];
        fit->readout[row][i] = v[i][first];
    }
    double gap = a[first][first] - second;
    if (row == root)
        fit->gap = gap;
    return gap >= 1e-9 && isfinite(gap);
}

static int estimate(const Graph *g, const MJ *desc, const MJ *args, Estimate *fit, mt_edge_host *host) {
    const MJ *obs = mj_get(args, "obs"), *ids = mj_get(desc, "ids"), *method = mj_get(desc, "method");
    int n = g->n, root = g->root, world, aligned = mj_equal_text(method, "aligned");
    int width = mj_equal_text(mj_get(desc, "algebra"), "complex") ? 2 : 4;
    if (!obs || obs->n != (size_t)n || !flag(mj_get(args, "in_world"), &world))
        return 0;
    for (int i = 0; i < n; i++) {
        const MJ *id = mj_at(ids, i);
        if (!id || id->tag != MT_EDGE_TEXT)
            return 0;
        MJ *value = obs->tag == MT_EDGE_OBJECT ? mj_field(obs, id->str, id->n) : mj_at(obs, i);
        if (!vector(value, width, fit->obs[i]) || (width == 4 && !normalize(fit->obs[i], 4, 1)))
            return 0;
        if (!world)
            product(g->signature[i], fit->obs[i], fit->obs[i], width, 1, 0);
    }
    Quat lifted[GRAPH_NODES];
    if (aligned) {
        fit->min_dot = INFINITY;
        for (int i = 0; i < n; i++) {
            memcpy(lifted[i], fit->obs[i], sizeof(Quat));
            orient(lifted[i], fit->obs[root]);
            for (int j = 0; j <= i; j++)
                fit->min_dot = fmin(fit->min_dot, dot(lifted[i], lifted[j], 4));
        }
    }
    const MJ *packets = mj_get(args, "packets");
    int direct = aligned && fit->min_dot <= 1e-10;
    if (packets || direct) {
        int status = history(g, packets, fit, direct, host);
        if (status != 1)
            return status;
    }
    if (!packets) {
        MJ *power = mj_get(desc, "power"), *support = mj_at(mj_get(desc, "support"), root);
        for (int i = 0; i < n; i++) {
            int present;
            if (!vector(mj_at(power, i), n, fit->weights[i]) || !mj_at(support, i) ||
                !flag(mj_at(support, i), &present))
                return 0;
            fit->participants += present;
        }
    }
    for (int i = 0; i < n; i++) {
        if (mj_equal_text(method, "markley")) {
            if (cancelled(host))
                return -3;
            if (!markley(fit, i, n, root))
                return 0;
        } else if (!direct) {
            for (int j = 0; j < n; j++) {
                const double *v = aligned ? lifted[j] : fit->obs[j];
                for (int k = 0; k < width; k++)
                    fit->readout[i][k] += fit->weights[i][j] * v[k];
            }
        }
        if ((width == 4 || mj_equal_text(method, "unit_phase")) && !normalize(fit->readout[i], width, 0))
            return 0;
    }
    return 1;
}

static int gain_graph(const MJ *desc, const MJ *args, GraphState *state, MJ *out, mt_edge_host *host) {
    int complex = mj_equal_text(mj_get(desc, "algebra"), "complex");
    Graph graph;
    Estimate *fit = calloc(1, sizeof(Estimate));
    int ok = 0;
    if (!fit || !load_graph(desc, &graph, complex ? 2 : 4))
        goto done;
    int status = estimate(&graph, desc, args, fit, host);
    if (status != 1) {
        ok = status;
        goto done;
    }
    int n = graph.n, r = graph.root;
    MJ *frame = mj_get(args, "frame");
    if (frame) {
        if (!bounded_int(frame, 0, INT_MAX, &state->tick))
            goto done;
    } else {
        if (state->tick == INT_MAX)
            goto done;
        state->tick++;
    }
    double minimum = fit->weights[r][0], spread = 0;
    for (int i = 0; i < n; i++) {
        if (!complex && cancelled(host)) {
            ok = -3;
            goto done;
        }
        minimum = fmin(minimum, fit->weights[r][i]);
        for (int j = 0; j < i; j++) {
            const double *a = fit->readout[i], *b = fit->readout[j];
            if (complex)
                spread = fmax(spread, hypot(a[0] - b[0], a[1] - b[1]));
            else {
                Quat relative;
                product(a, b, relative, 4, 0, 1);
                spread =
                    fmax(spread, 2 * atan2(norm(relative + 1, 3), fabs(relative[0])) * radians_to_degrees);
            }
        }
    }
    if (!add_field(out, "weights", numbers(fit->weights[r], n)) ||
        !add_field(out, "participants", integer_field(fit->participants)) ||
        !add_field(out, "all_participated", mj_bool(fit->participants == n)) ||
        !add_field(out, "min_weight", mj_num(minimum)) ||
        !add_field(out, "frame", integer_field(state->tick)))
        goto done;
    double *root = fit->readout[r];
    if (complex) {
        MJ *states = container(MT_EDGE_ARRAY, n);
        if (!add_field(out, "states", states))
            goto done;
        for (int i = 0; i < n; i++) {
            product(graph.signature[i], fit->readout[i], fit->readout[i], 2, 0, 0);
            if (!add_field(states, NULL, numbers(fit->readout[i], 2)))
                goto done;
        }
        ok = add_field(out, "root", numbers(root, 2)) && add_field(out, "re", mj_num(root[0])) &&
             add_field(out, "im", mj_num(root[1])) &&
             add_field(out, "mag", mj_num(hypot(root[0], root[1]))) &&
             add_field(out, "phase_rad", mj_num(atan2(root[1], root[0]))) &&
             add_field(out, "spread", mj_num(spread)) &&
             add_field(out, "partitions", mj_retain(mj_get(desc, "partitions")));
    } else {
        orient(root, state->source < 0 ? fit->obs[r] : state->q);
        memcpy(state->q, root, sizeof(Quat));
        state->source = state->tick;
        int aligned = mj_equal_text(mj_get(desc, "method"), "aligned");
        ok = add_field(out, "q", numbers(root, 4)) && add_field(out, "w", mj_num(root[0])) &&
             add_field(out, "x", mj_num(root[1])) && add_field(out, "y", mj_num(root[2])) &&
             add_field(out, "z", mj_num(root[3])) && add_field(out, "spread_deg", mj_num(spread)) &&
             add_field(out, aligned ? "min_dot" : "eig_gap", mj_num(aligned ? fit->min_dot : fit->gap));
    }
done:
    free(fit);
    return ok;
}
static double clamp(double x, double limit, int *saturated) {
    if (!isfinite(x) || !isfinite(limit) || limit <= 0)
        return NAN;
    if (fabs(x) <= limit)
        return x;
    *saturated = 1;
    return copysign(limit, x);
}
static int planar(const MJ *spec, const MJ *g, const MJ *args, MJ *out) {
    MJ *states = mj_get(args, "states"), *node = mj_get(args, "node"), *ids = mj_get(g, "ids");
    int n = ids ? (int)ids->n : states ? (int)states->n : 1, root = 0;
    if (n < 1 || n > GRAPH_NODES || (g && !bounded_int(mj_get(g, "root"), 0, n - 1, &root)))
        return 0;
    int index = root;
    if (node && !bounded_int(node, 0, n - 1, &index))
        return 0;
    double pose[3], target[2] = {0}, v[2];
    if (!vector(mj_get(args, "pose"), 3, pose))
        return 0;
    if (mj_get(spec, "target") && !vector(mj_get(spec, "target"), 2, target))
        return 0;
    if (states) {
        if (!array_size(states, n) || !vector(mj_at(states, index), 2, v))
            return 0;
    } else {
        if (!vector(mj_get(args, "root"), 2, v))
            return 0;
        if (g) {
            MJ *signatures = mj_get(g, "signatures");
            double si[2], sr[2], ratio[2];
            if (!vector(mj_at(signatures, index), 2, si) || !vector(mj_at(signatures, root), 2, sr))
                return 0;
            product(si, sr, ratio, 2, 0, 1);
            product(ratio, v, v, 2, 0, 0);
        }
    }
    if (mj_get(spec, "radius")) {
        double radius = scalar(spec, "radius", 0);
        if (!normalize(v, 2, 0))
            return 0;
        v[0] *= radius;
        v[1] *= radius;
    }
    double dx = target[0] + v[0] - pose[0], dy = target[1] + v[1] - pose[1];
    double a = atan2(v[1], v[0]) - pose[2];
    double phase = atan2(sin(a), cos(a)), kp = scalar(spec, "kp_pos", NAN);
    double vx = kp * dx, vy = kp * dy, speed = decision_norm(vx, vy), limit = scalar(spec, "max_speed", NAN);
    if (!isfinite(speed) || !isfinite(limit) || limit <= 0)
        return 0;
    int saturated = speed > limit;
    if (saturated) {
        vx *= limit / speed;
        vy *= limit / speed;
    }
    double yaw = clamp(scalar(spec, "kp_yaw", NAN) * phase, scalar(spec, "max_yaw_rate", NAN), &saturated);
    return add_field(out, "vx", mj_num(vx)) && add_field(out, "vy", mj_num(vy)) &&
           add_field(out, "yaw_rate", mj_num(yaw)) &&
           add_field(out, "formation_err", mj_num(hypot(dx, dy))) &&
           add_field(out, "phase_err_rad", mj_num(phase)) && add_field(out, "saturated", mj_bool(saturated));
}

typedef double ComplexRow[8][2];
static MJ *complex_row(ComplexRow data, int n) {
    MJ *row = container(MT_EDGE_ARRAY, n);
    for (int i = 0; i < n; i++)
        if (!add_field(row, NULL, numbers(data[i], 2))) {
            mj_drop(row);
            return NULL;
        }
    return row;
}
static int matrix(const MJ *v, int rows, int cols, double out[8][8]) {
    if (!array_size(v, rows))
        return 0;
    for (int i = 0; i < rows; i++)
        if (!vector(mj_at(v, i), cols, out[i]))
            return 0;
    return 1;
}
static int lti(const MJ *spec, const MJ *desc, const MJ *args, MJ *out, mt_edge_host *host) {
    Graph g;
    MJ *states = mj_get(args, "states"), *a = mj_get(spec, "A"), *k = mj_get(spec, "K");
    if (!load_graph(desc, &g, 2) || !array_size(states, g.n) || !a || !a->n || a->n > 8 || !k || !k->n ||
        k->n > 8)
        return 0;
    int n = (int)a->n, m = (int)k->n;
    double A[8][8], B[8][8], K[8][8];
    if (!matrix(a, n, n, A) || !matrix(k, m, n, K) || !matrix(mj_get(spec, "B"), n, m, B))
        return 0;
    ComplexRow x[GRAPH_NODES] = {0}, lap[GRAPH_NODES] = {0};
    for (int i = 0; i < g.n; i++) {
        MJ *row = mj_at(states, i);
        if (!array_size(row, n))
            return 0;
        for (int j = 0; j < n; j++) {
            MJ *v = mj_at(row, j);
            if (finite_num(v))
                x[i][j][0] = v->num;
            else if (!vector(v, 2, x[i][j]))
                return 0;
        }
    }
    for (int h = 0; h < g.edges; h++) {
        if (cancelled(host))
            return -3;
        GraphEdge e = g.edge[h];
        double gain[2];
        product(g.signature[e.to], g.signature[e.from], gain, 2, 0, 1);
        for (int j = 0; j < n; j++) {
            double v[2];
            product(gain, x[e.from][j], v, 2, 0, 0);
            for (int c = 0; c < 2; c++)
                lap[e.to][j][c] += e.raw * (x[e.to][j][c] - v[c]);
        }
    }
    MJ *u = container(MT_EDGE_ARRAY, g.n);
    if (!add_field(out, "u", u))
        return 0;
    MJ *next = container(MT_EDGE_ARRAY, g.n);
    if (!add_field(out, "x_next", next))
        return 0;
    double longest = 0;
    for (int i = 0; i < g.n; i++) {
        if (cancelled(host))
            return -3;
        ComplexRow command = {0}, future = {0};
        double square = 0;
        for (int h = 0; h < m; h++)
            for (int j = 0; j < n; j++)
                for (int c = 0; c < 2; c++)
                    command[h][c] += K[h][j] * lap[i][j][c];
        for (int h = 0; h < m; h++)
            for (int c = 0; c < 2; c++)
                command[h][c] = -command[h][c];
        for (int h = 0; h < n; h++)
            for (int c = 0; c < 2; c++) {
                double ax = 0, bu = 0;
                for (int j = 0; j < n; j++)
                    ax += A[h][j] * x[i][j][c];
                for (int j = 0; j < m; j++)
                    bu += B[h][j] * command[j][c];
                future[h][c] = ax + bu;
                square += future[h][c] * future[h][c];
            }
        if (!add_field(u, NULL, complex_row(command, m)) || !add_field(next, NULL, complex_row(future, n)))
            return 0;
        longest = fmax(longest, sqrt(square));
    }
    return add_field(out, "max_norm", mj_num(longest));
}

/* Principal ZYX inversion with the coupled yaw/roll angle assigned to yaw
 * at either pole. The first rotation column is also the roll hinge axis. */
static void angles(const double *q, double *zyx, double *roll_axis) {
    double w = q[0], x = q[1], y = q[2], z = q[3];
    roll_axis[0] = 1 - 2 * (y * y + z * z);
    roll_axis[1] = 2 * (x * y + w * z);
    roll_axis[2] = 2 * (x * z - w * y);
    double cp = decision_norm(roll_axis[0], roll_axis[1]);
    zyx[1] = atan2(-roll_axis[2], cp);
    if (cp > 1e-12) {
        zyx[0] = atan2(roll_axis[1], roll_axis[0]);
        zyx[2] = atan2(2 * (y * z + w * x), 1 - 2 * (x * x + y * y));
    } else {
        zyx[0] = atan2(-2 * (x * y - w * z), 1 - 2 * (x * x + z * z));
        zyx[2] = 0;
    }
}
static int predict(Quat q, const GraphState *state, int tick, int cap, double dt, int hinge,
                   mt_edge_host *host) {
    double sum[3] = {0};
    for (int j = state->source; j < tick; j++) {
        const GraphRate *rate = &state->rates[j % cap];
        if (rate->tick != j)
            return 0;
        if (cancelled(host))
            return -3;
        if (hinge) {
            for (int i = 0; i < 3; i++)
                sum[i] += rate->xyz[i];
        } else {
            double v[3];
            for (int i = 0; i < 3; i++)
                v[i] = rate->xyz[i] * dt;
            double a = norm(v, 3);
            if (!isfinite(a))
                return 0;
            if (!a)
                continue;
            double scale = sin(0.5 * a) / a;
            Quat dq = {cos(0.5 * a)};
            for (int i = 0; i < 3; i++)
                dq[i + 1] = scale * v[i];
            product(q, dq, q, 4, 0, 0);
            if (!normalize(q, 4, 0))
                return 0;
        }
    }
    if (hinge && tick > state->source) {
        double euler[3], axis[3];
        angles(q, euler, axis);
        for (int i = 0; i < 3; i++)
            euler[i] = 0.5 * (euler[i] + dt * sum[i]);
        double cy = cos(euler[0]), cp = cos(euler[1]), cr = cos(euler[2]);
        double sy = sin(euler[0]), sp = sin(euler[1]), sr = sin(euler[2]);
        q[0] = cy * cp * cr + sy * sp * sr;
        q[1] = cy * cp * sr - sy * sp * cr;
        q[2] = cy * sp * cr + sy * cp * sr;
        q[3] = sy * cp * cr - cy * sp * sr;
        if (!isfinite(norm(q, 4)))
            return 0;
    }
    return 1;
}
static int receive(GraphState *state, const MJ *packet, int tick) {
    int sent = tick;
    MJ *timestamp = mj_get(packet, "source_tick");
    Quat q;
    if ((timestamp && !bounded_int(timestamp, 0, INT_MAX, &sent)) || !vector(mj_get(packet, "q"), 4, q) ||
        !normalize(q, 4, 1))
        return 0;
    if (sent <= tick && sent >= state->source) {
        state->source = sent;
        memcpy(state->q, q, sizeof q);
    }
    return 1;
}
static int attitude(const MJ *spec, const MJ *args, GraphState *state, int cap, MJ *out, mt_edge_host *host) {
    MJ *packets = mj_get(args, "packets"), *stamp = mj_get(args, "tick"), *phase = mj_get(args, "phase");
    int tick;
    if (stamp) {
        if (!bounded_int(stamp, 0, INT_MAX, &tick) || tick <= state->tick)
            return 0;
    } else {
        if (state->tick == INT_MAX)
            return 0;
        tick = state->tick + 1;
    }
    if (mj_get(args, "q") && cancelled(host))
        return -3;
    if (mj_get(args, "q") && !receive(state, args, tick))
        return 0;
    if (packets) {
        if (packets->tag != MT_EDGE_ARRAY || packets->n > GRAPH_AGE)
            return 0;
        for (size_t i = 0; i < packets->n; ++i) {
            const MJ *packet = packets->values[i];
            if (cancelled(host))
                return -3;
            if (packet->n != 2 || !mj_get(packet, "source_tick") || !receive(state, packet, tick))
                return 0;
        }
    }
    if (state->source < 0 || tick - state->source > cap || (phase && phase->tag != MT_EDGE_TEXT))
        return 0;
    double rate[3] = {0}, rate_d[3] = {0}, dt = scalar(spec, "dt", NAN), force = scalar(args, "force_n", 0);
    Quat q, q_d, relative;
    if (!isfinite(force) || !(dt > 0) || !vector(mj_get(args, "q_d"), 4, q_d) || !normalize(q_d, 4, 1) ||
        (mj_get(args, "rate") && !vector(mj_get(args, "rate"), 3, rate)) ||
        (mj_get(args, "rate_d") && !vector(mj_get(args, "rate_d"), 3, rate_d)))
        return 0;
    int hinge = mj_equal_text(mj_get(spec, "kinematics"), "zyx_hinge"), use_prediction;
    memcpy(q, state->q, sizeof q);
    if (!flag(mj_get(spec, "predict"), &use_prediction))
        return 0;
    if (use_prediction) {
        int status = predict(q, state, tick, cap, dt, hinge, host);
        if (status != 1)
            return status;
    }
    product(q_d, q, relative, 4, 0, 1);
    orient(relative, NULL);
    double sine = norm(relative + 1, 3), angle = 2 * atan2(sine, relative[0]);
    double world[3], e[3], torque[3];
    for (int i = 0; i < 3; ++i)
        world[i] = relative[i + 1] * (sine ? angle / sine : 0);
    if (hinge) {
        double euler[3], axis[3];
        angles(q, euler, axis);
        e[0] = world[2];
        e[1] = -sin(euler[0]) * world[0] + cos(euler[0]) * world[1];
        e[2] = dot(axis, world, 3);
    } else {
        Quat v = {0, world[0], world[1], world[2]};
        product(q, v, v, 4, 1, 0);
        product(v, q, v, 4, 0, 0);
        memcpy(e, v + 1, sizeof e);
    }
    double kp = scalar(spec, "attitude_kp", NAN), kd = scalar(spec, "rate_kd", NAN),
           limit = scalar(spec, "torque_limit", NAN);
    int saturated = 0;
    for (int i = 0; i < 3; i++)
        torque[i] = clamp(kp * e[i] + kd * (rate_d[i] - rate[i]), limit, &saturated);
    MJ *loop = mj_get(spec, "force_loop"), *active = mj_get(loop, "active_phase");
    if (active && active->tag == MT_EDGE_TEXT && phase && active->n == phase->n &&
        !memcmp(phase->str, active->str, phase->n)) {
        double increment = scalar(loop, "ki", NAN) * dt * (force - scalar(loop, "target_n", NAN));
        state->offset = clamp(state->offset + increment, scalar(loop, "offset_limit_m", NAN), &saturated);
    } else
        state->offset = 0;
    state->tick = tick;
    state->rates[tick % cap].tick = tick;
    memcpy(state->rates[tick % cap].xyz, rate, sizeof rate);
    return add_field(out, "torque", numbers(torque, 3)) && add_field(out, "t0", mj_num(torque[0])) &&
           add_field(out, "t1", mj_num(torque[1])) && add_field(out, "t2", mj_num(torque[2])) &&
           add_field(out, "q_pred", numbers(q, 4)) &&
           add_field(out, "error_deg", mj_num(norm(world, 3) * radians_to_degrees)) &&
           add_field(out, "z_offset_m", mj_num(state->offset)) &&
           add_field(out, "age_ticks", integer_field(tick - state->source)) &&
           add_field(out, "source_tick", integer_field(state->source)) &&
           add_field(out, "saturated", mj_bool(saturated));
}
static int graph_args(const MJ *args, const char *const *keys) {
    for (size_t i = 0; i < args->n; i++) {
        size_t k = 0;
        while (keys[k] && !mj_equal_text(args->keys[i], keys[k]))
            ++k;
        if (!keys[k])
            return 0;
    }
    return 1;
}
/* Commit only a finite, successful update. No state is shared across runs. */
static int graph_run(GraphSession *s, GraphSlot *slot, const MJ *args, MJ **result, mt_edge_host *host) {
    static const char *const graph_keys[] = {"obs", "in_world", "frame", "reset", "packets", NULL};
    static const char *const attitude_keys[] = {
        "tick", "source_tick", "q", "q_d", "rate", "rate_d", "force_n", "phase", "packets", "reset", NULL};
    static const char *const planar_keys[] = {"states", "root", "node", "pose", NULL};
    static const char *const lti_keys[] = {"states", NULL};
    const MJ *spec = slot->spec, *g = slot->analysis, *mode = mj_get(spec, "mode");
    int wrist = mj_equal_text(mode, "attitude_force"), reset, cap = 0;
    if (!flag(mj_get(args, "reset"), &reset) ||
        (wrist && !bounded_int(mj_get(spec, "max_age_ticks"), 1, GRAPH_AGE, &cap)))
        return -1;
    if (cancelled(host))
        return -3;
    size_t bytes = sizeof(GraphState) + cap * sizeof(GraphRate);
    GraphState *previous = reset ? NULL : graph_current(s, slot);
    GraphState *next = calloc(1, bytes);
    MJ *out = container(MT_EDGE_OBJECT, 20);
    int success = 0;
    if (!next || !add_field(out, "result", mj_text("OK", 2)))
        goto finish;
    if (previous)
        memcpy(next, previous, bytes);
    else {
        next->source = next->tick = -1;
        for (int i = 0; i < cap; i++)
            next->rates[i].tick = -1;
    }
    if (!slot->control && graph_args(args, graph_keys))
        success = gain_graph(g, args, next, out, host);
    else if (wrist && graph_args(args, attitude_keys))
        success = attitude(spec, args, next, cap, out, host);
    else if (mj_equal_text(mode, "planar_formation") && graph_args(args, planar_keys))
        success = planar(spec, g, args, out);
    else if (mj_equal_text(mode, "lti_consensus") && graph_args(args, lti_keys))
        success = lti(spec, g, args, out, host);
finish:
    if (success == 1) {
        free(slot->state);
        slot->state = next;
        *result = out;
        return 0;
    }
    free(next);
    mj_drop(out);
    return success == -3 ? -3 : -1;
}
#endif
