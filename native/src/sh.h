/* Shared declarations of the claudit_shell extension. */
#ifndef SH_H
#define SH_H

#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <setjmp.h>
#include <string.h>

/* A longer command is a blob or a generated file: it is refused unread. */
#define SH_MAX_COMMAND_CHARS 1000000
/* Bounds the text one echo, printf or sed payload is decoded to. */
#define SH_MAX_LITERAL_CHARS 100000
/* Bounds the inline script text taken from one command. */
#define SH_MAX_SCRIPT_SPAN_CHARS 1000000

/* One call's memory; a failure jumps to fail with a Python exception set. */
typedef struct sh_block sh_block;
typedef struct {
    jmp_buf fail;
    sh_block *blocks;
    char *at, *end;   /* free room of the newest block */
    PyObject *held;   /* an owned reference a jump may cross */
} sh_ctx;

#define SH_FAIL(cx) longjmp((cx)->fail, 1)

void *sh_alloc(sh_ctx *cx, Py_ssize_t count, size_t size);
void *sh_grow(sh_ctx *cx, const void *items, Py_ssize_t n, Py_ssize_t *cap, size_t size);
void sh_free(sh_ctx *cx);

/* Append to a {v, n, cap} vector; an outgrown array stays in the arena. */
#define SH_PUSH(cx, vec, item) \
    do { \
        if ((vec).n == (vec).cap) \
            (vec).v = sh_grow((cx), (vec).v, (vec).n, &(vec).cap, sizeof(*(vec).v)); \
        (vec).v[(vec).n++] = (item); \
    } while (0)

/* ---- slices --------------------------------------------------------------- */

/* Code points of the command or of the arena, never owned. */
typedef struct {
    const Py_UCS4 *p;
    Py_ssize_t n;
} sh_str;

/* s[from:to], both inside s. */
static inline sh_str sh_cut(sh_str s, Py_ssize_t from, Py_ssize_t to)
{
    s.p += from;
    s.n = to - from;
    return s;
}

/* s[from:], empty when from is past the end. */
static inline sh_str sh_from(sh_str s, Py_ssize_t from)
{
    return sh_cut(s, from < s.n ? from : s.n, s.n);
}

/* `[0-9]`, where a pattern spells it so; `\d` and isdigit() take more. */
static inline int sh_digit(Py_UCS4 c)
{
    return c >= '0' && c <= '9';
}

static inline int sh_letter(Py_UCS4 c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

/* `[A-Za-z0-9_]` */
static inline int sh_name_char(Py_UCS4 c)
{
    return sh_letter(c) || sh_digit(c) || c == '_';
}

/* `\w` */
static inline int sh_word_char(Py_UCS4 c)
{
    return c == '_' || Py_UNICODE_ISALNUM(c);
}

/* For sh_any: what may stand right before a command word, whitespace aside. */
#define SH_COMMAND_DELIMITERS "|;&("

/* For sh_in: the operators that end a pipeline, and those that end a stage. */
#define SH_LIST_OPERATORS "; && ||"
#define SH_STAGE_OPERATORS SH_LIST_OPERATORS " |"

/* c is one of the ASCII characters of set. */
static inline int sh_any(Py_UCS4 c, const char *set)
{
    return c != 0 && c < 128 && strchr(set, (int)c) != NULL;
}

sh_str sh_text(sh_ctx *cx, PyObject *text);
PyObject *sh_object(sh_str s);
int sh_is(sh_str s, const char *text);
int sh_in(sh_str s, const char *list);
int sh_starts(sh_str s, const char *text);
Py_ssize_t sh_chr(sh_str s, Py_ssize_t from, Py_UCS4 c);
Py_ssize_t sh_find(sh_str s, Py_ssize_t from, const char *text);
sh_str sh_strip(sh_str s);
sh_str sh_basename(sh_str path);

/* ---- words ---------------------------------------------------------------- */

/* A decoded word with the provenance its quoting left. */
typedef struct {
    sh_str text;
    sh_str expansion;         /* text, each protected `$` as NUL */
    unsigned char op;         /* a shell operator, never quoted text */
    unsigned char literal;    /* nothing in it expands at run time */
    unsigned char unquoted;   /* an expansion outside quotes: it splits */
    unsigned char quoted;     /* it held a quote or a backslash */
    unsigned char tilde;      /* it starts with `~` or `NAME=~` */
    unsigned char doubled;    /* `(` right before a `(`, `)` right after a `)` */
    unsigned char glued;      /* `)` right before a word */
    unsigned char arm_end;    /* `;` right before a `;` or `&` */
} sh_word;

typedef struct {
    sh_word **v;
    Py_ssize_t n, cap;
} sh_words;

/* A view, cap = n: an append copies it. */
static inline sh_words sh_slice(sh_words w, Py_ssize_t from, Py_ssize_t to)
{
    sh_words view;
    view.v = from < to ? w.v + from : NULL;
    view.n = view.cap = from < to ? to - from : 0;
    return view;
}

static inline sh_words sh_tail(sh_words w, Py_ssize_t from)
{
    return sh_slice(w, from, w.n);
}

sh_words sh_tokens(sh_ctx *cx, sh_str text);
sh_word *sh_new_word(sh_ctx *cx, sh_str text, int literal);
int sh_file_sink(const sh_word *word);

/* A redirect operator's descriptor by value: 2 stands for every fd above 1. */
enum { SH_FD_NONE = -1, SH_FD_IN = 0, SH_FD_OUT = 1, SH_FD_OTHER = 2 };
int sh_fd(sh_str operator_text, sh_str *rest);
int sh_descriptor(sh_str target);
int sh_file_target(sh_str target);

/* Options separated by spaces, flags as single letters; one listed twice has its later meaning. */
typedef struct {
    const char *flags, *longs;  /* take no value */
    const char *values;         /* take one, attached or the next word */
    const char *optional;       /* take one only attached */
} sh_modes;

typedef struct {
    sh_str flag;
    sh_word *value;  /* NULL when none was given */
} sh_option;

typedef struct {
    struct {
        sh_option *v;
        Py_ssize_t n, cap;
    } options;
    sh_words operands;
} sh_args;

int sh_options(sh_ctx *cx, sh_words words, const sh_modes *modes, sh_args *out);
int sh_given(const sh_args *args, const char *flags);
sh_words sh_values(sh_ctx *cx, const sh_args *args, const char *flags);

/* ---- one command ---------------------------------------------------------- */

enum { SH_UNREAD, SH_PATCH, SH_PYTHON, SH_FILE };

typedef struct {
    sh_str context;       /* the opener's line, each `<<TAG` a space */
    sh_str body;
    Py_ssize_t line;      /* which line opened it, among those that open any */
    Py_ssize_t repeats;   /* runs of the literal loops around it */
    unsigned char kind;   /* what its line does with the body */
    unsigned char literal;
} sh_heredoc;

typedef struct {
    struct {
        sh_heredoc *v;
        Py_ssize_t n, cap;
    } heredocs;
    sh_str rest;      /* the text without the bodies, each opener as `<&-` */
    sh_words tokens;  /* of rest */
} sh_command;

typedef struct {
    Py_ssize_t added, deleted;
    int unknown;  /* a file was written, its line count not in the text */
} sh_churn;

sh_command sh_split_heredocs(sh_ctx *cx, sh_str text);
void sh_count_repeats(sh_ctx *cx, sh_command *command);
int sh_heredoc_marker(sh_words tokens, Py_ssize_t i);
int sh_names(sh_str context, const char *command);
int sh_redirect_target(sh_str context, Py_ssize_t *from, sh_str *target);

int sh_python_stdin(sh_str context);
int sh_shlex(sh_str s, Py_ssize_t *at, Py_UCS4 *out, sh_str *token);

typedef struct {
    sh_str *v;
    Py_ssize_t n, cap;
} sh_strs;
sh_strs sh_dash_c_sources(sh_ctx *cx, sh_str text);

int sh_windows_absolute(sh_str path);
sh_words sh_write_targets(sh_ctx *cx, sh_str command, sh_words args);

void sh_count_effects(sh_ctx *cx, sh_words tokens, sh_churn *churn);

sh_churn sh_count_churn(sh_ctx *cx, const sh_command *command);
int sh_survives_error(sh_ctx *cx, sh_str command, PyObject *error_text);

/* Bound once, from backend.bash_churn and urllib.parse. */
extern PyObject *sh_python_scan;
extern PyObject *sh_urlsplit;

#endif
