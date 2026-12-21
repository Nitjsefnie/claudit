/* Inline Python: `python -` on stdin, and the scripts `python -c` is given,
   read as shlex reads them. */
#include "sh.h"

/* ---- matching ------------------------------------------------------------- */

/* Past the interpreter's name and the whitespace after it, for a "python"
   at i, or -1: `python`, `python3`, `python3.12`. */
static Py_ssize_t past_python(sh_str s, Py_ssize_t i)
{
    Py_ssize_t start, digits;
    i += 6;
    if (i < s.n && s.p[i] == '3') {
        i++;
        if (i < s.n && s.p[i] == '.') {
            for (digits = i + 1; digits < s.n && Py_UNICODE_ISDECIMAL(s.p[digits]); digits++)
                ;
            if (digits > i + 1)
                i = digits;
        }
    }
    for (start = i; i < s.n && Py_UNICODE_ISSPACE(s.p[i]); i++)
        ;
    return i > start ? i : -1;
}

/* The context, one line, runs `python -`. */
int sh_python_stdin(sh_str context)
{
    Py_ssize_t i, end;
    for (i = 0; (i = sh_find(context, i, "python")) >= 0; i++) {
        if (i > 0 && !Py_UNICODE_ISSPACE(context.p[i - 1]) && !sh_any(context.p[i - 1], "|;&(/"))
            continue;
        end = past_python(context, i);
        if (end >= 0 && end < context.n && context.p[end] == '-'
            && (end + 1 == context.n || Py_UNICODE_ISSPACE(context.p[end + 1])))
            return 1;
    }
    return 0;
}

/* Where the command word holding the "python" at i may start, its delimiter
   included, or -1 when none does: `xpython` is another command. */
static Py_ssize_t word_start(sh_str s, Py_ssize_t i)
{
    Py_ssize_t run, k;
    if (i == 0)
        return 0;
    if (Py_UNICODE_ISSPACE(s.p[i - 1]) || sh_any(s.p[i - 1], "|;&("))
        return i - 1;
    if (s.p[i - 1] != '/')
        return -1;
    for (run = i - 1; run > 0 && !Py_UNICODE_ISSPACE(s.p[run - 1]); run--)
        ;
    for (k = i - 2; k >= run; k--)
        if (sh_any(s.p[k], "|;&("))
            return k;
    return run > 0 ? run - 1 : 0;
}

/* ---- shlex ---------------------------------------------------------------- */

enum { BETWEEN, WORD, SINGLE, DOUBLE, ESCAPE, DOUBLE_ESCAPE, STATES };

/* The next state for each state, by what the character is. */
enum { ORDINARY, BLANK, SINGLE_QUOTE, DOUBLE_QUOTE, BACKSLASH };
static const unsigned char next_state[5][STATES] = {
    {WORD, WORD, SINGLE, DOUBLE, WORD, DOUBLE},
    {BETWEEN, BETWEEN, SINGLE, DOUBLE, WORD, DOUBLE},
    {SINGLE, SINGLE, WORD, DOUBLE, WORD, DOUBLE},
    {DOUBLE, DOUBLE, SINGLE, WORD, WORD, DOUBLE},
    {ESCAPE, ESCAPE, SINGLE, DOUBLE_ESCAPE, WORD, DOUBLE},
};

static int char_class(Py_UCS4 c)
{
    switch (c) {
    case ' ': case '\t': case '\r': case '\n':
        return BLANK;
    case '\'':
        return SINGLE_QUOTE;
    case '"':
        return DOUBLE_QUOTE;
    case '\\':
        return BACKSLASH;
    default:
        return ORDINARY;
    }
}

/* Read the token at or after *at into out, which has room for s.n - *at:
   1 with the token, 0 at the end of s, -1 when a quote or an escape is open
   there. *at moves past the blank that ends the token. */
int sh_shlex(sh_str s, Py_ssize_t *at, Py_UCS4 *out, sh_str *token)
{
    Py_ssize_t i, n = 0;
    int state = BETWEEN, ended = 0;
    for (i = *at; i < s.n && !ended; i++) {
        Py_UCS4 c = s.p[i];
        int before = state;
        state = next_state[char_class(c)][state];
        if (state == BETWEEN) {
            ended = before == WORD;
            continue;
        }
        if (before == DOUBLE_ESCAPE && c != '"' && c != '\\')
            out[n++] = '\\';
        if (before >= ESCAPE || state == before || (before == BETWEEN && state == WORD))
            out[n++] = c;
    }
    *at = i;
    token->p = out;
    token->n = n;
    if (state >= SINGLE)
        return -1;
    return ended || state == WORD;
}

/* ---- `-c` scripts --------------------------------------------------------- */

typedef struct {
    Py_ssize_t at;    /* where the script's argument starts */
    Py_ssize_t span;  /* how much text its token takes */
    int valid;        /* shlex splits everything after it */
} candidate;

typedef struct {
    candidate *v;
    Py_ssize_t n, cap;
} candidates;

/* Every `python -c`, each at or after the end of the one before. */
static candidates find_candidates(sh_ctx *cx, sh_str text)
{
    candidates found = {NULL, 0, 0};
    Py_ssize_t i = 0, end, start, last_end = 0;
    while ((i = sh_find(text, i, "python")) >= 0) {
        end = past_python(text, i);
        if (end < 0 || end + 2 >= text.n || !sh_starts(sh_from(text, end), "-c")
            || !Py_UNICODE_ISSPACE(text.p[end + 2])) {
            i++;
            continue;
        }
        end += 3;
        start = word_start(text, i);
        if (start >= last_end) {
            candidate c = {end, 0, 0};
            SH_PUSH(cx, found, c);
            last_end = end;
        }
        i = end;
    }
    return found;
}

/* One backward pass gives every candidate its verdict and token span: for
   each state shlex could be in, whether it fails by the end of the text and
   where the token it is in ends. */
static void measure(sh_str text, candidates found)
{
    unsigned char fails[STATES] = {0, 0, 1, 1, 1, 1}, was_failing[STATES];
    Py_ssize_t ends[STATES], was_end[STATES], i = text.n, k;
    int state, kind, before = -1;
    for (state = 0; state < STATES; state++)
        ends[state] = text.n;
    for (k = found.n - 1; k >= 0; k--) {
        candidate *c = &found.v[k];
        while (i > c->at) {
            kind = char_class(text.p[--i]);
            if (kind == ORDINARY && before == ORDINARY)
                continue;  /* a second one changes nothing */
            before = kind;
            memcpy(was_failing, fails, sizeof(fails));
            memcpy(was_end, ends, sizeof(ends));
            for (state = 0; state < STATES; state++) {
                fails[state] = was_failing[next_state[kind][state]];
                ends[state] = was_end[next_state[kind][state]];
            }
            if (kind == BLANK)
                ends[WORD] = i + 1;
        }
        c->valid = !fails[BETWEEN];
        c->span = ends[BETWEEN] - c->at;
    }
}

/* The scripts given to `python -c`, in order, within the span budget. */
sh_strs sh_dash_c_sources(sh_ctx *cx, sh_str text)
{
    sh_strs sources = {NULL, 0, 0};
    candidates found = find_candidates(cx, text);
    Py_ssize_t k, kept = 0;
    measure(text, found);
    for (k = 0; k < found.n; k++) {
        candidate c = found.v[k];
        sh_str token;
        if (!c.valid || kept + c.span > SH_MAX_SCRIPT_SPAN_CHARS)
            continue;
        if (sh_shlex(sh_cut(text, 0, c.at + c.span), &c.at, sh_alloc(cx, c.span, sizeof(Py_UCS4)),
                     &token) == 1) {
            kept += c.span;
            SH_PUSH(cx, sources, token);
        }
    }
    return sources;
}
