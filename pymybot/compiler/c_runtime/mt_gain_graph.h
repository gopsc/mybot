/* Private per-run storage of edge graph/control instances. The session owns
 * its slots; each slot references a copy-on-write snapshot. No ABI changes. */
#ifndef MT_GAIN_GRAPH_H
#define MT_GAIN_GRAPH_H
#include "mt_json.h"

typedef struct GraphState GraphState;
typedef struct {
    const MJ *name, *spec, *analysis;
    GraphState *state;
    int control;
} GraphSlot;

typedef struct GraphSession {
    struct GraphSession *parent;
    size_t count;
    GraphSlot *slots;
} GraphSession;
#endif
