/* Bounded UTF-8 JSON reader and immutable path-copy updates (C11). */
#include "mt_json.h"
#include <float.h>
#include <math.h>
#include <inttypes.h>
#include <locale.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdatomic.h>
#include <string.h>

char *mj_copy(const char *s, size_t n) {
    if (n == SIZE_MAX) {
        return NULL;
    }
    char *p = malloc(n + 1);
    if (p) {
        memcpy(p, s, n);
        p[n] = 0;
    }
    return p;
}
static MJ *node(enum mt_edge_tag k) {
    MJ *v = calloc(1, sizeof(*v));
    if (v) {
        v->tag = k;
        v->refs = 1;
    }
    return v;
}
MJ *mj_retain(MJ *v) {
    if (v) {
        ++v->refs;
    }
    return v;
}
void mj_drop(MJ *v) {
    if (!v || --v->refs) {
        return;
    }
    if (v->values) {
        for (size_t i = 0; i < v->n; ++i) {
            mj_drop(v->values[i]);
            if (v->keys) {
                mj_drop(v->keys[i]);
            }
        }
    }
    free(v->keys);
    free(v->values);
    free(v->str);
    free(v);
}
MJ *mj_num(double n) {
    if (!isfinite(n)) {
        return NULL;
    }
    MJ *v = node(MT_EDGE_NUM);
    if (v) {
        v->num = n;
    }
    return v;
}
MJ *mj_bool(int b) {
    MJ *v = node(MT_EDGE_BOOL);
    if (v) {
        v->num = b != 0;
    }
    return v;
}
MJ *mj_text(const char *s, size_t n) {
    MJ *v = node(MT_EDGE_TEXT);
    if (v && !(v->str = mj_copy(s, n))) {
        mj_drop(v);
        return NULL;
    }
    if (v) {
        v->n = n;
    }
    return v;
}
MJ *mj_field(const MJ *v, const char *k, size_t n) {
    if (v && v->tag == MT_EDGE_OBJECT) {
        for (size_t i = 0; i < v->n; ++i) {
            if (v->keys[i]->n == n && !memcmp(v->keys[i]->str, k, n)) {
                return v->values[i];
            }
        }
    }
    return NULL;
}
MJ *mj_get(const MJ *v, const char *k) { return mj_field(v, k, strlen(k)); }
MJ *mj_at(const MJ *v, size_t i) { return v && v->tag == MT_EDGE_ARRAY && i < v->n ? v->values[i] : NULL; }
int mj_equal_text(const MJ *v, const char *s) {
    return v && v->tag == MT_EDGE_TEXT && strlen(s) == v->n && !memcmp(v->str, s, v->n);
}
static int add(MJ *v, MJ *key, MJ *value) {
    if (v->capacity == v->n) {
        size_t n = v->capacity ? v->capacity * 2 : 4;
        if (n > SIZE_MAX / sizeof(MJ *)) {
            return 0;
        }
        MJ **p = realloc(v->values, n * sizeof(*p));
        if (!p) {
            return 0;
        }
        v->values = p;
        if (key) {
            p = realloc(v->keys, n * sizeof(*p));
            if (!p) {
                return 0;
            }
            v->keys = p;
        }
        v->capacity = n;
    }
    if (key) {
        v->keys[v->n] = mj_retain(key);
    }
    v->values[v->n++] = mj_retain(value);
    return 1;
}
MJ *mj_replace(const MJ *v, MJ *const *path, size_t count, MJ *value) {
    if (!count) {
        return mj_retain(value);
    }
    MJ *k = path[0];
    if (!v || (k->tag == MT_EDGE_TEXT ? v->tag != MT_EDGE_OBJECT : v->tag != MT_EDGE_ARRAY)) {
        return NULL;
    }
    size_t index = v->n;
    for (size_t i = 0; i < v->n; ++i) {
        if ((k->tag == MT_EDGE_TEXT && k->n == v->keys[i]->n && !memcmp(k->str, v->keys[i]->str, k->n)) ||
            (k->tag == MT_EDGE_NUM && (double)i == k->num)) {
            index = i;
            break;
        }
    }
    if (index == v->n) {
        return NULL;
    }
    MJ *changed = mj_replace(v->values[index], path + 1, count - 1, value);
    MJ *copy = changed ? node(v->tag) : NULL;
    if (copy) {
        for (size_t i = 0; i < v->n; ++i) {
            if (!add(copy, v->keys ? v->keys[i] : NULL, i == index ? changed : v->values[i])) {
                mj_drop(copy);
                copy = NULL;
                break;
            }
        }
    }
    mj_drop(changed);
    return copy;
}
typedef struct {
    char *p;
    size_t n, cap, max;
} Buffer;
static int put(Buffer *b, const char *s, size_t n) {
    if (n > b->max - b->n) {
        return 0;
    }
    if (b->n + n + 1 > b->cap) {
        size_t cap = b->cap ? b->cap * 2 : 64;
        if (cap < b->n + n + 1) {
            cap = b->n + n + 1;
        }
        char *p = realloc(b->p, cap);
        if (!p) {
            return 0;
        }
        b->p = p;
        b->cap = cap;
    }
    memcpy(b->p + b->n, s, n);
    b->n += n;
    b->p[b->n] = 0;
    return 1;
}
typedef struct {
    const char *p, *end;
    unsigned limit;
} Parser;
static void ws(Parser *p) {
    while (p->p < p->end && strchr(" \t\n\r", *p->p) && *p->p) {
        ++p->p;
    }
}
static int take(Parser *p, char c) {
    if (p->p == p->end || *p->p != c) {
        return 0;
    }
    ++p->p;
    return 1;
}
static int hex4(Parser *p, unsigned *out) {
    if (p->end - p->p < 4) {
        return 0;
    }
    unsigned value = 0;
    for (int i = 0; i < 4; ++i) {
        char c = *p->p++;
        unsigned n;
        if (c >= '0' && c <= '9') {
            n = c - '0';
        } else if (c >= 'a' && c <= 'f') {
            n = c - 'a' + 10;
        } else if (c >= 'A' && c <= 'F') {
            n = c - 'A' + 10;
        } else {
            return 0;
        }
        value = (value << 4) | n;
    }
    *out = value;
    return 1;
}
static int utf8(const char *p, size_t left, unsigned *cp) {
    unsigned a = (unsigned char)p[0], n;
    if (a < 128) {
        *cp = a;
        return 1;
    }
    if (a >= 0xc2 && a <= 0xdf) {
        n = 2;
    } else if (a >= 0xe0 && a <= 0xef) {
        n = 3;
    } else if (a >= 0xf0 && a <= 0xf4) {
        n = 4;
    } else {
        return 0;
    }
    if (n > left) {
        return 0;
    }
    unsigned value = a & (127u >> n);
    for (unsigned i = 1; i < n; ++i) {
        a = (unsigned char)p[i];
        if ((a & 192) != 128) {
            return 0;
        }
        value = (value << 6) | (a & 63);
    }
    if ((n == 3 && value < 2048) || (n == 4 && value < 65536) || (value >= 0xd800 && value <= 0xdfff) ||
        value > 0x10ffff) {
        return 0;
    }
    *cp = value;
    return (int)n;
}
int mj_valid_utf8(const char *text, size_t n) {
    for (size_t i = 0; i < n;) {
        unsigned cp;
        int bytes = utf8(text + i, n - i, &cp);
        if (!bytes) {
            return 0;
        }
        i += (size_t)bytes;
    }
    return 1;
}
static int whitespace(unsigned c) {
    return (c >= 9 && c <= 13) || (c >= 28 && c <= 32) || c == 0x85 || c == 0xa0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200a) || c == 0x2028 || c == 0x2029 || c == 0x202f || c == 0x205f ||
           c == 0x3000;
}
int mj_success_status(const MJ *value) {
    if (!value || value->tag != MT_EDGE_TEXT) {
        return 0;
    }
    int seen = 0;
    for (size_t i = 0; i < value->n;) {
        unsigned cp;
        int bytes = utf8(value->str + i, value->n - i, &cp);
        if (!bytes) {
            return 0;
        }
        i += (size_t)bytes;
        if (whitespace(cp) && seen != 1) {
            continue;
        }
        if ((seen == 0 && cp == 'O') || (seen == 1 && cp == 'K')) {
            ++seen;
        } else {
            return 0;
        }
    }
    return seen == 2;
}
static int unicode(Buffer *b, unsigned c) {
    char a[4];
    size_t n;
    if (c < 128) {
        a[0] = (char)c;
        n = 1;
    } else if (c < 2048) {
        a[0] = (char)(192 | (c >> 6));
        a[1] = (char)(128 | (c & 63));
        n = 2;
    } else if (c < 65536) {
        a[0] = (char)(224 | (c >> 12));
        a[1] = (char)(128 | ((c >> 6) & 63));
        a[2] = (char)(128 | (c & 63));
        n = 3;
    } else {
        a[0] = (char)(240 | (c >> 18));
        a[1] = (char)(128 | ((c >> 12) & 63));
        a[2] = (char)(128 | ((c >> 6) & 63));
        a[3] = (char)(128 | (c & 63));
        n = 4;
    }
    return put(b, a, n);
}
static MJ *string_value(Parser *p) {
    size_t available = (size_t)(p->end - p->p);
    Buffer b = {.max = available < MJ_LIMIT ? available : MJ_LIMIT};
    if (!take(p, '"')) {
        return NULL;
    }
    while (p->p < p->end) {
        if (take(p, '"')) {
            MJ *v = mj_text(b.p ? b.p : "", b.n);
            free(b.p);
            return v;
        }
        if (take(p, '\\')) {
            if (p->p == p->end) {
                break;
            }
            char c = *p->p++;
            if (c == 'u') {
                unsigned u, w;
                if (!hex4(p, &u)) {
                    break;
                }
                if (u >= 0xd800 && u <= 0xdbff) {
                    if (!take(p, '\\') || !take(p, 'u') || !hex4(p, &w) || w < 0xdc00 || w > 0xdfff) {
                        break;
                    }
                    u = 65536 + ((u - 0xd800) << 10) + (w - 0xdc00);
                } else if (u >= 0xdc00 && u <= 0xdfff) {
                    break;
                }
                if (!unicode(&b, u)) {
                    break;
                }
            } else {
                const char *from = "\\\"/bfnrt", *to = "\\\"/\b\f\n\r\t";
                const char *k = c ? strchr(from, c) : NULL;
                if (!k || !put(&b, to + (k - from), 1)) {
                    break;
                }
            }
        } else {
            unsigned cp;
            int n = utf8(p->p, (size_t)(p->end - p->p), &cp);
            if (!n || cp < 32 || !put(&b, p->p, (size_t)n)) {
                break;
            }
            p->p += n;
        }
    }
    free(b.p);
    return NULL;
}
static int digit(char c) { return c >= '0' && c <= '9'; }
static MJ *number(Parser *p) {
    const char *s = p->p;
    take(p, '-');
    if (!take(p, '0')) {
        if (p->p == p->end || !digit(*p->p)) {
            return NULL;
        }
        while (p->p < p->end && digit(*p->p)) {
            ++p->p;
        }
    }
    int integer = 1;
    if (take(p, '.')) {
        integer = 0;
        if (p->p == p->end || !digit(*p->p)) {
            return NULL;
        }
        while (p->p < p->end && digit(*p->p)) {
            ++p->p;
        }
    }
    if (take(p, 'e') || take(p, 'E')) {
        integer = 0;
        if (!take(p, '-')) {
            take(p, '+');
        }
        if (p->p == p->end || !digit(*p->p)) {
            return NULL;
        }
        while (p->p < p->end && digit(*p->p)) {
            ++p->p;
        }
    }
    char *text = mj_copy(s, (size_t)(p->p - s));
    if (!text) {
        return NULL;
    }
    /* JSON always uses a dot. strtod follows the embedding controller's
     * LC_NUMERIC, which an action must never change process-wide. */
    char *localized = text;
    char *dot = strchr(text, '.');
    if (dot) {
        const char *separator = localeconv()->decimal_point;
        if (strcmp(separator, ".")) {
            size_t prefix = (size_t)(dot - text), sep = strlen(separator);
            localized = malloc(strlen(text) + sep);
            if (!localized) {
                free(text);
                return NULL;
            }
            memcpy(localized, text, prefix);
            memcpy(localized + prefix, separator, sep);
            strcpy(localized + prefix + sep, dot + 1);
        }
    }
    char *end;
    double x = strtod(localized, &end);
    MJ *v = *end ? NULL : mj_num(x);
    if (localized != text) {
        free(localized);
    }
    if (v && integer && !(x == 0 && text[0] == '-')) {
        v->str = text;
        return v;
    }
    if (v && integer) {
        v->str = mj_copy("0", 1);
        v->num = 0;
    }
    free(text);
    return v;
}
static MJ *parse(Parser *p, unsigned depth) {
    ws(p);
    if (p->p == p->end || depth > p->limit) {
        return NULL;
    }
    if (*p->p == '"') {
        return string_value(p);
    }
    if (*p->p == '-' || digit(*p->p)) {
        return number(p);
    }
    if (*p->p == '{' || *p->p == '[') {
        int obj = *p->p++ == '{';
        char close = obj ? '}' : ']';
        MJ *v = node(obj ? MT_EDGE_OBJECT : MT_EDGE_ARRAY);
        if (!v) {
            return NULL;
        }
        ws(p);
        if (take(p, close)) {
            return v;
        }
        do {
            ws(p);
            MJ *k = obj ? string_value(p) : NULL;
            ws(p);
            if (obj && (!k || depth + 1 > p->limit || mj_field(v, k->str, k->n) || !take(p, ':'))) {
                mj_drop(k);
                break;
            }
            MJ *child = parse(p, depth + 1);
            int success = child && add(v, k, child);
            mj_drop(k);
            mj_drop(child);
            if (!success) {
                break;
            }
            ws(p);
            if (take(p, close)) {
                return v;
            }
        } while (take(p, ','));
        mj_drop(v);
        return NULL;
    }
    const char *words[] = {"true", "false", "null"};
    for (int i = 0; i < 3; ++i) {
        size_t n = strlen(words[i]);
        if ((size_t)(p->end - p->p) >= n && !memcmp(p->p, words[i], n)) {
            p->p += n;
            return i == 2 ? node(MT_EDGE_NULL) : mj_bool(i == 0);
        }
    }
    return NULL;
}
static MJ *read_document(const char *s, size_t n, unsigned limit) {
    Parser p = {s, s + n, limit};
    MJ *v = parse(&p, 0);
    ws(&p);
    if (p.p != p.end) {
        mj_drop(v);
        v = NULL;
    }
    return v;
}
MJ *mj_parse(const char *s, size_t n, unsigned limit) {
    return s && n <= MJ_LIMIT ? read_document(s, n, limit) : NULL;
}
MJ *mj_parse_schema(const char *s, size_t n) {
    /* This compiler-owned document can contain several maximum-size Struct
     * strings. Each decoded string and each user-supplied document remains
     * subject to its independent 8 MiB bound. */
    return s ? read_document(s, n, 32) : NULL;
}
/* Shortest decimal that rounds back to the same binary64, with ties to
 * even. At a power of two the rounding interval is asymmetric: the nearest
 * n-digit decimal can miss below the lower boundary while its successor fits. */
int mj_digits(double x, char digits[18], int *exponent) {
    double magnitude = fabs(x);
    int power;
    int asymmetric = frexp(magnitude, &power) == 0.5;
    for (int n = 1; n <= 17; ++n) {
        char scientific[64];
        snprintf(scientific, sizeof(scientific), "%.*e", n - 1, magnitude);
        double nearest = strtod(scientific, NULL);
        if (nearest != magnitude && !(asymmetric && nearest < magnitude)) {
            continue;
        }
        const char *suffix = strchr(scientific, 'e');
        if (!suffix) {
            return 0;
        }
        int e = atoi(suffix + 1);
        uint64_t significand = 0;
        for (const char *p = scientific; p < suffix; ++p) {
            if (digit(*p)) {
                significand = 10 * significand + (unsigned)(*p - '0');
            }
        }
        if (nearest != magnitude) {
            ++significand;
            snprintf(scientific, sizeof(scientific), "%" PRIu64 "e%d", significand, e + 1 - n);
            if (strtod(scientific, NULL) != magnitude) {
                continue;
            }
        }
        char decimal[24];
        int length = snprintf(decimal, sizeof(decimal), "%" PRIu64, significand);
        *exponent = e + length - n;
        while (length > 1 && decimal[length - 1] == '0') {
            --length;
        }
        if (length > 17) {
            return 0;
        }
        memcpy(digits, decimal, (size_t)length);
        digits[length] = 0;
        return length;
    }
    return 0;
}

static size_t number_text(double x, char text[64]) {
    if (fabs(x) <= 1000000000 && trunc(x) == x) {
        char rev[12];
        unsigned whole = (unsigned)fabs(x), i = 0;
        do {
            rev[i++] = (char)('0' + whole % 10);
            whole /= 10;
        } while (whole);
        size_t n = 0;
        if (signbit(x)) {
            text[n++] = '-';
        }
        while (i) {
            text[n++] = rev[--i];
        }
        text[n++] = '.';
        text[n++] = '0';
        return n;
    }
    char digits[18];
    int exponent;
    int n = mj_digits(x, digits, &exponent);
    if (!n) {
        return 0;
    }
    char *p = text;
    if (signbit(x)) {
        *p++ = '-';
    }
    if (exponent < -4 || exponent >= 16) {
        *p++ = digits[0];
        if (n > 1) {
            *p++ = '.';
            memcpy(p, digits + 1, (size_t)n - 1);
            p += n - 1;
        }
        p += snprintf(p, 12, "e%+03d", exponent);
    } else if (exponent < 0) {
        *p++ = '0';
        *p++ = '.';
        for (int i = -1; i > exponent; --i) {
            *p++ = '0';
        }
        memcpy(p, digits, (size_t)n);
        p += n;
    } else {
        for (int i = 0; i <= exponent; ++i) {
            *p++ = i < n ? digits[i] : '0';
        }
        *p++ = '.';
        if (exponent + 1 < n) {
            size_t tail = (size_t)(n - exponent - 1);
            memcpy(p, digits + exponent + 1, tail);
            p += tail;
        } else {
            *p++ = '0';
        }
    }
    return (size_t)(p - text);
}
static int dump_number(double x, Buffer *b) {
    char text[64];
    size_t n = number_text(x, text);
    return n && put(b, text, n);
}
static int dump(const MJ *v, Buffer *b, int ascii, unsigned depth) {
    if (!v || depth > 32) {
        return 0;
    }
    if (v->tag == MT_EDGE_NULL) {
        return put(b, "null", 4);
    }
    if (v->tag == MT_EDGE_BOOL) {
        return v->num ? put(b, "true", 4) : put(b, "false", 5);
    }
    if (v->tag == MT_EDGE_NUM) {
        if (v->str) {
            return put(b, v->str, strlen(v->str));
        }
        return dump_number(v->num, b);
    }
    if (v->tag == MT_EDGE_TEXT) {
        if (!put(b, "\"", 1)) {
            return 0;
        }
        for (size_t i = 0; i < v->n;) {
            unsigned cp;
            int n = utf8(v->str + i, v->n - i, &cp);
            if (!n) {
                return 0;
            }
            const char *escape = cp == '"'    ? "\\\""
                                 : cp == '\\' ? "\\\\"
                                 : cp == 8    ? "\\b"
                                 : cp == 9    ? "\\t"
                                 : cp == 10   ? "\\n"
                                 : cp == 12   ? "\\f"
                                 : cp == 13   ? "\\r"
                                              : NULL;
            if (escape) {
                if (!put(b, escape, 2)) {
                    return 0;
                }
            } else if (cp < 32 || (ascii && cp >= 127)) {
                char code[14];
                int len;
                if (cp < 65536) {
                    len = snprintf(code, sizeof(code), "\\u%04x", cp);
                } else {
                    cp -= 65536;
                    len = snprintf(code, sizeof(code), "\\u%04x\\u%04x", 0xd800 + (cp >> 10),
                                   0xdc00 + (cp & 1023));
                }
                if (!put(b, code, (size_t)len)) {
                    return 0;
                }
            } else if (!put(b, v->str + i, (size_t)n)) {
                return 0;
            }
            i += (size_t)n;
        }
        return put(b, "\"", 1);
    }
    int obj = v->tag == MT_EDGE_OBJECT;
    if (!put(b, obj ? "{" : "[", 1)) {
        return 0;
    }
    for (size_t i = 0; i < v->n; ++i) {
        if (i && !put(b, ",", 1)) {
            return 0;
        }
        if (obj && (!dump(v->keys[i], b, ascii, depth + 1) || !put(b, ":", 1))) {
            return 0;
        }
        if (!dump(v->values[i], b, ascii, depth + 1)) {
            return 0;
        }
    }
    return put(b, obj ? "}" : "]", 1);
}
char *mj_dump(const MJ *v, int ascii, size_t *size) {
    Buffer b = {.max = MJ_LIMIT};
    if (!dump(v, &b, ascii, 0)) {
        free(b.p);
        return NULL;
    }
    *size = b.n;
    return b.p;
}

/* Stream tokens into an optional caller-owned compact buffer. Small objects
 * keep their key spans inline. Large objects share a bounded collision table
 * across threads; ordinary HAL packets never acquire the wide-object lock.
 * The cold BSS table is sized by the 8 MiB wire limit. Every entry beyond
 * the inline keys consumes at least five input bytes. */
#ifndef MT_RECEIPT_KEY_SLOTS
#define MT_RECEIPT_KEY_SLOTS (1u << 21)
#endif
#if MT_RECEIPT_KEY_SLOTS < 16 || (MT_RECEIPT_KEY_SLOTS & (MT_RECEIPT_KEY_SLOTS - 1))
#error "MT_RECEIPT_KEY_SLOTS must be a power of two >= 16"
#endif
#define INLINE_KEYS 8
#ifndef MT_RECEIPT_LAZY_KEYS
static atomic_flag wide_lock = ATOMIC_FLAG_INIT;
static uint64_t wide_keys[MT_RECEIPT_KEY_SLOTS];
static uint32_t wide_epoch;
#endif
typedef struct {
    Parser input;
    const char *base;
    char *out;
    size_t cap;
    MJReceipt info;
    size_t mask, used_keys;
    uint64_t *keys;
    uint32_t epoch;
} Scanner;
typedef struct {
    const char *start, *end;
    int escaped;
} Key;
static int write_token(Scanner *s, const char *p, size_t n) {
    if (n > SIZE_MAX - s->info.bytes) {
        return 0;
    }
    if (s->out) {
        if (n > s->cap - s->info.bytes) {
            return 0;
        }
        memcpy(s->out + s->info.bytes, p, n);
    }
    s->info.bytes += n;
    return 1;
}
static void skip_ws(Scanner *s) {
    const char *p = s->input.p;
    while (p < s->input.end && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')) {
        ++p;
    }
    if (p != s->input.p) {
        s->info.canonical = 0;
    }
    s->input.p = p;
}
static int punctuation(Scanner *s, char c) {
    if (!take(&s->input, c)) {
        return 0;
    }
    return write_token(s, s->input.p - 1, 1);
}
/* Decode one JSON string character. The caller handles the closing quote. */
static int character(Parser *p, unsigned *cp) {
    if (p->p == p->end) {
        return 0;
    }
    if (*p->p != '\\') {
        int n = utf8(p->p, (size_t)(p->end - p->p), cp);
        if (!n || *cp < 32) {
            return 0;
        }
        p->p += n;
        return 1;
    }
    ++p->p;
    if (p->p == p->end) {
        return 0;
    }
    char c = *p->p++;
    if (c == 'u') {
        unsigned hi, lo;
        if (!hex4(p, &hi)) {
            return 0;
        }
        if (hi >= 0xd800 && hi <= 0xdbff) {
            if (!take(p, '\\') || !take(p, 'u') || !hex4(p, &lo) || lo < 0xdc00 || lo > 0xdfff) {
                return 0;
            }
            hi = 0x10000 + ((hi - 0xd800) << 10) + (lo - 0xdc00);
        } else if (hi >= 0xdc00 && hi <= 0xdfff) {
            return 0;
        }
        *cp = hi;
        return 1;
    }
    const char *names = "\\\"/bfnrt", *values = "\\\"/\b\f\n\r\t";
    const char *at = c ? strchr(names, c) : NULL;
    if (!at) {
        return 0;
    }
    *cp = (unsigned char)values[at - names];
    return 1;
}
static size_t encoded(unsigned cp, char out[8]) {
    const char *escape = cp == '"'    ? "\\\""
                         : cp == '\\' ? "\\\\"
                         : cp == 8    ? "\\b"
                         : cp == 9    ? "\\t"
                         : cp == 10   ? "\\n"
                         : cp == 12   ? "\\f"
                         : cp == 13   ? "\\r"
                                      : NULL;
    if (escape) {
        memcpy(out, escape, 2);
        return 2;
    }
    if (cp < 32) {
        snprintf(out, 8, "\\u%04x", cp);
        return 6;
    }
    if (cp < 128) {
        out[0] = (char)cp;
        return 1;
    }
    char *p = out;
    unsigned tail;
    if (cp < 2048) {
        *p++ = (char)(0xc0 | (cp >> 6));
        tail = 1;
    } else if (cp < 65536) {
        *p++ = (char)(0xe0 | (cp >> 12));
        tail = 2;
    } else {
        *p++ = (char)(0xf0 | (cp >> 18));
        tail = 3;
    }
    while (tail) {
        --tail;
        *p++ = (char)(0x80 | ((cp >> (tail * 6)) & 63));
    }
    return (size_t)(p - out);
}
static int scan_string(Scanner *s, Key *key, int *ok) {
    Parser *p = &s->input;
    if (!punctuation(s, '"')) {
        return 0;
    }
    if (key) {
        key->start = p->p;
    }
    int seen = 0;
    for (;;) {
        const char *start = p->p;
        while (p->p < p->end && (unsigned char)*p->p >= 32 && (unsigned char)*p->p < 128 && *p->p != '"' &&
               *p->p != '\\' && !ok) {
            ++p->p;
        }
        if (p->p > start && !write_token(s, start, (size_t)(p->p - start))) {
            return 0;
        }
        if (p->p == p->end) {
            return 0;
        }
        if (*p->p == '"') {
            if (key) {
                key->end = p->p;
            }
            if (ok) {
                *ok = seen == 2;
            }
            return punctuation(s, '"');
        }
        unsigned cp;
        start = p->p;
        if (!character(p, &cp)) {
            return 0;
        }
        if (ok) {
            if (whitespace(cp) && seen != 1) {
            } else if ((seen == 0 && cp == 'O') || (seen == 1 && cp == 'K')) {
                ++seen;
            } else {
                seen = 3;
            }
        }
        if (*start == '\\') {
            if (key) {
                key->escaped = 1;
            }
            char buf[8];
            size_t n = encoded(cp, buf);
            if (n != (size_t)(p->p - start) || memcmp(buf, start, n)) {
                s->info.canonical = 0;
            }
            if (!write_token(s, buf, n)) {
                return 0;
            }
        } else if (!write_token(s, start, (size_t)(p->p - start))) {
            return 0;
        }
    }
}
static int equal_key(Key a, Key b) {
    size_t na = (size_t)(a.end - a.start), nb = (size_t)(b.end - b.start);
    if (!a.escaped && !b.escaped) {
        return na == nb && !memcmp(a.start, b.start, na);
    }
    Parser p = {a.start, a.end, 0}, q = {b.start, b.end, 0};
    while (p.p < p.end && q.p < q.end) {
        unsigned x, y;
        if (!character(&p, &x) || !character(&q, &y) || x != y) {
            return 0;
        }
    }
    return p.p == p.end && q.p == q.end;
}
/* In the explicitly reduced-memory build, an object can outgrow the
 * configured index. Revisit already-validated member spans for exact
 * duplicate detection while retaining constant memory. */
static int previous_unique(Key key, const char *object) {
    const char *p = object + 1, *limit = key.start - 1;
    while (p < limit) {
        while (p < limit && *p != '"') {
            ++p;
        }
        if (p == limit) {
            return 1;
        }
        const char *start = ++p;
        int escaped = 0;
        while (p < limit && *p != '"') {
            if (*p++ == '\\') {
                ++p;
                escaped = 1;
            }
        }
        if (p >= limit || equal_key(key, (Key){start, p, escaped})) {
            return 0;
        }
        ++p;
        int depth = 0;
        while (p < limit) {
            char c = *p++;
            if (c == '"') {
                while (p < limit && *p != '"') {
                    if (*p++ == '\\') {
                        ++p;
                    }
                }
                if (p < limit) {
                    ++p;
                }
            } else if (c == '{' || c == '[') {
                ++depth;
            } else if (c == '}' || c == ']') {
                --depth;
            } else if (!depth && c == ',') {
                break;
            }
        }
    }
    return 1;
}
static int wide_unique(Scanner *s, Key key, const char *object) {
    if (!s->mask) {
        size_t n = 16, needed = (size_t)(s->input.end - s->base) / 4;
        while (n < needed && n < MT_RECEIPT_KEY_SLOTS) {
            n *= 2;
        }
#ifdef MT_RECEIPT_LAZY_KEYS
        s->keys = calloc(n, sizeof(*s->keys));
        if (!s->keys) {
            return 0;
        }
        s->epoch = 1;
#else
        while (atomic_flag_test_and_set_explicit(&wide_lock, memory_order_acquire)) {
        }
        if (++wide_epoch == 1u << 16) {
            memset(wide_keys, 0, sizeof(wide_keys));
            wide_epoch = 1;
        }
        s->keys = wide_keys;
        s->epoch = wide_epoch;
#endif
        s->mask = n - 1;
    }
    if (s->used_keys > s->mask - s->mask / 8) {
        return previous_unique(key, object);
    }
    uint32_t parent = (uint32_t)(object - s->base);
    uint32_t hash = UINT32_C(2166136261) ^ parent;
    Parser source = {key.start, key.end, 0};
    while (source.p < source.end) {
        unsigned cp;
        if (!character(&source, &cp)) {
            return 0;
        }
        hash = (hash ^ cp) * UINT32_C(16777619);
    }
    size_t i = hash & s->mask;
    for (;; i = (i + 1) & s->mask) {
        uint64_t entry = s->keys[i];
        if ((entry >> 48) != s->epoch) {
            ++s->used_keys;
            s->keys[i] =
                ((uint64_t)s->epoch << 48) | ((uint64_t)parent << 24) | (uint32_t)(key.start - s->base);
            return 1;
        }
        if (((entry >> 24) & 0xffffff) == parent) {
            const char *start = s->base + (entry & 0xffffff);
            Parser p = {start, s->input.end, 0};
            int escaped = 0;
            while (p.p < p.end && *p.p != '"') {
                unsigned cp;
                escaped |= *p.p == '\\';
                if (!character(&p, &cp)) {
                    return 0;
                }
            }
            if (equal_key(key, (Key){start, p.p, escaped})) {
                return 0;
            }
        }
    }
}
static int scan_value(Scanner *, unsigned, int);
static int scan_collection(Scanner *s, unsigned depth, int obj) {
    const char *object = s->input.p;
    char close = obj ? '}' : ']';
    if (!punctuation(s, obj ? '{' : '[')) {
        return 0;
    }
    skip_ws(s);
    if (s->input.p < s->input.end && *s->input.p == close) {
        return depth != 0 && punctuation(s, close);
    }
    Key keys[INLINE_KEYS];
    size_t count = 0;
    for (;;) {
        int status = 0;
        if (obj) {
            Key key = {0};
            if (depth == 32 || !scan_string(s, &key, NULL)) {
                return 0;
            }
            size_t n = count < INLINE_KEYS ? count : INLINE_KEYS;
            for (size_t i = 0; i < n; i++) {
                if (equal_key(keys[i], key)) {
                    return 0;
                }
            }
            if (count < INLINE_KEYS) {
                keys[count] = key;
            } else if (!wide_unique(s, key, object)) {
                return 0;
            }
            static const char result_key[] = "result";
            if (depth == 0) {
                status = equal_key(key, (Key){result_key, result_key + 6, 0});
            }
            skip_ws(s);
            if (!punctuation(s, ':')) {
                return 0;
            }
            skip_ws(s);
        }
        if (!scan_value(s, depth + 1, status)) {
            return 0;
        }
        count++;
        skip_ws(s);
        if (punctuation(s, close)) {
            return 1;
        }
        if (!punctuation(s, ',')) {
            return 0;
        }
        skip_ws(s);
    }
}
/* Binary64 rounding midpoints have at most 1075 fractional decimal places.
 * Keep 1200 significant digits plus a sticky digit; this preserves the side
 * of every midpoint even for a megabyte-long mantissa followed by an exponent. */
static int scan_number(Scanner *s) {
    Parser *p = &s->input;
    const char *start = p->p;
    int neg = take(p, '-');
    const char *int_start = p->p;
    if (!take(p, '0')) {
        if (p->p == p->end || !digit(*p->p)) {
            return 0;
        }
        while (p->p < p->end && digit(*p->p)) {
            ++p->p;
        }
    }
    size_t whole = (size_t)(p->p - int_start);
    int decimal = take(p, '.');
    if (decimal) {
        if (p->p == p->end || !digit(*p->p)) {
            return 0;
        }
        while (p->p < p->end && digit(*p->p)) {
            ++p->p;
        }
    }
    const char *mant_end = p->p;
    int exponent = 0, scientific = take(p, 'e') || take(p, 'E');
    if (scientific) {
        int sign = take(p, '-') ? -1 : 1;
        if (sign == 1) {
            take(p, '+');
        }
        if (p->p == p->end || !digit(*p->p)) {
            return 0;
        }
        while (p->p < p->end && digit(*p->p)) {
            if (exponent < 2 * (int)MJ_LIMIT) {
                exponent = 10 * exponent + (*p->p - '0');
            }
            ++p->p;
        }
        exponent *= sign;
    }
    size_t bytes = (size_t)(p->p - start);
    int integer = !scientific && !decimal;
    if (integer && whole <= 308) {
        if (neg && whole == 1 && *int_start == '0') {
            s->info.canonical = 0;
            return write_token(s, "0", 1);
        }
        s->info.number_start = (size_t)(start - s->base);
        s->info.number_end = (size_t)(p->p - s->base);
        return write_token(s, start, bytes);
    }
    char buf[1240], *out = buf;
    if (neg) {
        *out++ = '-';
    }
    int digits = 0, leading = 0, kept = 0, sticky = 0;
    for (const char *q = int_start; q < mant_end; q++) {
        if (*q == '.') {
            continue;
        }
        digits++;
        if (!kept && *q == '0') {
            leading++;
            continue;
        }
        if (kept < 1200) {
            *out++ = *q;
            kept++;
        } else {
            sticky |= *q != '0';
        }
    }
    if (!kept) {
        *out++ = '0';
    }
    if (sticky) {
        *out++ = '1';
        kept++;
    }
    int power = exponent + digits - leading - kept - (int)(mant_end - int_start - whole - (decimal ? 1 : 0));
    snprintf(out, (size_t)(buf + sizeof(buf) - out), "e%d", power);
    double x = strtod(buf, NULL);
    if (!isfinite(x)) {
        return 0;
    }
    if (integer) {
        return write_token(s, start, bytes);
    }
    char text[64];
    size_t n = number_text(x, text);
    if (!n) {
        return 0;
    }
    if (n != bytes || memcmp(start, text, n)) {
        s->info.canonical = 0;
    }
    return write_token(s, text, n);
}
static int scan_value(Scanner *s, unsigned depth, int status) {
    if (depth > 32 || s->input.p == s->input.end) {
        return 0;
    }
    char c = *s->input.p;
    if (status) {
        s->info.result_ok = 0;
    }
    if (c == '"') {
        return scan_string(s, NULL, status ? &s->info.result_ok : NULL);
    }
    if (c == '{' || c == '[') {
        return scan_collection(s, depth, c == '{');
    }
    if (c == '-' || digit(c)) {
        return scan_number(s);
    }
    const char *word = c == 't' ? "true" : c == 'f' ? "false" : c == 'n' ? "null" : NULL;
    size_t n = word ? strlen(word) : 0;
    if (!n || (size_t)(s->input.end - s->input.p) < n || memcmp(s->input.p, word, n)) {
        return 0;
    }
    s->input.p += n;
    return write_token(s, word, n);
}
int mj_scan_receipt(const char *json, size_t size, MJReceipt *info, char *out, size_t capacity) {
    if (!json || !info || !size || size > MJ_LIMIT) {
        return 0;
    }
    Scanner s = {.input = {json, json + size, 32},
                 .base = json,
                 .out = out,
                 .cap = capacity,
                 .info = {.canonical = 1, .result_ok = 1}};
    skip_ws(&s);
    int valid = s.input.p < s.input.end && *s.input.p == '{' && scan_collection(&s, 0, 1);
    skip_ws(&s);
    valid &= s.input.p == s.input.end;
#ifdef MT_RECEIPT_LAZY_KEYS
    free(s.keys);
#else
    if (s.mask) {
        atomic_flag_clear_explicit(&wide_lock, memory_order_release);
    }
#endif
    *info = s.info;
    return valid;
}
int mj_validate_receipt(const char *json, size_t size, int *result_ok, size_t *bytes) {
    MJReceipt info;
    if (!result_ok || !bytes || !mj_scan_receipt(json, size, &info, NULL, 0)) {
        return 0;
    }
    *bytes = info.bytes;
    *result_ok = info.result_ok;
    return 1;
}

static int typed_text(Scanner *s, const char *text, size_t n) {
    if (!text || n > MJ_LIMIT || !write_token(s, "\"", 1)) {
        return 0;
    }
    size_t i = 0;
    while (i < n) {
        size_t first = i;
        while (i < n && (unsigned char)text[i] >= 32 && (unsigned char)text[i] < 128 && text[i] != '"' &&
               text[i] != '\\') {
            ++i;
        }
        if (i > first && !write_token(s, text + first, i - first)) {
            return 0;
        }
        if (i == n) {
            break;
        }
        unsigned cp;
        int bytes = utf8(text + i, n - i, &cp);
        if (!bytes) {
            return 0;
        }
        char tmp[8];
        size_t size = encoded(cp, tmp);
        if (!write_token(s, tmp, size)) {
            return 0;
        }
        i += (size_t)bytes;
    }
    return write_token(s, "\"", 1);
}
static size_t typed_integer(char text[32], const mt_edge_value *v) {
    int n = v->tag == MT_EDGE_INT ? snprintf(text, 32, "%" PRId64, v->signed_integer)
                                  : snprintf(text, 32, "%" PRIu64, v->unsigned_integer);
    return n > 0 ? (size_t)n : 0;
}
static int typed_value(Scanner *s, const mt_edge_value *v, unsigned depth) {
    if (depth > 32 || s->info.bytes > MJ_LIMIT) {
        return 0;
    }
    if (v->tag == MT_EDGE_TEXT) {
        return typed_text(s, v->text, v->size);
    }
    if (v->tag == MT_EDGE_NULL) {
        return write_token(s, "null", 4);
    }
    if (v->tag == MT_EDGE_INT || v->tag == MT_EDGE_UINT) {
        char text[32];
        size_t n = typed_integer(text, v);
        return n && write_token(s, text, n);
    }
    if (v->tag == MT_EDGE_BOOL) {
        if (v->number != 0 && v->number != 1) {
            return 0;
        }
        return v->number ? write_token(s, "true", 4) : write_token(s, "false", 5);
    }
    if (v->tag == MT_EDGE_NUM) {
        char number[64];
        if (!isfinite(v->number)) {
            return 0;
        }
        size_t n = number_text(v->number, number);
        return n && write_token(s, number, n);
    }
    int object = v->tag == MT_EDGE_OBJECT;
    if ((!object && v->tag != MT_EDGE_ARRAY) || (v->size && (object ? !v->members : !v->elements)) ||
        v->size > MJ_LIMIT / 2 || !write_token(s, object ? "{" : "[", 1)) {
        return 0;
    }
    for (size_t i = 0; i < v->size; i++) {
        const mt_edge_value *next;
        if (i && !write_token(s, ",", 1)) {
            return 0;
        }
        if (object) {
            const mt_edge_param *field = v->members + i;
            if (depth == 32 || !typed_text(s, field->name, field->name_size) || !write_token(s, ":", 1)) {
                return 0;
            }
            for (size_t j = 0; j < i; j++) {
                if (v->members[j].name_size == field->name_size &&
                    !memcmp(v->members[j].name, field->name, field->name_size)) {
                    return 0;
                }
            }
            next = &field->value;
            if (!depth && field->name_size == 6 && !memcmp(field->name, "result", 6)) {
                MJ status = {.tag = next->tag, .str = (char *)next->text, .n = next->size};
                if (next->tag == MT_EDGE_TEXT && (!next->text || next->size > MJ_LIMIT)) {
                    return 0;
                }
                s->info.result_ok = mj_success_status(&status);
            }
        } else {
            next = v->elements + i;
        }
        if (!typed_value(s, next, depth + 1)) {
            return 0;
        }
    }
    return write_token(s, object ? "}" : "]", 1);
}
int mj_field_receipt(const mt_edge_param *fields, size_t n, MJReceipt *info, char *out, size_t capacity) {
    Scanner s = {.out = out, .cap = capacity, .info = {.canonical = 1, .result_ok = 1}};
    mt_edge_value v = {.tag = MT_EDGE_OBJECT, .size = n, .members = fields};
    if (!n || !typed_value(&s, &v, 0)) {
        return 0;
    }
    *info = s.info;
    return 1;
}
static MJ *typed_dom(const mt_edge_value *v) {
    if (v->tag == MT_EDGE_TEXT) {
        return mj_text(v->text, v->size);
    }
    if (v->tag == MT_EDGE_NUM) {
        return mj_num(v->number);
    }
    if (v->tag == MT_EDGE_INT || v->tag == MT_EDGE_UINT) {
        char text[32];
        size_t n = typed_integer(text, v);
        MJ *value = mj_num(v->tag == MT_EDGE_INT ? (double)v->signed_integer : (double)v->unsigned_integer);
        if (value && !(value->str = mj_copy(text, n))) {
            mj_drop(value);
            value = NULL;
        }
        return value;
    }
    if (v->tag == MT_EDGE_BOOL) {
        return mj_bool(v->number != 0);
    }
    MJ *result = node(v->tag);
    if (!result || v->tag == MT_EDGE_NULL) {
        return result;
    }
    for (size_t i = 0; i < v->size; i++) {
        int object = v->tag == MT_EDGE_OBJECT;
        MJ *key = object ? mj_text(v->members[i].name, v->members[i].name_size) : NULL;
        MJ *value = typed_dom(object ? &v->members[i].value : v->elements + i);
        int ok = value && (!object || key) && add(result, key, value);
        mj_drop(value);
        mj_drop(key);
        if (!ok) {
            mj_drop(result);
            return NULL;
        }
    }
    return result;
}
MJ *mj_fields_dom(const mt_edge_param *fields, size_t n) {
    MJReceipt info;
    mt_edge_value v = {.tag = MT_EDGE_OBJECT, .size = n, .members = fields};
    return mj_field_receipt(fields, n, &info, NULL, 0) ? typed_dom(&v) : NULL;
}
