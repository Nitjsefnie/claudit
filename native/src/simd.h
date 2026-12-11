/* Byte scans: SSE2 on x86-64, NEON on AArch64, 8-byte words elsewhere. */
#ifndef CJ_SIMD_H
#define CJ_SIMD_H

#include <stdint.h>
#include <string.h>

#if defined(__SSE2__) || defined(_M_X64)
#include <emmintrin.h>
#define CJ_SSE2 1
#elif defined(__aarch64__) || defined(_M_ARM64)
#include <arm_neon.h>
#define CJ_NEON 1
#endif

#if defined(_MSC_VER) && !defined(__clang__)
#include <intrin.h>
static inline int cj_ctz64(uint64_t x)
{
    unsigned long i;
#if defined(_M_X64) || defined(_M_ARM64)
    _BitScanForward64(&i, x);
#else
    if (_BitScanForward(&i, (unsigned long)x))
        return (int)i;
    _BitScanForward(&i, (unsigned long)(x >> 32));
    i += 32;
#endif
    return (int)i;
}
/* x is never 0 */
static inline int cj_clz64(uint64_t x)
{
    unsigned long i;
#if defined(_M_X64) || defined(_M_ARM64)
    _BitScanReverse64(&i, x);
#else
    if (_BitScanReverse(&i, (unsigned long)(x >> 32)))
        return 31 - (int)i;
    _BitScanReverse(&i, (unsigned long)x);
#endif
    return 63 - (int)i;
}
#else
static inline int cj_ctz64(uint64_t x) { return __builtin_ctzll(x); }
static inline int cj_clz64(uint64_t x) { return __builtin_clzll(x); }
#endif

typedef const unsigned char *cj_ptr;

#if CJ_SSE2
#if defined(_MSC_VER) && !defined(__clang__)
#define CJ_ALIGN16 __declspec(align(16))
#else
#define CJ_ALIGN16 __attribute__((aligned(16)))
#endif
/* '"', '\\', 0x1f and 0x20 in each of 16 bytes. Defined in module.c, so no
   other unit knows the values: each use loads them, one instruction, where a
   known constant is rebuilt from an immediate in three after every call. */
enum { CJ_QUOTE, CJ_BSLASH, CJ_C1F, CJ_C20 };
#if defined(__GNUC__) && !defined(_WIN32)
__attribute__((visibility("hidden")))  /* addressed directly, not through the GOT */
#endif
extern const unsigned char cj_bytes16[4][16];
#define CJ_BYTES16(i) _mm_load_si128((const __m128i *)cj_bytes16[i])

/* Bit i set where byte i of the 16 at s is '"', '\\' or below 0x20; with
   high set also where it is 0x80 or above. *hi gets the high-bit mask. */
static inline uint64_t cj_block(cj_ptr s, int high, uint64_t *hi)
{
    __m128i x = _mm_loadu_si128((const __m128i *)s);
    __m128i c1f = CJ_BYTES16(CJ_C1F);
    __m128i m = _mm_or_si128(_mm_cmpeq_epi8(x, CJ_BYTES16(CJ_QUOTE)),
                             _mm_cmpeq_epi8(x, CJ_BYTES16(CJ_BSLASH)));
    m = _mm_or_si128(m, _mm_cmpeq_epi8(_mm_max_epu8(x, c1f), c1f));
    *hi = (uint64_t)(unsigned)_mm_movemask_epi8(x);
    return (uint64_t)(unsigned)_mm_movemask_epi8(m) | (high ? *hi : 0);
}
#define CJ_LANE 1
#elif CJ_NEON
static inline uint64_t cj_nmask(uint8x16_t v)
{
    uint8x8_t n = vshrn_n_u16(vreinterpretq_u16_u8(v), 4);
    return vget_lane_u64(vreinterpret_u64_u8(n), 0);
}
static inline uint64_t cj_block(cj_ptr s, int high, uint64_t *hi)
{
    uint8x16_t x = vld1q_u8(s);
    uint8x16_t m = vorrq_u8(vceqq_u8(x, vdupq_n_u8('"')), vceqq_u8(x, vdupq_n_u8('\\')));
    m = vorrq_u8(m, vcltq_u8(x, vdupq_n_u8(0x20)));
    *hi = cj_nmask(vcgeq_u8(x, vdupq_n_u8(0x80)));
    return cj_nmask(m) | (high ? *hi : 0);
}
#define CJ_LANE 4
#endif

static inline int cj_special(unsigned char c, int high)
{
    return c == '"' || c == '\\' || c < 0x20 || (high && c >= 0x80);
}

/* First byte in [s, end) that is '"', '\\' or a control character (or, with
   high, 0x80 and above); end if none. *nonascii is set when a byte of 0x80
   or above precedes the returned position. */
static inline cj_ptr cj_scan(cj_ptr s, cj_ptr end, int high, int *nonascii)
{
#if defined(CJ_LANE)
    cj_ptr s0 = s;
    uint64_t seen_hi = 0, hi, m;  /* the high-bit lanes of the blocks passed */
    int i;
    while (end - s >= 16) {
        m = cj_block(s, high, &hi);
        if (m)
            goto found;
        seen_hi |= hi;
        s += 16;
    }
    /* A tail of a span of 16 or more: re-read the last 16 bytes, dropping
       the lanes already seen, rather than finish byte by byte. */
    if (s < end && end - s0 >= 16) {
        int seen = (16 - (int)(end - s)) * CJ_LANE;
        m = cj_block(end - 16, high, &hi) >> seen;
        hi >>= seen;
        if (m)
            goto found;
        if (seen_hi | hi)
            *nonascii = 1;
        return end;
    }
    if (seen_hi)
        *nonascii = 1;
#endif
    /* 8 bytes at a time (no false negatives; a flagged word is re-read
       byte by byte below). */
    while (end - s >= 8) {
        const uint64_t ones = 0x0101010101010101ull, highs = 0x8080808080808080ull;
        uint64_t w, q, b, c;
        memcpy(&w, s, 8);
        q = w ^ (ones * '"');
        b = w ^ (ones * '\\');
        c = ((q - ones) & ~q) | ((b - ones) & ~b) | ((w - ones * 0x20) & ~w);
        if ((c | (high ? w : 0)) & highs)
            break;
        if (w & highs)
            *nonascii = 1;
        s += 8;
    }
    for (; s < end; s++) {
        if (cj_special(*s, high))
            return s;
        if (*s >= 0x80)
            *nonascii = 1;
    }
    return s;
#if defined(CJ_LANE)
found:
    i = cj_ctz64(m) / CJ_LANE;
    if (seen_hi | (hi & ((((uint64_t)1) << (i * CJ_LANE)) - 1)))
        *nonascii = 1;
    return s + i;
#endif
}

/* First byte in [s, end) of 0x80 or above; end if none. */
static inline cj_ptr cj_skip_ascii(cj_ptr s, cj_ptr end)
{
#if CJ_SSE2
    while (end - s >= 16) {
        unsigned m = (unsigned)_mm_movemask_epi8(_mm_loadu_si128((const __m128i *)s));
        if (m)
            return s + cj_ctz64(m);
        s += 16;
    }
#elif CJ_NEON
    while (end - s >= 16) {
        uint64_t m = cj_nmask(vcgeq_u8(vld1q_u8(s), vdupq_n_u8(0x80)));
        if (m)
            return s + cj_ctz64(m) / 4;
        s += 16;
    }
#endif
    while (end - s >= 8) {
        uint64_t w;
        memcpy(&w, s, 8);
        if (w & 0x8080808080808080ull)
            break;
        s += 8;
    }
    while (s < end && *s < 0x80)
        s++;
    return s;
}

#endif
