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
/* For sh_in: targets that keep nothing. */
#define SH_NULL_SINKS "/dev/null /dev/stdout /dev/stderr /dev/tty"
/* Bounds the inline script text taken from one command. */
#define SH_MAX_SCRIPT_SPAN_CHARS 1000000

typedef struct sh_block sh_block;
typedef struct {
    sh_block *blocks;
    char *at, *end;  /* free room of the newest chunk */
} sh_pool;

/* One call's memory and budgets; a failure jumps to fail with a Python exception set. */
typedef struct {
    jmp_buf fail;
    sh_pool pool;    /* what sh_alloc draws on */
    sh_pool scratch; /* freed by the function that uses it */
    sh_pool scope;   /* the names of the running scans, freed as each ends */
    sh_pool kept;    /* freed with the call */
    PyObject *held;  /* an owned reference a jump may cross */
    Py_ssize_t expanded, braced;  /* characters that expanding names made, and that brace expansion read */
} sh_ctx;

#define SH_FAIL(cx) longjmp((cx)->fail, 1)

/* Nothing is read of a command this long. */
static inline int sh_refused(Py_ssize_t length)
{
    return length == 0 || length > SH_MAX_COMMAND_CHARS;
}

void *sh_alloc(sh_ctx *cx, Py_ssize_t count, size_t size);
void *sh_grow(sh_ctx *cx, const void *items, Py_ssize_t n, Py_ssize_t *cap, size_t size);
void sh_release(sh_pool *pool, sh_pool mark);
void sh_free(sh_ctx *cx);

/* Between two calls sh_alloc draws on other. */
static inline void sh_swap(sh_ctx *cx, sh_pool *other)
{
    sh_pool pool = cx->pool;
    cx->pool = *other;
    *other = pool;
}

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
    if (from > 0)  /* an empty s may have a null p, which takes no offset, not even 0 */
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
    return c < 128 ? sh_name_char(c) : Py_UNICODE_ISALNUM(c) != 0;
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

static inline int sh_same(sh_str a, sh_str b)
{
    return a.n == b.n && (a.n == 0 || memcmp(a.p, b.p, (size_t)a.n * sizeof(Py_UCS4)) == 0);
}

sh_str sh_text(sh_ctx *cx, PyObject *text);
sh_str sh_copied(sh_ctx *cx, sh_str s);
sh_str sh_ascii(sh_ctx *cx, const char *text);
PyObject *sh_object(sh_str s);
int sh_is(sh_str s, const char *text);
int sh_in(sh_str s, const char *list);
int sh_starts(sh_str s, const char *text);
Py_ssize_t sh_chr(sh_str s, Py_ssize_t from, Py_UCS4 c);
Py_ssize_t sh_find(sh_str s, Py_ssize_t from, const char *text);
sh_str sh_strip(sh_str s);
sh_str sh_basename(sh_str path);

typedef struct {
    sh_str *v;
    Py_ssize_t n, cap;
} sh_strs;

/* ---- hash table ------------------------------------------------------------ */

/* Keyed by an owner and a name; its keys are not copied. */
typedef struct {
    const void *owner;
    sh_str name;
    Py_hash_t hash;
    void *value;
    int used;
} sh_slot;

typedef struct {
    sh_slot *v;
    Py_ssize_t n, cap;
} sh_table;

sh_slot *sh_lookup(const sh_table *table, const void *owner, sh_str name);
sh_slot *sh_insert(sh_ctx *cx, sh_table *table, const void *owner, sh_str name);

/* ---- words ---------------------------------------------------------------- */

typedef struct sh_word sh_word;
typedef struct {
    sh_word **v;
    Py_ssize_t n, cap;
} sh_words;

/* A decoded word with the provenance its quoting left. */
struct sh_word {
    sh_str text;
    sh_str expansion;         /* text, each protected `$` as NUL */
    const sh_str *braces;     /* the raw text whose braces expand, or NULL */
    struct {
        struct sh_captured {
            sh_words tokens;
            int closed;       /* the word's, where it stands */
        } *v;
        Py_ssize_t n, cap;
    } captures;               /* the commands of each `$( … )` in its double quotes, outside `${ … }` */
    int opened, closed;       /* how many `${` its end leaves open, and `}` close one open before it */
    Py_ssize_t heredoc;       /* one past the body this stdin marker stands for, or 0 */
    unsigned char op;         /* a shell operator, never quoted text */
    unsigned char literal;    /* nothing in it expands at run time */
    unsigned char unquoted;   /* an expansion outside quotes: it splits */
    unsigned char quoted;     /* it held a quote or a backslash */
    unsigned char tilde;      /* HOME stands in it: `~`, `NAME=~` or `NAME=…:~` */
    unsigned char doubled;    /* `(` right before a `(`, `)` right after a `)` */
    unsigned char glued;      /* `)` right before a word */
    unsigned char arm_end;    /* `;` right before a `;` or `&` */
    unsigned char joined;     /* it goes on the word before it, in a `${ … }` whose quotes close early */
    unsigned char unsure;     /* a brace expansion's word that a run would complete */
};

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

/* Nesting beyond it is refused, so that no command recurses without end. */
#define SH_MAX_DEPTH 32

/* What stands open from line to line: each quote and, in `"`, each `(` from a `$(` on, the innermost last. */
typedef struct {
    Py_UCS4 opened[SH_MAX_DEPTH];
    int depth;
    int flat;  /* `"` holds no `$( … )` with quotes of its own: for a text that leaves something open otherwise */
} sh_quotes;
#define SH_NEVER_CLOSED '\n'  /* a quote no line closes: nothing behind it is read as syntax */

Py_ssize_t sh_join_line(sh_str text, Py_ssize_t *next, sh_quotes *quotes, Py_UCS4 *out);
sh_str sh_joined(sh_ctx *cx, sh_str text);
sh_words sh_tokens(sh_ctx *cx, sh_str text, int keep_braces);
sh_words sh_expand_braces(sh_ctx *cx, sh_words words, Py_ssize_t from);
sh_word *sh_new_word(sh_ctx *cx, sh_str text, int literal);
int sh_file_sink(const sh_word *word);
int sh_literal_path(const sh_word *word);
int sh_null_sink(sh_str target);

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
    sh_str context;       /* the opener's line, each `<<TAG` and compared `>` a space */
    sh_str body;
    Py_ssize_t line;      /* which line opened it, among those that open any */
    Py_ssize_t repeats;   /* runs of the literal loops around it, less those a scan finds in a skipped default */
    unsigned char kind;   /* what its line does with the body */
    unsigned char literal;
} sh_heredoc;

typedef struct {
    sh_str text;
    struct {
        sh_heredoc *v;
        Py_ssize_t n, cap;
    } heredocs;
    sh_str rest;      /* the text without the bodies, its continued lines joined, each opener as `<&-` */
    sh_words tokens;  /* of rest */
} sh_command;

typedef struct {
    Py_ssize_t added, deleted;
    int unknown;  /* a file was written, its line count not in the text */
} sh_churn;

sh_command sh_split_heredocs(sh_ctx *cx, sh_str text);
sh_command sh_read_command(sh_ctx *cx, sh_str text);
void sh_count_repeats(sh_ctx *cx, sh_command *command);
int sh_heredoc_marker(sh_words tokens, Py_ssize_t i);
Py_ssize_t sh_for_count(sh_words tokens, Py_ssize_t i, Py_ssize_t *end);
int sh_names(sh_str context, const char *command);
int sh_redirect_target(sh_str context, Py_ssize_t *from, sh_str *target);

int sh_python_stdin(sh_str context);
int sh_python_name(sh_str name);
int sh_shlex(sh_str s, Py_ssize_t *at, Py_UCS4 *out, sh_str *token);
sh_strs sh_dash_c_sources(sh_ctx *cx, sh_str text);

int sh_writes_targets(sh_str command);
sh_words sh_write_targets(sh_ctx *cx, sh_str command, sh_words args);

typedef struct {
    sh_words scripts, files;
    int in_place, external;  /* external: a program is in a file */
} sh_sed;

typedef struct {
    sh_words sources;
    sh_word *target;
    int directory;  /* -t: the target is one */
    int file;       /* -T: it is none */
} sh_copy;

void sh_count_effects(sh_ctx *cx, sh_words tokens, sh_churn *churn);
sh_sed sh_sed_parts(sh_ctx *cx, sh_words args);
int sh_copy_parts(sh_ctx *cx, sh_words args, int install, sh_copy *out);

sh_churn sh_count_churn(sh_ctx *cx, const sh_command *command);
void sh_add_lines(Py_ssize_t *total, Py_ssize_t count, Py_ssize_t times);
void sh_count_python(sh_ctx *cx, sh_str source, Py_ssize_t times, sh_churn *churn);
int sh_survives_error(sh_ctx *cx, sh_str command, PyObject *error_text);
PyObject *sh_read_python(sh_ctx *cx, sh_str source);

sh_words sh_clone_operands(sh_str command, sh_words args);
sh_words sh_created(sh_ctx *cx, sh_str command, sh_words args);
int sh_looks_like_path(sh_str text, int windows);
sh_words sh_operand_paths(sh_ctx *cx, sh_str command, sh_words args, int windows);

/* ---- paths ------------------------------------------------------------------ */

/* A text cut behind each separator: one text is one node, and a longer one costs only what it adds. */
typedef struct sh_path sh_path;
struct sh_path {
    sh_path *parent;         /* NULL for the empty text */
    sh_str part;             /* its last part, a separator included */
    Py_ssize_t length;       /* of the whole text */
    sh_path *above;          /* the text up to the last `/` before the part's own */
    sh_path *closed, *open;  /* with and without a separator at its end, once asked for */
    sh_path *plain;          /* normalized, once asked for */
    unsigned char root, depth, booked;
};

enum { SH_READ = 1, SH_WRITE = 2 };
enum { SH_NO_KIND, SH_WHOLE, SH_SLICE };

typedef struct {
    sh_path **v;
    Py_ssize_t n, cap;
} sh_path_list;

/* What one or more scans found, zeroed before the first. */
typedef struct {
    int kind;                    /* a slice wins over a whole file */
    sh_path_list reads, writes;  /* each path once, first seen first */
    Py_ssize_t chars;            /* in the texts of the paths given to book, refused ones too */
    sh_table paths;              /* every path seen, by its parent and part */
    sh_path *empty;
} sh_targets;

typedef struct {
    sh_str text;
    sh_path *spelled, *resolved;
    int windows;
} sh_directory;

int sh_windows_absolute(sh_str path);
int sh_on_windows(const sh_path *path);
sh_str sh_path_text(sh_ctx *cx, const sh_path *path);
sh_path *sh_spelled(sh_ctx *cx, sh_targets *targets, sh_str text);
sh_path *sh_resolve(sh_ctx *cx, sh_targets *targets, sh_str text, sh_path *base);
int sh_directory_spelling(sh_ctx *cx, sh_str path, const sh_path *base);
int sh_source_name(sh_ctx *cx, sh_str path, const sh_path *base, sh_str *name);
sh_directory sh_directory_of(sh_ctx *cx, sh_targets *targets, sh_str text, sh_path *base);
sh_path *sh_resolve_child(sh_ctx *cx, sh_targets *targets, const sh_directory *directory, sh_str name,
                          sh_path *base);
void sh_book(sh_ctx *cx, sh_targets *targets, sh_path *path, int access);

/* ---- segments --------------------------------------------------------------- */

/* The operator before a segment; a `|&` counts as `|`. */
enum { SH_FIRST, SH_END, SH_AND, SH_OR, SH_PIPE, SH_BACKGROUND };

typedef struct {
    sh_words words;
    int op;
} sh_segment;

typedef struct {
    sh_segment *v;
    Py_ssize_t n, cap;
} sh_segments;

/* Reserved words; no text tokenizes to the four that mark a `case`. */
enum {
    SH_NO_KEYWORD, SH_IF, SH_WHILE, SH_UNTIL, SH_THEN, SH_DO, SH_BANG, SH_GROUP, SH_TIME, SH_ELIF, SH_ELSE,
    SH_ARM, SH_FALL, SH_FI, SH_DONE, SH_GROUP_END, SH_ESAC, SH_FOR, SH_SELECT, SH_CASE
};
#define SH_BIT(keyword) (1UL << (keyword))
#define SH_OPENERS (SH_BIT(SH_IF) | SH_BIT(SH_WHILE) | SH_BIT(SH_UNTIL))
#define SH_LOOPS (SH_BIT(SH_FOR) | SH_BIT(SH_SELECT))
#define SH_CLOSERS (SH_BIT(SH_FI) | SH_BIT(SH_DONE) | SH_BIT(SH_GROUP_END) | SH_BIT(SH_ESAC))
/* What may stand before a command. */
#define SH_LEADS \
    (SH_OPENERS | SH_BIT(SH_THEN) | SH_BIT(SH_DO) | SH_BIT(SH_BANG) | SH_BIT(SH_GROUP) | SH_BIT(SH_TIME) \
     | SH_BIT(SH_ELIF) | SH_BIT(SH_ELSE) | SH_BIT(SH_ARM) | SH_BIT(SH_FALL))
#define SH_CASE_TEXT "case in"
#define SH_ARM_TEXT ";;"
#define SH_FALL_TEXT ";&"
#define SH_ESAC_TEXT "in esac"

int sh_keyword_of(sh_str text);
int sh_bare(sh_words words, Py_ssize_t k, const char *text);
int sh_reserved(sh_words words, Py_ssize_t k);
int sh_keyword(sh_words words, Py_ssize_t k);
Py_ssize_t sh_past_lead(sh_words words, Py_ssize_t k);
int sh_declares(sh_str text);
int sh_operator(const sh_word *word, const char *list);
void sh_join_defaults(sh_words tokens);
void sh_plain_tests(sh_words tokens);
sh_segments sh_split_segments(sh_ctx *cx, sh_words tokens);
Py_ssize_t sh_matching_paren(sh_words words, Py_ssize_t open);
Py_ssize_t sh_assigned(sh_str text);
Py_ssize_t sh_capture(sh_words words, sh_words *inner);

typedef struct {
    sh_words operands, writes, inputs;
} sh_redirects;

int sh_split_redirects(sh_ctx *cx, sh_words words, sh_redirects *out);
void sh_names_in(sh_ctx *cx, sh_str text, int unicode, sh_strs *names);
sh_strs sh_expression_names(sh_ctx *cx, sh_words words);
sh_strs sh_arithmetic_names(sh_ctx *cx, sh_words words);
sh_str sh_behind_builtin(sh_str name, sh_words words, Py_ssize_t *at);
enum { SH_MOVES = 1, SH_EVALUATES };  /* what sh_cd_operands answers; the second may set any name too */
int sh_cd_operands(sh_str name, sh_words words, sh_words *operands);
sh_strs sh_reassigned_names(sh_ctx *cx, sh_str name, sh_words words, int *aliased);

sh_words sh_mark_cases(sh_ctx *cx, sh_words tokens);

/* ---- functions --------------------------------------------------------------- */

const sh_word *sh_function_header(sh_words words, Py_ssize_t k, Py_ssize_t *body);
int sh_subshell_body(sh_words tokens, Py_ssize_t k);
int sh_redirecting(const sh_word *word);
int sh_command_first(sh_ctx *cx, sh_words words, sh_words *out);
int sh_hides_compound(sh_words words, Py_ssize_t k);
void sh_function_names(sh_ctx *cx, sh_words tokens, sh_table *names);
Py_ssize_t sh_function_end(sh_ctx *cx, sh_segments segments, Py_ssize_t i, Py_ssize_t k);

/* ---- the path scan --------------------------------------------------------- */

/* What the scans of one command share. */
typedef struct {
    sh_targets *targets;
    const sh_command *command;
    sh_words **scripts;     /* by heredoc, the paths its script writes, once asked for */
    Py_ssize_t walk_budget; /* tokens */
    sh_table functions;     /* the names the command defines one for */
    int walks, arithmetic;
    int lastpipe;           /* whether the text names it, -1 until asked */
} sh_shared;

/* The running state of a command, or of one nested in it. */
typedef struct sh_scan sh_scan;
struct sh_scan {
    sh_shared *shared;
    const sh_scan *outer;  /* whose names it sees as well */
    sh_path *base;         /* the cwd, NULL when unknown */
    sh_table names;        /* a NULL value is set, but unknown */
    sh_strs assigned;      /* names given a value, in order */
    Py_ssize_t evals;      /* how many ran: one may have set any name given a value before it */
    int aliased;           /* a nameref may stand for any name: none is known */
    int cdpath;            /* CDPATH has a value: a relative `cd` may lead anywhere */
    Py_ssize_t moves;      /* calls like `cd` */
    Py_ssize_t repeats;    /* passes of the unrolled loops around it */
    int cut;               /* every name holds an unknown value */
    Py_ssize_t lost;       /* where structure the walk did not open began: one past the writes before it, or 0 */
    int depth, kind, reads;
    int captured;          /* its output is: it reads nothing into the context */
};

void sh_scan_targets(sh_ctx *cx, const sh_command *command, sh_str cwd, sh_targets *targets);
void sh_scan_segment(sh_ctx *cx, sh_scan *scan, sh_words words);
void sh_scan_child(sh_ctx *cx, sh_scan *scan, sh_words tokens);
int sh_expand(sh_ctx *cx, sh_scan *scan, const sh_word *word, sh_str *out);
void sh_assign(sh_ctx *cx, sh_scan *scan, sh_str name, sh_str text);
void sh_forget(sh_ctx *cx, sh_scan *scan, sh_str name);
void sh_forget_arithmetic(sh_ctx *cx, sh_scan *scan, sh_words words);
void sh_open_outputs(sh_ctx *cx, sh_scan *scan, sh_words writes);

/* What a list restores: the cwd, how many names were assigned, how often the cwd moved and an `eval` ran. */
typedef struct {
    sh_path *base;
    Py_ssize_t names, moves, evals;
} sh_mark;

/* One and-or list: where it opened, what its first element left, and the current element. */
typedef struct {
    sh_mark opened, first, element;
    int begun;              /* the first element is done */
    Py_ssize_t command;     /* names assigned before the current command */
    int piped, tail;        /* tail: behind the first `||` */
    int negated;            /* a `!` stands before the element, or in the group that is the element */
    int failed;             /* a negated `cd` stands in the list */
} sh_list;

void sh_list_open(sh_scan *scan, sh_list *list);
void sh_list_forget(sh_ctx *cx, sh_scan *scan, Py_ssize_t start);
int sh_list_step(sh_ctx *cx, sh_scan *scan, sh_list *list, int op);

int sh_is_shell(sh_str name);
int sh_inline_flag(sh_str option);
int sh_needs_walk(sh_str text);
int sh_confirms_walk(sh_words tokens);
void sh_walk(sh_ctx *cx, sh_scan *scan, sh_words tokens);
sh_words sh_called(sh_ctx *cx, sh_scan *scan, sh_words segment);
sh_words sh_unwrapped(sh_ctx *cx, sh_scan *scan, sh_words segment);

/* ---- Codex programs --------------------------------------------------------- */

/* A string, a template and a regex are each one token. */
typedef struct {
    sh_str text;
    Py_ssize_t close;  /* an opening bracket's closer, any other token's own index */
} sh_js_token;

typedef struct {
    sh_js_token *v;
    Py_ssize_t n, cap;
} sh_js_tokens;

int sh_js_name_start(Py_UCS4 c);
sh_js_tokens sh_js_lex(sh_ctx *cx, sh_str program);
sh_churn sh_program_churn(sh_ctx *cx, sh_str program);
void sh_program_targets(sh_ctx *cx, sh_str program, sh_targets *targets);

/* Bound once, from backend.bash_churn, urllib.parse, ntpath and json. */
extern PyObject *sh_python_scan;
extern PyObject *sh_urlsplit;
extern PyObject *sh_ntpath;
extern PyObject *sh_scan_once;

#endif
