/* Single-invocation simulation host for ABI v1. No physical drivers.
 * Wire format and fixture generator: pymybot/edge/bridge.py. */
#include "mybot_rt.h"
#include <float.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#ifndef MT_EDGE_FIXTURE
#define MT_EDGE_FIXTURE 0
#endif

#if MT_EDGE_FIXTURE
#include "fixture.h"
#endif

_Static_assert(MT_ABI_VERSION == 1 && sizeof(double) == 8 && DBL_MANT_DIG == 53, "ABI mismatch");
enum { TICKET = 64, HEADER = 1 + TICKET + 4, REQUEST = 4096, REPLY = 16384 };

typedef struct {
    unsigned char ticket[TICKET];
    uint32_t calls, records;
    int failed;
#if MT_EDGE_FIXTURE
    size_t cursor;
#else
    unsigned char reply[REPLY];
#endif
    unsigned char request[REQUEST];
} Session;

static void encode(unsigned char *p, uint32_t n) {
    p[0] = (unsigned char)(n >> 24);
    p[1] = (unsigned char)(n >> 16);
    p[2] = (unsigned char)(n >> 8);
    p[3] = (unsigned char)n;
}

static uint32_t decode(const unsigned char *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

static int send_record(Session *s, char kind, uint32_t index, const void *body, size_t n) {
    unsigned char prefix[4 + HEADER];
    if (s->failed || n > 8u * 1024 * 1024 || s->records == UINT32_MAX) return 0;
    encode(prefix, (uint32_t)(HEADER + n));
    prefix[4] = (unsigned char)kind;
    memcpy(prefix + 5, s->ticket, TICKET);
    encode(prefix + 5 + TICKET, index);
    if (fwrite(prefix, 1, sizeof prefix, stdout) != sizeof prefix ||
        fwrite(body, 1, n, stdout) != n || fflush(stdout)) return 0;
    s->records++;
    return 1;
}

static int append_string(unsigned char *p, size_t *used, const char *str, size_t n) {
    if (REQUEST - *used < 4 || n > REQUEST - *used - 4) return 0;
    encode(p + *used, (uint32_t)n);
    memcpy(p + *used + 4, str, n);
    *used += 4 + n;
    return 1;
}

#if MT_EDGE_FIXTURE
/* Fixture records are immutable length-prefixed request/receipt pairs.
 * Compare exact bytes except for finite binary64 arguments. */
static const unsigned char *next_record(Session *s, size_t *n) {
    if (sizeof mt_fixture_data - s->cursor < 4) return NULL;
    *n = decode(mt_fixture_data + s->cursor);
    s->cursor += 4;
    if (!*n || *n > sizeof mt_fixture_data - s->cursor) return NULL;
    s->cursor += *n;
    return mt_fixture_data + s->cursor - *n;
}
#else
static int receive_reply(Session *s, mt_receipt *r) {
    unsigned char prefix[4 + HEADER];
    if (fread(prefix, 1, sizeof prefix, stdin) != sizeof prefix) return 0;
    uint32_t size = decode(prefix);
    if (size <= HEADER || size > HEADER + REPLY || prefix[4] != 'A' ||
        memcmp(prefix + 5, s->ticket, TICKET) || decode(prefix + 5 + TICKET) != s->calls) return 0;
    r->size = size - HEADER;
    r->json = (const char *)s->reply;
    return fread(s->reply, 1, r->size, stdin) == r->size;
}
#endif

static int32_t play(void *userdata, const char *device, size_t count, const mt_edge_param *params,
                    mt_receipt *r) {
    Session *s = userdata;
    unsigned char *p = s->request;
    size_t n = 0;
    if (s->failed || s->calls == UINT32_MAX || !append_string(p, &n, device, strlen(device))) return 1;
#if MT_EDGE_FIXTURE
    size_t length = 0, checked = 0;
    const unsigned char *expected = next_record(s, &length);
    if (!expected || length > REQUEST) return 1;
#endif
    for (size_t i = 0; i < count; i++) {
        mt_edge_value v = params[i].value;
        if (!append_string(p, &n, params[i].name, params[i].name_size) || n == REQUEST) return 1;
        if (v.tag == MT_EDGE_NUM) {
            p[n++] = 'n';
            if (!isfinite(v.number) || REQUEST - n < 8) return 1;
#if MT_EDGE_FIXTURE
            if (n + 8 > length || memcmp(expected + checked, p + checked, n - checked)) return 1;
            double want;
            memcpy(&want, expected + n, 8);
            if (!isfinite(want) || fabs(want - v.number) > 1e-10) return 1;
            checked = n + 8;
#endif
            memcpy(p + n, &v.number, 8);
            n += 8;
        } else if (v.tag == MT_EDGE_TEXT) {
            p[n++] = 't';
            if (!append_string(p, &n, v.text, v.size)) return 1;
        } else if (v.tag == MT_EDGE_BOOL) {
            p[n++] = v.number ? '1' : '0';
        } else return 1;
    }
    if (!send_record(s, 'D', ++s->calls, p, n)) return 1;
#if MT_EDGE_FIXTURE
    if (length != n || memcmp(expected + checked, p + checked, n - checked)) return 1;
    r->json = (const char *)next_record(s, &r->size);
    if (!r->json || r->size > REPLY) return 1;
#else
    if (!receive_reply(s, r)) return 1;
#endif
    return send_record(s, 'A', s->calls, r->json, r->size) ? 0 : 1;
}

static void output(void *userdata, const char *text, size_t n, int echo) {
    Session *s = userdata;
    if (!send_record(s, echo ? 'E' : 'R', s->records + 1, text, n)) s->failed = 1;
}

static int32_t budget(void *userdata) {
    return ((Session *)userdata)->failed;
}

/* Cross the same vtable as a compiled action, exercising an argument
 * that would lose precision in binary32 and both returned doubles. */
static int32_t probe(mt_rt *rt, mt_frame *frame, int32_t a, int32_t b, const char *s, const char *t,
                     double x, double *out) {
    if (rt->abi_version != MT_ABI_VERSION || frame || a != 7 || b != -3 || s || t) return -4;
    out[0] = -x;
    out[1] = x - 1.0;
    return 0;
}

static int selftest(void) {
    mt_rt rt;
    mt_vtable ops = {.push_f64 = probe};
    double out[2] = {0};
    mt_rt_init(&rt, NULL, &ops);
    if (rt.ops.push_f64(&rt, NULL, 7, -3, NULL, NULL, 0x1.0000000000001p0, out) ||
        out[0] != -0x1.0000000000001p0 || out[1] != 0x1p-52) return 4;
    return fputs("OK\n", stdout) < 0 || fflush(stdout) ? 4 : 0;
}

int main(void) {
    static Session session;
    memset(&session, 0, sizeof session);
    const uint16_t endian = 1;
    if (*(const unsigned char *)&endian != 1 || !mt_edge_schema() || !mt_program_json()) return 4;
#ifdef MT_EDGE_COMMAND
    const char *command = MT_EDGE_COMMAND;
#else
    char command[16];
    if (!fgets(command, sizeof command, stdin)) return 4;
    char *lf = strchr(command, '\n');
    if (!lf) return 4;
    *lf = 0;
#endif
    if (!strcmp(command, "SELFTEST")) return selftest();
    if (strcmp(command, MT_EDGE_FIXTURE ? "FIXTURE" : "RUN")) return 4;
#ifndef MT_EDGE_COMMAND
    if (fread(session.ticket, 1, TICKET, stdin) != TICKET) return 4;
#endif
    mt_edge_host host = {.userdata = &session, .play = play, .budget = budget, .output = output};
    int status = mt_run_edge(&host);
#if MT_EDGE_FIXTURE
    if (!status && session.cursor != sizeof mt_fixture_data) status = 2;
#endif
    unsigned char code = (unsigned char)status;
    if (!send_record(&session, 'T', session.records, &code, 1)) return 4;
    return status;
}
