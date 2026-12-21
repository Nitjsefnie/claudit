/* File effects of a pipeline's literal output, a payload being only its line count. */
#include "sh.h"

#define UNKNOWN ((Py_ssize_t)-1)

/* What a stage hands on; sink: it writes a file by itself, deleting removed lines. */
typedef struct {
    Py_ssize_t payload;
    int sink;
    Py_ssize_t removed;
} effect;

/* ---- payload lines -------------------------------------------------------- */

/* Text seen one character at a time. */
typedef struct {
    Py_ssize_t newlines;
    Py_UCS4 last;  /* 0 before the first */
} meter;

static void feed(meter *m, Py_UCS4 c)
{
    m->newlines += c == '\n';
    m->last = c;
}

/* As git counts: "a\nb\n" and "a\nb" are two lines, "" none. */
static Py_ssize_t lines(const meter *m)
{
    return m->newlines + (m->last != 0 && m->last != '\n');
}

static int all_literal(sh_words args)
{
    Py_ssize_t i;
    for (i = 0; i < args.n; i++)
        if (!args.v[i]->literal)
            return 0;
    return 1;
}

static Py_ssize_t total_chars(sh_words args)
{
    Py_ssize_t i, total = 0;
    for (i = 0; i < args.n; i++)
        total += args.v[i]->text.n;
    return total;
}

/* The character a printf backslash escape writes, or 0 for another one. */
static Py_UCS4 escaped(Py_UCS4 code)
{
    static const char codes[] = "ntrabfv\\", chars[] = "\n\t\r\a\b\f\v\\";
    return sh_any(code, codes) ? (Py_UCS4)chars[strchr(codes, (int)code) - codes] : 0;
}

/* ---- echo and printf ------------------------------------------------------ */

static int echo_options(sh_str word)
{
    Py_ssize_t i;
    for (i = 1; i < word.n && sh_any(word.p[i], "neE"); i++)
        ;
    return word.n > 1 && word.p[0] == '-' && i == word.n;
}

static Py_ssize_t echo_lines(sh_words args)
{
    meter m = {0, 0};
    int newline = 1, escapes = 0;
    Py_ssize_t i = 0, k;
    for (; i < args.n && echo_options(args.v[i]->text); i++)
        for (k = 1; k < args.v[i]->text.n; k++) {
            if (args.v[i]->text.p[k] == 'n')
                newline = 0;
            else
                escapes = args.v[i]->text.p[k] == 'e';
        }
    args = sh_tail(args, i);
    if (!all_literal(args) || total_chars(args) + args.n - 1 > SH_MAX_LITERAL_CHARS)
        return UNKNOWN;
    for (i = 0; i < args.n; i++) {
        sh_str word = args.v[i]->text;
        if (i > 0)
            feed(&m, ' ');
        for (k = 0; k < word.n; k++) {
            Py_UCS4 c = word.p[k];
            if (escapes && c == '\\') {
                if (k + 1 < word.n && word.p[k + 1] == 'c')
                    return lines(&m);
                /* `\\c` stops too, leaving half an escape before the stop. */
                if (k + 1 == word.n || (c = escaped(word.p[k + 1])) == 0
                    || (c == '\\' && k + 2 < word.n && word.p[k + 2] == 'c'))
                    return UNKNOWN;
                k++;
            }
            feed(&m, c);
        }
    }
    if (newline)
        feed(&m, '\n');
    return lines(&m);
}

/* The characters a format writes itself and its `%s` slots; 0 for any other directive. */
static int printf_shape(sh_str format, Py_ssize_t *own, Py_ssize_t *slots)
{
    Py_ssize_t i;
    *own = *slots = 0;
    for (i = 0; i < format.n; i++) {
        Py_UCS4 c = format.p[i];
        if (c == '\\' || c == '%') {
            if (++i == format.n)
                return 0;
            if (c == '%' && format.p[i] == 's') {
                ++*slots;
                continue;
            }
            if (c == '%' ? format.p[i] != '%' : escaped(format.p[i]) == 0)
                return 0;
        }
        ++*own;
    }
    return 1;
}

static Py_ssize_t printf_lines(sh_words args)
{
    meter m = {0, 0};
    Py_ssize_t own, slots, rounds = 1, used = 0, i, k;
    sh_str format;
    if (args.n > 0 && sh_is(args.v[0]->text, "--"))
        args = sh_tail(args, 1);
    if (args.n == 0 || !all_literal(args) || sh_starts(args.v[0]->text, "-")
        || total_chars(args) > SH_MAX_LITERAL_CHARS)
        return UNKNOWN;
    format = args.v[0]->text;
    args = sh_tail(args, 1);
    if (!printf_shape(format, &own, &slots))
        return UNKNOWN;
    if (slots > 0 && args.n > slots)
        rounds = (args.n + slots - 1) / slots;
    if (rounds * own + total_chars(args) > SH_MAX_LITERAL_CHARS)
        return UNKNOWN;
    while (rounds-- > 0) {
        for (i = 0; i < format.n; i++) {
            Py_UCS4 c = format.p[i];
            if (c == '%' && format.p[++i] == 's') {
                if (used < args.n) {
                    sh_str value = args.v[used++]->text;
                    for (k = 0; k < value.n; k++)
                        feed(&m, value.p[k]);
                }
                continue;
            }
            feed(&m, c == '\\' ? escaped(format.p[++i]) : c);
        }
    }
    return lines(&m);
}

/* ---- sed ------------------------------------------------------------------ */

static const sh_modes sed_modes = {
    "nErusz", "--quiet --silent --regexp-extended --posix --unbuffered", "-e -f --expression --file",
    "-i --in-place"};

/* Past the ASCII digits at i. */
static Py_ssize_t past_digits(sh_str s, Py_ssize_t i)
{
    while (i < s.n && sh_digit(s.p[i]))
        i++;
    return i;
}

/* The lines an `a` command with literal text appends. */
static Py_ssize_t append_lines(sh_str script)
{
    Py_ssize_t i = past_digits(script, 0), n = 1;
    if (i == script.n || script.p[i++] != 'a' || i == script.n)
        return UNKNOWN;
    if (sh_starts(sh_from(script, i), "\\\n"))
        i += 2;
    else {
        if (!sh_any(script.p[i], " \t"))
            return UNKNOWN;
        while (i < script.n && sh_any(script.p[i], " \t"))
            i++;
    }
    for (script = sh_from(script, i), i = 0; i < script.n; i++) {
        Py_UCS4 c = script.p[i], next = i + 1 < script.n ? script.p[i + 1] : 0;
        /* A second program or an escape sed may read otherwise. */
        if (c == ';' || (c == '\n' && (i == 0 || script.p[i - 1] != '\\'))
            || (c == '\\' && next != 'n' && next != '\n' && next != '\\'))
            return UNKNOWN;
    }
    for (i = 0; i < script.n; i++) {
        n += script.p[i] == '\n';
        if (script.p[i] == '\\')
            n += script.p[++i] != '\\';
    }
    return n;
}

/* *at moves past the closing delimiter, or to -1 without one. */
static Py_ssize_t field_lines(sh_str script, Py_ssize_t *at, Py_UCS4 delimiter, int replacement, int *empty)
{
    meter m = {0, 0};
    int unknown = 0;
    Py_ssize_t i = *at;
    while (i < script.n) {
        Py_UCS4 c = script.p[i++];
        if (c == delimiter) {
            *at = i;
            *empty = m.last == 0;
            return unknown ? UNKNOWN : lines(&m);
        }
        if (c == '\\' && i < script.n) {
            c = script.p[i++];
            if (c == 'n')
                c = '\n';
            else if (c != '\n' && c != delimiter && !sh_any(c, replacement ? "\\&" : "\\.*[^$"))
                unknown = 1;
        }
        else if (sh_any(c, replacement ? "&" : ".*[^$+?(){}|"))
            unknown = 1;
        feed(&m, c);
    }
    *at = -1;
    return UNKNOWN;
}

/* One old/new pair: how often it matches is not in the text. */
static int substitution(sh_str script, effect *out)
{
    Py_ssize_t i = 2, removed, added;
    Py_UCS4 delimiter;
    int empty;
    if (script.n < 4 || script.p[0] != 's')
        return 0;
    delimiter = script.p[1];
    if (Py_UNICODE_ISALNUM(delimiter) || sh_any(delimiter, "\\\n"))
        return 0;
    removed = field_lines(script, &i, delimiter, 0, &empty);
    if (i < 0 || (empty && removed != UNKNOWN))
        return 0;
    added = field_lines(script, &i, delimiter, 1, &empty);
    if (i < 0 || added == UNKNOWN)
        return 0;
    if (i < script.n && script.p[i] >= '1' && script.p[i] <= '9')
        i = past_digits(script, i);
    i += i < script.n && script.p[i] == 'g';
    if (i != script.n || (removed == UNKNOWN && !empty))
        return 0;
    out->payload = added;
    out->removed = removed == UNKNOWN ? 0 : removed;
    return 1;
}

/* `d`, for every line, one line or a range. */
static int deletes_lines(sh_str script)
{
    Py_ssize_t i = past_digits(script, 0), from;
    if (i > 0 && i < script.n && script.p[i] == ',') {
        from = i + 1;
        i = past_digits(script, from);
        if (i == from)
            return 0;
    }
    return i + 1 == script.n && script.p[i] == 'd';
}

/* The programs and files of a sed command, none with an unknown option. */
sh_sed sh_sed_parts(sh_ctx *cx, sh_words args)
{
    sh_sed sed;
    sh_args parsed;
    memset(&sed, 0, sizeof(sed));
    if (!sh_options(cx, args, &sed_modes, &parsed))
        return sed;
    sed.files = parsed.operands;
    sed.scripts = sh_values(cx, &parsed, "-e --expression");
    sed.external = sh_given(&parsed, "-f --file");
    sed.in_place = sh_given(&parsed, "-i --in-place");
    if (sed.scripts.n == 0 && sed.files.n > 0 && !sed.external) {
        sed.scripts = sh_slice(sed.files, 0, 1);
        sed.files = sh_tail(sed.files, 1);
    }
    return sed;
}

static effect sed_effect(sh_ctx *cx, sh_words args)
{
    effect out = {UNKNOWN, 0, 0};
    sh_sed sed = sh_sed_parts(cx, args);
    Py_ssize_t i;
    for (i = 0; sed.in_place && i < sed.files.n; i++)
        out.sink |= sh_file_sink(sed.files.v[i]);
    if (sed.scripts.n != 1 || !sed.scripts.v[0]->literal || sed.external)
        return out;
    if (out.sink) {
        if (substitution(sed.scripts.v[0]->text, &out))
            return out;
        if (deletes_lines(sed.scripts.v[0]->text)) {
            out.payload = 0;
            return out;
        }
    }
    out.payload = append_lines(sed.scripts.v[0]->text);
    return out;
}

/* ---- copies --------------------------------------------------------------- */

#define COPY_FLAGS "abcfHilLnprRsTuvDZ"
#define COPY_LONGS "--no-target-directory --force --verbose --no-clobber --interactive --strip --compare"
#define COPY_VALUES "-t --target-directory -S --suffix --no-preserve"
#define COPY_OPTIONAL "--backup --update --preserve --reflink --sparse"
static const sh_modes copy_modes = {COPY_FLAGS, COPY_LONGS, COPY_VALUES, COPY_OPTIONAL};
static const sh_modes install_modes = {
    COPY_FLAGS "d", COPY_LONGS " --directory",
    COPY_VALUES " -o --owner -g --group -m --mode --strip-program", COPY_OPTIONAL};

/* What a cp, mv or install names; 0 when it copies nothing that can be told. */
int sh_copy_parts(sh_ctx *cx, sh_words args, int install, sh_copy *out)
{
    sh_args parsed;
    sh_words targets;
    if (!sh_options(cx, args, install ? &install_modes : &copy_modes, &parsed)
        || (install && sh_given(&parsed, "-d --directory")))
        return 0;
    out->sources = parsed.operands;
    out->file = sh_given(&parsed, "-T --no-target-directory");
    targets = sh_values(cx, &parsed, "-t");
    if (targets.n == 0)
        targets = sh_values(cx, &parsed, "--target-directory");
    out->directory = targets.n > 0;
    if (targets.n == 0) {
        if (out->sources.n < 2)
            return 0;
        targets = out->sources;
        out->sources = sh_slice(targets, 0, targets.n - 1);
    }
    out->target = targets.v[targets.n - 1];
    return out->sources.n > 0;
}

/* Only a copy of /dev/null has a known size. */
static effect copy_effect(sh_ctx *cx, sh_words args, int install)
{
    effect out = {UNKNOWN, 0, 0};
    sh_copy copy;
    Py_ssize_t i;
    if (!sh_copy_parts(cx, args, install, &copy))
        return out;
    out.sink = sh_file_sink(copy.target);
    for (i = 0; i < copy.sources.n && sh_is(copy.sources.v[i]->text, "/dev/null"); i++)
        ;
    if (i == copy.sources.n)
        out.payload = 0;
    return out;
}

/* ---- stages --------------------------------------------------------------- */

/* The quoted `EXIT=$?`: its value changes the bytes, never the line count. */
static int exit_marker(sh_words args)
{
    return args.n == 2 && !args.v[1]->unquoted
           && (sh_is(args.v[1]->expansion, "EXIT=$?") || sh_is(args.v[1]->expansion, "exit=$?"));
}

/* The effect of the command words, with incoming on its stdin. */
static effect stage_effect(sh_ctx *cx, sh_words words, Py_ssize_t incoming)
{
    static const sh_modes tee_modes = {"aip", "--append --ignore-interrupts", "", "--output-error"};
    sh_str name = sh_basename(words.v[0]->text);
    sh_words args = sh_tail(words, 1);
    effect out = {UNKNOWN, 0, 0};
    sh_args parsed;
    Py_ssize_t i;
    if (sh_is(name, "echo"))
        out.payload = exit_marker(words) ? 1 : echo_lines(args);
    else if (sh_is(name, "printf"))
        out.payload = printf_lines(args);
    else if (sh_is(name, "sed"))
        return sed_effect(cx, args);
    else if (sh_in(name, "cp install mv"))
        return copy_effect(cx, args, sh_is(name, "install"));
    else if (sh_in(name, ": true false"))
        out.payload = 0;
    else if (sh_is(name, "cat")) {
        for (i = 0; i < args.n && sh_is(args.v[i]->text, "/dev/null"); i++)
            ;
        if (i == args.n)
            out.payload = i == 0 ? incoming : 0;
    }
    else if (sh_is(name, "tee")) {
        out.payload = incoming;
        if (sh_options(cx, args, &tee_modes, &parsed))
            for (i = 0; i < parsed.operands.n; i++)
                out.sink |= sh_file_sink(parsed.operands.v[i]);
    }
    else if (!sh_in(name, "ln touch"))
        out.sink = sh_write_targets(cx, name, args).n > 0;
    return out;
}

/* Where a stage's output goes, by its redirects. */
enum { SINK_NONE = -1, SINK_DISCARD = 0, SINK_FILE = 1 };

typedef struct {
    sh_words args;       /* the words that are no redirect */
    int sink;            /* stdout */
    int stdin_replaced;
} redirects;

static redirects read_redirects(sh_ctx *cx, sh_words words)
{
    redirects out = {{NULL, 0, 0}, SINK_NONE, 0};
    Py_ssize_t i;
    for (i = 0; i < words.n; i++) {
        const sh_word *word = words.v[i], *target;
        sh_str kind;
        int fd = word->op ? sh_fd(word->text, &kind) : SH_FD_NONE;
        if (!word->op || !sh_in(kind, "> >> <<< < >& <& >| &> &>>")) {
            SH_PUSH(cx, out.args, words.v[i]);
            continue;
        }
        if (i + 1 == words.n) {
            out.args.n = 0;
            out.sink = SINK_DISCARD;
            return out;
        }
        target = words.v[++i];
        if (kind.p[0] == '<')
            out.stdin_replaced |= fd == SH_FD_NONE || fd == SH_FD_IN;
        else if (fd == SH_FD_NONE || fd == SH_FD_OUT)
            /* `>& file` opens the file; against a digit or `-` it duplicates. */
            out.sink = !(sh_is(kind, ">&") && sh_descriptor(target->text)) && sh_file_sink(target);
    }
    return out;
}

/* stdin is closed or reads /dev/null. */
static int stdin_empty(sh_words words)
{
    Py_ssize_t i;
    sh_str kind;
    for (i = 0; i + 1 < words.n; i++)
        if (words.v[i]->op && sh_fd(words.v[i]->text, &kind) <= SH_FD_IN && sh_in(kind, "< <&")
            && sh_in(words.v[i + 1]->text, "- /dev/null"))
            return 1;
    return 0;
}

/* A descriptor above 1 opens a file. */
static int opens_other_file(sh_words words)
{
    Py_ssize_t i;
    sh_str kind;
    for (i = 0; i + 1 < words.n; i++)
        if (words.v[i]->op && sh_fd(words.v[i]->text, &kind) == SH_FD_OTHER && sh_in(kind, ">> > >|")
            && sh_file_sink(words.v[i + 1]))
            return 1;
    return 0;
}

static void book(sh_churn *churn, Py_ssize_t payload, Py_ssize_t removed)
{
    if (payload == UNKNOWN)
        churn->unknown = 1;
    else
        churn->added += payload;
    churn->deleted += removed;
}

/* A payload counts once, at the first file it reaches; inherited is the enclosing group's stdout. */
static void count_pipelines(sh_ctx *cx, sh_words tokens, int inherited, sh_churn *churn)
{
    Py_ssize_t i, start = 0, pending = UNKNOWN;
    for (i = 0; i <= tokens.n; i++) {
        int ends = i == tokens.n || (tokens.v[i]->op && sh_in(tokens.v[i]->text, SH_LIST_OPERATORS));
        sh_words words;
        redirects stage;
        effect out;
        if (!ends && !(tokens.v[i]->op && sh_is(tokens.v[i]->text, "|")))
            continue;
        words = sh_slice(tokens, start, i);
        stage = read_redirects(cx, words);
        start = i + 1;
        if (stage.args.n == 0) {
            pending = UNKNOWN;
            continue;
        }
        if (stage.stdin_replaced)
            pending = stdin_empty(words) ? 0 : UNKNOWN;
        out = stage_effect(cx, stage.args, pending);
        pending = out.payload;
        if (!sh_in(sh_basename(stage.args.v[0]->text), "echo printf : true false") && opens_other_file(words))
            churn->unknown = 1;
        if (out.sink || stage.sink == SINK_FILE
            || (stage.sink == SINK_NONE && ends && inherited == SINK_FILE)) {
            book(churn, pending, out.removed);
            pending = 0;
        }
        if (ends)
            pending = UNKNOWN;
        else if (stage.sink != SINK_NONE)
            pending = 0;
    }
}

/* One flat brace group is read; any other nesting counts nothing. */
void sh_count_effects(sh_ctx *cx, sh_words tokens, sh_churn *churn)
{
    Py_ssize_t i, open = -1, close = -1, boundary;
    redirects group;
    for (i = 0; i < tokens.n; i++) {
        if (!tokens.v[i]->op)
            continue;
        if (sh_in(tokens.v[i]->text, "( ) << |& &"))
            return;
        if (sh_is(tokens.v[i]->text, "{")) {
            if (open >= 0)
                return;
            open = i;
        }
        else if (sh_is(tokens.v[i]->text, "}")) {
            if (open < 0 || close >= 0)
                return;
            close = i;
        }
    }
    if (open < 0) {
        if (tokens.n > 0)
            count_pipelines(cx, tokens, SINK_NONE, churn);
        return;
    }
    if (close < 0 || (open > 0 && !sh_in(tokens.v[open - 1]->text, SH_LIST_OPERATORS)))
        return;
    for (boundary = close + 1; boundary < tokens.n; boundary++)
        if (tokens.v[boundary]->op && sh_in(tokens.v[boundary]->text, SH_STAGE_OPERATORS))
            break;
    group = read_redirects(cx, sh_slice(tokens, close + 1, boundary));
    if (group.args.n > 0)
        return;
    /* What a group feeds into a pipe is not followed. */
    if (boundary == tokens.n || !sh_is(tokens.v[boundary]->text, "|")) {
        count_pipelines(cx, sh_slice(tokens, 0, open), SINK_NONE, churn);
        count_pipelines(cx, sh_slice(tokens, open + 1, close), group.sink, churn);
    }
    count_pipelines(cx, sh_tail(tokens, boundary + 1), SINK_NONE, churn);
}
