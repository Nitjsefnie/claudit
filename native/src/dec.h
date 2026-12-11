/* Shared internals of the decoder (decode.c) and validator (validate.c). */
#ifndef CJ_DEC_H
#define CJ_DEC_H

#include "cj.h"
#include <math.h>
#include "simd.h"

typedef struct {
    cj_ptr p, end, start;
    PyObject *doc;
    PyObject **stk;
    Py_ssize_t sp, cap;
    unsigned char *scr;
    Py_ssize_t scr_cap;
    PyObject *stk_local[128];
    unsigned char scr_local[512];
} dec;

typedef struct {
    Py_ssize_t base;
    const cj_node *shape;
    int is_obj;
} frame;

#define EOD "unexpected end of data"
#define IS_DIGIT(c) ((unsigned)((c) - '0') < 10u)

void cj_fail(dec *d, cj_ptr at, const char *msg);
int cj_skip_value(dec *d, int depth);

/* Skip whitespace; fail at the end of the input (a value or token must
   follow wherever this is called). */
static inline int skip_ws(dec *d)
{
    if (d->p < d->end && *d->p > ' ')
        return 0;
    while (d->p < d->end && (*d->p == ' ' || *d->p == '\n' || *d->p == '\r' || *d->p == '\t'))
        d->p++;
    if (d->p == d->end) {
        cj_fail(d, d->end, EOD);
        return -1;
    }
    return 0;
}

static inline int lit(dec *d, const char *word, Py_ssize_t n)
{
    Py_ssize_t i;
    for (i = 0; i < n; i++) {
        if (d->p + i == d->end) {
            cj_fail(d, d->end, EOD);
            return -1;
        }
        if (d->p[i] != (unsigned char)word[i]) {
            cj_fail(d, d->p, "invalid literal");
            return -1;
        }
    }
    d->p += n;
    return 0;
}

static inline int hexval(unsigned char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    c |= 0x20;
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    return -1;
}

/* Four hex digits at s (end bounds the read), or -1. */
static inline long hex4(cj_ptr s, cj_ptr end)
{
    int a, b, c, e;
    if (end - s < 4)
        return -1;
    a = hexval(s[0]); b = hexval(s[1]); c = hexval(s[2]); e = hexval(s[3]);
    if ((a | b | c | e) < 0)
        return -1;
    return (long)((a << 12) | (b << 8) | (c << 4) | e);
}

/* The byte each two-character escape (backslash, then the index) stands
   for; 0 where the escape is \\u or invalid. */
static const unsigned char cj_esc[256] = {
    ['"'] = '"', ['\\'] = '\\', ['/'] = '/', ['b'] = '\b', ['f'] = '\f', ['n'] = '\n', ['r'] = '\r', ['t'] = '\t'};

/* Decode one escape at p (p[0] == '\\') into out (room for 4 bytes).
   Returns the bytes written and advances *pp, or -1 after cj_fail(). */
static inline int unescape(dec *d, cj_ptr *pp, unsigned char *out)
{
    cj_ptr p = *pp;
    long cp, lo;
    if (d->end - p < 2) {
        cj_fail(d, d->end, EOD);
        return -1;
    }
    switch (p[1]) {
    case '"': *out = '"'; break;
    case '\\': *out = '\\'; break;
    case '/': *out = '/'; break;
    case 'b': *out = '\b'; break;
    case 'f': *out = '\f'; break;
    case 'n': *out = '\n'; break;
    case 'r': *out = '\r'; break;
    case 't': *out = '\t'; break;
    case 'u':
        cp = hex4(p + 2, d->end);
        if (cp < 0) {
            cj_fail(d, p, "invalid escaped sequence in string");
            return -1;
        }
        p += 6;
        if (cp >= 0xDC00 && cp <= 0xDFFF) {
            cj_fail(d, p, "invalid high surrogate in string");
            return -1;
        }
        if (cp >= 0xD800 && cp <= 0xDBFF) {
            if (d->end - p < 6 || p[0] != '\\' || p[1] != 'u') {
                cj_fail(d, p, "no low surrogate in string");
                return -1;
            }
            lo = hex4(p + 2, d->end);
            if (lo < 0xDC00 || lo > 0xDFFF) {
                cj_fail(d, p, "invalid low surrogate in string");
                return -1;
            }
            p += 6;
            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
        }
        *pp = p;
        if (cp < 0x80) {
            out[0] = (unsigned char)cp;
            return 1;
        }
        if (cp < 0x800) {
            out[0] = (unsigned char)(0xC0 | (cp >> 6));
            out[1] = (unsigned char)(0x80 | (cp & 0x3F));
            return 2;
        }
        if (cp < 0x10000) {
            out[0] = (unsigned char)(0xE0 | (cp >> 12));
            out[1] = (unsigned char)(0x80 | ((cp >> 6) & 0x3F));
            out[2] = (unsigned char)(0x80 | (cp & 0x3F));
            return 3;
        }
        out[0] = (unsigned char)(0xF0 | (cp >> 18));
        out[1] = (unsigned char)(0x80 | ((cp >> 12) & 0x3F));
        out[2] = (unsigned char)(0x80 | ((cp >> 6) & 0x3F));
        out[3] = (unsigned char)(0x80 | (cp & 0x3F));
        return 4;
    default:
        cj_fail(d, p, "invalid escaped sequence in string");
        return -1;
    }
    *pp = p + 2;
    return 1;
}

static const double pow10_exact[23] = {
    1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11,
    1e12, 1e13, 1e14, 1e15, 1e16, 1e17, 1e18, 1e19, 1e20, 1e21, 1e22};

typedef struct {
    cj_ptr start, digits, int_end, end;
    int neg, is_float;
} numtext;

/* Scan the number at d->p; returns 0 or -1 after cj_fail(). */
static inline int scan_num(dec *d, numtext *t)
{
    cj_ptr p = d->p, end = d->end;
    t->start = p;
    t->neg = 0;
    t->is_float = 0;
    if (*p == '-') {
        t->neg = 1;
        p++;
        if (p == end) {
            cj_fail(d, p, EOD);
            return -1;
        }
    }
    t->digits = p;
    if (*p == '0') {
        p++;
        if (p < end && IS_DIGIT(*p)) {
            cj_fail(d, t->digits, "number with leading zero is not allowed");
            return -1;
        }
    }
    else if (IS_DIGIT(*p)) {
        while (p < end && IS_DIGIT(*p))
            p++;
    }
    else {
        cj_fail(d, p, "no digit after sign");
        return -1;
    }
    t->int_end = p;
    if (p < end && *p == '.') {
        p++;
        if (p == end) {
            cj_fail(d, p, EOD);
            return -1;
        }
        if (!IS_DIGIT(*p)) {
            cj_fail(d, p, "no digit after decimal point");
            return -1;
        }
        while (p < end && IS_DIGIT(*p))
            p++;
        t->is_float = 1;
    }
    if (p < end && (*p == 'e' || *p == 'E')) {
        p++;
        if (p < end && (*p == '+' || *p == '-'))
            p++;
        if (p == end) {
            cj_fail(d, p, EOD);
            return -1;
        }
        if (!IS_DIGIT(*p)) {
            cj_fail(d, p, "no digit after exponent sign");
            return -1;
        }
        while (p < end && IS_DIGIT(*p))
            p++;
        t->is_float = 1;
    }
    t->end = p;
    d->p = p;
    return 0;
}

/* The double the number text denotes, correctly rounded; -1.0 with an
   exception set on failure (only memory). */
static inline double num_double(numtext *t)
{
    cj_ptr p = t->digits;
    uint64_t m = 0;
    int nd = 0, frac = 0;
    long e = 0;
    char local[128], *buf;
    Py_ssize_t n = t->end - t->start;
    double v;
    for (; p < t->end && IS_DIGIT(*p); p++) {
        if (nd < 19) {
            m = m * 10 + (*p - '0');
            if (m)
                nd++;
        }
        else
            goto slow;
    }
    if (p < t->end && *p == '.') {
        for (p++; p < t->end && IS_DIGIT(*p); p++) {
            if (nd >= 19)
                goto slow;
            m = m * 10 + (*p - '0');
            if (m)
                nd++;
            frac++;
        }
    }
    if (p < t->end) {
        int eneg = 0;
        p++;
        if (*p == '+' || *p == '-')
            eneg = (*p++ == '-');
        for (; p < t->end; p++) {
            if (e > 100000)
                goto slow;
            e = e * 10 + (*p - '0');
        }
        if (eneg)
            e = -e;
    }
    e -= frac;
    if (m < ((uint64_t)1 << 53) && e >= -22 && e <= 22) {
        v = (double)m;
        v = e >= 0 ? v * pow10_exact[e] : v / pow10_exact[-e];
        return t->neg ? -v : v;
    }
slow:
    buf = n < (Py_ssize_t)sizeof(local) ? local : PyMem_Malloc(n + 1);
    if (buf == NULL) {
        PyErr_NoMemory();
        return -1.0;
    }
    memcpy(buf, t->start, n);
    buf[n] = '\0';
    v = PyOS_string_to_double(buf, NULL, NULL);
    if (buf != local)
        PyMem_Free(buf);
    return v;
}

#endif
