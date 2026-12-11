/* dumps: compact JSON bytes, identical to orjson 3.13.0's for the JSON
   types. Every write is preceded by a reserve that covers it. */
#include "cj.h"
#include <math.h>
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

static CJ_NOINLINE int grow(enc *e, Py_ssize_t need)
{
    Py_ssize_t ncap;
    char *n;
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

static inline int reserve(enc *e, Py_ssize_t need)
{
    return need <= e->cap - e->len ? 0 : grow(e, need);
}

static inline int put(enc *e, const char *s, Py_ssize_t n)
{
    Py_ssize_t len;
    if (n == 0)
        return 0;
    if (reserve(e, n) < 0)
        return -1;
    len = e->len;  /* read before the copy, which may alias it */
    memcpy(e->buf + len, s, n);
    e->len = len + n;
    return 0;
}

static int encode_error(const char *msg)
{
    PyErr_SetString(PyExc_TypeError, msg);
    return -1;
}

/* ---- scalars ------------------------------------------------------------- */

static const char digit_pairs[] =
    "00010203040506070809101112131415161718192021222324252627282930313233343536373839"
    "40414243444546474849505152535455565758596061626364656667686970717273747576777879"
    "8081828384858687888990919293949596979899";

/* The digits of v (1 to 10^8 - 1) at out, written as one 8-byte word
   (room for 8); returns how many. Its leading zeros are its low bytes. */
static inline int upto8(uint64_t v, char *out)
{
    uint64_t d = cj_bcd8(v);
    int zeros = cj_ctz64(d) / 8;
    cj_store8(out, (d | CJ_ZEROS) >> (8 * zeros));
    return 8 - zeros;
}

/* Decimal digits of v into out (room for 24: whole words are stored);
   returns the length. */
static int utoa(uint64_t v, char *out)
{
    char tmp[24], *p = tmp + sizeof(tmp);
    int n;
    if (v < 10) {
        out[0] = (char)('0' + v);
        return 1;
    }
    if (v < 100000000)
        return upto8(v, out);
    if (v < 10000000000000000ull) {
        uint64_t hi = v / 100000000;
        n = upto8(hi, out);
        cj_store8(out + n, cj_bcd8(v - hi * 100000000) | CJ_ZEROS);
        return n + 8;
    }
    while (v >= 100) {
        unsigned r = (unsigned)(v % 100);
        v /= 100;
        p -= 2;
        memcpy(p, digit_pairs + 2 * r, 2);
    }
    if (v >= 10) {
        p -= 2;
        memcpy(p, digit_pairs + 2 * v, 2);
    }
    else
        *--p = (char)('0' + v);
    n = (int)(tmp + sizeof(tmp) - p);
    memcpy(out, p, (size_t)n);
    return n;
}

/* The integer text of o (an int) into out (room for 25); -1 out of range. */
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

CJ_INLINE int put_int(enc *e, PyObject *o)
{
    int n;
    char *w;
    if (reserve(e, 40) < 0)
        return -1;
    w = e->buf + e->len;
    if (PyLong_CheckExact(o) && PyUnstable_Long_IsCompact((PyLongObject *)o)) {
        /* a single digit: below 2^PyLong_SHIFT in size */
        Py_ssize_t c = PyUnstable_Long_CompactValue((PyLongObject *)o);
        if (c < 0) {
            *w++ = '-';
            e->len++;
            c = -c;
        }
        if (c < 10) {
            *w = (char)('0' + c);
            e->len++;
        }
        else
            e->len += c < 100000000 ? upto8((uint64_t)c, w) : utoa((uint64_t)c, w);
        return 0;
    }
    n = int_text(o, w);
    if (n == -1)
        return encode_error("Integer exceeds 64-bit range");
    if (n < 0)
        return -1;
    e->len += n;
    return 0;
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

#if defined(CJ_LANE)
/* n (below 16) bytes from s to w, in whole words that overlap. */
static inline void copy15(char *w, const char *s, Py_ssize_t n)
{
    if (n >= 8) {
        memcpy(w, s, 8);
        memcpy(w + n - 8, s + n - 8, 8);
    }
    else if (n >= 4) {
        memcpy(w, s, 4);
        memcpy(w + n - 4, s + n - 4, 4);
    }
    else if (n > 0) {
        w[0] = s[0];
        w[n / 2] = s[n / 2];
        w[n - 1] = s[n - 1];
    }
}
#endif

/* Escaped string body from UTF-8 (at least 16 bytes): only ASCII bytes ever
   need an escape, and each writes at most 6 bytes, so every chunk reserves 6
   per byte. */
static int put_utf8_body(enc *e, cj_ptr s, Py_ssize_t n)
{
    cj_ptr end = s + n;
    while (s < end) {
        cj_ptr ce = end - s < CHUNK ? end : s + CHUNK;
        char *o;
        /* 16 more for the whole-block stores below, which may run past
           the bytes they keep. */
        if (reserve(e, (ce - s) * 6 + 16) < 0)
            return -1;
        o = e->buf + e->len;
#if defined(CJ_LANE)
        /* Copy while scanning: store each block whole, keep its clean
           prefix, escape the byte that stopped it. */
        while (ce - s >= 16) {
            uint64_t hi, m = cj_block(s, 0, &hi);
            memcpy(o, s, 16);
            if (m == 0) {
                s += 16;
                o += 16;
                continue;
            }
            m = (uint64_t)(cj_ctz64(m) / CJ_LANE);
            s += m;
            o = escape(o + m, *s++);
        }
        if (s < ce) {
            /* The rest of the chunk is the end of the block ending at ce,
               which the string holds whole: its lanes before s are shifted
               out, then each stop is escaped and the bytes between copied. */
            uint64_t hi, m = cj_block(ce - 16, 0, &hi) >> ((16 - (ce - s)) * CJ_LANE);
            for (;;) {
                Py_ssize_t k = m ? cj_ctz64(m) / CJ_LANE : ce - s;
                copy15(o, (const char *)s, k);
                o += k;
                s += k;
                if (s == ce)
                    break;
                o = escape(o, *s++);
                m >>= (k + 1) * CJ_LANE;
            }
        }
#else
        while (s < ce) {
            int na = 0;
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
#endif
        e->len = o - e->buf;
    }
    return 0;
}

/* Bytes a string body must escape: '"', '\\' and the controls. */
static const unsigned char needs_escape[256] = {
    1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
    0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0};

/* A high bit set in the result's bytes when a byte of x is '"', '\\' or
   below 0x20 (a borrow may flag bytes above it as well): zero only when
   no byte is. Bytes of 0x80 and above are never flagged. */
static inline uint64_t specials8(uint64_t x)
{
    const uint64_t ones = 0x0101010101010101ull;
    uint64_t q = x ^ (ones * '"'), b = x ^ (ones * '\\');
    return (((q - ones) & ~q) | ((b - ones) & ~b) | ((x - ones * 0x20) & ~x)) & (ones * 0x80);
}

/* s[0..n) copied to w when no byte needs an escape; 0 otherwise (w then
   holds bytes the caller overwrites). Whole words, the last overlapping. */
static inline int clean_copy(char *w, const char *s, Py_ssize_t n)
{
    uint64_t x, acc = 0;
    uint32_t a, b;
    Py_ssize_t i;
    if (n >= 8) {
        for (i = 0; i + 8 < n; i += 8) {
            memcpy(&x, s + i, 8);
            acc |= specials8(x);
            memcpy(w + i, &x, 8);
        }
        memcpy(&x, s + n - 8, 8);
        memcpy(w + n - 8, &x, 8);
        return (acc | specials8(x)) == 0;
    }
    if (n >= 4) {
        memcpy(&a, s, 4);
        memcpy(&b, s + n - 4, 4);
        memcpy(w, &a, 4);
        memcpy(w + n - 4, &b, 4);
        return specials8(((uint64_t)b << 32) | a) == 0;
    }
    for (i = 0; i < n; i++) {
        if (needs_escape[(unsigned char)s[i]])
            return 0;
        w[i] = s[i];
    }
    return 1;
}

#if CJ_SSE2
/* The bytes of x that are '"', '\\', below 0x20 or 0x80 and above (a signed
   compare below 0x20 takes both), one bit each. */
static inline uint64_t stops16(__m128i x)
{
    __m128i m = _mm_or_si128(_mm_cmpeq_epi8(x, CJ_BYTES16(CJ_QUOTE)), _mm_cmpeq_epi8(x, CJ_BYTES16(CJ_BSLASH)));
    return (unsigned)_mm_movemask_epi8(_mm_or_si128(m, _mm_cmplt_epi8(x, CJ_BYTES16(CJ_C20))));
}
#elif CJ_NEON
static inline uint64_t stops16(uint8x16_t b)
{
    uint8x16_t m = vorrq_u8(vceqq_u8(b, vdupq_n_u8('"')), vceqq_u8(b, vdupq_n_u8('\\')));
    return cj_nmask(vorrq_u8(m, vcltq_s8(vreinterpretq_s8_u8(b), vdupq_n_s8(0x20))));
}
#endif

#if CJ_SSE2 || CJ_NEON
/* A bit (CJ_LANE bits) per byte of the 16 at p that is '"', '\\', below 0x20
   or 0x80 and above. */
static inline uint64_t specials16(const char *p)
{
#if CJ_SSE2
    return stops16(_mm_loadu_si128((const __m128i *)p));
#else
    return stops16(vld1q_u8((const uint8_t *)p));
#endif
}
#endif

/* The data of a compact ASCII str: right after its header, which is at
   least the 16 bytes clean_str_copy reads before a short str's end. */
typedef char cj_header_holds_a_block[sizeof(PyASCIIObject) >= 16 ? 1 : -1];
static inline const char *ascii_data(PyObject *o)
{
    return (const char *)((PyASCIIObject *)o + 1);
}

/* As clean_copy, for the data s of a compact ASCII str (n up to SHORT_STR),
   tested 16 bytes at a time. Below 16 the block ending at s + n starts in the
   str's header, which precedes its data in the same object, and the header's
   lanes are shifted out. */
static inline int clean_str_copy(char *w, const char *s, Py_ssize_t n)
{
#if CJ_SSE2 || CJ_NEON
    uint64_t m = 0;
    Py_ssize_t i;
    if (n >= 16) {
        for (i = 0; i + 16 < n; i += 16) {
            m |= specials16(s + i);
            memcpy(w + i, s + i, 16);
        }
        memcpy(w + n - 16, s + n - 16, 16);
        return (m | specials16(s + n - 16)) == 0;
    }
    if (n == 0)
        return 1;
    m = specials16(s + n - 16) >> ((16 - n) * CJ_LANE);
    copy15(w, s, n);
    return m == 0;
#else
    return clean_copy(w, s, n);
#endif
}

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

/* One code unit c at o: escaped if ASCII that needs it, else UTF-8; NULL for
   a surrogate. */
static inline char *put_unit(char *o, Py_UCS4 c)
{
    if (c >= 0x80)
        return utf8_cp(o, c);
    if (needs_escape[c])
        return escape(o, c);
    *o = (char)c;
    return o + 1;
}

/* A 16-unit block (as 16-bit lanes in lo, hi) narrowed to bytes. The
   narrowing saturates, so a unit of 0x80 or above becomes a byte of 0x80 or
   above, or 0 (a control byte) from an SSE2 lane of 0x8000 or above read as
   negative: stops16 flags every such byte. */
#if CJ_SSE2
typedef __m128i block_t;
#define narrow16(lo, hi) _mm_packus_epi16(lo, hi)
#define store16(p, b) _mm_storeu_si128((__m128i *)(p), b)

/* 8 UCS-4 units at u as 16-bit lanes: signed saturation keeps ASCII exact
   and leaves every other unit above 0x7f. */
static inline __m128i ucs4_lanes(const Py_UCS4 *u)
{
    return _mm_packs_epi32(_mm_loadu_si128((const __m128i *)u), _mm_loadu_si128((const __m128i *)u + 1));
}
#elif CJ_NEON
typedef uint8x16_t block_t;
#define narrow16(lo, hi) vcombine_u8(vqmovn_u16(lo), vqmovn_u16(hi))
#define store16(p, b) vst1q_u8((uint8_t *)(p), b)

static inline uint16x8_t ucs4_lanes(const Py_UCS4 *u)
{
    return vcombine_u16(vqmovn_u32(vld1q_u32(u)), vqmovn_u32(vld1q_u32(u + 4)));
}
#endif

/* The escaped UTF-8 of UCS-2 / UCS-4 units [j, end) at o; NULL at a
   surrogate. A block is stored whole; when it holds stops, each is written in
   place and the block's next lanes are stored again after it from tmp (its 16
   bytes, then 16 zeros), so the caller leaves 16 bytes of room past the 6 a
   unit may need. Units after the last whole block go one at a time. */
#define DEFINE_UNITS_BODY(K, T, VEC, LANES)                                         \
static char *units_body_##K(char *o, const T *u, Py_ssize_t j, Py_ssize_t end)   \
{                                                                                \
    unsigned char tmp[32] = {0};                                                 \
    Py_ssize_t last = end - 16;                                                  \
    while (VEC && j <= last) {                                                   \
        block_t b = narrow16(LANES(u + j), LANES(u + j + 8));                    \
        uint64_t bad = stops16(b);                                               \
        int p = 0;                                                               \
        store16(o, b);                                                           \
        if (bad == 0) {                                                          \
            o += 16;                                                             \
            j += 16;                                                             \
            continue;                                                            \
        }                                                                        \
        store16(tmp, b);                                                         \
        do {                                                                     \
            int i = cj_ctz64(bad) / BLOCK_LANE;                                  \
            o += i - p;                                                          \
            if ((o = put_unit(o, u[j + i])) == NULL)                             \
                return NULL;                                                     \
            p = i + 1;                                                           \
            memcpy(o, tmp + p, 16);                                              \
            bad &= ~((((uint64_t)1 << BLOCK_LANE) - 1) << (i * BLOCK_LANE));     \
        } while (bad);                                                           \
        o += 16 - p;                                                             \
        j += 16;                                                                 \
    }                                                                            \
    for (; j < end; j++)                                                         \
        if ((o = put_unit(o, u[j])) == NULL)                                     \
            return NULL;                                                         \
    return o;                                                                    \
}
#if CJ_SSE2 || CJ_NEON
#define BLOCK_LANE CJ_LANE
#if CJ_SSE2
#define ucs2_lanes(p) _mm_loadu_si128((const __m128i *)(p))
#else
#define ucs2_lanes(p) vld1q_u16(p)
#endif
DEFINE_UNITS_BODY(2, Py_UCS2, 1, ucs2_lanes)
DEFINE_UNITS_BODY(4, Py_UCS4, 1, ucs4_lanes)
#else
typedef int block_t;
#define BLOCK_LANE 1
#define narrow16(lo, hi) 0
#define stops16(b) 0
#define store16(p, b) ((void)(b))
#define no_lanes(p) 0
DEFINE_UNITS_BODY(2, Py_UCS2, 0, no_lanes)
DEFINE_UNITS_BODY(4, Py_UCS4, 0, no_lanes)
#endif

/* Escaped UTF-8 body of a non-ASCII str, encoded from its code units (no
   UTF-8 copy is made or kept). Each unit writes at most 6 bytes, and every
   chunk reserves 6 per unit, and 16 for the block stores, before writing. */
static int put_unicode_body(enc *e, int kind, const void *data, Py_ssize_t n)
{
    Py_ssize_t i = 0;
    while (i < n) {
        Py_ssize_t m = n - i < CHUNK ? n - i : CHUNK;
        char *o;
        if (reserve(e, m * 6 + 16) < 0)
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
        else if (kind == PyUnicode_2BYTE_KIND)
            o = units_body_2(o, (const Py_UCS2 *)data + i, 0, m);
        else
            o = units_body_4(o, (const Py_UCS4 *)data + i, 0, m);
        if (o == NULL)
            return encode_error("str is not valid UTF-8: surrogates not allowed");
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

/* Every str put_str does not copy whole: non-ASCII, longer than SHORT_STR,
   or needing an escape. The body escaped, from its UTF-8 or code units. */
static CJ_NOINLINE int put_str_slow(enc *e, PyObject *o)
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

CJ_INLINE int put_str(enc *e, PyObject *o)
{
    Py_ssize_t n = PyUnicode_GET_LENGTH(o), len;
    if (PyUnicode_IS_COMPACT_ASCII(o) && n <= SHORT_STR) {
        char *w;
        if (reserve(e, n + 2) < 0)
            return -1;
        len = e->len;
        w = e->buf + len;
        if (clean_str_copy(w + 1, ascii_data(o), n)) {
            w[0] = '"';
            w[n + 1] = '"';
            e->len = len + n + 2;
            return 0;
        }
    }
    return put_str_slow(e, o);
}

/* ---- containers ---------------------------------------------------------- */

static CJ_NOINLINE int put_container(enc *e, PyObject *o, int depth);
CJ_INLINE int put_value(enc *e, PyObject *o, int depth);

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
    uint64_t prefix;  /* the key's first 8 bytes, big-endian, zero-padded */
    const char *key;  /* its raw UTF-8: str data, or the arena */
    Py_ssize_t len;
    PyObject *val;
} sort_item;

static uint64_t key_prefix(const char *k, Py_ssize_t n)
{
    uint64_t p = 0;
    if (n >= 8)
        memcpy(&p, k, 8);
    else if (n >= 4) {
        /* Two overlapping words: the bytes they share are the same. */
        uint32_t lo, hi;
        memcpy(&lo, k, 4);
        memcpy(&hi, k + n - 4, 4);
        p = lo | (uint64_t)hi << (8 * (n - 4));
    }
    else {
        Py_ssize_t i;
        for (i = 0; i < n; i++)
            p |= (uint64_t)(unsigned char)k[i] << (8 * i);
    }
#if defined(_MSC_VER) && !defined(__clang__)
    return _byteswap_uint64(p);
#elif defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
    return __builtin_bswap64(p);
#else
    {
        uint64_t be = 0;
        Py_ssize_t i;
        for (i = 0; i < 8; i++)
            be = (be << 8) | (i < n ? (unsigned char)k[i] : 0);
        return be;
    }
#endif
}

/* Byte order of the keys. The prefix settles most pairs; equal prefixes (a
   zero pad included) fall back to the whole bytes. Equal keys (under
   OPT_NON_STR_KEYS, 1 and "1") are never less, so the stable sorts below
   keep them in dict order. */
static inline int item_less(const sort_item *x, const sort_item *y)
{
    Py_ssize_t n;
    int c;
    if (x->prefix != y->prefix)
        return x->prefix < y->prefix;
    n = x->len < y->len ? x->len : y->len;
    c = n ? memcmp(x->key, y->key, n) : 0;
    if (c)
        return c < 0;
    return x->len < y->len;
}

#define SMALL_SORT 16

static void insertion_sort(sort_item *a, Py_ssize_t n)
{
    Py_ssize_t i, j;
    for (i = 1; i < n; i++) {
        sort_item t = a[i];
        for (j = i; j > 0 && item_less(&t, &a[j - 1]); j--)
            a[j] = a[j - 1];
        a[j] = t;
    }
}

/* Bottom-up merge sort of a (n items) using tmp (n items): runs of
   SMALL_SORT sorted by insertion, then merged pairwise. */
static void merge_sort(sort_item *a, sort_item *tmp, Py_ssize_t n)
{
    Py_ssize_t w, i;
    sort_item *src = a, *dst = tmp, *t;
    for (i = 0; i < n; i += SMALL_SORT)
        insertion_sort(a + i, n - i < SMALL_SORT ? n - i : SMALL_SORT);
    for (w = SMALL_SORT; w < n; w *= 2) {
        for (i = 0; i < n; i += 2 * w) {
            Py_ssize_t l = i, m = i + w < n ? i + w : n, r = i + 2 * w < n ? i + 2 * w : n;
            Py_ssize_t x = l, y = m, k = l;
            while (x < m && y < r)
                dst[k++] = item_less(&src[y], &src[x]) ? src[y++] : src[x++];
            while (x < m)
                dst[k++] = src[x++];
            while (y < r)
                dst[k++] = src[y++];
        }
        t = src;
        src = dst;
        dst = t;
    }
    if (src != a)
        memcpy(a, src, (size_t)n * sizeof(sort_item));
}

/* sep, then "key": with the key's raw UTF-8 escaped; one reservation for a
   short key. */
static CJ_NOINLINE int put_key_slow(enc *e, char sep, const char *k, Py_ssize_t n)
{
    Py_ssize_t i;
    char *w;
    if (n > SHORT_STR) {
        char open[2] = {sep, '"'};
        if (put(e, open, 2) < 0 || put_utf8_body(e, (cj_ptr)k, n) < 0)
            return -1;
        return put(e, "\":", 2);
    }
    if (reserve(e, n * 6 + 4) < 0)
        return -1;
    w = e->buf + e->len;
    *w++ = sep;
    *w++ = '"';
    for (i = 0; i < n; i++) {
        unsigned char c = (unsigned char)k[i];
        if (needs_escape[c])
            w = escape(w, c);
        else
            *w++ = (char)c;
    }
    *w++ = '"';
    *w++ = ':';
    e->len = w - e->buf;
    return 0;
}

/* sep ('{' or ','), then "key": for the n bytes at k, which are a compact
   ASCII str's data when str is set (see clean_str_copy). */
CJ_INLINE int put_key(enc *e, char sep, const char *k, Py_ssize_t n, int str)
{
    if (n <= SHORT_STR) {
        Py_ssize_t len;
        char *w;
        if (reserve(e, n + 4) < 0)
            return -1;
        len = e->len;
        w = e->buf + len;
        if (str ? clean_str_copy(w + 2, k, n) : clean_copy(w + 2, k, n)) {
            w[0] = sep;
            w[1] = '"';
            w[n + 2] = '"';
            w[n + 3] = ':';
            e->len = len + n + 4;
            return 0;
        }
    }
    return put_key_slow(e, sep, k, n);
}

#define SMALL_DICT 8

static CJ_NOINLINE int put_sorted_dict(enc *e, PyObject *o, int depth)
{
    Py_ssize_t n = PyDict_GET_SIZE(o), pos = 0, i = 0;
    sort_item local[SMALL_DICT], *items = n <= SMALL_DICT ? local : PyMem_Malloc(2 * n * sizeof(sort_item));
    enc keys = {NULL, 0, 0, 0, NULL, NULL};  /* arena for keys that are not compact ASCII str */
    PyObject *k, *v;
    int rc = -1;
    if (items == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    while (i < n && PyDict_Next(o, &pos, &k, &v)) {
        sort_item *it = &items[i];
        it->key = NULL;
        it->prefix = (uint64_t)keys.len;  /* the key's arena offset, until the arena stops moving */
        it->val = v;
        if (PyUnicode_CheckExact(k) || ((e->opts & CJ_OPT_NON_STR_KEYS) && PyUnicode_Check(k))) {
            if (PyUnicode_IS_COMPACT_ASCII(k)) {
                it->key = ascii_data(k);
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
            it->len = keys.len - (Py_ssize_t)it->prefix;
        i++;
    }
    n = i;
    /* The arena has stopped moving: point its keys into it. */
    for (i = 0; i < n; i++) {
        if (items[i].key == NULL)
            items[i].key = keys.buf + items[i].prefix;
        items[i].prefix = key_prefix(items[i].key, items[i].len);
    }
    if (n <= SMALL_SORT)
        insertion_sort(items, n);
    else
        merge_sort(items, items + n, n);
    /* A key outside the arena is a compact ASCII str's data (no str's data
       starts at or just past the arena's end: its header lies before it). */
    for (i = 0; i < n; i++) {
        const char *key = items[i].key;
        if (put_key(e, i ? ',' : '{', key, items[i].len, (uintptr_t)key - (uintptr_t)keys.buf > (uintptr_t)keys.len) < 0
            || put_value(e, items[i].val, depth + 1) < 0)
            goto done;
    }
    rc = n ? put(e, "}", 1) : put(e, "{}", 2);
done:
    if (items != local)
        PyMem_Free(items);
    if (keys.buf != NULL)
        PyMem_Free(keys.buf);
    return rc;
}

static int put_dict(enc *e, PyObject *o, int depth)
{
    Py_ssize_t pos = 0;
    PyObject *k, *v;
    char sep = '{';
    if (e->opts & CJ_OPT_SORT_KEYS)
        return put_sorted_dict(e, o, depth);
    while (PyDict_Next(o, &pos, &k, &v)) {
        if (PyUnicode_CheckExact(k) || ((e->opts & CJ_OPT_NON_STR_KEYS) && PyUnicode_Check(k))) {
            if (PyUnicode_IS_ASCII(k)) {
                if (put_key(e, sep, (const char *)PyUnicode_1BYTE_DATA(k), PyUnicode_GET_LENGTH(k), PyUnicode_IS_COMPACT(k)) < 0)
                    return -1;
            }
            else if (put(e, &sep, 1) < 0 || put_str(e, k) < 0 || put(e, ":", 1) < 0)
                return -1;
        }
        else if (!(e->opts & CJ_OPT_NON_STR_KEYS))
            return encode_error("Dict key must be str");
        else {
            char t[40];
            int tn = key_text(k, t);
            if (tn < 0 || put_key(e, sep, t, tn, 0) < 0)
                return -1;
        }
        sep = ',';
        if (put_value(e, v, depth + 1) < 0)
            return -1;
    }
    return sep == '{' ? put(e, "{}", 2) : put(e, "}", 1);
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

/* Inlined into each container loop: the scalars a document is mostly made
   of cost no call, and a container one out-of-line call. */
CJ_INLINE int put_value(enc *e, PyObject *o, int depth)
{
    PyTypeObject *t = Py_TYPE(o);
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
    if (t == &PyLong_Type || (t != &PyBool_Type && PyLong_Check(o)))
        return put_int(e, o);
    if (t == &PyDict_Type || t == &PyList_Type || t == &PyTuple_Type
        || PyDict_Check(o) || PyList_Check(o))
        return put_container(e, o, depth);
    if (PyUnicode_Check(o))
        return put_str(e, o);
    PyErr_Format(PyExc_TypeError, "Type is not JSON serializable: %s", t->tp_name);
    return -1;
}

static int put_container(enc *e, PyObject *o, int depth)
{
    if (depth >= CJ_ENC_MAX_DEPTH)
        return encode_error("Recursion limit reached");
    if (PyDict_Check(o))
        return put_dict(e, o, depth);
    return put_seq(e, o, depth);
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
