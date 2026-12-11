/* libFuzzer target for claudit_json. An input whose first byte is 0xF8 or
   above (no JSON document can start with it) is a recipe for a Python value (ints past 64 bits, any float bits, str
   of every storage kind with surrogates, bools, None, subclasses, nested
   lists, tuples and dicts with non-str keys): dumps under every option must
   return bytes that decode, or raise TypeError; a recipe whose shared
   references write out past 100,000 containers and values is skipped, its
   text being exponentially long. Any other input is decoded
   in each mode (loads on bytes, bytearray, memoryview and str;
   Decoder(False); a shaped Decoder), the modes must agree, and an accepted
   value must survive dumps under every option and decode back equal. Any
   disagreement aborts. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>

PyMODINIT_FUNC PyInit_claudit_json(void);

static PyObject *check;

static const char harness[] =
    "import struct\n"
    "import sys\n"
    "import claudit_json as cj\n"
    "sys.setrecursionlimit(20000)\n"
    "SHAPE = {'a': False, 'b': [{'c': False}], 'message': {'content': [{'signature': False}]}}\n"
    "SHAPED = cj.Decoder(SHAPE)\n"
    "VALID = cj.Decoder(False)\n"
    "OPTS = (0, cj.OPT_SORT_KEYS, cj.OPT_NON_STR_KEYS, cj.OPT_SORT_KEYS | cj.OPT_NON_STR_KEYS)\n"
    "def same(a, b, ordered=True):\n"
    "    if type(a) is not type(b):\n"
    "        return False\n"
    "    if isinstance(a, float):\n"
    "        return a == b and str(a) == str(b)\n"
    "    if isinstance(a, dict):\n"
    "        if ordered and list(a) != list(b) or set(a) != set(b):\n"
    "            return False\n"
    "        return all(same(a[k], b[k], ordered) for k in a)\n"
    "    if isinstance(a, list):\n"
    "        return len(a) == len(b) and all(same(x, y, ordered) for x, y in zip(a, b))\n"
    "    return a == b\n"
    "def strip(v, shape):\n"
    "    if isinstance(shape, dict) and isinstance(v, dict):\n"
    "        return {k: strip(x, shape.get(k, True)) for k, x in v.items() if shape.get(k, True) is not False}\n"
    "    if isinstance(shape, list) and isinstance(v, list):\n"
    "        return [strip(x, shape[0]) for x in v]\n"
    "    return v\n"
    "def depth(v):\n"
    "    best, todo = 0, [(v, 1)]\n"
    "    while todo:\n"
    "        x, d = todo.pop()\n"
    "        if isinstance(x, (dict, list)):\n"
    "            best = max(best, d)\n"
    "            todo.extend((y, d + 1) for y in (x.values() if isinstance(x, dict) else x))\n"
    "    return best\n"
    "def run(fn, x):\n"
    "    try:\n"
    "        return True, fn(x)\n"
    "    except cj.JSONDecodeError:\n"
    "        return False, None\n"
    "class S(str): pass\n"
    "class I(int): pass\n"
    "def build(data):\n"
    "    stack, i = [], 1\n"
    "    while i < len(data):\n"
    "        op, i = data[i] % 12, i + 1\n"
    "        arg, i = data[i:i + 9], i + 9\n"
    "        n = int.from_bytes(arg, 'little', signed=True) if arg else 0\n"
    "        if op == 0: stack.append(n >> (arg[0] % 8 * 8) if arg else 0)\n"
    "        elif op == 1: stack.append(n)\n"
    "        elif op == 2: stack.append(struct.unpack('<d', arg[:8].ljust(8, b'\\0'))[0])\n"
    "        elif op == 3: stack.append(arg.decode('latin-1'))\n"
    "        elif op == 4: stack.append(arg[:8].ljust(8, b'\\0').decode('utf-16-le', 'surrogatepass'))\n"
    "        elif op == 5: stack.append(''.join(chr(b * 4421 % 0x110000) for b in arg))\n"
    "        elif op == 6: stack.append((True, False, None)[n % 3])\n"
    "        elif op == 7: stack.append(S(arg.decode('latin-1')) if n % 2 else I(n))\n"
    "        elif op in (8, 9) and stack:\n"
    "            k = (n % len(stack)) + 1\n"
    "            items, stack[-k:] = stack[-k:], []\n"
    "            stack.append(items if op == 8 else tuple(items))\n"
    "        elif op == 10 and len(stack) >= 2:\n"
    "            k = min(len(stack) // 2, (n % 8) + 1)\n"
    "            flat, stack[-2 * k:] = stack[-2 * k:], []\n"
    "            d = {}\n"
    "            for key, val in zip(flat[::2], flat[1::2]):\n"
    "                try:\n"
    "                    d[key] = val\n"
    "                except TypeError:\n"
    "                    d[len(d)] = val\n"
    "            stack.append(d)\n"
    "        elif op == 11: stack.append(stack[-1] if stack else 0)\n"
    "    return stack\n"
    "def expanded(v, seen):\n"
    "    if not isinstance(v, (list, tuple, dict)):\n"
    "        return 1\n"
    "    if id(v) not in seen:\n"
    "        seen[id(v)] = 1 + sum(expanded(x, seen) for x in (v.values() if isinstance(v, dict) else v))\n"
    "    return seen[id(v)]\n"
    "def check_encode(data):\n"
    "    value = build(data)\n"
    "    if expanded(value, {}) > 100000:\n"
    "        return  # shared references written out: text exponentially long\n"
    "    for opt in OPTS:\n"
    "        try:\n"
    "            out = cj.dumps(value, option=opt)\n"
    "        except TypeError:\n"
    "            continue\n"
    "        assert out == cj.dumps(value, option=opt), 'dumps is not deterministic'\n"
    "        cj.loads(out)\n"
    "def check(data):\n"
    "    if data and data[0] >= 0xF8:\n"
    "        return check_encode(data)\n"
    "    ok, v = run(cj.loads, data)\n"
    "    forms = [bytearray(data), memoryview(data)]\n"
    "    try:\n"
    "        forms.append(data.decode('utf-8'))\n"
    "    except UnicodeDecodeError:\n"
    "        assert not ok\n"
    "    for form in forms:\n"
    "        ok2, v2 = run(cj.loads, form)\n"
    "        assert ok2 == ok and (not ok or same(v, v2)), ('input form', type(form))\n"
    "    assert run(VALID.loads, data)[0] == ok, 'Decoder(False) verdict'\n"
    "    ok3, v3 = run(SHAPED.loads, data)\n"
    "    assert ok3 == ok and (not ok or same(strip(v, SHAPE), v3)), 'shaped Decoder'\n"
    "    if not ok:\n"
    "        return\n"
    "    for opt in OPTS:\n"
    "        try:\n"
    "            out = cj.dumps(v, option=opt)\n"
    "        except TypeError as e:\n"
    "            assert 'Recursion limit' in str(e) and depth(v) > 254, e\n"
    "            continue\n"
    "        assert same(v, cj.loads(out), not opt & cj.OPT_SORT_KEYS), ('round trip', opt)\n";

int LLVMFuzzerInitialize(int *argc, char ***argv)
{
    PyObject *globals, *done;
    (void)argc;
    (void)argv;
    if (PyImport_AppendInittab("claudit_json", PyInit_claudit_json) < 0)
        abort();
    Py_InitializeEx(0);
    globals = PyDict_New();
    if (globals == NULL || PyDict_SetItemString(globals, "__builtins__", PyEval_GetBuiltins()) < 0)
        abort();
    done = PyRun_String(harness, Py_file_input, globals, globals);
    if (done == NULL) {
        PyErr_Print();
        abort();
    }
    Py_DECREF(done);
    check = PyDict_GetItemString(globals, "check");
    if (check == NULL)
        abort();
    Py_INCREF(check);
    return 0;
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
    PyObject *b = PyBytes_FromStringAndSize((const char *)data, (Py_ssize_t)size), *r;
    if (b == NULL)
        abort();
    r = PyObject_CallOneArg(check, b);
    Py_DECREF(b);
    if (r == NULL) {
        PyErr_Print();
        abort();
    }
    Py_DECREF(r);
    return 0;
}
