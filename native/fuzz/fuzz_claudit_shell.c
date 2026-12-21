/* libFuzzer target for claudit_shell; the first byte picks how the rest is decoded, 0x01 starts an error text. */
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
    "    return len(source) % 3, len(source) % 2, (source[:20], 'a$b'), len(source) % 5 == 0\n"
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
    "def access(targets):\n"
    "    kind, reads, writes = targets\n"
    "    assert type(targets) is tuple and kind in (None, 'whole', 'slice') and (kind is not None) == bool(reads), targets\n"
    "    for paths in reads, writes:\n"
    "        assert type(paths) is list and len(set(paths)) == len(paths) and all(type(p) is str and p for p in paths), paths\n"
    "def lines(churn):\n"
    "    assert type(churn) is tuple and [type(n) for n in churn] == [int, int] and min(churn) >= 0, churn\n"
    "def check(data):\n"
    "    if not data:\n"
    "        return\n"
    "    command, _, error = decode(data).partition('\\x01')\n"
    "    if not error:\n"
    "        error = 'bash: ' + command[-40:] + ': Permission denied'\n"
    "    try:\n"
    "        churn = twice(cs.churn, command)\n"
    "        lines(churn)\n"
    "        assert type(twice(cs.churn_survives_error, command, error)) is bool\n"
    "        cwd = ('/w', '', 'C:\\\\w', '\\\\\\\\h\\\\s', '\\\\\\\\?\\\\C:', '../w/.', error[:12], error[-12:])[len(command) % 8]\n"
    "        targets = twice(cs.scan, command, cwd)\n"
    "        access(targets)\n"
    "        assert twice(cs.analyze, command, cwd) == (*churn, *targets)\n"
    "        assert type(cs.windows_absolute(cwd)) is bool\n"
    "        lines(twice(cs.program_churn, command))\n"
    "        access(twice(cs.program_targets, command))\n"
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
