/* Shell words: the tokenizer, the redirect grammar and option parsing. No
   expansion and no execution; a word keeps the provenance of its quoting
   until its reader has decided whether it is literal. */
#include "sh.h"

/* ---- quoted spans --------------------------------------------------------- */

/* Past the single-quoted span at i, or -1 when it is unterminated. */
static Py_ssize_t past_single(sh_str s, Py_ssize_t i)
{
    i = sh_chr(s, i + 1, '\'');
    return i < 0 ? -1 : i + 1;
}

/* Past the double-quoted span at i, or -1: unterminated, or holding a
   backslash before a newline, which the grammar does not read. */
static Py_ssize_t past_double(sh_str s, Py_ssize_t i)
{
    for (i++; i < s.n; i++) {
        if (s.p[i] == '"')
            return i + 1;
        if (s.p[i] == '\\' && (++i == s.n || s.p[i] == '\n'))
            return -1;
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

/* `~`, or `NAME=~`, at the start. */
static int leading_tilde(sh_str raw)
{
    Py_ssize_t i = 0;
    if (raw.p[0] == '~')
        return 1;
    if (sh_digit(raw.p[0]))
        return 0;
    while (i < raw.n && sh_name_char(raw.p[i]))
        i++;
    return i > 0 && i + 1 < raw.n && raw.p[i] == '=' && raw.p[i + 1] == '~';
}

/* The word raw (not empty), whose traits are seen. */
static sh_word *decode(sh_ctx *cx, sh_str raw, int seen)
{
    sh_word *word = sh_new_word(cx, raw, 1);
    Py_UCS4 *out;
    Py_ssize_t i = 0, n = 0;
    int protected_dollar = 0;
    if (seen & HAS_TILDE)
        word->tilde = (unsigned char)leading_tilde(raw);
    if (!(seen & HAS_QUOTE)) {
        word->literal = !(seen & (HAS_DOLLAR | HAS_GLOB)) && raw.p[0] != '~';
        word->unquoted = (seen & HAS_DOLLAR) != 0;
        return word;
    }
    word->quoted = 1;
    out = sh_alloc(cx, raw.n, sizeof(Py_UCS4));
    while (i < raw.n) {
        Py_UCS4 c = raw.p[i];
        Py_ssize_t end, j;
        if (c != '\'' && c != '"' && c != '\\') {
            int run;
            j = i;
            run = traits(raw, &i, 1);
            if ((run & (HAS_DOLLAR | HAS_GLOB)) || c == '~')
                word->literal = 0;
            if (run & HAS_DOLLAR)
                word->unquoted = 1;
            for (; j < i; j++)
                out[n++] = raw.p[j];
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
            if (raw.p[i + 1] != '\n')
                out[n++] = raw.p[i + 1] == '$' ? 0 : raw.p[i + 1];
        }
        else {
            for (j = i + 1; j < end - 1; j++) {
                Py_UCS4 d = raw.p[j];
                if (c == '"' && d == '\\' && sh_any(raw.p[j + 1], "$`\"\\")) {
                    d = raw.p[++j];
                    if (d == '`')
                        word->literal = 0;
                    if (d == '$')
                        d = 0;
                }
                else if (c == '"' && (d == '$' || d == '`'))
                    word->literal = 0;
                else if (d == '$')
                    d = 0;
                if (d == 0)
                    protected_dollar = 1;
                out[n++] = d;
            }
        }
        i = end;
    }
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

/* ---- tokenizer ------------------------------------------------------------ */

/* The end of the word at i; i itself when none starts there. No `}` stands
   at or after *no_brace, so an unclosed `${` is looked for once. */
static Py_ssize_t word_end(sh_str s, Py_ssize_t i, Py_ssize_t *no_brace)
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
            if (i + 1 < s.n && s.p[i + 1] == '{' && i < *no_brace) {
                end = sh_chr(s, i, '}');
                if (end < 0)
                    *no_brace = i;
                else
                    i = end;
            }
            i++;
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

/* The words of text; none when its syntax is malformed or unsupported. */
sh_words sh_tokens(sh_ctx *cx, sh_str text)
{
    static const Py_UCS4 semicolon[] = {';'};
    const sh_words none = {NULL, 0, 0};
    sh_words tokens = {NULL, 0, 0};
    Py_ssize_t i = 0, no_brace = text.n;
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
            int seen;
            end = word_end(text, i, &no_brace);
            if (end == i)
                return none;
            raw = sh_cut(text, i, end);
            seen = traits(raw, &from, 0);
            if ((seen & HAS_BRACE) && brace_expands(cx, raw))
                return none;
            word = decode(cx, raw, seen);
            word->op = sh_in(raw, "{ }");
        }
        SH_PUSH(cx, tokens, word);
        i = end;
    }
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

static int null_sink(sh_str target)
{
    return sh_in(target, "/dev/null /dev/stdout /dev/stderr /dev/tty");
}

/* A redirect's target text is a file, not a descriptor or a null sink. */
int sh_file_target(sh_str target)
{
    return target.n > 0 && !null_sink(target) && !sh_descriptor(target);
}

/* A word names a file to write, known or not. */
int sh_file_sink(const sh_word *word)
{
    return word->text.n > 0 && !word->op && !sh_is(word->text, "-") && !null_sink(word->text);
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

/* Parse words by modes; 0 when an operand cannot be told from an option:
   an operator, an unknown option or a missing value. */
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
