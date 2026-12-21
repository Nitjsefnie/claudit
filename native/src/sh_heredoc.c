/* Heredocs: cutting the bodies out of a command, what the opener's line does
   with a body, and how often the literal loops around it run it. */
#include "sh.h"

/* ---- openers -------------------------------------------------------------- */

typedef struct {
    Py_ssize_t start, end;  /* in its line */
    sh_str tag;
    int dash;      /* `<<-`: tabs before the terminator are dropped */
    int literal;   /* a quoted tag: nothing in the body expands */
} opener;

static int opener_at(sh_str line, Py_ssize_t i, opener *found)
{
    Py_UCS4 quote;
    Py_ssize_t from;
    if (!sh_starts(sh_from(line, i), "<<") || (i > 0 && line.p[i - 1] == '<'))
        return 0;
    found->start = i;
    i += 2;
    found->dash = i < line.n && line.p[i] == '-';
    i += found->dash;
    while (i < line.n && Py_UNICODE_ISSPACE(line.p[i]))
        i++;
    if (i == line.n)
        return 0;
    quote = line.p[i];
    if (quote == '\'' || quote == '"') {
        Py_ssize_t close = sh_chr(line, i + 1, quote);
        if (close < 0)
            return 0;
        found->tag = sh_cut(line, i + 1, close);
        found->end = close + 1;
        found->literal = 1;
        return 1;
    }
    for (from = i; i < line.n && sh_name_char(line.p[i]); i++)
        ;
    if (i == from || sh_digit(quote))
        return 0;
    found->tag = sh_cut(line, from, i);
    found->end = i;
    found->literal = 0;
    return 1;
}

static int next_opener(sh_str line, Py_ssize_t from, opener *found)
{
    for (; (from = sh_chr(line, from, '<')) >= 0; from++)
        if (opener_at(line, from, found))
            return 1;
    return 0;
}

/* ---- what a line does with its bodies ------------------------------------- */

/* A word starts at i: the text's start, whitespace or one of `|;&(`. */
static int command_start(sh_str s, Py_ssize_t i)
{
    return i == 0 || Py_UNICODE_ISSPACE(s.p[i - 1]) || sh_any(s.p[i - 1], "|;&(");
}

static int command_ends(sh_str s, Py_ssize_t i)
{
    return i == s.n || !sh_word_char(s.p[i]);
}

/* The context runs command, by its name alone. */
int sh_names(sh_str context, const char *command)
{
    Py_ssize_t i, length = (Py_ssize_t)strlen(command);
    for (i = 0; (i = sh_find(context, i, command)) >= 0; i++)
        if (command_start(context, i) && command_ends(context, i + length))
            return 1;
    return 0;
}

static int applies_a_patch(sh_str context)
{
    Py_ssize_t i, end;
    if (sh_names(context, "patch"))
        return 1;
    for (i = 0; (i = sh_find(context, i, "git")) >= 0; i++) {
        for (end = i + 3; end < context.n && Py_UNICODE_ISSPACE(context.p[end]); end++)
            ;
        if (end > i + 3 && command_start(context, i) && sh_starts(sh_from(context, end), "apply")
            && command_ends(context, end + 5))
            return 1;
    }
    return 0;
}

/* Past the stdout redirect operator at i, or -1. Only `1` and its zero-padded
   spellings may prefix it, and only where the digits start a word. */
static Py_ssize_t past_stdout_redirect(sh_str s, Py_ssize_t i)
{
    Py_UCS4 before = i > 0 ? s.p[i - 1] : 0;
    if (sh_digit(s.p[i])) {
        if (sh_name_char(before))
            return -1;
        while (i < s.n && s.p[i] == '0')
            i++;
        if (i + 1 >= s.n || s.p[i] != '1' || s.p[++i] != '>')
            return -1;
    }
    else if (sh_digit(before) || sh_any(before, "<>&"))
        return -1;
    if (s.p[i] == '&')
        return i + 1 < s.n && s.p[i + 1] == '>' ? i + 2 + (i + 2 < s.n && s.p[i + 2] == '>') : -1;
    if (s.p[i] != '>')
        return -1;
    return i + 1 + (i + 1 < s.n && sh_any(s.p[i + 1], ">|&"));
}

/* The next target of a stdout redirect at or after *from, which moves past
   it; 0 when there is none. */
int sh_redirect_target(sh_str context, Py_ssize_t *from, sh_str *target)
{
    Py_ssize_t i;
    for (i = *from; i < context.n; i++) {
        Py_ssize_t start, end;
        if (!sh_any(context.p[i], "01>&") || (start = past_stdout_redirect(context, i)) < 0)
            continue;
        while (start < context.n && Py_UNICODE_ISSPACE(context.p[start]))
            start++;
        if (start == context.n)
            continue;
        if (context.p[start] == '\'' || context.p[start] == '"') {
            end = sh_chr(context, start + 1, context.p[start]);
            if (end < start + 2)
                continue;
            *target = sh_cut(context, start + 1, end);
            *from = end + 1;
            return 1;
        }
        for (end = start; end < context.n && !Py_UNICODE_ISSPACE(context.p[end])
                          && !sh_any(context.p[end], "'\";&|<>()"); end++)
            ;
        if (end == start)
            continue;
        *target = sh_cut(context, start, end);
        *from = end;
        return 1;
    }
    return 0;
}

static int writes_a_file(sh_str context)
{
    Py_ssize_t from = 0;
    sh_str target;
    if (sh_names(context, "tee"))
        return 1;
    if (!sh_names(context, "cat"))
        return 0;
    while (sh_redirect_target(context, &from, &target))
        if (sh_file_target(target))
            return 1;
    return 0;
}

static unsigned char context_kind(sh_str context)
{
    if (applies_a_patch(context))
        return SH_PATCH;
    if (sh_python_stdin(context))
        return SH_PYTHON;
    return writes_a_file(context) ? SH_FILE : SH_UNREAD;
}

/* ---- splitting ------------------------------------------------------------ */

/* The line at *next, which moves to the line after it, or to -1 at the last. */
static sh_str take_line(sh_str text, Py_ssize_t *next)
{
    Py_ssize_t start = *next, end = sh_chr(text, start, '\n');
    *next = end < 0 ? -1 : end + 1;
    return sh_cut(text, start, end < 0 ? text.n : end);
}

static sh_str take_body(sh_str text, Py_ssize_t *next, const opener *opened)
{
    Py_ssize_t start = *next < 0 ? text.n : *next, end = start;
    while (*next >= 0) {
        sh_str line = take_line(text, next), probe = line;
        while (opened->dash && probe.n > 0 && probe.p[0] == '\t')
            probe = sh_from(probe, 1);
        probe = sh_strip(probe);
        if (probe.n == opened->tag.n
            && (probe.n == 0 || memcmp(probe.p, opened->tag.p, (size_t)probe.n * sizeof(Py_UCS4)) == 0))
            break;
        end = (Py_ssize_t)(line.p - text.p) + line.n;
    }
    return sh_cut(text, start, end);
}

static void copy(Py_UCS4 *out, Py_ssize_t *n, sh_str s)
{
    if (s.n > 0)
        memcpy(out + *n, s.p, (size_t)s.n * sizeof(Py_UCS4));
    *n += s.n;
}

/* The command's heredocs and the rest of its text. An opener leaves the
   descriptor close `<&-`, which cuts its stage from the pipe as it did. */
sh_command sh_split_heredocs(sh_ctx *cx, sh_str text)
{
    static const Py_UCS4 marker[] = {'<', '&', '-'}, space[] = {' '};
    const sh_str close = {marker, 3}, blank = {space, 1};
    sh_command command;
    Py_ssize_t next = 0, n = 0, opened_lines = 0;
    Py_UCS4 *rest;
    memset(&command, 0, sizeof(command));
    command.rest = text;
    if (sh_find(text, 0, "<<") < 0)
        return command;
    rest = sh_alloc(cx, text.n, sizeof(Py_UCS4));
    while (next >= 0) {
        sh_str line;
        opener found;
        Py_ssize_t from = 0, written = 0, first = command.heredocs.n;
        Py_UCS4 *context;
        if (next > 0)
            rest[n++] = '\n';
        line = take_line(text, &next);
        if (!next_opener(line, 0, &found)) {
            copy(rest, &n, line);
            continue;
        }
        context = sh_alloc(cx, line.n, sizeof(Py_UCS4));
        do {
            sh_heredoc heredoc;
            memset(&heredoc, 0, sizeof(heredoc));
            copy(rest, &n, sh_cut(line, from, found.start));
            copy(rest, &n, close);
            copy(context, &written, sh_cut(line, from, found.start));
            copy(context, &written, blank);
            from = found.end;
            heredoc.body = take_body(text, &next, &found);
            heredoc.literal = (unsigned char)found.literal;
            heredoc.repeats = 1;
            heredoc.line = opened_lines;
            SH_PUSH(cx, command.heredocs, heredoc);
        } while (next_opener(line, from, &found));
        copy(rest, &n, sh_from(line, from));
        copy(context, &written, sh_from(line, from));
        opened_lines++;
        {
            sh_str whole = {context, written};
            unsigned char kind = context_kind(whole);
            for (; first < command.heredocs.n; first++) {
                command.heredocs.v[first].context = whole;
                command.heredocs.v[first].kind = kind;
            }
        }
    }
    command.rest.p = rest;
    command.rest.n = n;
    return command;
}

/* ---- loops ---------------------------------------------------------------- */

/* No product or sum of counts passes it, so that neither overflows. */
#define MANY ((Py_ssize_t)1 << (sizeof(Py_ssize_t) * 4 + 8))

/* A stdin close at i, as an opener leaves it. */
int sh_heredoc_marker(sh_words tokens, Py_ssize_t i)
{
    sh_str rest;
    return tokens.v[i]->op && sh_fd(tokens.v[i]->text, &rest) <= SH_FD_IN && sh_is(rest, "<&")
           && i + 1 < tokens.n && sh_is(tokens.v[i + 1]->text, "-");
}

/* The number of words the `for` header at i lists, or -1 when only a run
   would tell; *end is past the list. */
static Py_ssize_t for_count(sh_words tokens, Py_ssize_t i, Py_ssize_t *end)
{
    Py_ssize_t j = i + 2;
    int literal = 1;
    *end = j;
    if (j >= tokens.n || tokens.v[j]->op || !sh_is(tokens.v[j]->text, "in"))
        return -1;
    for (j++; j < tokens.n && !tokens.v[j]->op; j++)
        literal &= tokens.v[j]->literal;
    *end = j;
    return literal ? j - i - 3 : -1;
}

/* Set how often each heredoc's body runs: the product of the literal loops
   its marker stands in, and once wherever the count is uncertain. */
void sh_count_repeats(sh_ctx *cx, sh_command *command)
{
    struct {
        Py_ssize_t *v;
        Py_ssize_t n, cap;
    } runs = {NULL, 0, 0}, found = {NULL, 0, 0};  /* runs: products, outermost first */
    sh_words tokens = command->tokens;
    Py_ssize_t i = 0, pending = -1;
    int first = 1;  /* a command may start here */
    while (i < tokens.n) {
        const sh_word *word = tokens.v[i];
        Py_ssize_t around = runs.n > 0 ? runs.v[runs.n - 1] : 1;
        if (word->op) {
            if (sh_heredoc_marker(tokens, i)) {
                SH_PUSH(cx, found, around);
                i += 2;
                first = 0;
                continue;
            }
            first = sh_in(word->text, "; && || | & |&");
            i++;
            continue;
        }
        if (first && sh_is(word->text, "for")) {
            pending = for_count(tokens, i, &i);
            continue;
        }
        if (first && sh_in(word->text, "while until select"))
            pending = -1;
        else if (first && sh_is(word->text, "do")) {
            Py_ssize_t times = pending < 0 ? 1 : pending;
            SH_PUSH(cx, runs, times > 0 && around > MANY / times ? MANY : around * times);
            pending = -1;
        }
        else if (first && sh_is(word->text, "done") && runs.n > 0)
            runs.n--;
        first = sh_in(word->text, "do then else elif { !");
        i++;
    }
    if (found.n == command->heredocs.n)
        for (i = 0; i < found.n; i++)
            command->heredocs.v[i].repeats = found.v[i];
}
