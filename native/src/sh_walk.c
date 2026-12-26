/* Compound commands, wrappers, substitutions and function calls: the commands inside run for real. */
#include "sh.h"

/* Bounds the passes of nested unrolled loops, all multiplied. */
#define MAX_LOOP_ITERATIONS 16

/* ---- whether a command needs the walk ---------------------------------------- */

/* Wrappers whose command follows their options: the flags, and the options that take a value, short and long. */
static const struct {
    const char *name, *flags, *valued, *long_flags, *long_valued;
} wrappers[] = {
    {"sudo", "AbEHknPS", "CghprTtUu", "", ""}, {"env", "0iv", "u", "", ""}, {"time", "p", "", "", ""},
    {"nohup", "", "", "", ""}, {"nice", "0123456789", "n", "", ""}, {"timeout", "v", "ks", "", ""},
    {"uv", "", "p", "--no-sync --frozen --offline --no-project --isolated",
     "--python --project --with --with-requirements --extra"},  /* behind its `run` */
    {NULL, NULL, NULL, NULL, NULL}};

static int find_wrapper(sh_str name)
{
    int i;
    for (i = 0; name.n > 0 && wrappers[i].name != NULL; i++)
        if (name.p[0] == (unsigned char)wrappers[i].name[0] && sh_is(name, wrappers[i].name))
            return i;
    return -1;
}

int sh_is_shell(sh_str name)
{
    return sh_in(name, "sh bash zsh dash ksh ash");
}

/* The option whose value is a whole script. */
int sh_inline_flag(sh_str option)
{
    return sh_in(option, "-c -lc -ic -lic");
}

static int inline_flag(sh_words words, Py_ssize_t k)
{
    return k < words.n && sh_inline_flag(words.v[k]->text);
}

/* A word that opens a compound or wraps a command; `uv` does so only with `run` behind it. */
static int starts_walk(sh_str name)
{
    return ((SH_OPENERS | SH_LOOPS) & SH_BIT(sh_keyword_of(name))) || sh_is(name, "case")
           || (find_wrapper(name) >= 0 && !sh_is(name, "uv"));
}

static int name_part(Py_UCS4 c)
{
    return sh_word_char(c) || c == '.' || c == '-';
}

/* A space or one of set at i, or the text ends there. */
static int bounds(sh_str s, Py_ssize_t i, const char *set)
{
    return i < 0 || i >= s.n || Py_UNICODE_ISSPACE(s.p[i]) || sh_any(s.p[i], set);
}

static Py_ssize_t past_space(sh_str s, Py_ssize_t i)
{
    while (i < s.n && Py_UNICODE_ISSPACE(s.p[i]))
        i++;
    return i;
}

/* `function NAME (` behind the word that ends at i. */
static int names_function(sh_str s, Py_ssize_t i)
{
    Py_ssize_t start = past_space(s, i), end;
    for (end = start; end < s.n && !Py_UNICODE_ISSPACE(s.p[end]) && !sh_any(s.p[end], "()"); end++)
        ;
    if (start == i || end == start)
        return 0;
    end = past_space(s, end);
    return end < s.n && s.p[end] == '(';
}

/* A text without any of these takes the plain loop over its segments. */
int sh_needs_walk(sh_str text)
{
    Py_ssize_t i = 0, end;
    while (i < text.n) {
        Py_UCS4 c = text.p[i];
        sh_str word;
        if (c == '!' && bounds(text, i - 1, ";&|({") && i + 1 < text.n && Py_UNICODE_ISSPACE(text.p[i + 1]))
            return 1;
        if (c == '{' && bounds(text, i - 1, ";&|<>()") && bounds(text, i + 1, ";&|<>()"))
            return 1;
        if (c == '(' && ((i > 0 && text.p[i - 1] == '$')
                         || ((end = past_space(text, i + 1)) < text.n && text.p[end] == ')')))
            return 1;
        if (!name_part(c)) {
            i++;
            continue;
        }
        for (end = i; end < text.n && name_part(text.p[end]); end++)
            ;
        word = sh_cut(text, i, end);
        if (starts_walk(word) || sh_is_shell(word) || (sh_is(word, "function") && names_function(text, end))
            || (sh_is(word, "uv") && sh_starts(sh_from(text, past_space(text, end)), "run")))
            return 1;
        i = end;
    }
    return 0;
}

/* One of them stands outside quotes: `grep 'for x'` runs no compound. */
int sh_confirms_walk(sh_words tokens)
{
    Py_ssize_t k;
    for (k = 0; k < tokens.n; k++) {
        const sh_word *word = tokens.v[k];
        sh_str text = word->expansion;
        if (word->op) {
            if (sh_is(word->text, "{") || (sh_is(word->text, "(") && sh_subshell_body(tokens, k)))
                return 1;
            continue;
        }
        if (!word->literal && ((text.n > 0 && text.p[text.n - 1] == '$') || sh_find(text, 0, "$(") >= 0))
            return 1;
        if (word->quoted)
            continue;
        text = sh_basename(word->text);
        if (starts_walk(text) || sh_is(text, "!") || (sh_is_shell(text) && inline_flag(tokens, k + 1))
            || (sh_is(text, "uv") && k + 1 < tokens.n && sh_is(tokens.v[k + 1]->text, "run")))
            return 1;
    }
    return 0;
}

/* ---- wrappers and calls ------------------------------------------------------ */

/* Where the command behind the wrapper at `at` starts, or -1 behind an unknown option. */
static Py_ssize_t wrapped_start(sh_words words, Py_ssize_t at, int wrapper)
{
    const char *name = wrappers[wrapper].name;
    Py_ssize_t i = at + 1, k;
    if (strcmp(name, "uv") == 0 && (i == words.n || !sh_is(words.v[i++]->text, "run")))
        return -1;
    while (i < words.n && words.v[i]->text.n > 1 && words.v[i]->text.p[0] == '-') {
        sh_str word = words.v[i++]->text;
        if (sh_is(word, "--"))
            break;
        if (sh_in(word, wrappers[wrapper].long_flags))
            continue;
        if (sh_in(word, wrappers[wrapper].long_valued)) {
            i++;
            continue;
        }
        for (k = 1; k < word.n; k++) {
            if (sh_any(word.p[k], wrappers[wrapper].valued)) {
                i += k + 1 == word.n;
                break;
            }
            if (!sh_any(word.p[k], wrappers[wrapper].flags))
                return -1;
        }
    }
    i += strcmp(name, "timeout") == 0;
    if (strcmp(name, "sudo") == 0 || strcmp(name, "env") == 0 || strcmp(name, "time") == 0)
        while (i < words.n && sh_assigned(words.v[i]->text))
            i++;
    return i;
}

/* The words behind an empty first one, a command that does nothing. */
static sh_words nameless(sh_ctx *cx, sh_words words)
{
    sh_words out = {NULL, 0, 0};
    Py_ssize_t i;
    SH_PUSH(cx, out, sh_new_word(cx, sh_cut(words.v[0]->text, 0, 0), 1));
    for (i = 1; i < words.n; i++)
        SH_PUSH(cx, out, words.v[i]);
    return out;
}

/* The segment past each wrapper with known options; the string of a `bash -c` is scanned here. */
sh_words sh_unwrapped(sh_ctx *cx, sh_scan *scan, sh_words segment)
{
    Py_ssize_t at = 0, start;
    int wrapper;
    sh_str name;
    sh_words moved;
    while (at < segment.n && (wrapper = find_wrapper(sh_basename(segment.v[at]->text))) >= 0) {
        start = wrapped_start(segment, at, wrapper);
        if (start < 0 || start >= segment.n || segment.v[start]->op)
            break;
        at = start;
    }
    segment = sh_tail(segment, at);
    if (segment.n == 0)
        return segment;
    name = sh_basename(segment.v[0]->text);
    if (at > 0 && sh_cd_operands(name, sh_tail(segment, 1), &moved)) {
        /* A child's `cd` moves nothing here; its redirects still open. */
        return nameless(cx, segment);
    }
    if (segment.n > 2 && sh_is_shell(name) && inline_flag(segment, 1) && segment.v[2]->literal
        && scan->depth < SH_MAX_DEPTH)
        sh_scan_child(cx, scan, sh_tokens(cx, sh_joined(cx, segment.v[2]->text), 1));
    return segment;
}

/* The cwd and every name are unknown from here. */
static void cut(sh_scan *scan)
{
    scan->base = NULL;
    scan->cut = 1;
}

/* A call's redirects open, then its body may have moved or set anything. */
static sh_words call(sh_ctx *cx, sh_scan *scan, sh_words words)
{
    sh_redirects redirects;
    if (sh_split_redirects(cx, words, &redirects))
        sh_open_outputs(cx, scan, redirects.writes);
    cut(scan);
    return sh_slice(words, 0, 0);
}

/* Nothing after a call or what may be one; else the segment, its command word first and expanded. */
sh_words sh_called(sh_ctx *cx, sh_scan *scan, sh_words segment)
{
    Py_ssize_t at = 0, i;
    sh_word *word;
    sh_words out;
    sh_str text;
    int known;
    if (segment.v[0]->op && (SH_CLOSERS & SH_BIT(sh_keyword_of(segment.v[0]->text))))
        return segment;
    if (!sh_command_first(cx, segment, &out))
        return call(cx, scan, segment);
    segment = out;
    word = segment.v[0];
    text = word->text;
    known = sh_in(text, "[ [[") || sh_expand(cx, scan, word, &text);
    if (known && sh_lookup(&scan->shared->functions, NULL, text) != NULL)
        return call(cx, scan, sh_tail(segment, 1));
    if (known && sh_behind_builtin(text, sh_tail(segment, 1), &at).n == 0)
        at = 0;
    if (at > 0) {
        word = segment.v[at];
        text = word->text;
        known = sh_expand(cx, scan, word, &text);
    }
    if (known ? sh_is(text, "eval") : !word->tilde)
        return call(cx, scan, sh_tail(segment, 1));
    if (!known || sh_same(text, word->text))
        return segment;
    out = sh_slice(segment, 0, at);
    SH_PUSH(cx, out, sh_new_word(cx, text, 1));
    for (i = at + 1; i < segment.n; i++)
        SH_PUSH(cx, out, segment.v[i]);
    return out;
}

/* ---- the walk ----------------------------------------------------------------- */

/* An open compound: the cwd it opened at and the list it stands in. */
typedef struct {
    int keyword;
    int certain;       /* its body runs, once */
    int moved;         /* a part of it left the cwd elsewhere */
    int failed;        /* a negated `cd` stands in this part */
    sh_path *opened;
    Py_ssize_t names, writes;  /* assigned and booked before it */
    sh_list outer;
} frame;

typedef struct {
    frame *v;
    Py_ssize_t n, cap;
} frames;

typedef struct {
    sh_scan *scan;
    sh_segments segments;
    frames *open;
    sh_list list;
    int unmatched;  /* a function header had no body here: no later one is looked for */
} walk;

static void run(sh_ctx *cx, sh_scan *scan, sh_segments segments, frames *open, int after);

/* The compounds a `then`, a `done` and the like may belong to; 0 for any other word. */
static unsigned long owners(int keyword)
{
    switch (keyword) {
    case SH_THEN: case SH_ELIF: case SH_ELSE: case SH_FI:
        return SH_BIT(SH_IF);
    case SH_DO: case SH_DONE:
        return SH_BIT(SH_WHILE) | SH_BIT(SH_UNTIL) | SH_LOOPS;
    case SH_GROUP_END:
        return SH_BIT(SH_GROUP);
    case SH_ARM: case SH_FALL: case SH_ESAC:
        return SH_BIT(SH_CASE);
    default:
        return 0;
    }
}

/* The segments, a reserved word right behind a closer, `( … )`, `[[ … ]]` or `for NAME` starting one, as after `;`. */
static sh_segments parted(sh_ctx *cx, sh_segments segments)
{
    sh_segments out = {NULL, 0, 0};
    Py_ssize_t i, end, body;
    for (i = 0; i < segments.n; i++) {
        sh_segment part = segments.v[i];
        sh_words words = part.words;
        Py_ssize_t start = 0, k = 0;
        while (k < words.n) {
            int keyword = sh_reserved(words, k);
            if (SH_LEADS & SH_BIT(keyword)) {
                k = sh_past_lead(words, k);
                continue;
            }
            if (sh_function_header(words, k, &body) != NULL) {
                k = body;
                continue;
            }
            end = -1;
            if (sh_bare(words, k, "("))
                end = sh_matching_paren(words, k);
            else if (sh_bare(words, k, "[[")) {
                for (end = k; end < words.n && !sh_bare(words, end, "]]"); end++)
                    ;
                if (end == words.n)
                    end = -1;
            }
            else if (SH_CLOSERS & SH_BIT(keyword))
                end = k;
            else if ((SH_LOOPS & SH_BIT(keyword)) && sh_bare(words, k + 2, "do"))
                end = k + 1;
            if (end < 0 || sh_reserved(words, end + 1) == SH_NO_KEYWORD)
                break;
            k = end + 1;
            part.words = sh_slice(words, start, k);
            SH_PUSH(cx, out, part);
            start = k;
            part.op = SH_END;
        }
        part.words = sh_tail(words, start);
        SH_PUSH(cx, out, part);
    }
    return out;
}

/* Behind a cut no list restores anything. */
static void take_step(sh_ctx *cx, walk *w, int op)
{
    if (w->scan->cut) {
        w->scan->base = NULL;
        w->list.piped = op == SH_PIPE;
    }
    else if (op != SH_FIRST && sh_list_step(cx, w->scan, &w->list, op) && w->open->n > 0)
        w->open->v[w->open->n - 1].failed = 1;
}

/* Structure this walk did not open: no earlier frame places a closer. */
static void lose_track(walk *w)
{
    if (w->scan->lost == 0)
        w->scan->lost = 1 + (w->open->n > 0 ? w->open->v[0].writes : w->scan->shared->targets->writes.n);
    w->open->n = 0;
    cut(w->scan);
}

/* A call here leaves each open compound, whose closer may still refuse it, without its opening cwd. */
static void scan_words(sh_ctx *cx, walk *w, sh_words words)
{
    int before = w->scan->cut;
    Py_ssize_t i;
    sh_scan_segment(cx, w->scan, words);
    if (w->scan->cut && !before)
        for (i = 0; i < w->open->n; i++)
            w->open->v[i].opened = NULL;
}

static void open_compound(sh_ctx *cx, walk *w, int keyword, int certain)
{
    frame opened;
    opened.keyword = keyword;
    opened.certain = certain;
    opened.moved = opened.failed = 0;
    opened.opened = w->scan->base;
    opened.names = w->scan->assigned.n;
    opened.writes = w->scan->shared->targets->writes.n;
    opened.outer = w->list;
    SH_PUSH(cx, *w->open, opened);
    sh_list_open(w->scan, &w->list);
}

/* The next part of the compound begins; behind an `else` or in an arm, the part before may not have run. */
static void branch(sh_ctx *cx, walk *w, int keyword)
{
    frame *top = &w->open->v[w->open->n - 1];
    top->moved |= w->scan->base != top->opened;
    if (keyword != SH_THEN && keyword != SH_DO) {
        sh_list_forget(cx, w->scan, top->names);
        if (keyword == SH_ARM)
            w->scan->base = top->opened;
        else if (top->moved)
            w->scan->base = NULL;
    }
    else if (top->failed)
        w->scan->base = NULL;
    top->failed = 0;
    sh_list_open(w->scan, &w->list);
}

/* Whether a closer redirects to several files: Bash refuses that and makes none of the compound's writes. */
static int refused(walk *w, sh_words words, Py_ssize_t before)
{
    sh_path_list *writes = &w->scan->shared->targets->writes;
    Py_ssize_t i;
    for (i = 1; i < words.n && (words.v[i]->braces == NULL || sh_is(words.v[i - 1]->text, "<<<")); i++)
        ;
    if (i >= words.n)
        return 0;
    while (writes->n > before)
        writes->v[--writes->n]->booked &= (unsigned char)~SH_WRITE;
    return 1;
}

/* The closer's redirects open, and expand, as the compound opened. */
static void close_compound(sh_ctx *cx, walk *w, sh_words words)
{
    frame top = w->open->v[--w->open->n];
    sh_path *after;
    Py_ssize_t i;
    w->list = top.outer;
    w->list.negated |= top.failed;
    if (refused(w, words, top.writes))
        top.certain = 0;
    for (i = 1; i < words.n && words.v[i]->literal; i++)
        ;
    if (!top.certain || i < words.n)
        sh_list_forget(cx, w->scan, top.names);
    after = top.certain || (w->scan->base == top.opened && !top.moved) ? w->scan->base : NULL;
    w->scan->base = top.opened;
    scan_words(cx, w, words);
    w->scan->base = after;
}

/* The segment of the `done` that closes the loop headed at segment i, or -1. */
static Py_ssize_t loop_end(sh_segments segments, Py_ssize_t i)
{
    Py_ssize_t depth = 0, k;
    for (i++; i < segments.n; i++)
        for (k = 0; k < segments.v[i].words.n; k++) {
            int keyword = sh_reserved(segments.v[i].words, k);
            if (keyword == SH_NO_KEYWORD || keyword == SH_CASE)
                break;
            if (keyword == SH_DONE && k == 0 && depth-- == 0)
                return i;
            if ((owners(SH_DO) & SH_BIT(keyword)) && ++depth > SH_MAX_DEPTH)
                return -1;
            if (SH_LOOPS & SH_BIT(keyword))
                break;
        }
    return -1;
}

static int is_identifier(sh_ctx *cx, sh_str text)
{
    PyObject *object;
    Py_ssize_t i;
    int answer;
    for (i = 0; i < text.n && sh_name_char(text.p[i]); i++)
        ;
    if (i == text.n || text.p[i] < 128)
        return text.n > 0 && i == text.n && !sh_digit(text.p[0]);
    object = sh_object(text);
    if (object == NULL)
        SH_FAIL(cx);
    answer = PyUnicode_IsIdentifier(object);
    Py_DECREF(object);
    return answer > 0;
}

/* The words of a loop that unrolls, with its `done` at *end; 0 for any other loop. */
static int unrolls(walk *w, Py_ssize_t i, Py_ssize_t k, int named, sh_words *values, Py_ssize_t *end)
{
    sh_words words = w->segments.v[i].words;
    Py_ssize_t count, past, j, cost = 0;
    if (!named || !sh_is(words.v[k]->text, "for") || (count = sh_for_count(words, k, &past)) < 0)
        return 0;
    *values = sh_slice(words, k + 3, k + 3 + count);
    for (j = 0; j < count; j++)
        if (values->v[j]->tilde || values->v[j]->braces != NULL)
            return 0;  /* it expands at run time */
    if (w->scan->repeats * (count > 2 ? count : 2) > MAX_LOOP_ITERATIONS || (*end = loop_end(w->segments, i)) < 0)
        return 0;
    for (j = i + 1; j < *end; j++) {
        sh_words body = w->segments.v[j].words;
        cost += body.n;
        for (past = 0; past < body.n; past++)
            if (sh_in(body.v[past]->text, "break continue exit return"))
                return 0;
    }
    if (count * cost > w->scan->shared->walk_budget)
        return 0;
    w->scan->shared->walk_budget -= count * cost;
    return 1;
}

/* A literal `for` unrolls with its name bound; any other loop leaves it unknown. */
static Py_ssize_t loop(sh_ctx *cx, walk *w, Py_ssize_t i, Py_ssize_t k)
{
    sh_scan *scan = w->scan;
    sh_words words = w->segments.v[i].words, values;
    Py_ssize_t close = sh_bare(words, k + 1, "(") ? sh_matching_paren(words, k + 1) : k + 1, end, j;
    Py_ssize_t repeats = scan->repeats;
    int keyword = sh_reserved(words, k), named;
    sh_segments body;
    if ((close >= 0 && (sh_bare(words, close + 1, "{") || sh_bare(words, close + 1, "do")))
        || (i + 1 < w->segments.n && sh_bare(w->segments.v[i + 1].words, 0, "{"))) {
        lose_track(w);
        return i + 1;
    }
    sh_forget_arithmetic(cx, scan, words);
    named = k + 1 < words.n && is_identifier(cx, words.v[k + 1]->text);
    if (!unrolls(w, i, k, named, &values, &end)) {
        /* `for ((…))` assigns names in its header. */
        sh_strs names = {NULL, 0, 0};
        if (named)
            SH_PUSH(cx, names, words.v[k + 1]->text);
        for (j = k + 1; !named && j < words.n; j++)
            sh_names_in(cx, words.v[j]->text, 0, &names);
        for (j = 0; j < names.n; j++)
            sh_forget(cx, scan, names.v[j]);
        open_compound(cx, w, keyword, 0);
        return i + 1;
    }
    scan->repeats = repeats * (values.n > 2 ? values.n : 2);
    open_compound(cx, w, keyword, 1);
    body.v = w->segments.v + i + 1;
    body.n = body.cap = end - i - 1;
    for (j = 0; j < values.n; j++) {
        sh_assign(cx, scan, words.v[k + 1]->text, values.v[j]->text);
        run(cx, scan, body, w->open, w->segments.v[end].op);
    }
    sh_list_open(scan, &w->list);  /* the `done` steps the last pass's operator again */
    scan->repeats = repeats;
    return end;
}

/* Take segment i; the index of the next one. */
static Py_ssize_t take_segment(sh_ctx *cx, walk *w, Py_ssize_t i)
{
    sh_words words = w->segments.v[i].words;
    Py_ssize_t k = 0, end, body;
    int keyword;
    take_step(cx, w, w->segments.v[i].op);
    while ((keyword = sh_keyword(words, k)) != SH_NO_KEYWORD) {
        unsigned long owned = owners(keyword), bit = SH_BIT(keyword);
        if (owned && !(w->open->n > 0 && (owned & SH_BIT(w->open->v[w->open->n - 1].keyword)))) {
            lose_track(w);
            if ((SH_CLOSERS & bit) && k == 0) {
                refused(w, words, w->scan->lost - 1);  /* which compound it closes is not known */
                break;
            }
        }
        else if ((SH_CLOSERS & bit) && k == 0) {
            close_compound(cx, w, words);
            return i + 1;
        }
        else if (SH_LOOPS & bit)
            return loop(cx, w, i, k);
        else if (keyword == SH_CASE) {
            open_compound(cx, w, keyword, 0);
            scan_words(cx, w, nameless(cx, sh_tail(words, k)));
            return i + 1;
        }
        else if ((SH_OPENERS | SH_BIT(SH_GROUP)) & bit)
            open_compound(cx, w, keyword, keyword == SH_GROUP);
        else if (keyword == SH_BANG)
            w->list.negated = 1;
        else if (owned && !(SH_CLOSERS & bit))
            branch(cx, w, keyword);
        k = sh_past_lead(words, k);
    }
    if (sh_hides_compound(words, k)) {
        if (sh_function_header(words, k, &body) != NULL) {
            end = w->unmatched ? -1 : sh_function_end(cx, w->segments, i, k);
            w->unmatched = end < 0;
            if (end >= 0)
                return end + 1;
        }
        lose_track(w);
    }
    if (k < words.n)
        scan_words(cx, w, sh_tail(words, k));
    return i + 1;
}

/* Walk the segments, a list of their own; after is the operator behind them. */
static void run(sh_ctx *cx, sh_scan *scan, sh_segments segments, frames *open, int after)
{
    walk w;
    Py_ssize_t i = 0;
    w.scan = scan;
    w.segments = segments;
    w.open = open;
    w.unmatched = 0;
    sh_list_open(scan, &w.list);
    while (i < segments.n)
        i = take_segment(cx, &w, i);
    take_step(cx, &w, after);
}

/* A scan past the budget books nothing. */
void sh_walk(sh_ctx *cx, sh_scan *scan, sh_words tokens)
{
    frames open = {NULL, 0, 0};
    Py_ssize_t i;
    if (tokens.n > scan->shared->walk_budget)
        return;
    scan->shared->walk_budget -= tokens.n;
    for (i = 0; i < tokens.n && !sh_is(tokens.v[i]->text, "case"); i++)
        ;
    if (i < tokens.n)
        tokens = sh_mark_cases(cx, tokens);
    run(cx, scan, parted(cx, sh_split_segments(cx, tokens)), &open, SH_FIRST);
}
