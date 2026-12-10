/* Count compact JSON bytes for exact built-in scalars and flat containers.
 * Return None to let the Python encoder handle everything outside this subset.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <stdint.h>
#include <string.h>

static Py_ssize_t digits(uint64_t n) {
    Py_ssize_t width = 1;
    while (n >= 10) {
        n /= 10;
        ++width;
    }
    return width;
}

static Py_ssize_t string_size(PyObject *text) {
    Py_ssize_t n;
    const char *utf8 = PyUnicode_AsUTF8AndSize(text, &n);
    if (!utf8) {
        if (PyErr_ExceptionMatches(PyExc_UnicodeEncodeError))
            PyErr_Clear();
        return -1;
    }
    if (n > PY_SSIZE_T_MAX - 2)
        return -1;
    for (Py_ssize_t i = 0; i < n; ++i) {
        unsigned char c = (unsigned char)utf8[i];
        if (c < 0x20 || c == '"' || c == '\\')
            return -1;
    }
    return n + 2;
}

static Py_ssize_t atom(PyObject *value) {
    if (PyUnicode_CheckExact(value))
        return string_size(value);
    if (value == Py_None || value == Py_True)
        return 4;
    if (value == Py_False)
        return 5;
    if (PyLong_CheckExact(value)) {
        int overflow;
        long long i = PyLong_AsLongLongAndOverflow(value, &overflow);
        if (overflow)
            return -1;
        uint64_t magnitude = i < 0 ? -(uint64_t)i : (uint64_t)i;
        return digits(magnitude) + (i < 0);
    }
    if (PyFloat_CheckExact(value)) {
        double v = PyFloat_AS_DOUBLE(value), a = fabs(v);
        if (!isfinite(v))
            return -1;
        /* Python prints integral binary64s in fixed notation below 1e16.
         * Beyond 2^53 the shortest representation can round decimal digits,
         * but still has the same width throughout this range. */
        if (a < 1e16 && (double)(uint64_t)a == a) {
            return digits((uint64_t)a) + 2 + (signbit(v) != 0);
        }
        PyObject *repr = PyObject_Repr(value);
        if (!repr)
            return -1;
        Py_ssize_t size = PyUnicode_GetLength(repr);
        Py_DECREF(repr);
        return size;
    }
    return -1;
}

static int add_size(Py_ssize_t *total, Py_ssize_t size) {
    if (size < 0 || size > PY_SSIZE_T_MAX - *total)
        return 0;
    *total += size;
    return 1;
}

static PyObject *flat_size(PyObject *self, PyObject *value) {
    (void)self;
    Py_ssize_t n, total = 2;
    if (PyDict_CheckExact(value)) {
        n = PyDict_Size(value);
        Py_ssize_t pos = 0;
        PyObject *key, *item;
        if (!add_size(&total, n) || !add_size(&total, n ? n - 1 : 0))
            goto fallback;
        while (PyDict_Next(value, &pos, &key, &item)) {
            if (!PyUnicode_CheckExact(key) || !add_size(&total, string_size(key)) ||
                !add_size(&total, atom(item)))
                goto fallback;
        }
    } else if (PyList_CheckExact(value)) {
        n = PyList_GET_SIZE(value);
        if (!add_size(&total, n ? n - 1 : 0))
            goto fallback;
        for (Py_ssize_t i = 0; i < n; ++i) {
            if (!add_size(&total, atom(PyList_GET_ITEM(value, i))))
                goto fallback;
        }
    } else {
        total = atom(value);
        if (total < 0)
            goto fallback;
    }
    return PyLong_FromSsize_t(total);
fallback:
    if (PyErr_Occurred())
        return NULL;
    Py_RETURN_NONE;
}

/* Optional compact argument adapters for the ABI operations with the highest
 * callback frequency. CPython enters exactly the same checked host methods
 * as the ctypes fallback. The standalone edge host never links Python. */
#include "compiler/c_runtime/mybot_rt.h"
#define PAIR_ADAPTERS(X)                                                                                     \
    X(static_header) X(row_dispatch) X(slot_probe) X(reflex_bind) X(session_pop) X(reflex_return)
#define INDEX(name) entry_##name,
enum { entry_numeric_row, PAIR_ADAPTERS(INDEX) };
#undef INDEX

static int32_t enter_host(mt_rt *rt, mt_frame *frame, unsigned entry, int a, int b, const char *data,
                          int checked, double first) {
    PyGILState_STATE gil = PyGILState_Ensure();
    PyObject *context = *(PyObject **)rt->userdata;
    PyObject *func = PyTuple_GET_ITEM(PyTuple_GET_ITEM(context, 0), entry);
    PyObject *args[5];
    args[0] = PyLong_FromLong(frame->frame_id);
    unsigned count;
    if (entry == entry_numeric_row) {
        args[1] = PyLong_FromLong(b);
        args[2] = b == 1 ? Py_NewRef(Py_None) : PyLong_FromVoidPtr((void *)data);
        args[3] = PyFloat_FromDouble(first);
        args[4] = PyBool_FromLong(checked);
        count = 5;
    } else {
        args[1] = PyLong_FromLong(a);
        args[2] = PyLong_FromLong(b);
        count = 3;
    }
    PyObject *result = NULL;
    if (!PyErr_Occurred())
        result = PyObject_Vectorcall(func, args, count, NULL);
    for (unsigned i = 0; i < count; ++i)
        Py_XDECREF(args[i]);
    long status = result ? PyLong_AsLong(result) : -4;
    Py_XDECREF(result);
    if (PyErr_Occurred()) {
        PyObject *type, *exc, *traceback;
        PyErr_Fetch(&type, &exc, &traceback);
        PyErr_NormalizeException(&type, &exc, &traceback);
        if (exc) {
            PyObject *host = PyTuple_GET_ITEM(context, 1);
            PyObject *existing = PyObject_GetAttrString(host, "error");
            if (existing == Py_None)
                PyObject_SetAttrString(host, "error", exc);
            Py_XDECREF(existing);
        }
        Py_XDECREF(type);
        Py_XDECREF(exc);
        Py_XDECREF(traceback);
        PyErr_Clear();
        status = -4;
    }
    PyGILState_Release(gil);
    return (int32_t)status;
}

#define CALLBACK(name)                                                                                       \
    static int32_t call_##name(mt_rt *rt, mt_frame *frame, int32_t a, int32_t b, const char *s,              \
                               const char *t, double x, double *out) {                                       \
        (void)out;                                                                                           \
        return enter_host(rt, frame, entry_##name, a, b, s, t != NULL, x);                                   \
    }
CALLBACK(numeric_row)
PAIR_ADAPTERS(CALLBACK)
#undef CALLBACK

static PyObject *callback_addresses(PyObject *self, PyObject *unused) {
    (void)self;
    (void)unused;
    PyObject *dict = PyDict_New();
    if (!dict)
        return NULL;
#define ADD(name)                                                                                            \
    {                                                                                                        \
        PyObject *address = PyLong_FromVoidPtr((void *)call_##name);                                         \
        if (!address || PyDict_SetItemString(dict, #name, address) < 0) {                                    \
            Py_XDECREF(address);                                                                             \
            Py_DECREF(dict);                                                                                 \
            return NULL;                                                                                     \
        }                                                                                                    \
        Py_DECREF(address);                                                                                  \
    }
    ADD(numeric_row)
    PAIR_ADAPTERS(ADD)
#undef ADD
    return dict;
}

static PyMethodDef methods[] = {
    {"callback_addresses", callback_addresses, METH_NOARGS,
     "Native ABI callback addresses in context order."},
    {"flat_size", flat_size, METH_O, "Return a compact size or None for encoder fallback."},
    {NULL, NULL, 0, NULL}};
static struct PyModuleDef definition = {
    PyModuleDef_HEAD_INIT, "_native_fastpaths", NULL, -1, methods, NULL, NULL, NULL, NULL};
PyMODINIT_FUNC PyInit__native_fastpaths(void) {
    PyObject *module = PyModule_Create(&definition);
    if (module && PyModule_AddIntConstant(module, "ABI_VERSION", MT_ABI_VERSION) < 0) {
        Py_DECREF(module);
        return NULL;
    }
    return module;
}
