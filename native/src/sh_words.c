/* Shell words, the redirect grammar and option parsing, with nothing expanded or executed. */
#include "sh.h"

/* ---- quoted spans --------------------------------------------------------- */

/* Past the single-quoted span at i, or -1 when it is unterminated. */
static Py_ssize_t past_single(sh_str s, Py_ssize_t i)
{
    i = sh_chr(s, i + 1, '\'');
    return i < 0 ? -1 : i + 1;
}

/* The `$` at i starts a `$(`, not the `$((` of arithmetic. One with nothing behind it (`d="$("`) starts none:
   the Python scan this replaced raised there. */
static int substitutes(sh_str s, Py_ssize_t i)
{
    return i + 2 < s.n && s.p[i + 1] == '(' && s.p[i + 2] != '(';
}

/* Past the `$( … )` at i, whose quotes are its own; -1 without a close, or at a backslash or backtick outside them. */
static Py_ssize_t past_substitution(sh_str s, Py_ssize_t i)
{
    Py_UCS4 opened[SH_MAX_DEPTH];  /* each `(` and `"`, the innermost last */
    int depth = 0;
    for (i++; i < s.n; i++) {
        Py_UCS4 c = s.p[i];
        if (depth > 0 && opened[depth - 1] == '"') {
            i += c == '\\';
            depth -= c == '"';
            if (c != '$' || i + 1 == s.n || s.p[i + 1] != '(')
                continue;
            c = s.p[++i];
        }
        if (c == ')' && --depth == 0)
            return i + 1;
        if (c == '\'' && (i = sh_chr(s, i + 1, c)) < 0)
            return -1;
        if (sh_any(c, "\\`") || (sh_any(c, "(\"") && depth == SH_MAX_DEPTH))
            return -1;
        if (sh_any(c, "(\""))
            opened[depth++] = c;
    }
    return -1;
}

static Py_ssize_t past_double(sh_str s, Py_ssize_t i)
{
    Py_ssize_t end;
    for (i++; i < s.n; i++) {
        if (s.p[i] == '"')
            return i + 1;
        if (s.p[i] == '\\')
            i++;
        else if (s.p[i] == '$' && substitutes(s, i) && (end = past_substitution(s, i)) >= 0)
            i = end - 1;
    }
    return -1;
}

static Py_ssize_t past_backtick(sh_str s, Py_ssize_t i)
{
    for (i++; i < s.n; i++) {
        if (s.p[i] == '`')
            return i + 1;
        if (s.p[i] == '\\')
            i++;
    }
    return -1;
}

/* Past the quoted span or escaped character at i, or -1. */
static Py_ssize_t past_quoted(sh_str s, Py_ssize_t i)
{
    if (s.p[i] == '\'')
        return past_single(s, i);
    if (s.p[i] == '"')
        return past_double(s, i);
    return i + 1 < s.n ? i + 2 : -1;
}

/* ---- continued lines ------------------------------------------------------- */

static void open_quote(sh_quotes *quotes, Py_UCS4 c)
{
    if (quotes->depth < SH_MAX_DEPTH)
        quotes->opened[quotes->depth++] = c;
    else
        quotes->opened[SH_MAX_DEPTH - 1] = SH_NEVER_CLOSED;
}

/* Copy the line at *next, joined at each backslash-newline bash drops; *next moves on, to -1 at the last. */
Py_ssize_t sh_join_line(sh_str text, Py_ssize_t *next, sh_quotes *quotes, Py_UCS4 *out)
{
    Py_ssize_t i, n = 0;
    int between = quotes->depth == 0 || quotes->opened[quotes->depth - 1] == '(';  /* where a `#` starts a comment */
    int comment = 0;
    for (i = *next; i < text.n && text.p[i] != '\n'; i++) {
        Py_UCS4 c = text.p[i], in = quotes->depth > 0 ? quotes->opened[quotes->depth - 1] : 0;
        if (c == '\\' && !comment && in != '\'' && i + 1 < text.n) {
            if (text.p[++i] == '\n')
                continue;
            out[n++] = c;
            out[n++] = text.p[i];
            between = 0;
            continue;
        }
        out[n++] = c;
        if (comment)
            continue;
        if (c == '$' && in == '"' && !quotes->flat && substitutes(text, i)) {
            out[n++] = text.p[++i];
            open_quote(quotes, '(');
            between = 1;
        }
        else if (in != 0 && in != '(') {
            quotes->depth -= c == in;
            between = 0;
        }
        else if (c == '\'' || c == '"') {
            open_quote(quotes, c);
            between = 0;
        }
        else if (c == '#' && between)
            comment = 1;
        else {
            if (in == '(' && c == '(')
                open_quote(quotes, c);
            quotes->depth -= in == '(' && c == ')';
            between = Py_UNICODE_ISSPACE(c) || sh_any(c, "|;&<>()");
        }
    }
    *next = i < text.n ? i + 1 : -1;
    return n;
}

/* The text without each backslash-newline bash drops. */
sh_str sh_joined(sh_ctx *cx, sh_str text)
{
    Py_ssize_t next, n;
    Py_UCS4 *out;
    sh_quotes quotes;
    if (sh_find(text, 0, "\\\n") < 0)
        return text;
    out = sh_alloc(cx, text.n, sizeof(Py_UCS4));
    quotes.flat = 0;
    for (;;) {
        quotes.depth = 0;
        for (next = n = 0; next >= 0;) {
            if (next > 0)
                out[n++] = '\n';
            n += sh_join_line(text, &next, &quotes, out + n);
        }
        if (quotes.depth == 0 || quotes.flat)
            break;
        quotes.flat = 1;
    }
    text.p = out;
    text.n = n;
    return text;
}

/* ---- decoding ------------------------------------------------------------- */

enum { HAS_QUOTE = 1, HAS_DOLLAR = 2, HAS_GLOB = 4, HAS_TILDE = 8, HAS_BRACE = 16 };

/* Which syntax characters s[from:] holds, up to its first quote with stop. */
static int traits(sh_str s, Py_ssize_t *from, int stop)
{
    int seen = 0;
    Py_ssize_t i;
    for (i = *from; i < s.n; i++) {
        switch (s.p[i]) {
        case '\'': case '"': case '\\':
            if (stop) {
                *from = i;
                return seen;
            }
            seen |= HAS_QUOTE;
            break;
        case '$': case '`':
            seen |= HAS_DOLLAR;
            break;
        case '*': case '?': case '[':
            seen |= HAS_GLOB;
            break;
        case '~':
            seen |= HAS_TILDE;
            break;
        case '{':
            seen |= HAS_BRACE;
            break;
        default:
            break;
        }
    }
    *from = s.n;
    return seen;
}

sh_word *sh_new_word(sh_ctx *cx, sh_str text, int literal)
{
    sh_word *word = sh_alloc(cx, 1, sizeof(sh_word));
    memset(word, 0, sizeof(sh_word));
    word->text = word->expansion = text;
    word->literal = literal != 0;
    return word;
}

/* The word starts with `~`, or is an assignment whose value does or has an unquoted `:~`. */
static int home_tilde(sh_str raw)
{
    Py_ssize_t i = 0, end;
    if (raw.p[0] == '~')
        return 1;
    if (sh_digit(raw.p[0]))
        return 0;
    while (i < raw.n && sh_name_char(raw.p[i]))
        i++;
    if (i == 0 || i + 1 >= raw.n || raw.p[i] != '=')
        return 0;
    if (raw.p[i + 1] == '~')
        return 1;
    while (i + 1 < raw.n) {
        if (raw.p[i] == ':' && raw.p[i + 1] == '~')
            return 1;
        end = sh_any(raw.p[i], "'\"\\") ? past_quoted(raw, i) : -1;
        i = end < 0 ? i + 1 : end;
    }
    return 0;
}

/* Decode the word's double-quoted text into out; how much that gave. A `$( … )` in a `${ … }` may not run. */
static Py_ssize_t decode_double(sh_ctx *cx, sh_str text, sh_word *word, int *protected_dollar, int *open,
                                Py_UCS4 *out)
{
    Py_ssize_t j, end, n = 0, parens = 0;
    for (j = 0; j < text.n; j++) {
        Py_UCS4 d = text.p[j];
        switch (d) {
        case '\\':
            if (j + 1 == text.n || !sh_any(text.p[j + 1], "$`\"\\"))
                break;
            d = text.p[++j];
            if (d == '`')
                word->literal = 0;
            if (d == '$') {
                *protected_dollar = 1;
                d = 0;
            }
            break;
        case '$':
            word->literal = 0;
            open[1] += j + 1 < text.n && text.p[j + 1] == '{';
            if (!substitutes(text, j) || (end = past_substitution(text, j)) < 0)
                break;
            if (open[0] + open[1] == 0) {
                struct sh_captured captured = {sh_tokens(cx, sh_cut(text, j + 2, end - 1), 1), word->closed};
                SH_PUSH(cx, word->captures, captured);
            }
            while (j < end - 1)
                out[n++] = text.p[j++];
            d = text.p[j];
            break;
        case '`':
            word->literal = 0;
            break;
        case '}':
            word->closed += open[1] == 0;
            open[1] -= open[1] > 0;
            break;
        case '(':
            parens++;
            break;
        case ')':
            if (--parens < 0)  /* a `case` pattern may have closed the substitutions before it */
                parens = word->captures.n = 0;
            break;
        default:
            break;
        }
        out[n++] = d;
    }
    return n;
}

/* The word raw, whose traits are seen. */
static sh_word *decode(sh_ctx *cx, sh_str raw, int seen)
{
    sh_word *word = sh_new_word(cx, raw, 1);
    Py_UCS4 *out;
    Py_ssize_t i = 0, n = 0;
    int protected_dollar = 0, open[2] = {0, 0};  /* the `${` still open, by where: outside quotes, inside */
    if (seen & HAS_TILDE)
        word->tilde = (unsigned char)home_tilde(raw);
    if (!(seen & HAS_QUOTE)) {
        word->literal = !(seen & (HAS_DOLLAR | HAS_GLOB)) && !sh_starts(raw, "~");
        word->unquoted = (seen & HAS_DOLLAR) != 0;
        return word;
    }
    word->quoted = 1;
    out = sh_alloc(cx, raw.n, sizeof(Py_UCS4));
    while (i < raw.n) {
        Py_UCS4 c = raw.p[i];
        Py_ssize_t end, j;
        if (c != '\'' && c != '"' && c != '\\') {
            Py_ssize_t start = i;
            int run;
            j = i;
            run = traits(raw, &i, 1);
            if ((run & (HAS_DOLLAR | HAS_GLOB)) || c == '~')
                word->literal = 0;
            if (run & HAS_DOLLAR)
                word->unquoted = 1;
            for (; j < i; j++) {
                if (raw.p[j] == '{')
                    open[0] += j > start && raw.p[j - 1] == '$';
                else if (raw.p[j] == '}')
                    open[0] -= open[0] > 0;
                out[n++] = raw.p[j];
            }
            continue;
        }
        end = past_quoted(raw, i);
        if (end < 0) {  /* a quote inside `${…}` or backticks that closes nowhere */
            i++;
            continue;
        }
        if (c == '\\') {
            if (raw.p[i + 1] == '$')
                protected_dollar = 1;
            out[n++] = raw.p[i + 1] == '$' ? 0 : raw.p[i + 1];
        }
        else if (c == '"')
            n += decode_double(cx, sh_cut(raw, i + 1, end - 1), word, &protected_dollar, open, out + n);
        else
            for (j = i + 1; j < end - 1; j++) {
                protected_dollar |= raw.p[j] == '$';
                out[n++] = raw.p[j] == '$' ? 0 : raw.p[j];
            }
        i = end;
    }
    word->opened = open[0] + open[1];
    word->expansion.p = out;
    word->expansion.n = n;
    word->text = word->expansion;
    if (protected_dollar) {
        Py_UCS4 *text = sh_alloc(cx, n, sizeof(Py_UCS4));
        for (i = 0; i < n; i++)
            text[i] = out[i] == 0 ? '$' : out[i];
        word->text.p = text;
    }
    return word;
}

/* ---- brace expansion ------------------------------------------------------ */

static int brace_number(sh_str s, Py_ssize_t *i)
{
    Py_ssize_t start;
    if (*i < s.n && s.p[*i] == '-')
        ++*i;
    start = *i;
    while (*i < s.n && sh_digit(s.p[*i]))
        ++*i;
    return *i > start;
}

static int brace_dots(sh_str s, Py_ssize_t *i)
{
    *i += 2;
    return *i <= s.n && s.p[*i - 2] == '.' && s.p[*i - 1] == '.';
}

/* `1..5`, `a..e`, either with a step. */
static int brace_range(sh_str s)
{
    Py_ssize_t i = 0;
    if (s.n > 0 && sh_letter(s.p[0])) {
        i = 1;
        if (!brace_dots(s, &i) || i == s.n || !sh_letter(s.p[i++]))
            return 0;
    }
    else if (!brace_number(s, &i) || !brace_dots(s, &i) || !brace_number(s, &i))
        return 0;
    return i == s.n || (brace_dots(s, &i) && brace_number(s, &i) && i == s.n);
}

/* raw holds an unquoted brace list or range. */
static int brace_expands(sh_ctx *cx, sh_str raw)
{
    struct {
        struct open {
            Py_ssize_t at;
            int comma;
        } *v;
        Py_ssize_t n, cap;
    } opens = {NULL, 0, 0};
    Py_ssize_t i, end;
    for (i = 0; i < raw.n; i++) {
        switch (raw.p[i]) {
        case '\'': case '"': case '\\':
            end = past_quoted(raw, i);
            if (end > 0)
                i = end - 1;
            break;
        case '{': {
            struct open opened;
            opened.at = i;
            opened.comma = 0;
            SH_PUSH(cx, opens, opened);
            break;
        }
        case ',':
            if (opens.n > 0)
                opens.v[opens.n - 1].comma = 1;
            break;
        case '}':
            if (opens.n > 0) {
                struct open opened = opens.v[--opens.n];
                if (opened.comma || brace_range(sh_cut(raw, opened.at + 1, i)))
                    return 1;
            }
            break;
        default:
            break;
        }
    }
    return 0;
}

#define MAX_BRACE_WORDS 256
#define MAX_BRACE_CHARS 100000
/* Bounds what the brace expansions of one call read, refused ones too: each text is read once for its first pair. */
#define MAX_CALL_BRACE_CHARS (4 * SH_MAX_COMMAND_CHARS)

/* Room for one word: marks gets its first expanding pair, the `{`, each `,` of its own and the `}`. */
typedef struct {
    Py_ssize_t *opens, *commas, *marks;
    Py_ssize_t n;  /* marks set, none without a pair */
} brace_marks;

static void first_braces(sh_str raw, brace_marks *found)
{
    Py_ssize_t i, end, start = -1, close = 0, depth = 0;
    for (i = 0; i < raw.n; i++) {
        switch (raw.p[i]) {
        case '\'': case '"': case '\\':
            end = past_quoted(raw, i);
            if (end > 0)
                i = end - 1;
            break;
        case '{':
            found->opens[depth++] = i;
            found->commas[i] = 0;
            break;
        case ',':
            if (depth > 0)
                found->commas[found->opens[depth - 1]]++;
            break;
        case '}':
            if (depth == 0)
                break;
            end = found->opens[--depth];
            if ((start < 0 || end < start)
                && (found->commas[end] > 0 || brace_range(sh_cut(raw, end + 1, i)))) {
                start = end;
                close = i;
            }
            break;
        default:
            break;
        }
    }
    found->n = 0;
    for (i = start, depth = 0; start >= 0 && i <= close; i++) {
        Py_UCS4 c = raw.p[i];
        if (sh_any(c, "'\"\\")) {
            end = past_quoted(raw, i);
            if (end > 0)
                i = end - 1;
            continue;
        }
        depth -= c == '}';
        if ((depth == 0 && (c == '{' || c == '}')) || (depth == 1 && c == ','))
            found->marks[found->n++] = i;
        depth += c == '{';
    }
}

/* What a run would expand stands unquoted between the marked braces. */
static int runtime_braces(sh_str raw, const brace_marks *found)
{
    Py_ssize_t i, end;
    for (i = found->marks[0]; i < found->marks[found->n - 1]; i++) {
        if (sh_any(raw.p[i], "$`*?["))
            return 1;
        if (sh_any(raw.p[i], "'\"\\")) {
            end = past_quoted(raw, i);
            if (end > 0)
                i = end - 1;
        }
    }
    return 0;
}

/* The finite comma lists of raw in shell order; 0 when a range, a runtime part or their number refuses. */
static int brace_words(sh_ctx *cx, sh_str raw, sh_strs *words)
{
    sh_strs pending = {NULL, 0, 0};
    Py_ssize_t size = raw.n, k;
    brace_marks found;
    found.opens = sh_alloc(cx, raw.n, sizeof(Py_ssize_t));
    found.commas = sh_alloc(cx, raw.n, sizeof(Py_ssize_t));
    found.marks = sh_alloc(cx, raw.n, sizeof(Py_ssize_t));
    SH_PUSH(cx, pending, raw);
    while (pending.n > 0) {
        sh_str word = pending.v[--pending.n];
        Py_ssize_t start, close, count;
        if ((cx->braced += word.n) > MAX_CALL_BRACE_CHARS)
            return 0;
        first_braces(word, &found);
        if (found.n == 0) {
            SH_PUSH(cx, *words, word);
            continue;
        }
        count = found.n - 1;
        if (count < 2 || runtime_braces(word, &found) || words->n + pending.n + count > MAX_BRACE_WORDS)
            return 0;
        start = found.marks[0];
        close = found.marks[count];
        size += count * (word.n - (close - start + 1)) + close - start - count;
        if (size > MAX_BRACE_CHARS)
            return 0;
        for (k = count - 1; k >= 0; k--) {
            Py_ssize_t from = found.marks[k] + 1, n = found.marks[k + 1] - from;
            Py_UCS4 *text = sh_alloc(cx, word.n, sizeof(Py_UCS4));
            sh_str expanded = {text, start + n + word.n - close - 1};
            memcpy(text, word.p, (size_t)start * sizeof(Py_UCS4));
            memcpy(text + start, word.p + from, (size_t)n * sizeof(Py_UCS4));
            memcpy(text + start + n, word.p + close + 1, (size_t)(word.n - close - 1) * sizeof(Py_UCS4));
            SH_PUSH(cx, pending, expanded);
        }
    }
    return 1;
}

/* The words with those from `from` on expanded, a redirect's aside; braces that cannot be keep one unknown word. */
sh_words sh_expand_braces(sh_ctx *cx, sh_words words, Py_ssize_t from)
{
    static const Py_UCS4 dollar[] = {'$'};
    const sh_pool empty = {NULL, NULL, NULL};
    sh_words out;
    Py_ssize_t i, k;
    for (i = from; i < words.n && words.v[i]->braces == NULL; i++)
        ;
    if (i >= words.n)
        return words;
    out = sh_slice(words, 0, i);
    for (; i < words.n; i++) {
        sh_strs expanded = {NULL, 0, 0};
        int finite;
        if (words.v[i]->braces == NULL || (i > 0 && sh_redirecting(words.v[i - 1]))) {
            SH_PUSH(cx, out, words.v[i]);
            continue;
        }
        sh_swap(cx, &cx->scratch);
        finite = brace_words(cx, *words.v[i]->braces, &expanded);
        sh_swap(cx, &cx->scratch);
        for (k = 0; finite && k < expanded.n; k++) {
            sh_str raw = sh_copied(cx, expanded.v[k]);
            Py_ssize_t start = 0;
            sh_word *word = decode(cx, raw, traits(raw, &start, 0));
            word->unsure = !word->literal;
            SH_PUSH(cx, out, word);
        }
        sh_release(&cx->scratch, empty);
        if (!finite) {
            sh_word *unknown = sh_new_word(cx, *words.v[i]->braces, 0);
            unknown->unsure = 1;
            unknown->expansion.p = dollar;
            unknown->expansion.n = 1;
            SH_PUSH(cx, out, unknown);
        }
    }
    return out;
}

/* ---- tokenizer ------------------------------------------------------------ */

/* What the search for a `}` found out: an unclosed `${` is looked for once. */
typedef struct {
    Py_ssize_t none;  /* no `}` stands at or after it */
    int unclosed;     /* a `${` with others in it had too few: each ends at the first `}` */
} brace_search;

/* Past the `${ … }` at i, those in it included; past its `$` when it is unclosed. */
static Py_ssize_t past_braces(sh_str s, Py_ssize_t i, brace_search *search)
{
    Py_ssize_t end, depth = 0;
    if (i >= search->none)
        return i + 1;
    for (end = i; !search->unclosed && end < s.n; end++) {
        if (s.p[end] == '}' && --depth == 0)
            return end + 1;
        depth += s.p[end] == '$' && end + 1 < s.n && s.p[end + 1] == '{';
    }
    search->unclosed = 1;
    if ((end = sh_chr(s, i, '}')) < 0)
        search->none = end = i;
    return end + 1;
}

static Py_ssize_t word_end(sh_str s, Py_ssize_t i, brace_search *search)
{
    while (i < s.n) {
        Py_UCS4 c = s.p[i];
        Py_ssize_t end;
        switch (c) {
        case '\'': case '"': case '\\':
            end = past_quoted(s, i);
            if (end < 0)
                return i;
            i = end;
            break;
        case '$':
            i = i + 1 < s.n && s.p[i + 1] == '{' ? past_braces(s, i, search) : i + 1;
            break;
        case '`':
            end = past_backtick(s, i);
            i = end < 0 ? i + 1 : end;
            break;
        case '|': case ';': case '&': case '<': case '>': case '(': case ')':
            return i;
        default:
            if (Py_UNICODE_ISSPACE(c))
                return i;
            i++;
        }
    }
    return i;
}

static int all_digits(sh_str s)
{
    Py_ssize_t i;
    for (i = 0; i < s.n; i++)
        if (!Py_UNICODE_ISDIGIT(s.p[i]))
            return 0;
    return s.n > 0;
}

/* The end of the operator at i. */
static Py_ssize_t operator_end(sh_str s, Py_ssize_t i)
{
    sh_str at = sh_from(s, i);
    if (sh_starts(at, "&>>") || sh_starts(at, "<<<"))
        return i + 3;
    if (at.n >= 2 && sh_in(sh_cut(at, 0, 2), "&& || >> << |& >& <& >| &>"))
        return i + 2;
    return i + 1;
}

/* The words of a joined text; none when its syntax is malformed or unsupported, as braces are unless kept. */
sh_words sh_tokens(sh_ctx *cx, sh_str text, int keep_braces)
{
    static const Py_UCS4 semicolon[] = {';'};
    const sh_words none = {NULL, 0, 0};
    sh_words tokens = {NULL, 0, 0};
    Py_ssize_t i = 0;
    brace_search search = {text.n, 0};
    int tests = 0, defaults = 0;
    if (sh_chr(text, 0, 0) >= 0)
        return none;
    while (i < text.n) {
        Py_UCS4 c = text.p[i];
        Py_ssize_t end;
        sh_str raw;
        sh_word *word;
        if (c == ' ' || c == '\t' || c == '\r') {
            i++;
            continue;
        }
        if (c == '#') {
            end = sh_chr(text, i, '\n');
            i = end < 0 ? text.n : end;
            continue;
        }
        if (sh_any(c, "\n|;&<>()")) {
            end = operator_end(text, i);
            raw = sh_cut(text, i, end);
            if (c == '\n')
                raw.p = semicolon;
            if ((c == '<' || c == '>') && i > 0 && Py_UNICODE_ISDIGIT(text.p[i - 1]) && tokens.n > 0
                && all_digits(tokens.v[tokens.n - 1]->text)) {
                sh_str fd = tokens.v[--tokens.n]->text;
                Py_UCS4 *joined = sh_alloc(cx, fd.n + raw.n, sizeof(Py_UCS4));
                memcpy(joined, fd.p, (size_t)fd.n * sizeof(Py_UCS4));
                memcpy(joined + fd.n, raw.p, (size_t)raw.n * sizeof(Py_UCS4));
                raw.p = joined;
                raw.n += fd.n;
            }
            word = sh_new_word(cx, raw, 1);
            word->op = 1;
            if (c == '(')
                word->doubled = end < text.n && text.p[end] == '(';
            else if (c == ')') {
                word->doubled = i > 0 && text.p[i - 1] == ')';
                word->glued = end < text.n && !sh_any(text.p[end], " \t\r\n|;&<>()");
            }
            else if (c == ';')
                word->arm_end = end < text.n && sh_any(text.p[end], ";&");
        }
        else {
            Py_ssize_t from = 0;
            int seen, braces;
            end = word_end(text, i, &search);
            if (end == i)
                return none;
            raw = sh_cut(text, i, end);
            seen = traits(raw, &from, 0);
            braces = (seen & HAS_BRACE) && brace_expands(cx, raw);
            if (braces && !keep_braces)
                return none;
            word = decode(cx, raw, seen);
            word->op = sh_in(raw, "{ }");
            tests |= sh_is(raw, "[[");
            defaults |= word->opened > 0;
            if (braces) {
                sh_str *kept = sh_alloc(cx, 1, sizeof(sh_str));
                *kept = raw;
                word->braces = kept;
            }
        }
        SH_PUSH(cx, tokens, word);
        i = end;
    }
    if (defaults)
        sh_join_defaults(tokens);
    if (tests)
        sh_plain_tests(tokens);
    return tokens;
}

/* ---- redirects ------------------------------------------------------------ */

int sh_descriptor(sh_str target)
{
    Py_ssize_t i;
    for (i = 0; i < target.n && sh_digit(target.p[i]); i++)
        ;
    return target.n > 0 && (i == target.n || sh_is(target, "-"));
}

/* Leading zeros are insignificant: `01>` is `1>`, and `00<` is `0<`. */
int sh_fd(sh_str operator_text, sh_str *rest)
{
    Py_ssize_t i = 0, first;
    while (i < operator_text.n && operator_text.p[i] == '0')
        i++;
    first = i;
    while (i < operator_text.n && sh_digit(operator_text.p[i]))
        i++;
    *rest = sh_from(operator_text, i);
    if (i == 0)
        return SH_FD_NONE;
    if (i == first)
        return SH_FD_IN;
    return i == first + 1 && operator_text.p[first] == '1' ? SH_FD_OUT : SH_FD_OTHER;
}

int sh_null_sink(sh_str target)
{
    return sh_in(target, SH_NULL_SINKS);
}

/* A redirect's target text is a file, not a descriptor or a null sink. */
int sh_file_target(sh_str target)
{
    return target.n > 0 && !sh_null_sink(target) && !sh_descriptor(target);
}

/* A word names a file to write, known or not. */
int sh_file_sink(const sh_word *word)
{
    return word->text.n > 0 && !word->op && !sh_is(word->text, "-") && !sh_null_sink(word->text);
}

/* A word names one file, by its text alone. */
int sh_literal_path(const sh_word *word)
{
    return word->literal && sh_file_sink(word);
}

/* ---- options -------------------------------------------------------------- */

enum { MODE_UNKNOWN = -1, MODE_FLAG, MODE_VALUE, MODE_OPTIONAL };

static int option_mode(const sh_modes *modes, sh_str flag)
{
    if (sh_in(flag, modes->optional))
        return MODE_OPTIONAL;
    if (sh_in(flag, modes->values))
        return MODE_VALUE;
    if (sh_in(flag, modes->longs) || (flag.n == 2 && sh_any(flag.p[1], modes->flags)))
        return MODE_FLAG;
    return MODE_UNKNOWN;
}

/* The part of an option word that is its attached value. */
static sh_word *attached(sh_ctx *cx, const sh_word *word, Py_ssize_t from)
{
    sh_word *value = sh_new_word(cx, sh_from(word->text, from), word->literal);
    value->expansion = sh_from(word->expansion, from);
    value->unquoted = word->unquoted;
    return value;
}

/* 0 when an operand cannot be told: an operator, an unknown option or a missing value. */
int sh_options(sh_ctx *cx, sh_words words, const sh_modes *modes, sh_args *out)
{
    Py_ssize_t i, k;
    memset(out, 0, sizeof(*out));
    for (i = 0; i < words.n; i++)
        if (words.v[i]->op)
            return 0;
    for (i = 0; i < words.n;) {
        sh_word *word = words.v[i++];
        sh_str text = word->text;
        Py_ssize_t equals;
        sh_option option;
        int mode;
        if (sh_is(text, "--")) {
            for (; i < words.n; i++)
                SH_PUSH(cx, out->operands, words.v[i]);
            break;
        }
        if (text.n < 2 || text.p[0] != '-') {
            SH_PUSH(cx, out->operands, word);
            continue;
        }
        equals = sh_chr(text, 0, '=');
        option.flag = equals < 0 ? text : sh_cut(text, 0, equals);
        mode = option_mode(modes, option.flag);
        if (text.p[1] == '-' || (option.flag.n > 2 && mode != MODE_UNKNOWN)) {
            if (mode == MODE_UNKNOWN || (equals >= 0 && mode == MODE_FLAG))
                return 0;
            option.value = equals < 0 ? NULL : attached(cx, word, equals + 1);
        }
        else {
            for (k = 1;; k++) {
                Py_UCS4 *flag = sh_alloc(cx, 2, sizeof(Py_UCS4));
                flag[0] = '-';
                flag[1] = text.p[k];
                option.flag.p = flag;
                option.flag.n = 2;
                option.value = NULL;
                mode = option_mode(modes, option.flag);
                if (mode == MODE_UNKNOWN)
                    return 0;
                if (mode != MODE_FLAG) {
                    option.value = attached(cx, word, k + 1);
                    break;
                }
                if (k + 1 == text.n)
                    break;
                SH_PUSH(cx, out->options, option);
            }
        }
        if (mode == MODE_VALUE && (option.value == NULL || option.value->text.n == 0)) {
            if (i == words.n)
                return 0;
            option.value = words.v[i++];
        }
        SH_PUSH(cx, out->options, option);
    }
    return 1;
}

/* One of the options in flags was given. */
int sh_given(const sh_args *args, const char *flags)
{
    Py_ssize_t i;
    for (i = 0; i < args->options.n; i++)
        if (sh_in(args->options.v[i].flag, flags))
            return 1;
    return 0;
}

/* The values given to the options in flags, in order. */
sh_words sh_values(sh_ctx *cx, const sh_args *args, const char *flags)
{
    sh_words values = {NULL, 0, 0};
    Py_ssize_t i;
    for (i = 0; i < args->options.n; i++)
        if (args->options.v[i].value != NULL && sh_in(args->options.v[i].flag, flags))
            SH_PUSH(cx, values, args->options.v[i].value);
    return values;
}
