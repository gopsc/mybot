/* Immutable, reference-counted JSON values used by the edge runtime. */
#ifndef MT_JSON_H
#define MT_JSON_H
#include "mybot_rt.h"
#define MJ_LIMIT (8u * 1024u * 1024u)
typedef struct MJ MJ;
struct MJ {
    enum mt_edge_tag tag;
    size_t refs, n, capacity;
    double num;
    char *str;
    MJ **values, **keys;
};
MJ *mj_parse(const char *, size_t, unsigned depth);
MJ *mj_parse_schema(const char *, size_t);
MJ *mj_retain(MJ *);
void mj_drop(MJ *);
MJ *mj_num(double);
MJ *mj_bool(int);
MJ *mj_text(const char *, size_t);
MJ *mj_field(const MJ *, const char *, size_t);
MJ *mj_get(const MJ *, const char *);
MJ *mj_at(const MJ *, size_t);
MJ *mj_replace(const MJ *, MJ *const *, size_t, MJ *);
char *mj_dump(const MJ *, int ascii, size_t *);
char *mj_copy(const char *, size_t);
int mj_equal_text(const MJ *, const char *);
int mj_valid_utf8(const char *, size_t);
int mj_success_status(const MJ *);
/* Success denotes a valid nonempty document. result_ok also checks its optional
 * trimmed result field. bytes is the exact compact JSON representation length. */
int mj_validate_receipt(const char *, size_t, int *result_ok, size_t *bytes);
typedef struct MJReceipt {
    size_t bytes, number_start, number_end;
    int canonical, result_ok;
} MJReceipt;
int mj_scan_receipt(const char *, size_t, MJReceipt *, char *compact, size_t capacity);
MJ *mj_fields_dom(const mt_edge_param *, size_t);
int mj_field_receipt(const mt_edge_param *, size_t, MJReceipt *, char *compact, size_t capacity);
int mj_digits(double, char digits[18], int *exponent);
#endif
