/* Command segments, the captures and redirects in them, the names they set, and what a list leaves. */
#include "sh.h"

/* ---- reserved words -------------------------------------------------------- */

static const struct {
    unsigned char length;
    char text[8];
} keywords[] = {
    {0, ""}, {2, "if"}, {5, "while"}, {5, "until"}, {4, "then"}, {2, "do"}, {1, "!"}, {1, "{"}, {4, "time"},
    {4, "elif"}, {4, "else"}, {2, SH_ARM_TEXT}, {2, SH_FALL_TEXT}, {2, "fi"}, {4, "done"}, {1, "}"},
    {7, SH_ESAC_TEXT}, {3, "for"}, {6, "select"}, {7, SH_CASE_TEXT}};

/* The keyword the text spells, or 0. */
int sh_keyword_of(sh_str text)
{
    int k;
    for (k = 1; k <= SH_CASE; k++)
        if (text.n == keywords[k].length && text.p[0] == (unsigned char)keywords[k].text[0]
            && sh_starts(text, keywords[k].text))
            return k;
    return SH_NO_KEYWORD;
}

/* The word at k is text, unquoted. */
int sh_bare(sh_words words, Py_ssize_t k, const char *text)
{
    return k < words.n && !words.v[k]->quoted && sh_is(words.v[k]->text, text);
}

/* The keyword the word at k spells unquoted, or 0. */
int sh_reserved(sh_words words, Py_ssize_t k)
{
    return k < words.n && !words.v[k]->quoted ? sh_keyword_of(words.v[k]->text) : SH_NO_KEYWORD;
}

/* The same, where braces and the marks of a `case` must be operators and no other word may be one. */
int sh_keyword(sh_words words, Py_ssize_t k)
{
    static const unsigned long signs = SH_BIT(SH_GROUP) | SH_BIT(SH_GROUP_END) | SH_BIT(SH_CASE) | SH_BIT(SH_ARM)
                                       | SH_BIT(SH_FALL) | SH_BIT(SH_ESAC);
    int keyword = sh_reserved(words, k);
    return keyword && words.v[k]->op == ((signs & SH_BIT(keyword)) != 0) ? keyword : SH_NO_KEYWORD;
}

/* Past a reserved word and the options of `time`. */
Py_ssize_t sh_past_lead(sh_words words, Py_ssize_t k)
{
    int timed = sh_is(words.v[k]->text, "time");
    for (k++; timed && k < words.n && sh_in(words.v[k]->text, "-p --"); k++)
        ;
    return k;
}

int sh_declares(sh_str text)
{
    return sh_in(text, "export readonly local declare typeset");
}

int sh_operator(const sh_word *word, const char *list)
{
    return word->op && sh_in(word->text, list);
}

/* ---- splitting ------------------------------------------------------------- */

static int ending(const sh_word *word)
{
    if (!word->op)
        return SH_FIRST;
    if (sh_is(word->text, ";"))
        return SH_END;
    if (sh_is(word->text, "&&"))
        return SH_AND;
    if (sh_is(word->text, "||"))
        return SH_OR;
    if (sh_is(word->text, "&"))
        return SH_BACKGROUND;
    return sh_in(word->text, "| |&") ? SH_PIPE : SH_FIRST;
}

static void nest(const sh_word *word, Py_ssize_t *depth)
{
    if (word->op && sh_is(word->text, "("))
        ++*depth;
    else if (word->op && sh_is(word->text, ")") && *depth > 0)
        --*depth;
}

/* The `(` at i is that of a `$(`. */
static int substitutes(sh_words tokens, Py_ssize_t i)
{
    sh_str before;
    if (i == 0 || !sh_operator(tokens.v[i], "("))
        return 0;
    before = tokens.v[i - 1]->expansion;
    return before.n > 0 && before.p[before.n - 1] == '$';
}

/* Make all of a `${ … }` whose quotes close early one word, its operators text; a `$( … )` in it still runs. */
void sh_join_defaults(sh_words tokens)
{
    Py_ssize_t i, k, open = 0, first = 0;  /* how many `${` are open, and the word that opened them */
    for (i = 0; i < tokens.n; i++) {
        Py_ssize_t before = open, closed = tokens.v[i]->closed;
        if (before == 0)
            first = i;
        open = tokens.v[i]->opened + (before > closed ? before - closed : 0);
        for (k = first + 1; before > 0 && open == 0 && k <= i; k++) {
            if (!substitutes(tokens, k)) {
                tokens.v[k]->op = 0;
                tokens.v[k]->joined = 1;
            }
            else if ((k = sh_matching_paren(sh_slice(tokens, 0, i), k)) < 0)
                break;
        }
    }
}

/* Make each operator of a `[[ … ]]` an ordinary word: its `>` compares, but one in a `$( … )` inside still opens. */
void sh_plain_tests(sh_words tokens)
{
    struct {
        Py_ssize_t groups, command;  /* the open `(` of the test, and those from a `$(` in it on */
    } tests[SH_MAX_DEPTH];
    Py_ssize_t i = 0;
    int n = 0, lead = 1;  /* lead: a reserved word may stand here */
    while (i < tokens.n) {
        sh_word *word = tokens.v[i];
        if (n > 0 && tests[n - 1].command == 0) {
            lead = 1;
            if (sh_bare(tokens, i, "]]"))
                n--;
            else if (sh_operator(word, "(")) {
                if (substitutes(tokens, i))
                    tests[n - 1].command = 1;
                else
                    tests[n - 1].groups++;
            }
            else if (sh_operator(word, ")"))
                n -= tests[n - 1].groups-- == 0;  /* it closes what the test stands in */
            else if (ending(word) != SH_FIRST || sh_operator(word, "< >"))
                word->op = 0;
        }
        else if (lead && (SH_LEADS & SH_BIT(sh_reserved(tokens, i)))) {
            i = sh_past_lead(tokens, i);
            continue;
        }
        else if (word->op) {
            if (n > 0)
                tests[n - 1].command += sh_is(word->text, "(") - sh_is(word->text, ")");
            lead = !sh_redirecting(word);
        }
        else {
            if (lead && n < SH_MAX_DEPTH && sh_bare(tokens, i, "[[")) {
                tests[n].groups = tests[n].command = 0;
                n++;
            }
            lead = 0;
        }
        i++;
    }
}

/* The segments of the tokens; a `( … )` or a `$( … )` stays whole inside its own. */
sh_segments sh_split_segments(sh_ctx *cx, sh_words tokens)
{
    sh_segments out = {NULL, 0, 0};
    sh_segment segment = {{NULL, 0, 0}, SH_FIRST};
    Py_ssize_t i, start = 0, depth = 0;
    for (i = 0; i < tokens.n; i++) {
        int op;
        nest(tokens.v[i], &depth);
        op = depth == 0 ? ending(tokens.v[i]) : SH_FIRST;
        if (op == SH_FIRST)
            continue;
        if (i > start) {
            segment.words = sh_slice(tokens, start, i);
            SH_PUSH(cx, out, segment);
            segment.op = op;  /* of operators in a row the first counts */
        }
        start = i + 1;
    }
    if (tokens.n > start) {
        segment.words = sh_tail(tokens, start);
        SH_PUSH(cx, out, segment);
    }
    return out;
}

/* The `)` that closes the `(` at open, or -1. */
Py_ssize_t sh_matching_paren(sh_words words, Py_ssize_t open)
{
    Py_ssize_t i, depth = 0;
    for (i = open; i < words.n; i++) {
        if (!words.v[i]->op)
            continue;
        if (sh_is(words.v[i]->text, "("))
            depth++;
        else if (sh_is(words.v[i]->text, ")") && --depth == 0)
            return i;
    }
    return -1;
}

/* ---- captures -------------------------------------------------------------- */

/* The length of NAME where the text is `NAME=…` or `NAME+=…`, or 0. */
Py_ssize_t sh_assigned(sh_str text)
{
    Py_ssize_t i = 0;
    if (text.n == 0 || sh_digit(text.p[0]))
        return 0;
    while (i < text.n && sh_name_char(text.p[i]))
        i++;
    return i < text.n && (text.p[i] == '=' || sh_starts(sh_from(text, i), "+=")) ? i : 0;
}

/* The words before a last assignment that captures the only `$( … )`, whose commands are inner; -1 without one. */
Py_ssize_t sh_capture(sh_words words, sh_words *inner)
{
    Py_ssize_t i, name;
    int declared = 0;
    for (i = 0; i < words.n; i++) {
        const sh_word *word = words.v[i];
        sh_str value;
        if (word->op)
            return -1;
        if (sh_declares(word->text)) {
            declared = 1;
            continue;
        }
        if (declared && sh_starts(word->text, "-"))
            continue;
        if ((name = sh_assigned(word->text)) == 0)
            return -1;
        if (i + 1 == words.n && word->captures.n == 1) {
            *inner = word->captures.v[0].tokens;
            return i;
        }
        if (i + 1 == words.n || word->captures.n > 0)
            return -1;
        value = sh_from(word->expansion, name + 1);
        if (sh_operator(words.v[i + 1], "(") && value.n > 0 && value.p[value.n - 1] == '$') {
            Py_ssize_t close;
            if (i + 2 < words.n && sh_operator(words.v[i + 2], "("))
                return -1;
            close = sh_matching_paren(words, i + 1);
            if (close != words.n - 1)
                return -1;
            *inner = sh_slice(words, i + 2, close);
            return i;
        }
    }
    return -1;
}

/* ---- redirects ------------------------------------------------------------- */

/* The words, the files opened for output and those on stdin; 0 at an operator that cannot be read. */
int sh_split_redirects(sh_ctx *cx, sh_words words, sh_redirects *out)
{
    Py_ssize_t i;
    memset(out, 0, sizeof(*out));
    for (i = 0; i < words.n; i++) {
        sh_str kind;
        sh_word *target;
        int fd;
        if (!words.v[i]->op) {
            SH_PUSH(cx, out->operands, words.v[i]);
            continue;
        }
        fd = sh_fd(words.v[i]->text, &kind);
        if (!sh_in(kind, "> >> <<< < >& <& >| &> &>>") || i + 1 == words.n || words.v[i + 1]->op)
            return 0;
        target = words.v[++i];
        if (target->braces != NULL && !sh_is(kind, "<<<"))
            return 0;  /* several words */
        if (sh_in(kind, "> >> >| &> &>>"))
            SH_PUSH(cx, out->writes, target);
        else if (sh_in(kind, ">& <&") && !sh_descriptor(target->text)) {
            /* `>& file` is `&> file`, for no other descriptor than stdout. */
            if (kind.p[0] == '<' || (fd != SH_FD_NONE && fd != SH_FD_OUT))
                return 0;
            SH_PUSH(cx, out->writes, target);
        }
        else if (sh_is(kind, "<") && fd <= SH_FD_IN)
            SH_PUSH(cx, out->inputs, target);
    }
    return 1;
}

/* ---- names a command sets --------------------------------------------------- */

static int name_starts(Py_UCS4 c)
{
    return sh_letter(c) || c == '_';
}

/* The names in the text; with unicode, none that starts inside a word and all a word's letters. */
void sh_names_in(sh_ctx *cx, sh_str text, int unicode, sh_strs *names)
{
    Py_ssize_t i = 0, start;
    while (i < text.n) {
        if (!name_starts(text.p[i]) || (unicode && i > 0 && sh_word_char(text.p[i - 1]))) {
            i++;
            continue;
        }
        for (start = i; i < text.n && (unicode ? sh_word_char(text.p[i]) : sh_name_char(text.p[i])); i++)
            ;
        SH_PUSH(cx, *names, sh_cut(text, start, i));
    }
}

/* The names an arithmetic command mentions. */
sh_strs sh_expression_names(sh_ctx *cx, sh_words words)
{
    sh_strs names = {NULL, 0, 0};
    Py_ssize_t i;
    for (i = 0; i < words.n; i++)
        sh_names_in(cx, words.v[i]->text, 1, &names);
    return names;
}

/* The text holds `=` as an assignment, `++` or `--`. */
static int assigns(sh_str text)
{
    Py_ssize_t i;
    for (i = 0; i < text.n; i++) {
        Py_UCS4 c = text.p[i], next = i + 1 < text.n ? text.p[i + 1] : 0;
        if ((c == '+' || c == '-') && next == c)
            return 1;
        if (c == '=' && next != '=' && (i == 0 || !sh_any(text.p[i - 1], "=!")))
            return 1;
    }
    return 0;
}

/* The names in each `$(( … ))` of the words that assigns one. */
sh_strs sh_arithmetic_names(sh_ctx *cx, sh_words words)
{
    sh_strs names = {NULL, 0, 0};
    Py_ssize_t i, k;
    for (i = 0; i < words.n; i++) {
        sh_str text = words.v[i]->text;
        Py_ssize_t at;
        if (words.v[i]->op)
            continue;
        at = sh_find(text, 0, "$((");
        if (at >= 0 && assigns(sh_from(text, at + 3)))
            sh_names_in(cx, sh_from(text, at + 3), 1, &names);
        if (i + 1 < words.n && words.v[i + 1]->doubled && sh_is(words.v[i + 1]->text, "(") && text.n > 0
            && text.p[text.n - 1] == '$') {
            Py_ssize_t close = sh_matching_paren(words, i + 1);
            sh_words body = sh_slice(words, i + 3, close < 0 ? words.n : close - 1);
            for (k = 0; k < body.n && !assigns(body.v[k]->text); k++)
                ;
            for (k = k < body.n ? 0 : body.n; k < body.n; k++)
                sh_names_in(cx, body.v[k]->text, 1, &names);
            i = close < 0 ? words.n : close - 1;
        }
    }
    return names;
}

/* What `builtin` and `command` run, or name itself; *at is past its word. */
sh_str sh_behind_builtin(sh_str name, sh_words words, Py_ssize_t *at)
{
    *at = 0;
    while (sh_in(name, "builtin command")) {
        const char *options = sh_is(name, "command") ? "-- -p" : "--";
        while (*at < words.n && sh_in(words.v[*at]->text, options))
            ++*at;
        name = sh_from(name, name.n);
        if (*at < words.n && !sh_starts(words.v[*at]->text, "-"))
            name = sh_basename(words.v[*at]->text);
        ++*at;
    }
    return name;
}

/* A virtualenv's script, which does not `cd`; by its name alone, as no file is read. */
static int is_activate(sh_str path)
{
    const Py_ssize_t tail = (Py_ssize_t)strlen("/bin/activate");
    return sh_is(path, "bin/activate") || (path.n >= tail && sh_is(sh_from(path, path.n - tail), "/bin/activate"));
}

/* The command amounts to a `cd` with the operands, none when they do not say where: `source` and `eval` may `cd`. */
int sh_cd_operands(sh_str name, sh_words words, sh_words *operands)
{
    Py_ssize_t at;
    if (!sh_in(name, "cd pushd popd source . eval builtin command"))
        return 0;
    name = sh_behind_builtin(name, words, &at);
    if (!sh_in(name, "cd pushd popd source . eval") || (at > 0 && !sh_same(words.v[at - 1]->text, name)))
        return 0;  /* `command /bin/cd` runs no builtin */
    words = sh_tail(words, at);
    if (sh_in(name, "source .") && words.n > 0 && is_activate(words.v[0]->text))
        return 0;
    *operands = sh_slice(words, 0, 0);
    if (sh_is(name, "cd")
        || (sh_is(name, "pushd")
            && ((words.n == 1 && words.v[0]->text.n > 0 && !sh_any(words.v[0]->text.p[0], "-+"))
                || (words.n == 2 && sh_is(words.v[0]->text, "--")))))
        *operands = words;
    return sh_in(name, "eval source .") ? SH_EVALUATES : SH_MOVES;
}

/* The name an operand gives, behind the `-a` of an array option. */
static void operand_name(sh_ctx *cx, sh_str word, sh_strs *names)
{
    Py_ssize_t i;
    if (sh_starts(word, "-")) {
        i = sh_starts(word, "--") ? -1 : sh_chr(word, 1, 'a');
        word = i < 0 ? sh_from(word, word.n) : sh_from(word, i + 1);
    }
    if (word.n == 0 || !name_starts(word.p[0]))
        return;
    for (i = 0; i < word.n && sh_word_char(word.p[i]); i++)
        ;
    SH_PUSH(cx, *names, sh_cut(word, 0, i));
}

/* The builtins whose operands are names they set or unset. */
#define NAME_SETTERS "read mapfile readarray getopts unset"

/* The names a builtin that sets variables gives an unknown value; *aliased is set where one becomes a nameref. */
sh_strs sh_reassigned_names(sh_ctx *cx, sh_str name, sh_words words, int *aliased)
{
    sh_strs names = {NULL, 0, 0};
    Py_ssize_t i;
    int declares;
    if (!sh_in(name, NAME_SETTERS " let printf builtin command"))
        return names;
    name = sh_behind_builtin(name, words, &i);
    words = sh_tail(words, i);
    if (sh_is(name, "let"))
        return sh_expression_names(cx, words);
    if (sh_is(name, "printf")) {
        if (words.n > 0 && sh_starts(words.v[0]->text, "-v")) {
            if (words.v[0]->text.n > 2)
                operand_name(cx, sh_from(words.v[0]->text, 2), &names);
            else if (words.n > 1)
                operand_name(cx, words.v[1]->text, &names);
        }
        return names;
    }
    declares = !sh_in(name, NAME_SETTERS);
    if (declares && !sh_declares(name))  /* one behind `builtin` or `command`: take_assignments reads any other */
        return names;
    for (i = 0; i < words.n; i++)
        if (declares && sh_starts(words.v[i]->text, "-"))
            *aliased |= sh_in(name, "declare typeset local") && sh_chr(words.v[i]->text, 1, 'n') > 0;
        else if (!declares || sh_assigned(words.v[i]->text))
            operand_name(cx, words.v[i]->text, &names);
    if (sh_is(name, "read"))
        SH_PUSH(cx, names, sh_ascii(cx, "REPLY"));
    if (sh_in(name, "mapfile readarray"))
        SH_PUSH(cx, names, sh_ascii(cx, "MAPFILE"));
    if (sh_is(name, "getopts")) {
        SH_PUSH(cx, names, sh_ascii(cx, "OPTARG"));
        SH_PUSH(cx, names, sh_ascii(cx, "OPTIND"));
    }
    return names;
}

/* ---- lists ----------------------------------------------------------------- */

static sh_mark mark(const sh_scan *scan)
{
    sh_mark now;
    now.base = scan->base;
    now.names = scan->assigned.n;
    now.moves = scan->moves;
    now.evals = scan->evals;
    return now;
}

static void next_element(const sh_scan *scan, sh_list *list)
{
    list->element = mark(scan);
    list->command = list->element.names;
    list->piped = list->negated = 0;
}

void sh_list_open(sh_scan *scan, sh_list *list)
{
    list->opened = mark(scan);
    list->begun = list->tail = list->failed = 0;
    next_element(scan, list);
}

/* The names assigned from start on are unknown. */
void sh_list_forget(sh_ctx *cx, sh_scan *scan, Py_ssize_t start)
{
    Py_ssize_t i;
    for (i = start; i < scan->assigned.n; i++)
        sh_forget(cx, scan, scan->assigned.v[i]);
    if (scan->assigned.n > start)
        scan->assigned.n = start;
}

/* `shopt -s lastpipe` runs a pipeline's last command in this shell. */
static int lastpipe(sh_shared *shared)
{
    if (shared->lastpipe < 0)
        shared->lastpipe = sh_find(shared->command->text, 0, "lastpipe") >= 0;
    return shared->lastpipe;
}

/* Settle what op ends, before the next command runs; whether that was a negated `cd`, which succeeds by failing. */
int sh_list_step(sh_ctx *cx, sh_scan *scan, sh_list *list, int op)
{
    int failed;
    if (op == SH_PIPE || list->piped) {
        sh_list_forget(cx, scan, list->command);
        if (op != SH_PIPE && scan->moves > list->element.moves && lastpipe(scan->shared))
            scan->base = NULL;
        else {
            scan->base = list->element.base;
            scan->moves = list->element.moves;
            scan->evals = list->element.evals;
        }
        if (op == SH_PIPE) {
            list->command = scan->assigned.n;
            list->piped = 1;
            return 0;
        }
    }
    failed = list->negated && scan->moves > list->element.moves;
    if (list->tail) {
        if (scan->moves > list->element.moves)
            scan->base = NULL;
        sh_list_forget(cx, scan, list->element.names);
    }
    if (!list->begun) {
        list->begun = 1;
        list->first = mark(scan);
    }
    if (op == SH_BACKGROUND) {
        scan->base = list->opened.base;
        scan->moves = list->opened.moves;
        scan->evals = list->opened.evals;
        sh_list_forget(cx, scan, list->opened.names);
        sh_list_open(scan, list);
    }
    else if (op != SH_AND && op != SH_OR) {
        scan->base = scan->moves == list->first.moves ? list->first.base : NULL;
        sh_list_forget(cx, scan, list->first.names);
        sh_list_open(scan, list);
    }
    else {
        if (op == SH_OR && !list->tail) {
            list->tail = 1;
            scan->base = scan->moves == list->opened.moves ? list->opened.base : NULL;
            sh_list_forget(cx, scan, list->first.names);
        }
        list->failed |= failed;
        if (failed)
            scan->base = NULL;
        if (list->failed && op == SH_OR)
            list->first.base = NULL;  /* a tail that exits leaves the cwd of a failed `cd` */
        next_element(scan, list);
    }
    return failed;
}
