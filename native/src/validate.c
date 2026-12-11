/* Validation without building: the same accept/reject rules as decode.c
   for the values a Decoder shape skips, creating no Python object. */
#include "dec.h"

/* Strict UTF-8 (RFC 3629): no overlongs, surrogates or code points past
   U+10FFFF. 1 if [s, end) is valid. */
static int utf8_ok(cj_ptr s, cj_ptr end)
{
    while (s < end) {
        unsigned char c = *s;
        if (c < 0x80) {
            s = cj_skip_ascii(s, end);
            continue;
        }
        if (c >= 0xC2 && c <= 0xDF) {
            if (end - s < 2 || (s[1] & 0xC0) != 0x80)
                return 0;
            s += 2;
        }
        else if (c >= 0xE0 && c <= 0xEF) {
            unsigned char lo = c == 0xE0 ? 0xA0 : 0x80, hi = c == 0xED ? 0x9F : 0xBF;
            if (end - s < 3 || s[1] < lo || s[1] > hi || (s[2] & 0xC0) != 0x80)
                return 0;
            s += 3;
        }
        else if (c >= 0xF0 && c <= 0xF4) {
            unsigned char lo = c == 0xF0 ? 0x90 : 0x80, hi = c == 0xF4 ? 0x8F : 0xBF;
            if (end - s < 4 || s[1] < lo || s[1] > hi || (s[2] & 0xC0) != 0x80
                || (s[3] & 0xC0) != 0x80)
                return 0;
            s += 4;
        }
        else
            return 0;
    }
    return 1;
}

static int skip_str(dec *d)
{
    cj_ptr open = d->p, s = open + 1, p;
    int nonascii = 0;
    unsigned char tmp[4];
    for (;;) {
        p = cj_scan(s, d->end, 0, &nonascii);
        if (nonascii && !utf8_ok(s, p)) {
            cj_fail(d, open, "str is not valid UTF-8: surrogates not allowed");
            return -1;
        }
        nonascii = 0;
        if (p == d->end) {
            cj_fail(d, d->end, EOD);
            return -1;
        }
        if (*p == '"')
            break;
        if (*p != '\\') {
            cj_fail(d, p, "unexpected control character in string");
            return -1;
        }
        if (d->end - p >= 2 && cj_esc[p[1]])
            p += 2;
        else if (unescape(d, &p, tmp) < 0)
            return -1;
        s = p;
    }
    d->p = p + 1;
    return 0;
}

static int skip_num(dec *d)
{
    numtext t;
    Py_ssize_t ndig;
    if (scan_num(d, &t) < 0)
        return -1;
    ndig = t.int_end - t.digits;
    /* Without an exponent a number of at most 300 integer digits is below
       1e300, so only those two shapes can reach infinity. */
    if (ndig > 300 || memchr(t.int_end, 'e', t.end - t.int_end) != NULL
        || memchr(t.int_end, 'E', t.end - t.int_end) != NULL) {
        double v = num_double(&t);
        if (v == -1.0 && PyErr_Occurred())
            return -1;
        if (isinf(v)) {
            cj_fail(d, t.start, "number is infinity when parsed as double");
            return -1;
        }
    }
    return 0;
}

/* Validate the value at d->p, nested at depth, building nothing. */
int cj_skip_value(dec *d, int depth)
{
    int base = depth;
    /* kinds[i]: 1 object, 0 array, for nesting levels above base */
    unsigned char kinds[CJ_DEC_MAX_DEPTH + 1];
    int top = 0;  /* open containers inside the skipped value */
value:
    if (skip_ws(d) < 0)
        return -1;
    switch (*d->p) {
    case '"':
        if (skip_str(d) < 0)
            return -1;
        break;
    case '{':
    case '[':
        if (base + top >= CJ_DEC_MAX_DEPTH) {
            cj_fail(d, d->p, "recursion limit exceeded");
            return -1;
        }
        kinds[top++] = *d->p == '{';
        d->p++;
        if (skip_ws(d) < 0)
            return -1;
        if (*d->p == (kinds[top - 1] ? '}' : ']')) {
            d->p++;
            top--;
            break;
        }
        if (kinds[top - 1])
            goto key;
        goto value;
    case 't':
        if (lit(d, "true", 4) < 0)
            return -1;
        break;
    case 'f':
        if (lit(d, "false", 5) < 0)
            return -1;
        break;
    case 'n':
        if (lit(d, "null", 4) < 0)
            return -1;
        break;
    default:
        if (*d->p == '-' || IS_DIGIT(*d->p)) {
            if (skip_num(d) < 0)
                return -1;
            break;
        }
        cj_fail(d, d->p, "unexpected character, expected a JSON value");
        return -1;
    }
next:
    if (top == 0)
        return 0;
    if (skip_ws(d) < 0)
        return -1;
    if (*d->p == ',') {
        d->p++;
        if (kinds[top - 1])
            goto key;
        goto value;
    }
    if (*d->p == (kinds[top - 1] ? '}' : ']')) {
        d->p++;
        top--;
        goto next;
    }
    cj_fail(d, d->p, kinds[top - 1] ? "unexpected character, expected ',' or '}'"
                                 : "unexpected character, expected ',' or ']'");
    return -1;
key:
    if (skip_ws(d) < 0)
        return -1;
    if (*d->p != '"') {
        cj_fail(d, d->p, "unexpected character, expected a string key");
        return -1;
    }
    if (skip_str(d) < 0 || skip_ws(d) < 0)
        return -1;
    if (*d->p != ':') {
        cj_fail(d, d->p, "unexpected character, expected ':' after key");
        return -1;
    }
    d->p++;
    goto value;
}

