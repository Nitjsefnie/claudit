/* claudit_json: the module, its functions and the Decoder type. */
#include "cj.h"
#include "simd.h"

#if CJ_SSE2
CJ_ALIGN16 const unsigned char cj_bytes16[4][16] = {
    {34, 34, 34, 34, 34, 34, 34, 34, 34, 34, 34, 34, 34, 34, 34, 34},
    {92, 92, 92, 92, 92, 92, 92, 92, 92, 92, 92, 92, 92, 92, 92, 92},
    {31, 31, 31, 31, 31, 31, 31, 31, 31, 31, 31, 31, 31, 31, 31, 31},
    {32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32}};
#endif

static PyObject *m_loads(PyObject *module, PyObject *data)
{
    (void)module;
    return cj_loads(data, NULL);
}

static PyObject *m_dumps(PyObject *module, PyObject *const *args, Py_ssize_t nargs,
                         PyObject *kwnames)
{
    PyObject *opt = Py_None;
    long opts = 0;
    Py_ssize_t i;
    (void)module;
    if (nargs != 1) {
        PyErr_SetString(PyExc_TypeError, "dumps() takes exactly one positional argument");
        return NULL;
    }
    if (kwnames != NULL) {
        for (i = 0; i < PyTuple_GET_SIZE(kwnames); i++) {
            if (PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(kwnames, i), "option") != 0) {
                PyErr_Format(PyExc_TypeError, "dumps() got an unexpected keyword argument %R",
                             PyTuple_GET_ITEM(kwnames, i));
                return NULL;
            }
            opt = args[nargs + i];
        }
    }
    if (opt != Py_None) {
        if (!PyLong_Check(opt)) {
            PyErr_SetString(PyExc_TypeError, "Invalid opts");
            return NULL;
        }
        opts = PyLong_AsLong(opt);
        if (opts == -1 && PyErr_Occurred())
            PyErr_Clear();
        if (opts < 0 || (opts & ~(long)(CJ_OPT_NON_STR_KEYS | CJ_OPT_SORT_KEYS))) {
            PyErr_SetString(PyExc_TypeError, "Invalid opts");
            return NULL;
        }
    }
    return cj_dumps(args[0], opts);
}

/* ---- Decoder ------------------------------------------------------------- */

typedef struct {
    PyObject_HEAD
    cj_node *shape;
} DecoderObject;

static PyObject *decoder_new(PyTypeObject *type, PyObject *args, PyObject *kwds)
{
    static char *kwlist[] = {"shape", NULL};
    PyObject *spec;
    DecoderObject *self;
    cj_node *shape;
    if (!PyArg_ParseTupleAndKeywords(args, kwds, "O:Decoder", kwlist, &spec))
        return NULL;
    shape = cj_shape_compile(spec, 0);
    if (shape == NULL && PyErr_Occurred())
        return NULL;
    self = (DecoderObject *)type->tp_alloc(type, 0);
    if (self == NULL) {
        cj_shape_free(shape);
        return NULL;
    }
    self->shape = shape;
    return (PyObject *)self;
}

static void decoder_dealloc(PyObject *op)
{
    cj_shape_free(((DecoderObject *)op)->shape);
    Py_TYPE(op)->tp_free(op);
}

static PyObject *decoder_loads(PyObject *self, PyObject *data)
{
    return cj_loads(data, ((DecoderObject *)self)->shape);
}

static PyMethodDef decoder_methods[] = {
    {"loads", decoder_loads, METH_O,
     "Deserialize JSON, building only what the shape keeps."},
    {NULL, NULL, 0, NULL}};

static PyTypeObject DecoderType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "claudit_json.Decoder",
    .tp_basicsize = sizeof(DecoderObject),
    .tp_dealloc = decoder_dealloc,
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_doc = "Decoder(shape): loads() that validates every byte but builds only what\n"
              "shape keeps. A shape is True (build the value), False (validate it and\n"
              "leave its member out), a dict mapping member names (None: every other\n"
              "member) to shapes, or a one-element list giving every element's shape\n"
              "(not False: an element cannot be left out).\n"
              "Decoder(False).loads validates a document and returns None.",
    .tp_methods = decoder_methods,
    .tp_new = decoder_new,
};

/* ---- module -------------------------------------------------------------- */

static PyMethodDef methods[] = {
    {"loads", m_loads, METH_O, "Deserialize JSON (bytes, bytearray, memoryview or str)."},
    {"dumps", (PyCFunction)(void (*)(void))m_dumps, METH_FASTCALL | METH_KEYWORDS,
     "Serialize to compact JSON bytes; option is 0, OPT_SORT_KEYS and/or OPT_NON_STR_KEYS."},
    {NULL, NULL, 0, NULL}};

static struct PyModuleDef moduledef = {
    PyModuleDef_HEAD_INIT, "claudit_json",
    "claudit's JSON codec: orjson 3.13.0's accept/reject rules and output bytes for the JSON\n"
    "types. dumps raises TypeError on datetime, date, time, UUID, dataclass and non-int/str\n"
    "Enum values, which orjson serialises.",
    -1, methods, NULL, NULL, NULL, NULL};

PyMODINIT_FUNC PyInit_claudit_json(void)
{
    PyObject *m, *json, *base;
    if (PyType_Ready(&DecoderType) < 0 || cj_dtoa_init() < 0)
        return NULL;
    m = PyModule_Create(&moduledef);
    if (m == NULL)
        return NULL;
    json = PyImport_ImportModule("json");
    base = json ? PyObject_GetAttrString(json, "JSONDecodeError") : NULL;
    Py_XDECREF(json);
    if (base == NULL)
        goto error;
    if (cj_JSONDecodeError == NULL)
        cj_JSONDecodeError = PyErr_NewException("claudit_json.JSONDecodeError", base, NULL);
    Py_DECREF(base);
    if (cj_JSONDecodeError == NULL
        || PyModule_AddObjectRef(m, "JSONDecodeError", cj_JSONDecodeError) < 0
        || PyModule_AddObjectRef(m, "JSONEncodeError", PyExc_TypeError) < 0
        || PyModule_AddObjectRef(m, "Decoder", (PyObject *)&DecoderType) < 0
        || PyModule_AddIntConstant(m, "OPT_NON_STR_KEYS", CJ_OPT_NON_STR_KEYS) < 0
        || PyModule_AddIntConstant(m, "OPT_SORT_KEYS", CJ_OPT_SORT_KEYS) < 0)
        goto error;
    return m;
error:
    Py_DECREF(m);
    return NULL;
}
