/* Heredocs: their bodies, what the opener's line does with them, and how often loops run them. */
#include "sh.h"

/* ---- openers -------------------------------------------------------------- */

typedef struct {
    Py_ssize_t start, end;  /* in its line */
    sh_str tag;
    int dash;      /* `<<-`: tabs before the terminator are dropped */
    int literal;   /* a tag quoted in part or by a backslash: nothing in the body expands */
} opener;

/* The tag s without its quotes. */
static sh_str unquoted(sh_ctx *cx, sh_str s)
{
    Py_UCS4 *out = sh_alloc(cx, s.n, sizeof(Py_UCS4)), quote = 0;
    Py_ssize_t i, n = 0;
    for (i = 0; i < s.n; i++) {
        if (quote != 0 ? s.p[i] == quote : sh_any(s.p[i], "'\""))
            quote = quote != 0 ? 0 : s.p[i];
        else
            out[n++] = s.p[i];
    }
    s.p = out;
    s.n = n;
    return s;
}

static int opener_at(sh_ctx *cx, sh_str line, Py_ssize_t i, opener *found)
{
    Py_ssize_t from, end;
    int escaped;
    if (!sh_starts(sh_from(line, i), "<<") || (i > 0 && line.p[i - 1] == '<'))
        return 0;
    found->start = i;
    i += 2;
    found->dash = i < line.n && line.p[i] == '-';
    i += found->dash;
    while (i < line.n && Py_UNICODE_ISSPACE(line.p[i]))
        i++;
    escaped = i < line.n && line.p[i] == '\\';
    i += escaped;
    if (i == line.n || sh_digit(line.p[i]) || (escaped && !sh_name_char(line.p[i])))
        return 0;
    found->literal = escaped;
    for (from = i; i < line.n; i = end) {
        int quoted = sh_any(line.p[i], "'\"");
        for (end = i + quoted; end < line.n && sh_name_char(line.p[end]); end++)
            ;
        /* Only a first quoted part may hold more: `'<<A' > o; echo 'c'` only names an opener. */
        if (quoted && i == from)
            end = sh_chr(line, i + 1, line.p[i]);
        if (quoted ? end < 0 || end == line.n || line.p[end] != line.p[i] : end == i)
            break;
        found->literal |= quoted;
        end += quoted;
    }
    /* `<<\s*` stands in a pattern. */
    if (i == from || (escaped && i < line.n && !Py_UNICODE_ISSPACE(line.p[i]) && !sh_any(line.p[i], "|;&<>()")))
        return 0;
    found->tag = sh_cut(line, from, i);
    if (found->literal)
        found->tag = unquoted(cx, found->tag);
    found->end = i;
    return 1;
}

static int next_opener(sh_ctx *cx, sh_str line, Py_ssize_t from, opener *found)
{
    for (; (from = sh_chr(line, from, '<')) >= 0; from++)
        if (opener_at(cx, line, from, found))
            return 1;
    return 0;
}

/* ---- what a line does with its bodies ------------------------------------- */

static int command_start(sh_str s, Py_ssize_t i)
{
    return i == 0 || Py_UNICODE_ISSPACE(s.p[i - 1]) || sh_any(s.p[i - 1], SH_COMMAND_DELIMITERS);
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

/* Past the stdout redirect at i, or -1; a digit is a descriptor only where it starts a word. */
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

/* The next stdout redirect target at or after *from, which moves past it. */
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

/* Past the arithmetic command whose `((` is at i, or -1: closed by no `))`, it is nested subshells. */
static Py_ssize_t past_arithmetic(sh_str s, Py_ssize_t i)
{
    Py_ssize_t depth = 0;
    for (i += 2; i < s.n && depth >= 0 && depth < SH_MAX_DEPTH; i++)
        depth += (s.p[i] == '(') - (s.p[i] == ')');
    return depth < 0 && i < s.n && s.p[i] == ')' ? i + 1 : -1;
}

/* Blank each `>` between `[[` and `]]` or in a `(( … ))` or `$(( … ))`: it compares. */
static void blank_comparisons(Py_UCS4 *line, Py_ssize_t n)
{
    const sh_str s = {line, n};
    Py_ssize_t i = 0, end;
    while ((i = sh_find(s, i, "[[ ")) >= 0 && (end = sh_find(s, i, " ]]")) >= 0)
        for (; i < end; i++)
            if (line[i] == '>')
                line[i] = ' ';
    for (i = 0; (i = sh_find(s, i, "((")) >= 0; i++) {
        end = command_start(s, i) || line[i - 1] == '$' ? past_arithmetic(s, i) : -1;
        for (; i < end; i++)
            if (line[i] == '>')
                line[i] = ' ';
    }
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

/* The body at *next; with out, its continued lines are joined there, as bash does before it looks for the tag. */
static sh_str take_body(sh_str text, Py_ssize_t *next, const opener *opened, Py_UCS4 *out)
{
    sh_str body = {out != NULL ? out : text.p + (*next < 0 ? 0 : *next), 0};
    Py_ssize_t start = 0;
    sh_quotes text_only;
    text_only.opened[0] = SH_NEVER_CLOSED;
    text_only.depth = 1;
    text_only.flat = 0;
    while (*next >= 0) {
        sh_str line = {body.p + start, 0}, probe;
        line.n = out != NULL ? sh_join_line(text, next, &text_only, out + start) : take_line(text, next).n;
        probe = line;
        while (opened->dash && probe.n > 0 && probe.p[0] == '\t')
            probe = sh_from(probe, 1);
        if (sh_same(sh_strip(probe), opened->tag))
            break;
        body.n = start + line.n;
        start = body.n + 1;
        if (out != NULL && *next >= 0)
            out[body.n] = '\n';
    }
    return body;
}

static void copy(Py_UCS4 *out, Py_ssize_t *n, sh_str s)
{
    if (s.n > 0)
        memcpy(out + *n, s.p, (size_t)s.n * sizeof(Py_UCS4));
    *n += s.n;
}

/* An opener leaves `<&-` in the rest, so that its stage still reads nothing from the pipe. */
static sh_command split_heredocs(sh_ctx *cx, sh_str text, sh_quotes *quotes)
{
    static const Py_UCS4 marker[] = {'<', '&', '-'}, space[] = {' '};
    const sh_str close = {marker, 3}, blank = {space, 1};
    sh_command command;
    Py_ssize_t next = 0, n = 0, opened_lines = 0;
    Py_UCS4 *joined, *rest;  /* joined: each joined line, where the text has it */
    int continued;
    memset(&command, 0, sizeof(command));
    command.text = text;
    quotes->depth = 0;
    continued = sh_find(text, 0, "\\\n") >= 0;
    joined = sh_alloc(cx, text.n, sizeof(Py_UCS4));
    rest = sh_alloc(cx, text.n, sizeof(Py_UCS4));
    while (next >= 0) {
        sh_str line;
        opener found;
        Py_ssize_t from = 0, written = 0, first = command.heredocs.n;
        Py_UCS4 *context;
        if (next > 0)
            rest[n++] = '\n';
        if (continued) {
            line.p = joined + next;
            line.n = sh_join_line(text, &next, quotes, joined + next);
        }
        else
            line = take_line(text, &next);
        if (!next_opener(cx, line, 0, &found)) {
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
            heredoc.body = take_body(text, &next, &found,
                                     continued && !found.literal && next >= 0 ? joined + next : NULL);
            heredoc.literal = (unsigned char)found.literal;
            heredoc.repeats = 1;
            heredoc.line = opened_lines;
            SH_PUSH(cx, command.heredocs, heredoc);
        } while (next_opener(cx, line, from, &found));
        copy(rest, &n, sh_from(line, from));
        copy(context, &written, sh_from(line, from));
        blank_comparisons(context, written);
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

/* The text split, a second time where quotes read as nested leave something open. */
sh_command sh_split_heredocs(sh_ctx *cx, sh_str text)
{
    sh_command command;
    sh_quotes quotes;
    if (sh_find(text, 0, "<<") < 0) {
        memset(&command, 0, sizeof(command));
        command.text = text;
        command.rest = sh_joined(cx, text);
        return command;
    }
    quotes.flat = 0;
    command = split_heredocs(cx, text, &quotes);
    if (quotes.depth > 0) {
        quotes.flat = 1;
        command = split_heredocs(cx, text, &quotes);
    }
    return command;
}

/* ---- loops ---------------------------------------------------------------- */

/* No product or sum of counts passes it, so that neither overflows; those of the Python this replaced grew on. */
#define MANY ((Py_ssize_t)1 << (sizeof(Py_ssize_t) * 4 + 8))

/* A stdin close at i, as an opener leaves it. */
int sh_heredoc_marker(sh_words tokens, Py_ssize_t i)
{
    sh_str rest;
    return tokens.v[i]->op && sh_fd(tokens.v[i]->text, &rest) <= SH_FD_IN && sh_is(rest, "<&")
           && i + 1 < tokens.n && sh_is(tokens.v[i + 1]->text, "-");
}

/* How many words the `for` at i lists, -1 when only a run would tell; *end is past them. */
Py_ssize_t sh_for_count(sh_words tokens, Py_ssize_t i, Py_ssize_t *end)
{
    Py_ssize_t j = i + 2;
    int literal = 1;
    *end = i + 1 < tokens.n && tokens.v[i + 1]->op ? i + 1 : j;  /* `for ((` */
    if (j >= tokens.n || tokens.v[j]->op || !sh_is(tokens.v[j]->text, "in"))
        return -1;
    for (j++; j < tokens.n && !tokens.v[j]->op; j++)
        literal &= tokens.v[j]->literal;
    *end = j;
    return literal ? j - i - 3 : -1;
}

/* The command at i starts a list right in the body or list it stands in: it runs whenever that does. */
static int starts_list(sh_words tokens, Py_ssize_t i)
{
    if (i > 0 && !sh_operator(tokens.v[i - 1], ";"))
        return sh_bare(tokens, i - 1, "do") || sh_bare(tokens, i - 1, "{");
    for (i--; i >= 0 && sh_operator(tokens.v[i], ";"); i--)
        ;
    return i < 0 || !sh_operator(tokens.v[i], "&& || | |&");
}

/* How many loops the last command of the body that ends at i leaves: an `exit` all, a `break N` its one digit. */
static Py_ssize_t loops_left(sh_words tokens, Py_ssize_t i)
{
    sh_str count = {NULL, 0};
    for (i--; i > 0 && sh_operator(tokens.v[i], ";"); i--)
        ;
    if (i > 0 && !tokens.v[i]->op && (sh_bare(tokens, i - 1, "exit") || sh_bare(tokens, i - 1, "break")))
        count = tokens.v[i--]->text;
    if (!starts_list(tokens, i))
        return 0;
    if (sh_bare(tokens, i, "exit"))
        return PY_SSIZE_T_MAX;
    if (!sh_bare(tokens, i, "break"))
        return 0;
    if (count.n == 0)
        return 1;
    return count.n == 1 && sh_digit(count.p[0]) ? (Py_ssize_t)(count.p[0] - '0') : 0;
}

/* The compound that ends at i is a stage of a pipeline or a background job, so it runs in a shell of its own. */
static int in_own_shell(sh_words tokens, Py_ssize_t i)
{
    for (i++; i < tokens.n && sh_redirecting(tokens.v[i]); i += 2)
        ;
    return i < tokens.n && sh_operator(tokens.v[i], "| |& &");
}

enum { LOOP, GROUP };  /* a loop's body, or a `{ … }` of no loop */

typedef struct {
    Py_ssize_t outer, times;
    int kind;
    int continues;     /* it may start a pass before it reaches its end */
    int sure;          /* it runs whenever the body around it does, in the same shell */
    Py_ssize_t depth;  /* what stands open around it: `(`, `case` and `if` */
    Py_ssize_t left;   /* how many loops a command in it is sure to end, from this one on */
} entered;

/* The loop or group whose body ends at i; what it is sure to end runs once. */
static void leave(sh_words tokens, Py_ssize_t i, entered *loops, Py_ssize_t loop)
{
    entered *closed = &loops[loop];
    Py_ssize_t left = closed->kind == GROUP ? 0 : loops_left(tokens, i);
    if (left < closed->left)
        left = closed->left;
    if (closed->kind != GROUP && left > 0) {
        if (closed->continues || closed->times == 0)
            return;
        closed->times = 1;
        left--;
    }
    if (left > loops[closed->outer].left && closed->sure && !in_own_shell(tokens, i))
        loops[closed->outer].left = left;
}

/* The product of the literal loops around each marker, 0 in a default Bash skips; an uncertain count stays one. */
void sh_count_repeats(sh_ctx *cx, sh_command *command)
{
    enum { SUBSHELL, EXPANSION, CASE, IF };
    enum { NO_HEADER = -2 };  /* pending: the word count of the `for` before, or -1 when only a run would tell */
    entered next = {0, 1, GROUP, 0, 0, 0, 0};
    struct {
        entered *v;  /* an outer one before those in it, the first around the whole command */
        Py_ssize_t n, cap;
    } loops = {NULL, 0, 0};
    /* found: each marker's loop; opened: each open `(`, `case` and `if`; body: where a named body may start */
    struct {
        Py_ssize_t *v;
        Py_ssize_t n, cap;
    } found = {NULL, 0, 0}, opened = {NULL, 0, 0};
    sh_words tokens = command->tokens;
    Py_ssize_t i = 0, pending = NO_HEADER, header = 0, body = -1, loop = 0;
    int first = 1;  /* a command or a reserved word may start here */
    int defaults = 0;
    if (command->heredocs.n == 0)
        return;
    SH_PUSH(cx, loops, next);
    while (i < tokens.n) {
        const sh_word *word = tokens.v[i];
        first |= i == body;
        if (first && (sh_bare(tokens, i, "do") || sh_operator(word, "{"))) {
            next.outer = loop;
            next.kind = word->op && pending == NO_HEADER ? GROUP : LOOP;
            next.times = pending < 0 ? 1 : pending;
            next.depth = opened.n;
            /* The body of a `while` or `until`, which has no header here, may not run. */
            next.sure = (word->op || pending != NO_HEADER) && opened.n == loops.v[loop].depth
                        && starts_list(tokens, next.kind == GROUP ? i : header);
            loop = loops.n;
            SH_PUSH(cx, loops, next);
            pending = NO_HEADER;
        }
        else if (first && sh_operator(word, "}")) {
            leave(tokens, i, loops.v, loop);
            loop = loops.v[loop].outer;
        }
        if (word->op) {
            int behind = 0;
            if (sh_heredoc_marker(tokens, i)) {
                SH_PUSH(cx, found, loop);
                i += 2;
                first = 0;
                continue;
            }
            if (sh_is(word->text, "(")) {
                sh_str before = i > 0 ? tokens.v[i - 1]->expansion : word->text;
                SH_PUSH(cx, opened, before.n > 0 && sh_any(before.p[before.n - 1], "$<>") ? EXPANSION : SUBSHELL);
            }
            else if (sh_is(word->text, ")")) {
                Py_ssize_t closed = opened.n > 0 ? opened.v[opened.n - 1] : CASE;
                opened.n -= closed != CASE;  /* a pattern's closes nothing */
                behind = closed != EXPANSION;
            }
            first = behind || sh_in(word->text, SH_STAGE_OPERATORS " & |& (") || (first && sh_in(word->text, "{ }"));
            i++;
            continue;
        }
        defaults |= word->opened > 0;
        if (!first) {
            first = sh_is(word->text, "]]");
            i++;
            continue;
        }
        if (sh_is(word->text, "for")) {
            header = i;
            pending = sh_for_count(tokens, i, &i);
            continue;
        }
        if (sh_in(word->text, "while until select"))
            pending = NO_HEADER;
        else if (sh_is(word->text, "done")) {
            leave(tokens, i, loops.v, loop);
            loop = loops.v[loop].outer;
        }
        else if (sh_is(word->text, "continue")) {
            Py_ssize_t around = loop;
            while (around > 0 && loops.v[around].kind == GROUP)
                around = loops.v[around].outer;
            loops.v[around].continues = 1;
        }
        else if (sh_in(word->text, "function coproc"))
            body = i + 2;
        else if (sh_in(word->text, "case if"))
            SH_PUSH(cx, opened, sh_is(word->text, "if") ? IF : CASE);
        else if (opened.n > 0 && sh_in(word->text, "esac fi"))
            opened.n -= opened.v[opened.n - 1] == (sh_is(word->text, "fi") ? IF : CASE);
        first = sh_in(word->text, "do then else elif ! if while until time coproc ]] fi done esac");
        i = sh_past_lead(tokens, i);
    }
    if (found.n != command->heredocs.n)
        return;
    for (i = 1; i < loops.n; i++) {
        Py_ssize_t around = loops.v[loops.v[i].outer].times, times = loops.v[i].times;
        loops.v[i].times = times > 0 && around > MANY / times ? MANY : around * times;
    }
    for (i = 0; i < found.n; i++)
        command->heredocs.v[i].repeats = loops.v[found.v[i]].times;
    if (defaults) {
        /* The scan follows the names, and takes the heredocs of a default they rule out to run no time. */
        sh_targets unread;
        memset(&unread, 0, sizeof(unread));
        sh_scan_targets(cx, command, sh_cut(command->rest, 0, 0), &unread);
    }
}

/* The command split and tokenized, as its churn and its scan take it. */
sh_command sh_read_command(sh_ctx *cx, sh_str text)
{
    sh_command command = sh_split_heredocs(cx, text);
    command.tokens = sh_tokens(cx, command.rest, 0);
    return command;
}
