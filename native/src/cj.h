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

#if defined(_MSC_VER)
#define CJ_NOINLINE __declspec(noinline)
#define CJ_INLINE static __forceinline
#else
#define CJ_NOINLINE __attribute__((noinline))
#define CJ_INLINE static inline __attribute__((always_inline))
#endif

/* v (below 10^8) as 8 decimal digits, one per byte, first digit in the
   low byte: 4+4 digits, then 2-digit pairs, then digits, in one word. */
static inline uint64_t cj_bcd8(uint64_t v)
{
    uint64_t abcdefgh = (v / 10000) | ((v % 10000) << 32);
    uint64_t ab_cd = ((abcdefgh * 10486) >> 20) & 0x0000007F0000007Full;
    uint64_t pairs = ab_cd | ((abcdefgh - ab_cd * 100) << 16);
    uint64_t tens = ((pairs * 103) >> 10) & 0x000F000F000F000Full;
    return tens | ((pairs - tens * 10) << 8);
}

#define CJ_ZEROS 0x3030303030303030ull

/* w's bytes at p, its low byte first. */
static inline void cj_store8(char *p, uint64_t w)
{
#if (defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__) || defined(_MSC_VER)
    memcpy(p, &w, 8);
#else
    int i;
    for (i = 0; i < 8; i++)
        p[i] = (char)(w >> (8 * i));
#endif
}

#define CJ_OPT_NON_STR_KEYS 4
#define CJ_OPT_SORT_KEYS 32

/* A compiled Decoder shape. NULL materialises a value whole; cj_skip_node
   validates it and leaves it out of its object. */
typedef struct cj_node cj_node;
typedef struct {
    PyObject *name;  /* NULL marks an empty slot */
    cj_node *kid;
} cj_slot;
struct cj_node {
    int kind;
    Py_ssize_t nkeys;
    char **keys;
    Py_ssize_t *klens;
    PyObject **names;  /* each key interned, for an identity match */
    cj_slot *table;    /* names hashed by address, open addressing */
    Py_ssize_t mask;   /* the table's size less one */
    cj_node **kids;
    cj_node *other;
    cj_node *elem;
};
enum { CJ_SKIP = 1, CJ_OBJ = 2, CJ_ARR = 3 };
extern cj_node cj_skip_node;

static inline size_t cj_name_hash(const PyObject *name)
{
    uintptr_t a = (uintptr_t)name;
    return (size_t)((a >> 4) ^ (a >> 12));
}

extern PyObject *cj_JSONDecodeError;

PyObject *cj_loads(PyObject *data, const cj_node *shape);
PyObject *cj_dumps(PyObject *obj, long opts);
int cj_dtoa_init(void);
int cj_float_text(double v, char *out);
cj_node *cj_shape_compile(PyObject *spec, int depth);
void cj_shape_free(cj_node *node);

#endif
