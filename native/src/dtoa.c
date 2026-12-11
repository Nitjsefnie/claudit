/* Shortest round-trip float text (Raffaello Giulietti's Schubfach, after
   Alexander Bolz's C++ rendering), laid out as orjson 3.13.0 writes it. */
#include "cj.h"
#if defined(_MSC_VER) && !defined(__clang__)
#include <intrin.h>
#endif

typedef struct {
    uint64_t hi, lo;
} u128;

#define KMIN (-292)
#define KMAX 326
/* g[k - KMIN] = ceil(10^k / 2^e) with e = floor(log2(10^k)) + 1 - 128, so
   2^127 <= g < 2^128; built exactly with Python ints at import. */
static u128 pow10_table[KMAX - KMIN + 1];

static int floor_log2_pow10(int e) { return (e * 1741647) >> 19; }
static int floor_log10_pow2(int e) { return (e * 315653) >> 20; }
static int floor_log10_three_quarters_pow2(int e) { return (e * 315653 - 131237) >> 20; }

int cj_dtoa_init(void)
{
    PyObject *ten = PyLong_FromLong(10), *one = PyLong_FromLong(1), *sixty_four = PyLong_FromLong(64);
    PyObject *mask = NULL;
    int k, rc = -1;
    if (ten == NULL || one == NULL || sixty_four == NULL)
        goto done;
    mask = PyLong_FromUnsignedLongLong(UINT64_MAX);
    if (mask == NULL)
        goto done;
    for (k = KMIN; k <= KMAX; k++) {
        int e = floor_log2_pow10(k) + 1 - 128;
        PyObject *exp = PyLong_FromLong(k < 0 ? -k : k), *p = NULL, *shift = NULL, *num = NULL,
                 *den = NULL, *neg = NULL, *q = NULL, *val = NULL, *hi = NULL, *lo = NULL;
        int ok = 0;
        if (exp != NULL && (p = PyNumber_Power(ten, exp, Py_None)) != NULL
            && (shift = PyLong_FromLong(e < 0 ? -e : e)) != NULL) {
            if (k >= 0) {
                num = e < 0 ? PyNumber_Lshift(p, shift) : Py_NewRef(p);
                den = e < 0 ? Py_NewRef(one) : PyNumber_Lshift(one, shift);
            }
            else {
                num = PyNumber_Lshift(one, shift);
                den = Py_NewRef(p);
            }
            /* ceil(num / den) as -((-num) // den) */
            if (num != NULL && den != NULL && (neg = PyNumber_Negative(num)) != NULL
                && (q = PyNumber_FloorDivide(neg, den)) != NULL && (val = PyNumber_Negative(q)) != NULL
                && (hi = PyNumber_Rshift(val, sixty_four)) != NULL && (lo = PyNumber_And(val, mask)) != NULL) {
                u128 *g = &pow10_table[k - KMIN];
                g->hi = PyLong_AsUnsignedLongLong(hi);
                g->lo = PyLong_AsUnsignedLongLong(lo);
                ok = !PyErr_Occurred() && (g->hi >> 63) == 1;
            }
        }
        Py_XDECREF(exp); Py_XDECREF(p); Py_XDECREF(shift); Py_XDECREF(num); Py_XDECREF(den);
        Py_XDECREF(neg); Py_XDECREF(q); Py_XDECREF(val); Py_XDECREF(hi); Py_XDECREF(lo);
        if (!ok) {
            if (!PyErr_Occurred())
                PyErr_SetString(PyExc_RuntimeError, "claudit_json: power-of-ten table out of range");
            goto done;
        }
    }
    rc = 0;
done:
    Py_XDECREF(ten);
    Py_XDECREF(one);
    Py_XDECREF(sixty_four);
    Py_XDECREF(mask);
    return rc;
}

static u128 mul64(uint64_t a, uint64_t b)
{
    u128 r;
#if defined(__SIZEOF_INT128__) && !defined(CJ_NO_INT128)
    __extension__ typedef unsigned __int128 wide;
    wide p = (wide)a * b;
    r.hi = (uint64_t)(p >> 64);
    r.lo = (uint64_t)p;
#else
    uint64_t a0 = a & 0xffffffffu, a1 = a >> 32, b0 = b & 0xffffffffu, b1 = b >> 32;
    uint64_t p00 = a0 * b0, p01 = a0 * b1, p10 = a1 * b0, p11 = a1 * b1;
    uint64_t mid = (p00 >> 32) + (p01 & 0xffffffffu) + (p10 & 0xffffffffu);
    r.hi = p11 + (p01 >> 32) + (p10 >> 32) + (mid >> 32);
    r.lo = (mid << 32) | (p00 & 0xffffffffu);
#endif
    return r;
}

static uint64_t round_to_odd(u128 g, uint64_t cp)
{
    u128 x = mul64(g.lo, cp), y = mul64(g.hi, cp);
    uint64_t lo = y.lo + x.hi, hi = y.hi + (lo < y.lo);
    return hi | (lo > 1);
}

/* The shortest decimal digits * 10^exp10 that reads back as the finite,
   positive double whose bits are given; ties go to the even neighbour. */
static void shortest(uint64_t bits, uint64_t *digits, int *exp10)
{
    uint64_t ieee_m = bits & ((((uint64_t)1) << 52) - 1), c, cbl, cb, cbr, vbl, vb, vbr, lower, upper, s;
    int ieee_e = (int)((bits >> 52) & 0x7ff), q, k, h, is_even, lower_closer, u_in, w_in;
    if (ieee_e != 0) {
        c = ieee_m | (((uint64_t)1) << 52);
        q = ieee_e - 1075;
    }
    else {
        c = ieee_m;
        q = 1 - 1075;
    }
    is_even = (c % 2) == 0;
    lower_closer = ieee_m == 0 && ieee_e > 1;
    cbl = 4 * c - 2 + (uint64_t)lower_closer;
    cb = 4 * c;
    cbr = 4 * c + 2;
    k = lower_closer ? floor_log10_three_quarters_pow2(q) : floor_log10_pow2(q);
    h = q + floor_log2_pow10(-k) + 1;
    {
        u128 g = pow10_table[-k - KMIN];
        vbl = round_to_odd(g, cbl << h);
        vb = round_to_odd(g, cb << h);
        vbr = round_to_odd(g, cbr << h);
    }
    lower = vbl + (uint64_t)!is_even;
    upper = vbr - (uint64_t)!is_even;
    s = vb / 4;
    if (s >= 10) {
        uint64_t sp = s / 10;
        int up_in = lower <= 40 * sp, wp_in = 40 * sp + 40 <= upper;
        if (up_in != wp_in) {
            *digits = sp + (uint64_t)wp_in;
            *exp10 = k + 1;
            return;
        }
    }
    u_in = lower <= 4 * s;
    w_in = 4 * s + 4 <= upper;
    if (u_in != w_in) {
        *digits = s + (uint64_t)w_in;
        *exp10 = k;
        return;
    }
    *digits = s + (uint64_t)(vb > 4 * s + 2 || (vb == 4 * s + 2 && (s & 1) != 0));
    *exp10 = k;
}

/* v (below 10^8) as exactly 8 ASCII digits at p, computed in one 64-bit
   word (lanes: 4+4 digits, then 2-digit pairs, then digits) and stored
   whole, so no byte-sized store is read back by a wider load. */
static void eight_digits(char *p, uint32_t v)
{
    uint64_t abcdefgh = (uint64_t)(v / 10000) | ((uint64_t)(v % 10000) << 32);
    uint64_t ab_cd = ((abcdefgh * 10486) >> 20) & 0x0000007F0000007Full;
    uint64_t pairs = ab_cd | ((abcdefgh - ab_cd * 100) << 16);
    uint64_t tens = ((pairs * 103) >> 10) & 0x000F000F000F000Full;
    uint64_t digits = tens | ((pairs - tens * 10) << 8);
    digits |= 0x3030303030303030ull;
#if (defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__) || defined(_MSC_VER)
    memcpy(p, &digits, 8);  /* first digit in the low byte */
#else
    {
        int i;
        for (i = 0; i < 8; i++)
            p[i] = (char)(digits >> (8 * i));
    }
#endif
}

/* Decimal digits in v, 1 <= v < 10^17. */
static const uint64_t pow10_u64[18] = {
    1ull, 10ull, 100ull, 1000ull, 10000ull, 100000ull, 1000000ull, 10000000ull, 100000000ull,
    1000000000ull, 10000000000ull, 100000000000ull, 1000000000000ull, 10000000000000ull,
    100000000000000ull, 1000000000000000ull, 10000000000000000ull, 100000000000000000ull};

static int decimal_length(uint64_t v)
{
    int bits;
#if defined(_MSC_VER) && !defined(__clang__) && (defined(_M_X64) || defined(_M_ARM64))
    unsigned long i;
    _BitScanReverse64(&i, v);
    bits = (int)i + 1;
#elif defined(__GNUC__) || defined(__clang__)
    bits = 64 - __builtin_clzll(v);
#else
    for (bits = 0; (v >> bits) != 0 && bits < 64; bits++)
        ;
#endif
    bits = (bits * 1233) >> 12;
    return bits + (v >= pow10_u64[bits]);
}

/* orjson's float text for finite v into out (room for 40): fixed notation
   for decimal exponents -5..15 with ".0" on integral values, otherwise
   d[.ddd]e+x / d[.ddd]e-x. Returns the length. Copies move a fixed 17
   bytes (the most digits there are) and the length keeps what counts. */
int cj_float_text(double v, char *out)
{
    uint64_t bits, digits, rest;
    char buf[40], *d;
    int exp10, nd, e, n = 0;
    memcpy(&bits, &v, 8);
    if (bits >> 63)
        out[n++] = '-';
    bits &= ~(((uint64_t)1) << 63);
    if (bits == 0) {
        memcpy(out + n, "0.0", 3);
        return n + 3;
    }
    shortest(bits, &digits, &exp10);
    while (digits % 10 == 0) {
        digits /= 10;
        exp10++;
    }
    nd = decimal_length(digits);
    /* All 17 digit places (leading zeros included, then '0' padding for an
       integral value's zeros): one, then two independent runs of eight. */
    memset(buf + 17, '0', sizeof(buf) - 17);
    buf[0] = (char)('0' + digits / 10000000000000000ull);
    rest = digits % 10000000000000000ull;
    eight_digits(buf + 1, (uint32_t)(rest / 100000000));
    eight_digits(buf + 9, (uint32_t)(rest % 100000000));
    d = buf + 17 - nd;
    e = nd - 1 + exp10;
    if (e >= -5 && e < 16) {
        if (exp10 >= 0) {
            /* integral: the digits, exp10 zeros (buf is '0'-filled), ".0" */
            memcpy(out + n, d, 17);
            n += e + 1;
            out[n] = '.';
            out[n + 1] = '0';
            return n + 2;
        }
        if (e >= 0) {
            memcpy(out + n, d, 17);
            out[n + e + 1] = '.';
            memcpy(out + n + e + 2, d + e + 1, 17);
            return n + nd + 1;
        }
        memcpy(out + n, "0.00000", 7);
        memcpy(out + n + 1 - e, d, 17);
        return n + 1 - e + nd;
    }
    out[n] = d[0];
    out[n + 1] = '.';
    memcpy(out + n + 2, d + 1, 16);
    n += nd > 1 ? nd + 1 : 1;
    out[n++] = 'e';
    out[n++] = e < 0 ? '-' : '+';
    if (e < 0)
        e = -e;
    if (e >= 100)
        out[n++] = (char)('0' + e / 100);
    if (e >= 10)
        out[n++] = (char)('0' + e / 10 % 10);
    out[n++] = (char)('0' + e % 10);
    return n;
}
