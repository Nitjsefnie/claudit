/* libFuzzer target for claudit_shell. The first byte says how the rest
   becomes a command: UTF-8 (undecodable bytes as lone surrogates), Latin-1,
   UTF-16 with lone surrogates kept, or code points spread over the whole
   range; what follows a 0x01 character is the error text of a failure. Every
   entry point must return its documented type, twice the same, and raise
   nothing. Anything else aborts. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>

PyMODINIT_FUNC PyInit_claudit_shell(void);

static PyObject *check;

static const char harness[] =
    "import claudit_shell as cs\n"
    "def reader(source):\n"
    "    assert type(source) is str\n"
    "    return len(source) % 3, len(source) % 2, (), len(source) % 5 == 0\n"
    "cs.bind(reader)\n"
    "def decode(data):\n"
    "    kind, data = data[0] % 4, data[1:]\n"
    "    if kind == 0:\n"
    "        return data.decode('utf-8', 'surrogateescape')\n"
    "    if kind == 1:\n"
    "        return data.decode('latin-1')\n"
    "    if kind == 2:\n"
    "        return data[:len(data) // 2 * 2].decode('utf-16-le', 'surrogatepass')\n"
    "    return ''.join(chr(b if b < 128 else b * 4421 % 0x110000) for b in data)\n"
    "def twice(fn, *args):\n"
    "    first = fn(*args)\n"
    "    assert first == fn(*args), (fn.__name__, 'is not deterministic')\n"
    "    return first\n"
    "def check(data):\n"
    "    if not data:\n"
    "        return\n"
    "    command, _, error = decode(data).partition('\\x01')\n"
    "    if not error:\n"
    "        error = 'bash: ' + command[-40:] + ': Permission denied'\n"
    "    try:\n"
    "        churn = twice(cs.churn, command)\n"
    "        assert type(churn) is tuple and [type(n) for n in churn] == [int, int] and min(churn) >= 0, churn\n"
    "        assert type(twice(cs.churn_survives_error, command, error)) is bool\n"
    "    except MemoryError:\n"
    "        pass\n";

int LLVMFuzzerInitialize(int *argc, char ***argv)
{
    PyObject *globals, *done;
    (void)argc;
    (void)argv;
    if (PyImport_AppendInittab("claudit_shell", PyInit_claudit_shell) < 0)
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
