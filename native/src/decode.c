/* loads: one pass over the input, iterative (an explicit frame stack, so the
   C stack never grows with nesting), rejecting where orjson 3.13.0 rejects. */
#include "dec.h"

PyObject *cj_JSONDecodeError;

/* ---- errors -------------------------------------------------------------- */

void cj_fail(dec *d, cj_ptr at, const char *msg)
{
    PyObject *doc, *exc;
    if (PyErr_Occurred() && !PyErr_ExceptionMatches(PyExc_UnicodeError))
        return;  /* MemoryError and the like pass through unchanged */
    PyErr_Clear();
    if (d->doc && PyUnicode_Check(d->doc))
        doc = Py_NewRef(d->doc);
    else
        doc = PyUnicode_DecodeUTF8((const char *)d->start, d->end - d->start, "replace");
    if (doc == NULL)
        return;
    exc = PyObject_CallFunction(cj_JSONDecodeError, "sOn", msg, doc,
                                (Py_ssize_t)(at - d->start));
    Py_DECREF(doc);
    if (exc != NULL) {
        PyErr_SetObject(cj_JSONDecodeError, exc);
        Py_DECREF(exc);
    }
}

/* ---- buffers ------------------------------------------------------------- */

static CJ_NOINLINE int grow_stack(dec *d)
{
    Py_ssize_t ncap = d->cap * 2;
    PyObject **n;
    if (d->stk == d->stk_local) {
        n = PyMem_Malloc(ncap * sizeof(PyObject *));
        if (n != NULL)
            memcpy(n, d->stk, d->sp * sizeof(PyObject *));
    }
    else
        n = PyMem_Realloc(d->stk, ncap * sizeof(PyObject *));
    if (n == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    d->stk = n;
    d->cap = ncap;
    return 0;
}

static inline int push(dec *d, PyObject *v)
{
    if (d->sp == d->cap && grow_stack(d) < 0) {
        Py_DECREF(v);
        return -1;
    }
    d->stk[d->sp++] = v;
    return 0;
}

/* Room for need more bytes at offset used of the scratch buffer. */
static int scr_room(dec *d, Py_ssize_t used, Py_ssize_t need)
{
    Py_ssize_t ncap;
    unsigned char *n;
    if (used + need <= d->scr_cap)
        return 0;
    ncap = d->scr_cap;
    while (ncap < used + need) {
        if (ncap > PY_SSIZE_T_MAX / 2) {
            PyErr_NoMemory();
            return -1;
        }
        ncap *= 2;
    }
    /* A fresh buffer takes exactly the old one's capacity: a write past the
       room the copy loops keep would lose its bytes here (a wrong string),
       never live on in an allocator's slack. */
    n = PyMem_Malloc(ncap);
    if (n == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    memcpy(n, d->scr, d->scr_cap);
    if (d->scr != d->scr_local)
        PyMem_Free(d->scr);
    d->scr = n;
    d->scr_cap = ncap;
    return 0;
}

/* ---- strings ------------------------------------------------------------- */

static PyObject *ascii_str(cj_ptr s, Py_ssize_t n)
{
    PyObject *u = PyUnicode_New(n, 127);
    if (u != NULL)
        memcpy(PyUnicode_1BYTE_DATA(u), s, n);
    return u;
}

/* Units widened from ASCII bytes: 16 at a time while the next 16 bytes are
   ASCII (SSE2 or NEON); returns how many it wrote. */
static inline Py_ssize_t widen_ascii2(cj_ptr p, cj_ptr end, Py_UCS2 *o)
{
    cj_ptr p0 = p;
#if CJ_SSE2
    const __m128i z = _mm_setzero_si128();
    while (end - p >= 16) {
        __m128i x = _mm_loadu_si128((const __m128i *)p);
        if (_mm_movemask_epi8(x))
            break;
        _mm_storeu_si128((__m128i *)o, _mm_unpacklo_epi8(x, z));
        _mm_storeu_si128((__m128i *)o + 1, _mm_unpackhi_epi8(x, z));
        p += 16;
        o += 16;
    }
#elif CJ_NEON
    while (end - p >= 16) {
        uint8x16_t x = vld1q_u8(p);
        if (vmaxvq_u8(x) >= 0x80)
            break;
        vst1q_u16(o, vmovl_u8(vget_low_u8(x)));
        vst1q_u16(o + 8, vmovl_u8(vget_high_u8(x)));
        p += 16;
        o += 16;
    }
#else
    (void)end;
    (void)o;
#endif
    return p - p0;
}

static inline Py_ssize_t widen_ascii4(cj_ptr p, cj_ptr end, Py_UCS4 *o)
{
    cj_ptr p0 = p;
#if CJ_SSE2
    const __m128i z = _mm_setzero_si128();
    while (end - p >= 16) {
        __m128i x = _mm_loadu_si128((const __m128i *)p), lo, hi;
        if (_mm_movemask_epi8(x))
            break;
        lo = _mm_unpacklo_epi8(x, z);
        hi = _mm_unpackhi_epi8(x, z);
        _mm_storeu_si128((__m128i *)o, _mm_unpacklo_epi16(lo, z));
        _mm_storeu_si128((__m128i *)o + 1, _mm_unpackhi_epi16(lo, z));
        _mm_storeu_si128((__m128i *)o + 2, _mm_unpacklo_epi16(hi, z));
        _mm_storeu_si128((__m128i *)o + 3, _mm_unpackhi_epi16(hi, z));
        p += 16;
        o += 16;
    }
#elif CJ_NEON
    while (end - p >= 16) {
        uint8x16_t x = vld1q_u8(p);
        uint16x8_t lo, hi;
        if (vmaxvq_u8(x) >= 0x80)
            break;
        lo = vmovl_u8(vget_low_u8(x));
        hi = vmovl_u8(vget_high_u8(x));
        vst1q_u32(o, vmovl_u16(vget_low_u16(lo)));
        vst1q_u32(o + 4, vmovl_u16(vget_high_u16(lo)));
        vst1q_u32(o + 8, vmovl_u16(vget_low_u16(hi)));
        vst1q_u32(o + 12, vmovl_u16(vget_high_u16(hi)));
        p += 16;
        o += 16;
    }
#else
    (void)end;
    (void)o;
#endif
    return p - p0;
}

/* The code point of the valid UTF-8 sequence at *pp (lead 0x80 or above),
   advancing past it. */
static inline Py_UCS4 utf8_next(cj_ptr *pp)
{
    cj_ptr p = *pp;
    if (p[0] < 0xE0) {
        *pp = p + 2;
        return ((Py_UCS4)(p[0] & 0x1F) << 6) | (p[1] & 0x3F);
    }
    if (p[0] < 0xF0) {
        *pp = p + 3;
        return ((Py_UCS4)(p[0] & 0x0F) << 12) | ((Py_UCS4)(p[1] & 0x3F) << 6) | (p[2] & 0x3F);
    }
    *pp = p + 4;
    return ((Py_UCS4)(p[0] & 0x07) << 18) | ((Py_UCS4)(p[1] & 0x3F) << 12) | ((Py_UCS4)(p[2] & 0x3F) << 6)
           | (p[3] & 0x3F);
}

/* The str of the UTF-8 [s, s + n), which holds a byte of 0x80 or above, in
   the kind its widest character needs, as PyUnicode_DecodeUTF8 builds it:
   one pass validates (RFC 3629: no overlongs, surrogates or code points past
   U+10FFFF) and counts, the second decodes into the str's own buffer. */
static PyObject *utf8_str(dec *d, cj_ptr at, cj_ptr s, Py_ssize_t n)
{
    cj_ptr p = s, end = s + n;
    Py_ssize_t cont = 0;
    Py_UCS4 maxchar = 0xFF;
    PyObject *u;
    while (p < end) {
        unsigned char c = *p;
        if (c < 0x80) {
            p = cj_skip_ascii(p, end);
            continue;
        }
        if (c >= 0xC2 && c <= 0xDF) {
            if (end - p < 2 || (p[1] & 0xC0) != 0x80)
                goto bad;
            if (c >= 0xC4)
                maxchar = maxchar > 0xFFFF ? maxchar : 0xFFFF;
            p += 2;
            cont += 1;
        }
        else if (c >= 0xE0 && c <= 0xEF) {
            unsigned char lo = c == 0xE0 ? 0xA0 : 0x80, hi = c == 0xED ? 0x9F : 0xBF;
            if (end - p < 3 || p[1] < lo || p[1] > hi || (p[2] & 0xC0) != 0x80)
                goto bad;
            maxchar = maxchar > 0xFFFF ? maxchar : 0xFFFF;
            p += 3;
            cont += 2;
        }
        else if (c >= 0xF0 && c <= 0xF4) {
            unsigned char lo = c == 0xF0 ? 0x90 : 0x80, hi = c == 0xF4 ? 0x8F : 0xBF;
            if (end - p < 4 || p[1] < lo || p[1] > hi || (p[2] & 0xC0) != 0x80 || (p[3] & 0xC0) != 0x80)
                goto bad;
            maxchar = 0x10FFFF;
            p += 4;
            cont += 3;
        }
        else
            goto bad;
    }
    u = PyUnicode_New(n - cont, maxchar);
    if (u == NULL)
        return NULL;
    p = s;
    if (maxchar == 0xFF) {
        Py_UCS1 *o = PyUnicode_1BYTE_DATA(u);
        while (p < end) {
            cj_ptr r = cj_skip_ascii(p, end);
            memcpy(o, p, r - p);
            o += r - p;
            p = r;
            if (p < end)
                *o++ = (Py_UCS1)utf8_next(&p);
        }
    }
    else if (maxchar == 0xFFFF) {
        Py_UCS2 *o = PyUnicode_2BYTE_DATA(u);
        while (p < end) {
            Py_ssize_t k = widen_ascii2(p, end, o);
            p += k;
            o += k;
            if (p >= end)
                break;
            *o++ = (Py_UCS2)(*p < 0x80 ? *p++ : utf8_next(&p));
        }
    }
    else {
        Py_UCS4 *o = PyUnicode_4BYTE_DATA(u);
        while (p < end) {
            Py_ssize_t k = widen_ascii4(p, end, o);
            p += k;
            o += k;
            if (p >= end)
                break;
            *o++ = *p < 0x80 ? *p++ : utf8_next(&p);
        }
    }
    return u;
bad:
    cj_fail(d, at, "str is not valid UTF-8: surrogates not allowed");
    return NULL;
}

/* Keys up to 64 ASCII bytes are interned once and cached: the dict lookups
   the callers make with literal keys then compare by identity. A slot keeps
   its key's length and two words that hold every byte of a key of 16 or
   fewer (its first and last 8, 4 or 1 bytes, overlapping), and a hit
   compares every byte, so two keys sharing a slot never stand in for each
   other. */
#define KEY_CACHE_BITS 12
#define KEY_CACHE (1 << KEY_CACHE_BITS)
static struct {
    PyObject *key;
    uint64_t a, b;
    Py_ssize_t n;
} key_cache[KEY_CACHE];

static PyObject *cached_key(cj_ptr s, Py_ssize_t n)
{
    uint64_t a = 0, b = 0, h;
    PyObject *k;
    if (n > 64)
        return ascii_str(s, n);
    if (n >= 8) {
        memcpy(&a, s, 8);
        memcpy(&b, s + n - 8, 8);
    }
    else if (n >= 4) {
        uint32_t lo, hi;
        memcpy(&lo, s, 4);
        memcpy(&hi, s + n - 4, 4);
        a = lo | (uint64_t)hi << 32;
    }
    else if (n > 0)
        a = s[0] | (uint64_t)s[n / 2] << 8 | (uint64_t)s[n - 1] << 16;
    h = (a ^ (b << 7) ^ (b >> 57) ^ (uint64_t)n) * 0x9E3779B97F4A7C15ull;
    h >>= 64 - KEY_CACHE_BITS;
    if (key_cache[h].key != NULL && key_cache[h].n == n && key_cache[h].a == a && key_cache[h].b == b
        && (n <= 16 || memcmp(PyUnicode_1BYTE_DATA(key_cache[h].key) + 8, s + 8, n - 16) == 0))
        return Py_NewRef(key_cache[h].key);
    k = ascii_str(s, n);
    if (k == NULL)
        return NULL;
    PyUnicode_InternInPlace(&k);
    if (PyObject_Hash(k) == -1) {
        Py_DECREF(k);
        return NULL;
    }
    Py_XSETREF(key_cache[h].key, Py_NewRef(k));
    key_cache[h].a = a;
    key_cache[h].b = b;
    key_cache[h].n = n;
    return k;
}

/* The rest of a string whose first escape (or an error) is at p: the text
   from s copied into the scratch buffer with its escapes decoded, a 16-byte
   block at a time, each block stored whole and its clean prefix kept. */
static CJ_NOINLINE PyObject *parse_escaped(dec *d, cj_ptr open, cj_ptr s, cj_ptr p, int nonascii)
{
    cj_ptr end = d->end;
    Py_ssize_t used = p - s;
    int w;
    if (scr_room(d, 0, used + 32) < 0)
        return NULL;
    memcpy(d->scr, s, used);
    s = p;
    /* A block is stored only while 32 bytes are free before it, so at the top
       of the loop, after a stop inside one, at least 17 are: an escape writes
       at most 4. */
    for (;;) {
        if (s == end) {
            cj_fail(d, end, EOD);
            return NULL;
        }
        if (*s == '"')
            break;
        if (*s != '\\') {
            cj_fail(d, s, "unexpected control character in string");
            return NULL;
        }
        if (end - s >= 2 && cj_esc[s[1]]) {
            d->scr[used++] = cj_esc[s[1]];
            s += 2;
        }
        else {
            w = unescape(d, &s, d->scr + used);
            if (w < 0)
                return NULL;
            if (d->scr[used] >= 0x80)  /* a lead byte when the escape wrote more than one */
                nonascii = 1;
            used += w;
        }
#if defined(CJ_LANE)
        for (;;) {
            /* The last block the input holds, or the scratch has room for
               while keeping 32 bytes free after it. An address, not a pointer:
               when no block fits it lies before s, perhaps before the input. */
            uintptr_t last = (uintptr_t)end - 16;
            uint64_t hi, m, seen_hi = 0;
            if ((Py_ssize_t)(last - (uintptr_t)s) > d->scr_cap - used - 32)
                last = (uintptr_t)s + (uintptr_t)(d->scr_cap - used - 32);
            while ((uintptr_t)s <= last) {
                m = cj_block(s, 0, &hi);
                memcpy(d->scr + used, s, 16);
                if (m == 0) {
                    seen_hi |= hi;
                    s += 16;
                    used += 16;
                    continue;
                }
                m = (uint64_t)(cj_ctz64(m) / CJ_LANE);
                nonascii |= (seen_hi | (hi & ((((uint64_t)1) << (m * CJ_LANE)) - 1))) != 0;
                s += m;
                used += (Py_ssize_t)m;
                goto special;
            }
            nonascii |= seen_hi != 0;
            if (end - s < 16)
                break;
            if (scr_room(d, used, 48) < 0)
                return NULL;
        }
#endif
        p = cj_scan(s, end, 0, &nonascii);
        if (scr_room(d, used, (p - s) + 32) < 0)
            return NULL;
        memcpy(d->scr + used, s, p - s);
        used += p - s;
        s = p;
#if defined(CJ_LANE)
    special:;
#endif
    }
    d->p = s + 1;
    if (nonascii)
        return utf8_str(d, open, d->scr, used);
    return ascii_str(d->scr, used);
}

/* The string whose opening quote is at d->p. */
static PyObject *parse_str(dec *d, int is_key)
{
    cj_ptr open = d->p, s = open + 1, q;
    int nonascii = 0;
    q = cj_scan(s, d->end, 0, &nonascii);
    if (q < d->end && *q == '"') {
        d->p = q + 1;
        if (nonascii)
            return utf8_str(d, open, s, q - s);
        return is_key ? cached_key(s, q - s) : ascii_str(s, q - s);
    }
    return parse_escaped(d, open, s, q, nonascii);
}

/* ---- numbers ------------------------------------------------------------- */

static PyObject *parse_num(dec *d)
{
    numtext t;
    double v;
    if (scan_num(d, &t) < 0)
        return NULL;
    if (!t.is_float) {
        Py_ssize_t nd = t.int_end - t.digits;
        if (nd <= 19) {
            uint64_t m = 0;
            cj_ptr p;
            for (p = t.digits; p < t.int_end; p++)
                m = m * 10 + (uint64_t)(*p - '0');
            if (!t.neg)
                return PyLong_FromUnsignedLongLong(m);
            if (m <= (uint64_t)INT64_MAX)
                return PyLong_FromLongLong(-(long long)m);
            if (m == (uint64_t)INT64_MAX + 1)
                return PyLong_FromLongLong(INT64_MIN);
        }
        else if (nd == 20 && !t.neg && memcmp(t.digits, "18446744073709551615", 20) <= 0) {
            uint64_t m = 0;
            cj_ptr p;
            for (p = t.digits; p < t.int_end; p++)
                m = m * 10 + (uint64_t)(*p - '0');
            return PyLong_FromUnsignedLongLong(m);
        }
    }
    v = num_double(&t);
    if (v == -1.0 && PyErr_Occurred())
        return NULL;
    if (isinf(v)) {
        cj_fail(d, t.start, "number is infinity when parsed as double");
        return NULL;
    }
    return PyFloat_FromDouble(v);
}

/* ---- the document -------------------------------------------------------- */

static inline const cj_node *member_shape(const cj_node *obj, PyObject *key)
{
    Py_ssize_t i, n;
    const char *k;
    if (obj == NULL || obj->kind != CJ_OBJ)
        return NULL;
    /* Interned, the key is the shape's own interned name when they are equal
       (speed only: no test sees this branch go, the byte compare below gives
       the same answer). */
    if (PyUnicode_CHECK_INTERNED(key)) {
        size_t j;
        for (j = cj_name_hash(key) & (size_t)obj->mask; obj->table[j].name != NULL; j = (j + 1) & (size_t)obj->mask)
            if (obj->table[j].name == key)
                return obj->table[j].kid;
        return obj->other;
    }
    if (PyUnicode_IS_ASCII(key)) {
        k = (const char *)PyUnicode_1BYTE_DATA(key);
        n = PyUnicode_GET_LENGTH(key);
    }
    else {
        k = PyUnicode_AsUTF8AndSize(key, &n);
        if (k == NULL) {
            PyErr_Clear();
            return obj->other;
        }
    }
    for (i = 0; i < obj->nkeys; i++)
        if (obj->klens[i] == n && memcmp(obj->keys[i], k, n) == 0)
            return obj->kids[i];
    return obj->other;
}

static PyObject *close_container(dec *d, frame *f)
{
    Py_ssize_t n = d->sp - f->base, i;
    PyObject **items = d->stk + f->base, *c;
    if (!f->is_obj) {
        c = PyList_New(n);
        if (c != NULL) {
            for (i = 0; i < n; i++)
                PyList_SET_ITEM(c, i, items[i]);
            d->sp = f->base;
        }
        return c;
    }
    c = PyDict_New();
    if (c == NULL)
        return NULL;
    for (i = 0; i < n; i += 2) {
        if (PyDict_SetItem(c, items[i], items[i + 1]) < 0) {
            Py_DECREF(c);
            return NULL;
        }
    }
    for (i = 0; i < n; i++)
        Py_DECREF(items[i]);
    d->sp = f->base;
    return c;
}

static PyObject *parse(dec *d, const cj_node *shape)
{
    frame frames[CJ_DEC_MAX_DEPTH];
    int depth = 0;
    PyObject *v, *k;
    frame *f;
    cj_ptr at;
value:
    if (skip_ws(d) < 0)
        return NULL;
    at = d->p;
    switch (*at) {
    case '"':
        v = parse_str(d, 0);
        break;
    case '{':
    case '[':
        if (depth >= CJ_DEC_MAX_DEPTH) {
            cj_fail(d, at, "recursion limit exceeded");
            return NULL;
        }
        f = &frames[depth++];
        f->base = d->sp;
        f->is_obj = *at == '{';
        f->shape = shape;
        d->p++;
        if (skip_ws(d) < 0)
            return NULL;
        if (*d->p == (f->is_obj ? '}' : ']')) {
            d->p++;
            depth--;
            v = f->is_obj ? PyDict_New() : PyList_New(0);
            break;
        }
        if (f->is_obj)
            goto key;
        shape = (shape && shape->kind == CJ_ARR) ? shape->elem : NULL;
        goto value;
    case 't':
        v = lit(d, "true", 4) < 0 ? NULL : Py_NewRef(Py_True);
        break;
    case 'f':
        v = lit(d, "false", 5) < 0 ? NULL : Py_NewRef(Py_False);
        break;
    case 'n':
        v = lit(d, "null", 4) < 0 ? NULL : Py_NewRef(Py_None);
        break;
    default:
        if (*at == '-' || IS_DIGIT(*at)) {
            v = parse_num(d);
            break;
        }
        cj_fail(d, at, "unexpected character, expected a JSON value");
        return NULL;
    }
have:
    if (v == NULL)
        return NULL;
    if (depth == 0)
        return v;
    if (push(d, v) < 0)
        return NULL;
member_done:
    f = &frames[depth - 1];
    if (skip_ws(d) < 0)
        return NULL;
    if (*d->p == ',') {
        d->p++;
        if (f->is_obj)
            goto key;
        shape = (f->shape && f->shape->kind == CJ_ARR) ? f->shape->elem : NULL;
        goto value;
    }
    if (*d->p == (f->is_obj ? '}' : ']')) {
        d->p++;
        v = close_container(d, f);
        depth--;
        goto have;
    }
    cj_fail(d, d->p, f->is_obj ? "unexpected character, expected ',' or '}'"
                            : "unexpected character, expected ',' or ']'");
    return NULL;
key:
    f = &frames[depth - 1];
    if (skip_ws(d) < 0)
        return NULL;
    if (*d->p != '"') {
        cj_fail(d, d->p, "unexpected character, expected a string key");
        return NULL;
    }
    k = parse_str(d, 1);
    if (k == NULL)
        return NULL;
    if (skip_ws(d) < 0 || *d->p != ':') {
        if (!PyErr_Occurred())
            cj_fail(d, d->p, "unexpected character, expected ':' after key");
        Py_DECREF(k);
        return NULL;
    }
    d->p++;
    shape = member_shape(f->shape, k);
    if (shape == &cj_skip_node) {
        Py_DECREF(k);
        if (cj_skip_value(d, depth) < 0)
            return NULL;
        goto member_done;
    }
    if (push(d, k) < 0)
        return NULL;
    goto value;
}

PyObject *cj_loads(PyObject *data, const cj_node *shape)
{
    dec d;
    Py_buffer view;
    int has_view = 0;
    PyObject *v = NULL;
    const char *buf;
    Py_ssize_t len;
    d.doc = NULL;
    if (PyBytes_CheckExact(data)) {
        buf = PyBytes_AS_STRING(data);
        len = PyBytes_GET_SIZE(data);
    }
    else if (PyUnicode_CheckExact(data)) {
        d.doc = data;
        buf = PyUnicode_AsUTF8AndSize(data, &len);
        if (buf == NULL) {
            d.start = d.end = (cj_ptr) "";
            cj_fail(&d, d.start, "str is not valid UTF-8: surrogates not allowed");
            return NULL;
        }
    }
    else if ((PyByteArray_CheckExact(data) || PyMemoryView_Check(data))
             && PyObject_GetBuffer(data, &view, PyBUF_SIMPLE) == 0) {
        /* The buffer stays exported until the parse ends, so a memoryview
           cannot be released, nor a bytearray resized, underneath it. */
        has_view = 1;
        buf = view.buf;
        len = view.len;
    }
    else {
        PyErr_Clear();  /* a non-contiguous memoryview's BufferError */
        d.start = d.end = (cj_ptr) "";
        cj_fail(&d, d.start, "Input must be bytes, bytearray, memoryview, or str");
        return NULL;
    }
    d.start = d.p = (cj_ptr)buf;
    d.end = d.start + len;
    d.stk = d.stk_local;
    d.sp = 0;
    d.cap = sizeof(d.stk_local) / sizeof(d.stk_local[0]);
    d.scr = d.scr_local;
    d.scr_cap = sizeof(d.scr_local);
    if (len == 0)
        cj_fail(&d, d.p, "Input is a zero-length, empty document");
    else if (len >= 3 && memcmp(buf, "\xef\xbb\xbf", 3) == 0)
        cj_fail(&d, d.p, "UTF-8 byte order mark (BOM) is not supported");
    else {
        /* A shape of False validates the whole document and builds nothing. */
        if (shape == &cj_skip_node)
            v = cj_skip_value(&d, 0) < 0 ? NULL : Py_NewRef(Py_None);
        else
            v = parse(&d, shape);
        if (v != NULL) {
            while (d.p < d.end && (*d.p == ' ' || *d.p == '\n' || *d.p == '\r' || *d.p == '\t'))
                d.p++;
            if (d.p != d.end) {
                cj_fail(&d, d.p, "unexpected content after document");
                Py_CLEAR(v);
            }
        }
    }
    while (d.sp > 0)
        Py_DECREF(d.stk[--d.sp]);
    if (d.stk != d.stk_local)
        PyMem_Free(d.stk);
    if (d.scr != d.scr_local)
        PyMem_Free(d.scr);
    if (has_view)
        PyBuffer_Release(&view);
    return v;
}

