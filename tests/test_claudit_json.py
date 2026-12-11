"""claudit_json: orjson 3.13.0's reject set, value types and output bytes.

Every loads and dumps expectation below was measured from orjson 3.13.0, the
codec this module replaces (kept as literals, so the suite needs no orjson), or is stdlib json's
where it agrees with orjson on every value given; the Decoder test pins claudit_json's own shape contract."""
from __future__ import annotations

import ctypes
import hashlib
import json
import math
import sys
from typing import Any, cast

from claudit_json import OPT_NON_STR_KEYS, OPT_SORT_KEYS, Decoder, JSONDecodeError, JSONEncodeError, dumps, loads
import pytest

NEST = 1024  # the deepest nesting loads accepts
DEEP = object()  # a near miss only checked for acceptance


def nest(depth: int, kind: str) -> bytes:
    """depth levels of arrays, objects, or both alternating."""
    opens = {"array": [b"["], "object": [b'{"a":'], "mixed": [b"[", b'{"a":']}[kind]
    closes = {b"[": b"]", b'{"a":': b"}"}
    seq = [opens[i % len(opens)] for i in range(depth)]
    return b"".join(seq) + (b"0" if seq[-1] != b"[" else b"") + b"".join(closes[o] for o in reversed(seq))


# (class, rejected input, accepted near miss, the near miss's value)
REJECTS = [
    ("NaN", b"NaN", b'"NaN"', "NaN"), ("-NaN", b"[-NaN]", b"[-0]", [0]), ("nan", b"nan", b"null", None),
    ("Infinity", b"Infinity", b"1e308", 1e308), ("-Infinity", b"-Infinity", b"-1e308", -1e308),
    ("inf", b"[inf]", b"[1]", [1]), ("overflow", b"1e400", b"1e-400", 0.0),
    ("overflow digits", b"1" * 310, b"1" * 309, 1.1111111111111112e308),
    ("overlong", b'"\xc0\xaf"', b'"\x2f"', "/"), ("overlong 3", b'"\xe0\x80\xaf"', b'"\xe0\xa0\x80"', "\u0800"),
    ("UTF-8 surrogate", b'"\xed\xa0\x80"', b'"\xed\x9f\xbf"', "\ud7ff"),
    ("past U+10FFFF", b'"\xf4\x90\x80\x80"', b'"\xf4\x8f\xbf\xbf"', "\U0010ffff"),
    ("truncated", b'"\xe2\x82"', b'"\xe2\x82\xac"', "\u20ac"), ("stray continuation", b'"a\x80"', b'"a\xc2\x80"', "a\x80"),
    ("byte outside string", b"[1]\xff", b"[1] ", [1]), ("lone high", b'"\\ud800"', b'"\\ud800\\udc00"', "\U00010000"),
    ("lone low", b'"\\udc00"', b'"\\uffff"', "\uffff"), ("misordered", b'"\\udc00\\ud800"', b'"\\ud83d\\ude00"', "\U0001f600"),
    ("high then other", b'"\\ud800\\u0041"', b'"\\u0041"', "A"), ("bad escape", b'"\\x0041"', b'"\\/"', "/"),
    ("raw control", b'"a\x1fb"', b'"a\x7fb"', "a\x7fb"), ("raw tab", b'"\t"', b'"\\t"', "\t"),
    ("leading zero", b"01", b"0", 0), ("leading zero neg", b"-01", b"-0.1", -0.1),
    ("trailing comma array", b"[1,]", b"[1]", [1]), ("trailing comma object", b'{"a":1,}', b'{"a":1}', {"a": 1}),
    ("trailing garbage", b"[1] x", b"[1]\r\n\t ", [1]), ("NUL after", b"[1]\x00", b"[1]", [1]),
    ("BOM", b"\xef\xbb\xbf[1]", b'"\xef\xbb\xbf"', "\ufeff"), ("empty", b"", b"0", 0), ("blank", b" \n", b" 0\n", 0),
    ("form feed", b"\x0c[]", b"\n[]", []), ("truncated doc", b'{"a":', b'{"a":0}', {"a": 0}),
    ("array depth", nest(NEST + 1, "array"), nest(NEST, "array"), DEEP),
    ("object depth", nest(NEST + 1, "object"), nest(NEST, "object"), DEEP),
    ("mixed depth", nest(NEST + 1, "mixed"), nest(NEST, "mixed"), DEEP),
    ("4-byte overlong", b'"\xf0\x80\x80\x80"', b'"\xf0\x90\x80\x80"', "\U00010000"), ("lead F5", b'"\xf5\x80\x80\x80"', b'"\xf4\x80\x80\x80"', "\U00100000"),
    ("bad third byte", b'"\xe2\x82A"', b'"\xe2\x82\xac"', "\u20ac"), ("bad fourth byte", b'"\xf0\x9f\x98A"', b'"\xf0\x9f\x98\x80"', "\U0001f600"),
    ("bad byte in a passed block", b'"' + b"\xff" * 16 + b'a"', b'"' + b"\xc3\xa9" * 8 + b'a"', "\u00e9" * 8 + "a"),
    ("literal at end", b"tru", b"true", True), ("bad literal", b"[fals]", b"[false]", [False]), ("escape at end", b'"\\', b'"\\\\"', "\\"),
    ("short \\u", b'"\\u12', b'"\\u12F4"', "\u12f4"), ("bad hex digits", b'"\\u1-g4"', b'"\\u12f4"', "\u12f4"), ("end after escape", b'"\\n', b'"\\n"', "\n"),
    ("unterminated", b'"abc', b'"abc"', "abc"), ("unterminated block", b'"' + b"a" * 20, b'"' + b"a" * 20 + b'"', "a" * 20),
    ("unterminated non-ASCII", b'"' + b"\xc3\xa9" * 10, b'"' + b"\xc3\xa9" * 10 + b'"', "\u00e9" * 10),
    ("unterminated at a block's end", b'"' + b"\xc3\xa9" * 8, b'"' + b"\xc3\xa9" * 8 + b'"', "\u00e9" * 8), ("sign at end", b"-", b"-0", 0),
    ("point at end", b"1.", b"1.0", 1.0), ("no fraction digit", b"1.x", b"1.5", 1.5), ("exponent at end", b"1e", b"1e0", 1.0),
    ("exponent sign at end", b"1e+", b"1e+0", 1.0), ("no exponent digit", b"1ex", b"1e5", 100000.0), ("exponent past 10^5", b"1E10000000", b"1E-10000000", 0.0),
    ("exponent past 2^64", b"1e18446744073709551621", b"1e-18446744073709551621", 0.0),
    ("missing colon", b'{"a" 1}', b'{"a":1}', {"a": 1}), ("end after key", b'{"a"', b'{"a":0}', {"a": 0}), ("missing comma", b"[1 2]", b"[1,2]", [1, 2]),
    ("missing member comma", b'{"a":1 "b":2}', b'{"a":1,"b":2}', {"a": 1, "b": 2}), ("end in array", b"[1", b"[1]", [1]), ("end after [", b"[", b"[]", []),
    ("end after {", b"{", b"{}", {}), ("end before key", b'{"a":1,', b'{"a":1}', {"a": 1}), ("bad key escape", b'{"\\x":1}', b'{"\\/":1}', {"/": 1}),
    ("bad second byte", b'"\xc3A"', b'"\xc3\xa9"', "\u00e9"), ("truncated 2-byte", b'"a\xc3"', b'"a\xc3\x80"', "a\u00c0"),
    ("truncated 4-byte", b'"\xf0\x9f\x98"', b'"\xf0\x9f\x98\x80"', "\U0001f600"), ("bad third of four", b'"\xf0\x9fA\x80"', b'"\xf0\x9f\x98\x80"', "\U0001f600"),
    ("high then text", b'"\\ud800abcdefg"', b'"\\ud800\\udc00abcdefg"', "\U00010000abcdefg"),
    ("bad byte after an ASCII block", b'"\xc3\xa9' + b"a" * 15 + b'\xff"', b'"\xc3\xa9' + b"a" * 15 + b'\xc3\xa9"', "\u00e9" + "a" * 15 + "\u00e9"),
    ("high then escape", b'"\\ud800\\n\\u0041"', b'"\\ud83d\\ude00\\n"', "\U0001f600\n"), ("low past DFFF", b'"\\ud800\\ue000"', b'"\\ud800\\udfff"', "\U000103ff"),
]


def inside(doc: bytes, deep: bool) -> bytes:
    """doc as the member a Decoder skips; a nest loses its outer level so the depth stays."""
    return b'{"x":' + ((doc[1:-1] if doc[:1] == b"[" else doc[5:-1]) if deep else doc) + b"}"


@pytest.mark.parametrize("bad,near,value", [r[1:] for r in REJECTS], ids=[r[0] for r in REJECTS])
def test_rejects_where_orjson_rejects_and_accepts_the_near_miss(bad, near, value):
    for decode, doc in ((loads, bad), (Decoder(False).loads, bad), (Decoder({"x": False}).loads, inside(bad, value is DEEP))):
        with pytest.raises(JSONDecodeError):
            decode(doc)
    got = loads(near)
    assert value is DEEP or got == value
    assert Decoder(False).loads(near) is None and Decoder({"x": False}).loads(inside(near, value is DEEP)) == {}


# (input, value, its type); the type is compared exactly
ACCEPTS = [(b'"' + b"a" * 20 + b'"', "a" * 20, str), (b"-0", 0, int), (b"-0.0", -0.0, float), (b"0e0", 0.0, float), (b"1E+2", 100.0, float),
           (b"18446744073709551615", 2**64 - 1, int), (b"18446744073709551616", 1.8446744073709552e19, float),
           (b"-9223372036854775808", -2**63, int), (b"-9223372036854775809", -9.223372036854776e18, float),
           (b"2.5e-324", 5e-324, float), (b"1.7976931348623157e308", 1.7976931348623157e308, float),
           (b'"\\u0000\x7f"', "\x00\x7f", str), (b'{"a":1,"b":2,"a":3}', {"a": 3, "b": 2}, dict),
           (b'"\\"\\\\\\/\\b\\f\\n\\r\\t\\u00e9"', '"\\/\b\f\n\r\t\u00e9', str), (b"[true,false,null]", [True, False, None], list),
           (b"1234567890123456789.5", 1.2345678901234568e18, float), (b"-10000000000000000000", -1e19, float),
           (b"1.8446744073709551628345", 1.8446744073709551, float)]


@pytest.mark.parametrize("raw,value,kind", ACCEPTS)
def test_accepted_values_keep_orjsons_types(raw, value, kind):
    for got in (loads(raw), loads(bytearray(raw)), loads(memoryview(raw)), loads(raw.decode())):
        assert got.__class__ is kind and got == value and repr(got) == repr(value)


def test_keys_never_stand_in_for_each_other():
    keys = [f"{i:0{w}d}" for w in (3, 5, 12) for i in range(5000)] + [f"{i:05d}".center(21, "x") for i in range(5000)]  # per width, more than the cache holds
    assert [list(loads(dumps(dict.fromkeys(keys, 0)))) for _ in "12"] == [keys, keys]


def test_input_types_and_error_classes():
    for bad in cast(tuple[Any, ...], (type("B", (bytes,), {})(b"[1]"), memoryview(b"[1, 2]")[::2], 1, None, '"\ud800"')):
        with pytest.raises(JSONDecodeError) as caught:
            loads(bad)
        assert isinstance(caught.value, json.JSONDecodeError) and isinstance(caught.value, ValueError)
    assert JSONEncodeError is TypeError
    for call, args, kwargs in ((dumps, (), {}), (dumps, (1,), {"foo": None}), (Decoder, (), {})):
        with pytest.raises(TypeError):
            cast(Any, call)(*args, **kwargs)


SORT, NSK = OPT_SORT_KEYS, OPT_NON_STR_KEYS
# (value, option, bytes orjson.dumps wrote)
ENCODES = [(1e16, 0, b"1e+16"), (1e15, 0, b"1000000000000000.0"), (1e-5, 0, b"0.00001"), (1e-6, 0, b"1e-6"), (12345678.5, 0, b"12345678.5"), (3.0, 0, b"3.0"),
           (1.2345e-5, 0, b"0.000012345"), (100.0, 0, b"100.0"), (-0.0, 0, b"-0.0"), (0.1, 0, b"0.1"), (1.7800590868057611e-307, 0, b"1.7800590868057611e-307"),
           (5e-324, 0, b"5e-324"), (1.7976931348623157e308, 0, b"1.7976931348623157e+308"), (7.8545495444763625e-90, 0, b"7.854549544476363e-90"),
           (12582911.999999998, 0, b"12582911.999999998"), (2.0**-981, 0, b"4.892989160178156e-296"), (8.436609488623238e-170, 0, b"8.436609488623238e-170"),
           ([math.nan, math.inf, -math.inf], 0, b"[null,null,null]"), (2**64 - 1, 0, b"18446744073709551615"), (1234567890123456.8, 0, b"1234567890123456.8"),
           (-2**63, 0, b"-9223372036854775808"), ((1, [True, None]), 0, b"[1,[true,null]]"), (4.450147717014403e-308, 0, b"4.450147717014403e-308"),
           ('"\\/\b\f\n\r\t\x0b\x00\x1f\x7f\u2028é\U0001f600', 0,
            b'"\\"\\\\/\\b\\f\\n\\r\\t\\u000b\\u0000\\u001f\x7f\xe2\x80\xa8\xc3\xa9\xf0\x9f\x98\x80"'), (4.79858961933619e-309, 0, b"4.79858961933619e-309"),
           ({"b": 1, "a": {"d": 2, "c": 3}}, 0, b'{"b":1,"a":{"d":2,"c":3}}'), (1.2345678901234567, 0, b"1.2345678901234567"), (123456789, 0, b"123456789"),
           ({"b": 1, "a": {"d": 2, "c": 3}}, SORT, b'{"a":{"c":3,"d":2},"b":1}'), (219611447857586.12, 0, b"219611447857586.12"),
           ({"\uffff": 1, "\U0001f600": 2, "é": 3, "Z": 4, "": 5}, SORT,
            b'{"":5,"Z":4,"\xc3\xa9":3,"\xef\xbf\xbf":1,"\xf0\x9f\x98\x80":2}'), (18014398509481992.0, 0, b"1.801439850948199e+16"), (-12345, 0, b"-12345"),
           ({1: 0, 1.5: 1, None: 3, -0.0: 4, math.nan: 5, 1e16: 6, -2**63: 7}, NSK,
            b'{"1":0,"1.5":1,"null":3,"-0.0":4,"null":5,"1e+16":6,"-9223372036854775808":7}'), (['a"cd', 'a\\bc', 'ab\x1f'], 0, b'["a\\"cd","a\\\\bc","ab\\u001f"]'),
           ({"b": 0, 2: 1, "10": 2}, NSK | SORT, b'{"10":2,"2":1,"b":0}'), (123456789012.5, 0, b"123456789012.5"), ('a\x01bcdefghijk', 0, b'"a\\u0001bcdefghijk"'),
           ({False: 0, True: 1, None: 2}, NSK, b'{"false":0,"true":1,"null":2}'), ("caf\u00e9", 0, b'"caf\xc3\xa9"'), (1234567890123, 0, b"1234567890123"),
           ("a" * 70 + '"' + "b" * 30 + "\n", 0, b'"' + b"a" * 70 + b'\\"' + b"b" * 30 + b'\\n"'), ("\u4e2d" + "abcdefgh" * 2, 0, b'"\xe4\xb8\xadabcdefghabcdefgh"'),
           ({f"k{i:02d}": i for i in reversed(range(20))}, SORT, b"{" + b",".join(b'"k%02d":%d' % (i, i) for i in range(20)) + b"}"),
           ("\u4e2d" + "a" * 16 + 'q"rs\\tu\u00e9\x01' + "w" * 16, 0, b'"\xe4\xb8\xad' + b"a" * 16 + b'q\\"rs\\\\tu\xc3\xa9\\u0001' + b"w" * 16 + b'"'),
           ("\U0001f600" + "abcdefghijklmnop" + 'q"rs\\tu\U00010041\x01' + "w" * 16, 0,
            b'"\xf0\x9f\x98\x80abcdefghijklmnop' + b'q\\"rs\\\\tu\xf0\x90\x81\x81\\u0001' + b"w" * 16 + b'"'), (type("T", (str,), {"__slots__": ()})("a" * 40), 0, b'"' + b"a" * 40 + b'"'),
           ({"abcdefgh_b": 1, "abcdefgh_a_long": 2}, SORT, b'{"abcdefgh_a_long":2,"abcdefgh_b":1}'), ({'k"\\\n\x01': 1}, 0, b'{"k\\"\\\\\\n\\u0001":1}'),
           ({"abcdz": 1, "abcdea": 2, "abcd": 3, "abc": 4}, SORT, b'{"abc":4,"abcd":3,"abcdea":2,"abcdz":1}'), ({"1": 0, 1: 1}, NSK | SORT, b'{"1":0,"1":1}'),
           ({1: 1, "1": 0}, NSK | SORT, b'{"1":1,"1":0}'), ({"5": 1, **{f"k{i:02d}": i for i in range(20)}, 5: 0}, NSK | SORT,
                                                            b'{"5":1,"5":0,' + b",".join(b'"k%02d":%d' % (i, i) for i in range(20)) + b"}"),
           ("", 0, b'""'), ("abc", 0, b'"abc"'), ("abcd", 0, b'"abcd"'), ("abcdefghi", 0, b'"abcdefghi"'), (False, 0, b"false"),
           ("a" * 70, 0, b'"' + b"a" * 70 + b'"'), ({"k" * 70: 1}, 0, b'{"' + b"k" * 70 + b'":1}'), ("\u00e9abc", 0, b'"\xc3\xa9abc"'),
           ({"\u00e9": 1}, 0, b'{"\xc3\xa9":1}'), ({12: 0, -5: 1}, NSK, b'{"12":0,"-5":1}'), ({"a\u00e9": 1, "a": 2}, SORT, b'{"a":2,"a\xc3\xa9":1}'),
           (type("S", (str,), {})("ab"), 0, b'"ab"'), ({type("S", (str,), {})("k"): 1}, NSK, b'{"k":1}'), (type("I", (int,), {})(12345), 0, b"12345"),
           (type("D", (dict,), {})(a=type("L", (list,), {})([1])), 0, b'{"a":[1]}'), ("ab\n" * 2000, 0, b'"' + b"ab\\n" * 2000 + b'"'),
           ({"\x00": 1, "": 2}, SORT, b'{"":2,"\\u0000":1}'), ({type("S", (str,), {})("b"): 1, "a": 2}, NSK | SORT, b'{"a":2,"b":1}'),
           ("\u00e9\n", 0, b'"\xc3\xa9\\n"'), ("\u00e9" + "a" * 20, 0, b'"\xc3\xa9' + b"a" * 20 + b'"'), ("\u00e9abcdefghij", 0, b'"\xc3\xa9abcdefghij"'),
           ("\U0001f600\u00e9", 0, b'"\xf0\x9f\x98\x80\xc3\xa9"'), ({}, SORT, b"{}"), ({"a": {}, "b": [{}]}, 0, b'{"a":{},"b":[{}]}'),
           ({f"k{i:02d}": i for i in reversed(range(40))}, SORT, b"{" + b",".join(b'"k%02d":%d' % (i, i) for i in range(40)) + b"}")]


@pytest.mark.parametrize("value,option,raw", ENCODES)
def test_dumps_writes_orjsons_bytes(value, option, raw):
    assert dumps(value, option=option) == raw


def lanes(stops: str) -> str:
    """Each stopping unit after 0..15 clean ones: every lane of a 16-unit block."""
    return "".join("a" * k + c for c in stops for k in range(16)) + "z" * 16


# (value, sha256 of the bytes orjson.dumps wrote); the last crosses the 4096-unit chunk edge mid-block
LANE_DIGESTS = [("\u4e2d" + lanes('\u00e9\u2192\x80\ua000"\\\x01\x1f'), "a855f0e53902ed99705ec22f3669d17384783d4bd76897ea62d37febca9f7263"),
                ("\U0001f600" + lanes('\U00010041\u00e9\x80\ua000"\\\x01\x1f'), "22cf640004511b802ecc53935b34d017f82c168fb5ade33fb66bc82944b3bf16"),
                ("\u4e2d" + "a" * 4100, "e1884bb377829fa655e7d36c4ff9eb892d8609279341177a0f42da65b275037d")]


@pytest.mark.parametrize("value,digest", LANE_DIGESTS)
def test_dumps_matches_orjson_in_every_block_lane(value, digest):
    assert hashlib.sha256(dumps(value)).hexdigest() == digest


# each stop at every byte of every length to 80; wide strings that fill their reservation, end a chunk on a stop or are all non-ASCII
STRS = ["a" * i + c + "a" * (n - 1 - i) for n in range(1, 81) for i in range(n) for c in '"\\\x01\x1f\u00e9'] + [
    "", "\u4e2d" + "\x01" * 1007, "\U0001f600" + "\x1f" * 1007, "\u4e2d" + "a" * 4094 + '"' + "a" * 20, "\u00e9" * 40, "\u4e2d" * 40]


def test_dumps_matches_stdlib_json_on_strings_and_keys():  # on str-only values json escapes, keeps raw and orders keys as orjson does
    for s in STRS:
        for v, sort in ((s, 0), ([s, s], 0), ({"b": s, s: s}, 0), ({"b": s, s: s, "\u00e9" * 9: 0, "\u00e9" * 40: 1}, SORT)):
            assert dumps(v, option=sort) == json.dumps(v, ensure_ascii=False, separators=(",", ":"), sort_keys=sort > 0).encode(), (s, sort)


# after an escape, a stop in every lane, non-ASCII bytes before stops and filling blocks, and strings past the scratch buffer
DECODE_LANES = [lanes('"\\\x01\n'), *("\n" + "a" * k + "\u00e9\t" for k in range(14)), "\n" + "\u00e9" * 8 + "\n", "\u00e9" * 8 + "a",
                "a" * 600 + "\n", lanes("\n") * 40, ("\u00e9" + "a" * 20) * 2,
                "\u4e2d" + "abcdefghijklmnopqrst\u00e9\u07ff" + "b" * 9, "\U0001f600" + "abcdefghijklmnopqrst\u4e2d\U0010ffff" + "b" * 9,
                "a\u0105b", "\u4e2d" + "abcdefghijklmnop" * 2, "\U0001f600" + "abcdefghijklmnop",
                *(lead + "a" * t for lead in ("\u4e2d", "\U0001f600") for t in range(1, 16))]  # widened runs that end short of a block
# escaped strings whose 16-byte copy runs end at, just before and just past the scratch room limit, local and grown: r escapes set the
# block alignment, and a 3- or 4-byte \u escape right after a stop writes past the room a looser bound would leave
EDGES = [b'"' + b"\\n" * r + b"a" * (base - r + k) + esc + b"a" * 40 + b'"'
         for base in (990, 2014) for r in range(1, 17) for k in range(40) for esc in (b"", b"\\u4e2d", b"\\ud83d\\ude00")]


def test_loads_keeps_escaped_strings_inside_the_scratch_room():
    assert [loads(raw) for raw in EDGES] == [json.loads(raw) for raw in EDGES]


@pytest.mark.parametrize("value", DECODE_LANES)
def test_loads_matches_its_input_in_every_block_lane(value):
    raw = json.dumps({"x": value, "y": value}, ensure_ascii=False).encode()
    got = loads(raw)
    assert got == {"x": value, "y": value} and Decoder({"x": False}).loads(raw) == {"y": value}
    for s in got.values():  # the unit after a str's last stays 0, as CPython requires: no write runs past the string
        k = 4 if max(s) > "\uffff" else 2 if max(s) > "\xff" else 1
        assert ctypes.string_at(id(s) + sys.getsizeof(s) - k, k) == bytes(k)


def nested(depth: int) -> list:
    out: list = []
    for _ in range(depth - 1):
        out = [out]
    return out


circular: list = []
circular.append(circular)
# (value, option): orjson.dumps raised TypeError for each
ENCODE_ERRORS = [(2**64, 0), (-2**63 - 1, 0), ("\ud800", 0), ({"\udfff": 0}, SORT), ({1: 0}, 0), ({2**64: 0}, NSK),
                 ({(1,): 0}, NSK), ({type("S", (str,), {})("k"): 0}, 0), (b"x", 0), (type("F", (float,), {})(1.0), 0),
                 (type("T", (tuple,), {})(), 0), ({1, 2}, 0), (nested(255), 0), (circular, 0), (1, 1 << 12), (1, "x"), (1, 2**64 + 32),
                 (1, -1), ({1: 0}, SORT), ({(1,): 0}, NSK | SORT), ({"\udfff": 0}, 0), ({"a": b"x"}, 0), ({"a": b"x"}, SORT)]


@pytest.mark.parametrize("value,option", ENCODE_ERRORS)
def test_dumps_raises_where_orjson_raises(value, option):
    with pytest.raises(JSONEncodeError):
        dumps(value, option=option)
    assert dumps(nested(254)) == b"[" * 254 + b"]" * 254


def test_decoder_shape_validates_what_it_does_not_build():
    shaped = Decoder({"a": False, "b": [{"c": False}], None: True})
    raw = b'{"a":{"x":[1]},"b":[{"c":"\\u00e9","d":1},2],"e":3}'
    assert shaped.loads(raw) == {"b": [{"d": 1}, 2], "e": 3}
    assert Decoder({None: False, "e": True}).loads(raw) == {"e": 3}
    for bad in (b'{"a":NaN}', b'{"a":"\\ud800"}', b'{"a":"\xff"}', b'{"a":1e400}', b'{"a":[1,]}', b'{"a":' + nest(NEST, "array") + b"}"):
        with pytest.raises(JSONDecodeError):
            shaped.loads(bad)
    for spec, error in (({1: False}, TypeError), ([False], ValueError), (1, TypeError), ([1, 2], TypeError), ([{1: False}], TypeError),
                        ({"\ud800": False}, UnicodeEncodeError), (nested(1025), TypeError), (nested(1026), ValueError)):  # [] at the depth limit, then past it
        with pytest.raises(error):
            Decoder(cast(Any, spec))
    for spec, doc, built in ((True, [1], [1]), ({}, {"a": 1}, {"a": 1}), ([{"a": False}], {"a": 1}, {"a": 1}), ({"a": False}, [{"a": 1}], [{"a": 1}]),
                             ({"\u00e9": False}, {"\u00e9": 1, "a": 2}, {"a": 2}),  # a long or multi-unit non-ASCII key is compared by bytes
                             ({"": False, "\u00e9\u00e9": False, "k" * 70: False},
                              {"": 1, "\u00e9\u00e9": 2, "\u00e8\u00e8": 3, "k" * 70: 4, "j" * 70: 5}, {"\u00e8\u00e8": 3, "j" * 70: 5})):
        assert Decoder(cast(Any, spec)).loads(dumps(doc)) == built
    for many in ([f"k{j}_{i}" for i in range(1000)] for j in range(20)):  # member tables long enough that some probe wraps around the end
        assert Decoder(dict.fromkeys(many, False)).loads(dumps({**dict.fromkeys(many, 0), "z": 1})) == {"z": 1}
