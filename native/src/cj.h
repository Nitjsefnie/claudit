/* Shared declarations of the claudit_json extension. */
#ifndef CJ_H
#define CJ_H

#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <string.h>

/* Deepest nesting loads accepts and dumps writes, as orjson 3.13.0 does. */
#define CJ_DEC_MAX_DEPTH 1024
#define CJ_ENC_MAX_DEPTH 254

#define CJ_OPT_NON_STR_KEYS 4
#define CJ_OPT_SORT_KEYS 32

/* A compiled Decoder shape. NULL materialises a value whole; cj_skip_node
   validates it and leaves it out of its object. */
typedef struct cj_node cj_node;
struct cj_node {
    int kind;
    Py_ssize_t nkeys;
    char **keys;
    Py_ssize_t *klens;
    cj_node **kids;
    cj_node *other;
    cj_node *elem;
};
enum { CJ_SKIP = 1, CJ_OBJ = 2, CJ_ARR = 3 };
extern cj_node cj_skip_node;

extern PyObject *cj_JSONDecodeError;

PyObject *cj_loads(PyObject *data, const cj_node *shape);
PyObject *cj_dumps(PyObject *obj, long opts);
int cj_dtoa_init(void);
int cj_float_text(double v, char *out);
cj_node *cj_shape_compile(PyObject *spec, int depth);
void cj_shape_free(cj_node *node);

#endif
