/* The arena, and slices with the text semantics of Python's str. */
#include "sh.h"

/* ---- arena ---------------------------------------------------------------- */

#define ALIGN 16
#define CHUNK 32768

/* Under AddressSanitizer every allocation is its own block, so that a write
   past one hits a red zone instead of its neighbour. */
#if defined(__SANITIZE_ADDRESS__)
#define OWN_BLOCKS 1
#elif defined(__has_feature)
#if __has_feature(address_sanitizer)
#define OWN_BLOCKS 1
#endif
#endif
#ifndef OWN_BLOCKS
#define OWN_BLOCKS 0
#endif

struct sh_block {
    sh_block *next;
};

static char *new_block(sh_ctx *cx, size_t size)
{
    sh_block *block = PyMem_Malloc(ALIGN + size);
    if (block == NULL) {
        PyErr_NoMemory();
        SH_FAIL(cx);
    }
    block->next = cx->blocks;
    cx->blocks = block;
    return (char *)block + ALIGN;
}

void *sh_alloc(sh_ctx *cx, Py_ssize_t count, size_t size)
{
    size_t bytes;
    char *room;
    if ((size_t)count > (size_t)(PY_SSIZE_T_MAX - 2 * ALIGN) / size) {
        PyErr_NoMemory();
        SH_FAIL(cx);
    }
    bytes = (size_t)count * size;
    if (OWN_BLOCKS)
        return new_block(cx, bytes);
    bytes = (bytes + ALIGN - 1) & ~(size_t)(ALIGN - 1);
    if (bytes > CHUNK / 4)
        return new_block(cx, bytes);
    if (bytes > (size_t)(cx->end - cx->at)) {
        cx->at = new_block(cx, CHUNK);
        cx->end = cx->at + CHUNK;
    }
    room = cx->at;
    cx->at += bytes;
    return room;
}

void *sh_grow(sh_ctx *cx, const void *items, Py_ssize_t n, Py_ssize_t *cap, size_t size)
{
    Py_ssize_t room = n < 4 ? 8 : 2 * n;
    void *grown = sh_alloc(cx, room, size);
    if (n > 0)
        memcpy(grown, items, (size_t)n * size);
    *cap = room;
    return grown;
}

void sh_free(sh_ctx *cx)
{
    while (cx->blocks != NULL) {
        sh_block *block = cx->blocks;
        cx->blocks = block->next;
        PyMem_Free(block);
    }
    Py_CLEAR(cx->held);
}

/* ---- slices --------------------------------------------------------------- */

sh_str sh_text(sh_ctx *cx, PyObject *text)
{
    sh_str s;
    Py_UCS4 *copy;
    s.n = PyUnicode_GET_LENGTH(text);
    copy = sh_alloc(cx, s.n, sizeof(Py_UCS4));
    if (s.n > 0 && PyUnicode_AsUCS4(text, copy, s.n, 0) == NULL)
        SH_FAIL(cx);
    s.p = copy;
    return s;
}

PyObject *sh_object(sh_str s)
{
    return PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, s.n ? (const void *)s.p : "", s.n);
}

int sh_starts(sh_str s, const char *text)
{
    Py_ssize_t i;
    for (i = 0; text[i] != 0; i++)
        if (i == s.n || s.p[i] != (unsigned char)text[i])
            return 0;
    return 1;
}

int sh_is(sh_str s, const char *text)
{
    return s.n == (Py_ssize_t)strlen(text) && sh_starts(s, text);
}

/* s is one of the words of list, which one space separates. */
int sh_in(sh_str s, const char *list)
{
    while (*list != 0) {
        Py_ssize_t i = 0;
        while (i < s.n && list[i] != 0 && list[i] != ' ' && s.p[i] == (unsigned char)list[i])
            i++;
        if (i == s.n && i > 0 && (list[i] == 0 || list[i] == ' '))
            return 1;
        while (*list != 0 && *list++ != ' ')
            ;
    }
    return 0;
}

/* The index of c at or after from, or -1. */
Py_ssize_t sh_chr(sh_str s, Py_ssize_t from, Py_UCS4 c)
{
    for (; from < s.n; from++)
        if (s.p[from] == c)
            return from;
    return -1;
}

Py_ssize_t sh_find(sh_str s, Py_ssize_t from, const char *text)
{
    while ((from = sh_chr(s, from, (unsigned char)text[0])) >= 0) {
        if (sh_starts(sh_from(s, from), text))
            return from;
        from++;
    }
    return -1;
}

sh_str sh_strip(sh_str s)
{
    while (s.n > 0 && Py_UNICODE_ISSPACE(s.p[0]))
        s = sh_from(s, 1);
    while (s.n > 0 && Py_UNICODE_ISSPACE(s.p[s.n - 1]))
        s.n--;
    return s;
}

sh_str sh_basename(sh_str path)
{
    Py_ssize_t i = path.n;
    while (i > 0 && path.p[i - 1] != '/')
        i--;
    return sh_from(path, i);
}
