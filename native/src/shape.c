/* Decoder shapes: compiled from the Python spec into a tree of cj_node. */
#include "cj.h"

cj_node cj_skip_node = {CJ_SKIP, 0, NULL, NULL, NULL, NULL, 0, NULL, NULL, NULL};

void cj_shape_free(cj_node *n)
{
    Py_ssize_t i;
    if (n == NULL || n == &cj_skip_node)
        return;
    for (i = 0; i < n->nkeys; i++) {
        PyMem_Free(n->keys[i]);
        Py_XDECREF(n->names[i]);
        cj_shape_free(n->kids[i]);
    }
    PyMem_Free(n->keys);
    PyMem_Free(n->klens);
    PyMem_Free(n->names);
    PyMem_Free(n->table);
    PyMem_Free(n->kids);
    cj_shape_free(n->other);
    cj_shape_free(n->elem);
    PyMem_Free(n);
}

/* True (materialise), False (skip), {key: shape, None: shape for the other
   keys} for an object, [shape] for every element of an array. */
cj_node *cj_shape_compile(PyObject *spec, int depth)
{
    cj_node *n;
    if (depth > CJ_DEC_MAX_DEPTH) {
        PyErr_SetString(PyExc_ValueError, "Decoder shape nests too deeply");
        return NULL;
    }
    if (spec == Py_True)
        return NULL;
    if (spec == Py_False)
        return &cj_skip_node;
    if (!PyDict_CheckExact(spec) && !(PyList_CheckExact(spec) && PyList_GET_SIZE(spec) == 1)) {
        PyErr_SetString(PyExc_TypeError,
                        "Decoder shape must be True, False, a dict or a one-element list");
        return NULL;
    }
    n = PyMem_Calloc(1, sizeof(cj_node));
    if (n == NULL) {
        PyErr_NoMemory();
        return NULL;
    }
    if (PyList_CheckExact(spec)) {
        n->kind = CJ_ARR;
        n->elem = cj_shape_compile(PyList_GET_ITEM(spec, 0), depth + 1);
        if (n->elem == NULL && PyErr_Occurred())
            goto error;
        if (n->elem == &cj_skip_node) {
            /* An array keeps every element; skip the member holding it. */
            n->elem = NULL;
            PyErr_SetString(PyExc_ValueError, "Decoder shape [False]: an array element cannot be left out");
            goto error;
        }
        return n;
    }
    {
        Py_ssize_t pos = 0, size = PyDict_GET_SIZE(spec);
        PyObject *k, *v;
        n->kind = CJ_OBJ;
        n->keys = PyMem_Calloc(size ? size : 1, sizeof(char *));
        n->klens = PyMem_Calloc(size ? size : 1, sizeof(Py_ssize_t));
        n->kids = PyMem_Calloc(size ? size : 1, sizeof(cj_node *));
        n->names = PyMem_Calloc(size ? size : 1, sizeof(PyObject *));
        if (n->keys == NULL || n->klens == NULL || n->kids == NULL || n->names == NULL) {
            PyErr_NoMemory();
            goto error;
        }
        while (PyDict_Next(spec, &pos, &k, &v)) {
            cj_node *kid = cj_shape_compile(v, depth + 1);
            const char *u;
            Py_ssize_t ulen;
            if (kid == NULL && PyErr_Occurred())
                goto error;
            if (k == Py_None) {
                cj_shape_free(n->other);
                n->other = kid;
                continue;
            }
            if (!PyUnicode_CheckExact(k) || (u = PyUnicode_AsUTF8AndSize(k, &ulen)) == NULL) {
                cj_shape_free(kid);
                if (!PyErr_Occurred())
                    PyErr_SetString(PyExc_TypeError, "Decoder shape keys must be str or None");
                goto error;
            }
            n->keys[n->nkeys] = PyMem_Malloc(ulen ? ulen : 1);
            if (n->keys[n->nkeys] == NULL) {
                cj_shape_free(kid);
                PyErr_NoMemory();
                goto error;
            }
            memcpy(n->keys[n->nkeys], u, ulen);
            n->klens[n->nkeys] = ulen;
            n->names[n->nkeys] = Py_NewRef(k);
            PyUnicode_InternInPlace(&n->names[n->nkeys]);
            n->kids[n->nkeys++] = kid;
            /* Interning fails silently (out of memory only); an uninterned
               name would never match a cached key by identity. */
            if (!PyUnicode_CHECK_INTERNED(n->names[n->nkeys - 1])) {
                PyErr_NoMemory();
                goto error;
            }
        }
        /* At most half full, so a probe always meets an empty slot. */
        n->mask = 3;
        while (n->mask + 1 < 2 * n->nkeys)
            n->mask = 2 * n->mask + 1;
        n->table = PyMem_Calloc((size_t)n->mask + 1, sizeof(cj_slot));
        if (n->table == NULL) {
            PyErr_NoMemory();
            goto error;
        }
        for (pos = 0; pos < n->nkeys; pos++) {
            size_t i = cj_name_hash(n->names[pos]) & (size_t)n->mask;
            while (n->table[i].name != NULL)
                i = (i + 1) & (size_t)n->mask;
            n->table[i].name = n->names[pos];
            n->table[i].kid = n->kids[pos];
        }
    }
    return n;
error:
    cj_shape_free(n);
    return NULL;
}
