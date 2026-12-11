/* dumps: compact JSON bytes, identical to orjson 3.13.0's for the JSON
   types. Every write is preceded by a reserve that covers it. */
#include "cj.h"
#include <math.h>
#include <stdlib.h>
#include "simd.h"

typedef struct {
    char *buf;
    Py_ssize_t len, cap;
    long opts;
    /* The output starts in local (a caller's array) and moves into a bytes
       object, grown in place, once it outgrows it; with local NULL the
       buffer is PyMem memory (the sort-key arena). */
    char *local;
    PyObject *out;
} enc;

static int reserve(enc *e, Py_ssize_t need)
{
    Py_ssize_t ncap;
    char *n;
    if (need <= e->cap - e->len)
        return 0;
    if (need > PY_SSIZE_T_MAX / 2 - e->len) {
        PyErr_NoMemory();
        return -1;
    }
    ncap = e->cap * 2;
    if (ncap < e->len + need)
        ncap = e->len + need;
    if (e->local != NULL) {
        if (e->out == NULL) {
            e->out = PyBytes_FromStringAndSize(NULL, ncap);
            if (e->out == NULL)
                return -1;
            memcpy(PyBytes_AS_STRING(e->out), e->buf, e->len);
        }
        else if (_PyBytes_Resize(&e->out, ncap) < 0)
            return -1;
        e->buf = PyBytes_AS_STRING(e->out);
        e->cap = ncap;
        return 0;
    }
    n = PyMem_Realloc(e->buf, ncap);
    if (n == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    e->buf = n;
    e->cap = ncap;
    return 0;
}

static inline int put(enc *e, const char *s, Py_ssize_t n)
{
    if (n == 0)
        return 0;
    if (reserve(e, n) < 0)
        return -1;
    memcpy(e->buf + e->len, s, n);
    e->len += n;
    return 0;
}

static int encode_error(const char *msg)
{
    PyErr_SetString(PyExc_TypeError, msg);
    return -1;
}

/* ---- scalars ------------------------------------------------------------- */

/* Decimal digits of v into out (room for 21); returns the length. */
static int utoa(uint64_t v, char *out)
{
    char tmp[24];
    int n = 0, i;
    do {
        tmp[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    for (i = 0; i < n; i++)
        out[i] = tmp[n - 1 - i];
    return n;
}

/* The integer text of o (an int) into out (room for 21); -1 out of range. */
static int int_text(PyObject *o, char *out)
{
    int overflow;
    long long v;
    if (PyLong_CheckExact(o) && PyUnstable_Long_IsCompact((PyLongObject *)o)) {
        Py_ssize_t c = PyUnstable_Long_CompactValue((PyLongObject *)o);
        if (c < 0) {
            out[0] = '-';
            return 1 + utoa((uint64_t)0 - (uint64_t)c, out + 1);
        }
        return utoa((uint64_t)c, out);
    }
    v = PyLong_AsLongLongAndOverflow(o, &overflow);
    if (overflow == 0) {
        if (v == -1 && PyErr_Occurred())
            return -2;
        if (v < 0) {
            out[0] = '-';
            return 1 + utoa((uint64_t)0 - (uint64_t)v, out + 1);
        }
        return utoa((uint64_t)v, out);
    }
    if (overflow > 0) {
        unsigned long long u = PyLong_AsUnsignedLongLong(o);
        if (u == (unsigned long long)-1 && PyErr_Occurred()) {
            if (!PyErr_ExceptionMatches(PyExc_OverflowError))
                return -2;
            PyErr_Clear();
            return -1;
        }
        return utoa(u, out);
    }
    return -1;
}

/* ---- strings ------------------------------------------------------------- */

static const char hexdig[] = "0123456789abcdef";

static inline char *escape(char *o, unsigned c)
{
    *o++ = '\\';
    switch (c) {
    case '"': *o++ = '"'; break;
    case '\\': *o++ = '\\'; break;
    case '\b': *o++ = 'b'; break;
    case '\f': *o++ = 'f'; break;
    case '\n': *o++ = 'n'; break;
    case '\r': *o++ = 'r'; break;
    case '\t': *o++ = 't'; break;
    default:
        *o++ = 'u';
        *o++ = '0';
        *o++ = '0';
        *o++ = hexdig[c >> 4];
        *o++ = hexdig[c & 15];
    }
    return o;
}

#define CHUNK 4096

/* Escaped string body from UTF-8: only ASCII bytes ever need an escape,
   and each writes at most 6 bytes, so every chunk reserves 6 per byte. */
static int put_utf8_body(enc *e, cj_ptr s, Py_ssize_t n)
{
    cj_ptr end = s + n;
    int na = 0;
    while (s < end) {
        cj_ptr ce = end - s < CHUNK ? end : s + CHUNK;
        char *o;
        /* 16 more for the whole-block stores below, which may run past
           the bytes they keep. */
        if (reserve(e, (ce - s) * 6 + 16) < 0)
            return -1;
        o = e->buf + e->len;
#if CJ_SSE2
        /* Copy while scanning: store each block whole, keep its clean
           prefix, escape the byte that stopped it. */
        while (ce - s >= 16) {
            uint64_t hi, m = cj_block(s, 0, &hi);
            _mm_storeu_si128((__m128i *)o, _mm_loadu_si128((const __m128i *)s));
            if (m == 0) {
                s += 16;
                o += 16;
                continue;
            }
            m = (uint64_t)cj_ctz64(m);
            s += m;
            o = escape(o + m, *s++);
        }
#endif
        while (s < ce) {
            cj_ptr r = cj_scan(s, ce, 0, &na);
            memcpy(o, s, r - s);
            o += r - s;
            if (r == ce) {
                s = ce;
                break;
            }
            o = escape(o, *r);
            s = r + 1;
        }
        e->len = o - e->buf;
    }
    return 0;
}

/* Bytes a string body must escape: '"', '\\' and the controls. */
static const unsigned char needs_escape[256] = {
    1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
    0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0};

/* UTF-8 of c (0x80 and above) at o; NULL for a surrogate. */
static inline char *utf8_cp(char *o, Py_UCS4 c)
{
    if (c < 0x800) {
        *o++ = (char)(0xC0 | (c >> 6));
        *o++ = (char)(0x80 | (c & 0x3F));
    }
    else if (c >= 0xD800 && c <= 0xDFFF)
        return NULL;
    else if (c < 0x10000) {
        *o++ = (char)(0xE0 | (c >> 12));
        *o++ = (char)(0x80 | ((c >> 6) & 0x3F));
        *o++ = (char)(0x80 | (c & 0x3F));
    }
    else {
        *o++ = (char)(0xF0 | (c >> 18));
        *o++ = (char)(0x80 | ((c >> 12) & 0x3F));
        *o++ = (char)(0x80 | ((c >> 6) & 0x3F));
        *o++ = (char)(0x80 | (c & 0x3F));
    }
    return o;
}

#if CJ_SSE2
/* Copy 8 UCS-2 / UCS-4 units at src to o when all are ASCII that needs no
   escape. */
static inline int ascii8(int kind, const void *src, char *o)
{
    __m128i x, b, c1f = _mm_set1_epi8(0x1f), m;
    if (kind == PyUnicode_2BYTE_KIND) {
        x = _mm_loadu_si128((const __m128i *)src);
        if (_mm_movemask_epi8(_mm_cmpeq_epi16(_mm_and_si128(x, _mm_set1_epi16((short)0xff80)),
                                              _mm_setzero_si128())) != 0xffff)
            return 0;
    }
    else {
        __m128i lo = _mm_loadu_si128((const __m128i *)src);
        __m128i hi = _mm_loadu_si128((const __m128i *)src + 1);
        if (_mm_movemask_epi8(_mm_cmpeq_epi32(_mm_and_si128(_mm_or_si128(lo, hi),
                                                            _mm_set1_epi32((int)0xffffff80)),
                                              _mm_setzero_si128())) != 0xffff)
            return 0;
        x = _mm_packs_epi32(lo, hi);
    }
    b = _mm_packus_epi16(x, x);
    m = _mm_or_si128(_mm_cmpeq_epi8(b, _mm_set1_epi8('"')), _mm_cmpeq_epi8(b, _mm_set1_epi8('\\')));
    m = _mm_or_si128(m, _mm_cmpeq_epi8(_mm_max_epu8(b, c1f), c1f));
    if (_mm_movemask_epi8(m) & 0xff)
        return 0;
    _mm_storel_epi64((__m128i *)o, b);
    return 1;
}
#endif

/* Escaped UTF-8 body of a non-ASCII str, encoded from its code units (no
   UTF-8 copy is made or kept). Each unit writes at most 6 bytes, and every
   chunk reserves 6 per unit before writing. */
static int put_unicode_body(enc *e, int kind, const void *data, Py_ssize_t n)
{
    Py_ssize_t i = 0;
    while (i < n) {
        Py_ssize_t m = n - i < CHUNK ? n - i : CHUNK, j, stop;
        char *o;
        if (reserve(e, m * 6) < 0)
            return -1;
        o = e->buf + e->len;
        if (kind == PyUnicode_1BYTE_KIND) {
            cj_ptr s = (cj_ptr)data + i, se = s + m;
            int na = 0;
            while (s < se) {
                cj_ptr r = cj_scan(s, se, 1, &na);
                memcpy(o, s, r - s);
                o += r - s;
                if (r == se)
                    break;
                o = *r >= 0x80 ? utf8_cp(o, *r) : escape(o, *r);
                s = r + 1;
            }
        }
        else {
            for (j = i; j < i + m; j = stop) {
#if CJ_SSE2
                if (i + m - j >= 8 && ascii8(kind, (const char *)data + j * kind, o)) {
                    o += 8;
                    stop = j + 8;
                    continue;
                }
#endif
                stop = i + m - j >= 8 ? j + 8 : i + m;
                for (; j < stop; j++) {
                    Py_UCS4 c = PyUnicode_READ(kind, data, j);
                    if (c >= 0x80) {
                        o = utf8_cp(o, c);
                        if (o == NULL)
                            return encode_error("str is not valid UTF-8: surrogates not allowed");
                    }
                    else if (needs_escape[c])
                        o = escape(o, c);
                    else
                        *o++ = (char)c;
                }
            }
        }
        e->len = o - e->buf;
        i += m;
    }
    return 0;
}

/* The raw UTF-8 of str o (no quotes, no escapes) appended to e: the sort
   order of keys is the order of these bytes. */
static int put_raw_utf8(enc *e, PyObject *o)
{
    int kind = PyUnicode_KIND(o);
    const void *data = PyUnicode_DATA(o);
    Py_ssize_t n = PyUnicode_GET_LENGTH(o), j;
    char *p;
    if (PyUnicode_IS_ASCII(o))
        return put(e, data, n);
    if (reserve(e, n * 4) < 0)
        return -1;
    p = e->buf + e->len;
    for (j = 0; j < n; j++) {
        Py_UCS4 c = PyUnicode_READ(kind, data, j);
        if (c < 0x80)
            *p++ = (char)c;
        else if ((p = utf8_cp(p, c)) == NULL)
            return encode_error("str is not valid UTF-8: surrogates not allowed");
    }
    e->len = p - e->buf;
    return 0;
}

#define SHORT_STR 64

static int put_str(enc *e, PyObject *o)
{
    Py_ssize_t n, i;
    const char *u;
    char *w;
    if (!PyUnicode_IS_ASCII(o)) {
        if (put(e, "\"", 1) < 0
            || put_unicode_body(e, PyUnicode_KIND(o), PyUnicode_DATA(o), PyUnicode_GET_LENGTH(o)) < 0)
            return -1;
        return put(e, "\"", 1);
    }
    u = (const char *)PyUnicode_1BYTE_DATA(o);
    n = PyUnicode_GET_LENGTH(o);
    if (n > SHORT_STR) {
        if (put(e, "\"", 1) < 0 || put_utf8_body(e, (cj_ptr)u, n) < 0)
            return -1;
        return put(e, "\"", 1);
    }
    /* A short string in one reservation: 6 bytes a byte and the quotes. */
    if (reserve(e, n * 6 + 2) < 0)
        return -1;
    w = e->buf + e->len;
    *w++ = '"';
    for (i = 0; i < n; i++) {
        unsigned char c = (unsigned char)u[i];
        if (needs_escape[c])
            w = escape(w, c);
        else
            *w++ = (char)c;
    }
    *w++ = '"';
    e->len = w - e->buf;
    return 0;
}

/* ---- containers ---------------------------------------------------------- */

static int put_value(enc *e, PyObject *o, int depth);

/* The text of a non-str key under OPT_NON_STR_KEYS into out (room 40);
   the length, or -1 with the error set. */
static int key_text(PyObject *k, char *out)
{
    int n;
    if (k == Py_True) {
        memcpy(out, "true", 4);
        return 4;
    }
    if (k == Py_False) {
        memcpy(out, "false", 5);
        return 5;
    }
    if (k == Py_None) {
        memcpy(out, "null", 4);
        return 4;
    }
    if (PyLong_Check(k)) {
        n = int_text(k, out);
        if (n == -1)
            return encode_error("Dict integer key must be within 64-bit range");
        return n < 0 ? -1 : n;
    }
    if (PyFloat_CheckExact(k)) {
        double v = PyFloat_AS_DOUBLE(k);
        if (!isfinite(v)) {
            memcpy(out, "null", 4);
            return 4;
        }
        return cj_float_text(v, out);
    }
    return encode_error("Dict key must a type serializable with OPT_NON_STR_KEYS");
}

typedef struct {
    const char *key;  /* the key's raw UTF-8: str data, or (off) the arena */
    Py_ssize_t off, len, idx;
    PyObject *val;
} sort_item;

/* Byte order of the keys, then their dict order (a stable sort). */
static int sort_cmp(const void *a, const void *b)
{
    const sort_item *x = a, *y = b;
    Py_ssize_t n = x->len < y->len ? x->len : y->len;
    int c = n ? memcmp(x->key, y->key, n) : 0;
    if (c)
        return c;
    if (x->len != y->len)
        return x->len < y->len ? -1 : 1;
    return x->idx < y->idx ? -1 : (x->idx > y->idx);
}

#define SMALL_DICT 8

static int put_sorted_dict(enc *e, PyObject *o, int depth)
{
    Py_ssize_t n = PyDict_GET_SIZE(o), pos = 0, i = 0, j;
    sort_item local[SMALL_DICT], *items = n <= SMALL_DICT ? local : PyMem_Malloc(n * sizeof(sort_item));
    enc keys = {NULL, 0, 0, 0, NULL, NULL};  /* arena for keys that are not ASCII str */
    PyObject *k, *v;
    int rc = -1;
    if (items == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    while (i < n && PyDict_Next(o, &pos, &k, &v)) {
        sort_item *it = &items[i];
        it->key = NULL;
        it->off = keys.len;
        it->idx = i;
        it->val = v;
        if (PyUnicode_CheckExact(k) || ((e->opts & CJ_OPT_NON_STR_KEYS) && PyUnicode_Check(k))) {
            if (PyUnicode_IS_ASCII(k)) {
                it->key = (const char *)PyUnicode_1BYTE_DATA(k);
                it->len = PyUnicode_GET_LENGTH(k);
            }
            else if (put_raw_utf8(&keys, k) < 0)
                goto done;
        }
        else if (!(e->opts & CJ_OPT_NON_STR_KEYS)) {
            encode_error("Dict key must be str");
            goto done;
        }
        else {
            char t[40];
            int tn = key_text(k, t);
            if (tn < 0 || put(&keys, t, tn) < 0)
                goto done;
        }
        if (it->key == NULL)
            it->len = keys.len - it->off;
        i++;
    }
    n = i;
    /* The arena has stopped moving: point its keys into it. */
    for (i = 0; i < n; i++)
        if (items[i].key == NULL)
            items[i].key = keys.buf + items[i].off;
    if (n <= SMALL_DICT) {
        for (i = 1; i < n; i++) {
            sort_item t = items[i];
            for (j = i; j > 0 && sort_cmp(&items[j - 1], &t) > 0; j--)
                items[j] = items[j - 1];
            items[j] = t;
        }
    }
    else
        qsort(items, n, sizeof(sort_item), sort_cmp);
    if (put(e, "{", 1) < 0)
        goto done;
    for (i = 0; i < n; i++) {
        if ((i && put(e, ",", 1) < 0) || put(e, "\"", 1) < 0
            || put_utf8_body(e, (cj_ptr)items[i].key, items[i].len) < 0
            || put(e, "\":", 2) < 0 || put_value(e, items[i].val, depth + 1) < 0)
            goto done;
    }
    rc = put(e, "}", 1);
done:
    if (items != local)
        PyMem_Free(items);
    PyMem_Free(keys.buf);
    return rc;
}

static int put_dict(enc *e, PyObject *o, int depth)
{
    Py_ssize_t pos = 0;
    PyObject *k, *v;
    int first = 1;
    if (e->opts & CJ_OPT_SORT_KEYS)
        return put_sorted_dict(e, o, depth);
    if (put(e, "{", 1) < 0)
        return -1;
    while (PyDict_Next(o, &pos, &k, &v)) {
        if (!first && put(e, ",", 1) < 0)
            return -1;
        first = 0;
        if (PyUnicode_CheckExact(k) || ((e->opts & CJ_OPT_NON_STR_KEYS) && PyUnicode_Check(k))) {
            if (put_str(e, k) < 0)
                return -1;
        }
        else if (!(e->opts & CJ_OPT_NON_STR_KEYS))
            return encode_error("Dict key must be str");
        else {
            char t[40];
            int tn = key_text(k, t);
            if (tn < 0 || put(e, "\"", 1) < 0 || put(e, t, tn) < 0 || put(e, "\"", 1) < 0)
                return -1;
        }
        if (put(e, ":", 1) < 0 || put_value(e, v, depth + 1) < 0)
            return -1;
    }
    return put(e, "}", 1);
}

static int put_seq(enc *e, PyObject *o, int depth)
{
    Py_ssize_t i;
    if (put(e, "[", 1) < 0)
        return -1;
    /* The size is re-read every step: nothing here runs Python code, but a
       list may never be indexed past its current end. */
    for (i = 0; i < PySequence_Fast_GET_SIZE(o); i++) {
        if ((i && put(e, ",", 1) < 0) || put_value(e, PySequence_Fast_GET_ITEM(o, i), depth + 1) < 0)
            return -1;
    }
    return put(e, "]", 1);
}

static int put_value(enc *e, PyObject *o, int depth)
{
    PyTypeObject *t = Py_TYPE(o);
    int n;
    if (t == &PyUnicode_Type)
        return put_str(e, o);
    if (o == Py_None)
        return put(e, "null", 4);
    if (o == Py_True)
        return put(e, "true", 4);
    if (o == Py_False)
        return put(e, "false", 5);
    if (t == &PyFloat_Type) {
        double v = PyFloat_AS_DOUBLE(o);
        if (!isfinite(v))
            return put(e, "null", 4);
        /* Written in place: 40 bytes covers any float or integer text. */
        if (reserve(e, 40) < 0)
            return -1;
        e->len += cj_float_text(v, e->buf + e->len);
        return 0;
    }
    if (t == &PyLong_Type || (t != &PyBool_Type && PyLong_Check(o))) {
        if (reserve(e, 40) < 0)
            return -1;
        n = int_text(o, e->buf + e->len);
        if (n == -1)
            return encode_error("Integer exceeds 64-bit range");
        if (n < 0)
            return -1;
        e->len += n;
        return 0;
    }
    if (t == &PyDict_Type || t == &PyList_Type || t == &PyTuple_Type
        || PyDict_Check(o) || PyList_Check(o)) {
        if (depth >= CJ_ENC_MAX_DEPTH)
            return encode_error("Recursion limit reached");
        if (PyDict_Check(o))
            return put_dict(e, o, depth);
        return put_seq(e, o, depth);
    }
    if (PyUnicode_Check(o))
        return put_str(e, o);
    PyErr_Format(PyExc_TypeError, "Type is not JSON serializable: %s", t->tp_name);
    return -1;
}

PyObject *cj_dumps(PyObject *obj, long opts)
{
    char local[2048];
    enc e = {local, 0, sizeof(local), opts, local, NULL};
    if (put_value(&e, obj, 0) < 0) {
        Py_XDECREF(e.out);
        return NULL;
    }
    if (e.out == NULL)
        return PyBytes_FromStringAndSize(local, e.len);
    if (_PyBytes_Resize(&e.out, e.len) < 0)
        return NULL;
    return e.out;
}
