/* Shortest round-trip float text, laid out as orjson 3.13.0 writes it.

   The digits come from the scaling step of Victor Zverovich's Zmij
   (https://github.com/vitaut/zmij), which orjson's printer also runs:
   one 64x128-bit multiplication by 10^(-k-1) yields the shorter candidate
   and the fraction its extra digit is read from.
   Copyright (c) 2025 - present, Victor Zverovich. Used under the MIT
   license: the above copyright notice and this permission notice shall be
   included in all copies or substantial portions of the Software. */
#include "cj.h"
#include "simd.h"
#if !defined(CJ_DTOA_SSE2) && (defined(__x86_64__) || defined(_M_X64))
#define CJ_DTOA_SSE2 1
#endif

typedef struct {
    uint64_t hi, lo;
} u128;

#define KMIN (-293)
#define KMAX 324
/* pow10_table[k - KMIN] = floor(10^k * 2^(127 - floor(log2(10^k)))), so
   2^127 <= entry < 2^128; built exactly with Python ints at import. */
static u128 pow10_table[KMAX - KMIN + 1];

static int floor_log2_pow10(int e) { return (e * 1741647) >> 19; }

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
        int s = 127 - floor_log2_pow10(k);
        PyObject *exp = PyLong_FromLong(k < 0 ? -k : k), *p = NULL, *shift = NULL, *val = NULL,
                 *num = NULL, *hi = NULL, *lo = NULL;
        int ok = 0;
        if (exp != NULL && (p = PyNumber_Power(ten, exp, Py_None)) != NULL
            && (shift = PyLong_FromLong(s < 0 ? -s : s)) != NULL) {
            if (k >= 0)
                val = s < 0 ? PyNumber_Rshift(p, shift) : PyNumber_Lshift(p, shift);
            else if ((num = PyNumber_Lshift(one, shift)) != NULL)
                val = PyNumber_FloorDivide(num, p);
            if (val != NULL && (hi = PyNumber_Rshift(val, sixty_four)) != NULL
                && (lo = PyNumber_And(val, mask)) != NULL) {
                u128 *g = &pow10_table[k - KMIN];
                g->hi = PyLong_AsUnsignedLongLong(hi);
                g->lo = PyLong_AsUnsignedLongLong(lo);
                ok = !PyErr_Occurred() && (g->hi >> 63) == 1;
            }
        }
        Py_XDECREF(exp); Py_XDECREF(p); Py_XDECREF(shift); Py_XDECREF(val);
        Py_XDECREF(num); Py_XDECREF(hi); Py_XDECREF(lo);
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

/* (x * 10 + c) >> 64 */
static int times10_hi(uint64_t x, uint64_t c)
{
    u128 p = mul64(x, 10);
    return (int)(p.hi + (p.lo + c < p.lo));
}

/* sig (15 or 16 digits) * 10^(exp + 1), then the 17th digit when
   has_last: the shortest correctly rounded decimal of bin_sig * 2^bin_exp. */
typedef struct {
    uint64_t sig;
    int exp, last, has_last;
} decimal;

static decimal to_decimal(uint64_t bin_sig, int bin_exp, int regular)
{
    decimal r;
    int dec_exp = (bin_exp * 315653 - (regular ? 0 : 131072)) >> 20;
    int shift = bin_exp + ((-(dec_exp + 1) * 217707) >> 16) + 1 + 6;
    u128 pow10 = pow10_table[-dec_exp - 1 - KMIN];
    uint64_t y = bin_sig << shift;
    u128 p = mul64(pow10.hi, y);
    uint64_t lo = p.lo + mul64(pow10.lo, y).hi, hi = p.hi + (lo < p.lo);
    uint64_t fractional = (hi << 58) | (lo >> 6), half_ulp = pow10.hi >> (7 - shift);
    int round_up, round_down;
    r.sig = hi >> 6;
    r.exp = dec_exp;
    if (!regular) {
        int low;
        round_up = half_ulp > ~(uint64_t)0 - fractional;
        round_down = (half_ulp >> 1) > fractional;
        r.last = times10_hi(fractional, (((uint64_t)1) << 63) - 1);
        low = times10_hi(fractional - (half_ulp >> 1), ~(uint64_t)0);
        if (r.last < low)
            r.last = low;
    }
    else {
        half_ulp += 1 - (bin_sig & 1);
        round_up = fractional + half_ulp < fractional;
        round_down = half_ulp > fractional;
        /* the bias covers the fraction's truncated low bits */
        r.last = fractional == ((uint64_t)1) << 62 ? 2 : times10_hi(fractional, (((uint64_t)1) << 63) + 6);
    }
    r.sig += (uint64_t)round_up;
    r.has_last = !(round_up || round_down);
    return r;
}

/* The digits of hi and lo (each below 10^8) as 16 bytes, one digit a
   byte, first digit lowest: w0 holds hi's, w1 lo's. Returns how many lead
   up to the last nonzero one (hi is never 0). Both halves split into
   4-digit groups, then pairs, then digits. */
#if CJ_DTOA_SSE2
static int bcd16(uint64_t hi, uint64_t lo, uint64_t *w0, uint64_t *w1)
{
    __m128i x = _mm_set_epi64x((long long)hi, (long long)lo), q, y, d100, z, bcd;
    int mask;
    /* (v / 10000) << 32 | v % 10000 in each 64-bit lane, then lanes reversed */
    q = _mm_srli_epi64(_mm_mul_epu32(x, _mm_set1_epi64x(109951163)), 40);
    y = _mm_add_epi64(x, _mm_mul_epu32(q, _mm_set1_epi64x(4294957296ll)));
    y = _mm_shuffle_epi32(y, _MM_SHUFFLE(0, 1, 2, 3));
    d100 = _mm_srli_epi16(_mm_mulhi_epu16(y, _mm_set1_epi32(5243)), 3);
    z = _mm_or_si128(_mm_slli_epi32(_mm_sub_epi16(y, _mm_mullo_epi16(d100, _mm_set1_epi32(100))), 16), d100);
    bcd = _mm_sub_epi16(_mm_slli_epi16(z, 8),
                        _mm_mullo_epi16(_mm_set1_epi16(2559), _mm_mulhi_epu16(z, _mm_set1_epi16(6554))));
    mask = _mm_movemask_epi8(_mm_cmpgt_epi8(bcd, _mm_setzero_si128()));
    *w0 = (uint64_t)_mm_cvtsi128_si64(bcd);
    *w1 = (uint64_t)_mm_cvtsi128_si64(_mm_unpackhi_epi64(bcd, bcd));
    return 64 - cj_clz64((uint64_t)mask);
}
#else
static uint64_t bcd8(uint64_t v)
{
    uint64_t abcdefgh = (v / 10000) | ((v % 10000) << 32);
    uint64_t ab_cd = ((abcdefgh * 10486) >> 20) & 0x0000007F0000007Full;
    uint64_t pairs = ab_cd | ((abcdefgh - ab_cd * 100) << 16);
    uint64_t tens = ((pairs * 103) >> 10) & 0x000F000F000F000Full;
    return tens | ((pairs - tens * 10) << 8);
}

static int bcd16(uint64_t hi, uint64_t lo, uint64_t *w0, uint64_t *w1)
{
    *w0 = bcd8(hi);
    *w1 = bcd8(lo);
    return *w1 ? 16 - cj_clz64(*w1) / 8 : 8 - cj_clz64(*w0) / 8;
}
#endif

/* w's bytes at p, its low byte first. */
static void store8(char *p, uint64_t w)
{
#if (defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__) || defined(_MSC_VER)
    memcpy(p, &w, 8);
#else
    int i;
    for (i = 0; i < 8; i++)
        p[i] = (char)(w >> (8 * i));
#endif
}

#define ZEROS 0x3030303030303030ull

/* orjson's float text for finite v into out (room for 40): fixed notation
   for decimal exponents -5..15 with ".0" on integral values, otherwise
   d[.ddd]e+x / d[.ddd]e-x. Returns the length. The up to 17 digits stay in
   registers (w0, w1, last) and are stored whole, '0'-padded, at the place
   each layout needs them; nothing written is read back. */
int cj_float_text(double v, char *out)
{
    uint64_t bits, mant, w0, w1, last;
    int raw_exp, n, e, nd, start;
    decimal d;
    char *p;
    memcpy(&bits, &v, 8);
    out[0] = '-';
    n = (int)(bits >> 63);
    bits &= ~(((uint64_t)1) << 63);
    if (bits == 0) {
        memcpy(out + n, "0.0", 3);
        return n + 3;
    }
    mant = bits & ((((uint64_t)1) << 52) - 1);
    raw_exp = (int)(bits >> 52);
    if (raw_exp == 0) {
        /* subnormal: renormalise the digits to 16 or 17 places */
        uint64_t s;
        d = to_decimal(mant, 1 - 1075, 1);
        s = d.sig * 10 + (uint64_t)(d.has_last ? d.last : 0);
        while (s < 1000000000000000ull) {
            s *= 10;
            d.exp--;
        }
        d.sig = s / 10;
        d.last = (int)(s % 10);
        d.has_last = d.last != 0;
    }
    else
        d = to_decimal(mant | (((uint64_t)1) << 52), raw_exp - 1075, mant != 0);
    start = d.sig < 1000000000000000ull;  /* 15 digits: a leading '0' to drop */
    e = d.exp + 16 - start;
    nd = bcd16(d.sig / 100000000, d.sig % 100000000, &w0, &w1);
    nd = (d.has_last ? 17 : nd) - start;
    w0 |= ZEROS;
    w1 |= ZEROS;
    last = d.has_last ? (uint64_t)('0' + d.last) : '0';
    if (start) {
        w0 = (w0 >> 8) | (w1 << 56);
        w1 = (w1 >> 8) | (last << 56);
        last = '0';
    }
    p = out + n;
    if (e >= -5 && e < 16) {
        int j = e + 1;
        if (e >= nd - 1) {
            /* integral: the digits, '0' padding to e + 1 places, ".0" */
            store8(p, w0);
            store8(p + 8, w1);
            p[j] = '.';
            p[j + 1] = '0';
            return n + j + 2;
        }
        if (e >= 0) {
            /* j integral digits, '.', the rest moved up one place */
            store8(p, w0);
            store8(p + 8, w1);
            if (j < 8) {
                store8(p + j + 1, (w0 >> (8 * j)) | (w1 << (64 - 8 * j)));
                store8(p + j + 9, (w1 >> (8 * j)) | (last << (64 - 8 * j)));
            }
            else if (j == 8) {
                store8(p + 9, w1);
                p[17] = (char)last;
            }
            else if (j < 16)
                store8(p + j + 1, (w1 >> (8 * (j - 8))) | (last << (64 - 8 * (j - 8))));
            else
                p[17] = (char)last;
            p[j] = '.';
            return n + nd + 1;
        }
        /* "0." and -e - 1 zeros, then the digits */
        store8(p, 0x3030303030302e30ull);
        p += 1 - e;
        store8(p, w0);
        store8(p + 8, w1);
        p[16] = (char)last;
        return n + 1 - e + nd;
    }
    store8(p + 1, w0);
    store8(p + 9, w1);
    p[17] = (char)last;
    p[0] = (char)w0;
    p[1] = '.';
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
