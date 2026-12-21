/* The arena, and slices with the text semantics of Python's str. */
#include "sh.h"

/* ---- arena ---------------------------------------------------------------- */

#define ALIGN 16
#define CHUNK 32768

/* Under AddressSanitizer each allocation is its own block, so an overflow hits a red zone. */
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
    block->next = cx->pool.blocks;
    cx->pool.blocks = block;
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
    if (bytes > (size_t)(cx->pool.end - cx->pool.at)) {
        cx->pool.at = new_block(cx, CHUNK);
        cx->pool.end = cx->pool.at + CHUNK;
    }
    room = cx->pool.at;
    cx->pool.at += bytes;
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

/* Free what the pool gave since mark was copied from it. */
void sh_release(sh_pool *pool, sh_pool mark)
{
    while (pool->blocks != mark.blocks) {
        sh_block *block = pool->blocks;
        pool->blocks = block->next;
        PyMem_Free(block);
    }
    *pool = mark;
}

void sh_free(sh_ctx *cx)
{
    const sh_pool none = {NULL, NULL, NULL};
    sh_release(&cx->pool, none);
    sh_release(&cx->scratch, none);
    sh_release(&cx->scope, none);
    sh_release(&cx->kept, none);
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

sh_str sh_ascii(sh_ctx *cx, const char *text)
{
    sh_str s;
    Py_UCS4 *copy;
    Py_ssize_t i;
    s.n = (Py_ssize_t)strlen(text);
    copy = sh_alloc(cx, s.n, sizeof(Py_UCS4));
    for (i = 0; i < s.n; i++)
        copy[i] = (unsigned char)text[i];
    s.p = copy;
    return s;
}

sh_str sh_copied(sh_ctx *cx, sh_str s)
{
    Py_UCS4 *copy = sh_alloc(cx, s.n, sizeof(Py_UCS4));
    if (s.n > 0)
        memcpy(copy, s.p, (size_t)s.n * sizeof(Py_UCS4));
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
    Py_ssize_t i;
    for (i = 0; i < s.n; i++)
        if (text[i] == 0 || s.p[i] != (unsigned char)text[i])
            return 0;
    return text[i] == 0;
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

/* ---- hash table ------------------------------------------------------------ */

/* Keyed as Python keys str, so that no text is made to collide. */
static Py_hash_t name_hash(const void *owner, sh_str name)
{
    Py_uhash_t hash = (Py_uhash_t)Py_HashBuffer(name.p, name.n * (Py_ssize_t)sizeof(Py_UCS4));
    return (Py_hash_t)(hash ^ ((Py_uhash_t)((uintptr_t)owner >> 4) * (Py_uhash_t)0x9E3779B97F4A7C15ULL));
}

/* The slot of the name, or the free one it would take. */
static sh_slot *find_slot(const sh_table *table, const void *owner, sh_str name, Py_hash_t hash)
{
    size_t mask = (size_t)table->cap - 1, i = (size_t)hash & mask;
    while (table->v[i].used
           && (table->v[i].hash != hash || table->v[i].owner != owner || !sh_same(table->v[i].name, name)))
        i = (i + 1) & mask;
    return &table->v[i];
}

sh_slot *sh_lookup(const sh_table *table, const void *owner, sh_str name)
{
    sh_slot *slot;
    if (table->n == 0)
        return NULL;
    slot = find_slot(table, owner, name, name_hash(owner, name));
    return slot->used ? slot : NULL;
}

/* The name's slot, a new one with a NULL value. */
sh_slot *sh_insert(sh_ctx *cx, sh_table *table, const void *owner, sh_str name)
{
    Py_hash_t hash = name_hash(owner, name);
    sh_slot *slot;
    if (4 * (table->n + 1) > 3 * table->cap) {
        sh_table grown;
        Py_ssize_t i;
        grown.n = table->n;
        grown.cap = table->cap == 0 ? 8 : 2 * table->cap;
        grown.v = sh_alloc(cx, grown.cap, sizeof(sh_slot));
        memset(grown.v, 0, (size_t)grown.cap * sizeof(sh_slot));
        for (i = 0; i < table->cap; i++)
            if (table->v[i].used)
                *find_slot(&grown, table->v[i].owner, table->v[i].name, table->v[i].hash) = table->v[i];
        *table = grown;
    }
    slot = find_slot(table, owner, name, hash);
    if (!slot->used) {
        slot->owner = owner;
        slot->name = name;
        slot->hash = hash;
        slot->used = 1;
        table->n++;
    }
    return slot;
}
