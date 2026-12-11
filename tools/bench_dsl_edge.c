/* Recording HAL shared by the full edge benchmark and its numeric ABI baseline. */
#define _POSIX_C_SOURCE 200809L
#include "mybot_rt.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define MAX_CALLS 10000
#ifdef MT_BENCH_TYPED
typedef struct {
    int second;
    double position;
} Sample;
#endif
typedef struct {
#ifdef MT_BENCH_TYPED
    Sample receipt_samples[MAX_CALLS], output_samples[MAX_CALLS];
    mt_edge_param fields[2];
#else
    char receipts[MAX_CALLS][128];
#ifndef MT_BENCH_NUMERIC
    char emitted[MAX_CALLS][128];
#endif
#endif
    size_t calls;
    size_t outputs;
    int invalid;
} Trace;

#ifndef MT_BENCH_TYPED
static int record(Trace *trace, const char *device, const char *key, double value) {
    if (trace->calls == MAX_CALLS || strcmp(key, "position") ||
        (strcmp(device, "servo") && strcmp(device, "second"))) {
        return 1;
    }
    char *row = trace->receipts[trace->calls++];
    int size =
        snprintf(row, sizeof(trace->receipts[0]), "{\"device\":\"%s\",\"position\":%.17g}", device, value);
    return size < 0 || (size_t)size >= sizeof(trace->receipts[0]);
}

#endif
#ifdef MT_BENCH_TYPED
static int sample(const char *device, double position, Sample *out) {
    if (!strcmp(device, "servo")) {
        out->second = 0;
    } else if (!strcmp(device, "second")) {
        out->second = 1;
    } else {
        return 0;
    }
    out->position = position;
    return 1;
}
static int32_t play(void *user, const char *device, size_t n, const mt_edge_param *p, mt_receipt *r) {
    Trace *trace = user;
    if (n != 1 || trace->calls == MAX_CALLS || strcmp(p->name, "position") || p->value.tag != MT_EDGE_NUM ||
        !sample(device, p->value.number, &trace->receipt_samples[trace->calls])) {
        return 1;
    }
    ++trace->calls;
    trace->fields[0] =
        (mt_edge_param){.name = "device",
                        .name_size = 6,
                        .value = {.tag = MT_EDGE_TEXT, .text = device, .size = strlen(device)}};
    trace->fields[1] = (mt_edge_param){.name = "position", .name_size = 8, .value = p->value};
    r->fields = trace->fields;
    r->count = 2;
    return 0;
}
static void observed(void *user, const mt_edge_param *fields, size_t n) {
    Trace *trace = user;
    if (trace->outputs >= trace->calls || n != 2 || fields[0].name_size != 6 ||
        memcmp(fields[0].name, "device", 6) || fields[0].value.tag != MT_EDGE_TEXT ||
        fields[1].name_size != 8 || memcmp(fields[1].name, "position", 8) ||
        fields[1].value.tag != MT_EDGE_NUM ||
        !sample(fields[0].value.text, fields[1].value.number, &trace->output_samples[trace->outputs])) {
        trace->invalid = 1;
        return;
    }
    ++trace->outputs;
}
static int run(Trace *trace) {
    mt_edge_host host = {.userdata = trace, .play = play, .output_fields = observed};
    int result = mt_run_edge(&host);
    return result ? result : trace->invalid || trace->outputs != trace->calls;
}
static void print_sample(size_t i, Sample s) {
    printf("%s{\"device\":\"%s\",\"position\":%.17g}", i ? "," : "", s.second ? "second" : "servo",
           s.position);
}
#elif defined(MT_BENCH_NUMERIC)
static int32_t play(void *context, const char *device, size_t count, const mt_param *p) {
    return count != 1 || record(context, device, p[0].name, p[0].value);
}
static int run(Trace *trace) { return mt_run_numeric(trace, NULL, play); }
#else
static int32_t play(void *context, const char *device, size_t count, const mt_edge_param *p,
                    mt_receipt *receipt) {
    Trace *trace = context;
    if (count != 1 || p[0].value.tag != MT_EDGE_NUM || record(trace, device, p[0].name, p[0].value.number)) {
        return 1;
    }
    receipt->json = trace->receipts[trace->calls - 1];
    receipt->size = strlen(receipt->json);
    return 0;
}
static void observe(void *context, const char *json, size_t length, int echo) {
    Trace *trace = context;
    /* All four workloads return exactly one ordinary receipt per driver call. */
    if (echo || !json || !length || trace->outputs >= trace->calls || length >= sizeof(trace->emitted[0])) {
        trace->invalid = 1;
        return;
    }
    memcpy(trace->emitted[trace->outputs], json, length);
    trace->emitted[trace->outputs][length] = '\0';
    ++trace->outputs;
}
static int run(Trace *trace) {
#ifdef MT_BENCH_HAL_ONLY
    /* Match the trajectory driver and output collector with no action engine.
     * Calling through a volatile pointer preserves the public HAL boundary. */
    int32_t (*volatile callback)(void *, const char *, size_t, const mt_edge_param *, mt_receipt *) = play;
    for (size_t i = 0; i < 5000; ++i) {
        mt_edge_param p = {
            .name = "position", .name_size = 8, .value = {.tag = MT_EDGE_NUM, .number = (double)(i % 181)}};
        mt_receipt r = {0};
        if (callback(trace, "servo", 1, &p, &r)) {
            return 1;
        }
        observe(trace, r.json, r.size, 0);
    }
    return trace->invalid || trace->outputs != trace->calls;
#else
    mt_edge_host host = {.userdata = trace, .play = play, .output = observe};
    int result = mt_run_edge(&host);
    return result ? result : trace->invalid || trace->outputs != trace->calls;
#endif
}
#endif

static int64_t monotonic_ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) {
        exit(2);
    }
    return (int64_t)t.tv_sec * INT64_C(1000000000) + t.tv_nsec;
}

int main(int argc, char **argv) {
    int repeats = argc == 2 ? atoi(argv[1]) : 0;
    if (repeats < 1) {
        return 2;
    }
    Trace *trace = calloc(1, sizeof(*trace));
    if (!trace) {
        return 2;
    }
    int status = 0;
    printf("{\"samples_ms\":[");
    for (int i = 0; i < repeats; ++i) {
        trace->calls = trace->outputs = 0;
        int64_t start = monotonic_ns();
        status = run(trace);
        int64_t elapsed = monotonic_ns() - start;
        printf("%s%.6f", i ? "," : "", (double)elapsed / 1e6);
        if (status) {
            break;
        }
    }
    printf("],\"status\":%d,\"trace\":[", status);
    for (size_t i = 0; i < trace->calls; ++i) {
#ifdef MT_BENCH_TYPED
        print_sample(i, trace->receipt_samples[i]);
#else
        printf("%s%s", i ? "," : "", trace->receipts[i]);
#endif
    }
#ifndef MT_BENCH_NUMERIC
    printf("],\"outputs\":[");
    for (size_t i = 0; i < trace->outputs; ++i) {
#ifdef MT_BENCH_TYPED
        print_sample(i, trace->output_samples[i]);
#else
        printf("%s%s", i ? "," : "", trace->emitted[i]);
#endif
    }
#endif
    puts("]}");
    free(trace);
    return 0;
}
