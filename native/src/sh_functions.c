/* Shell functions: the names a command defines, and where each body ends. */
#include "sh.h"

static int empty_parens(sh_words words, Py_ssize_t k)
{
    return k + 1 < words.n && sh_operator(words.v[k], "(") && sh_operator(words.v[k + 1], ")");
}

/* The word ends as the `x=$` or `a=` before a `( )` that heads no function. */
static int assigning(const sh_word *word)
{
    return word->expansion.n > 0 && sh_any(word->expansion.p[word->expansion.n - 1], "$=");
}

/* The name in the function header at k, *body behind it; NULL for no header. */
const sh_word *sh_function_header(sh_words words, Py_ssize_t k, Py_ssize_t *body)
{
    int named, parens;
    while (k < words.n && words.v[k]->text.n == 0 && words.v[k]->quoted)  /* a line continuation */
        k++;
    named = sh_bare(words, k, "function");
    k += named;
    if (k >= words.n || words.v[k]->op)
        return NULL;
    parens = empty_parens(words, k + 1);
    if (!named && (!parens || assigning(words.v[k])))
        return NULL;
    *body = k + 1 + 2 * parens;
    return words.v[k];
}

/* The `(` at k opens a function's subshell body, or the `( )` before one. */
int sh_subshell_body(sh_words tokens, Py_ssize_t k)
{
    if (k == 0 || tokens.v[k - 1]->op)
        return 0;
    if (!empty_parens(tokens, k))
        return k > 1 && sh_bare(tokens, k - 2, "function");
    for (k += 2; k < tokens.n && sh_operator(tokens.v[k], ";"); k++)
        ;
    return k < tokens.n && sh_operator(tokens.v[k], "(") && !tokens.v[k]->doubled;
}

static int redirects(const sh_word *word)
{
    return word->op && (sh_chr(word->text, 0, '<') >= 0 || sh_chr(word->text, 0, '>') >= 0);
}

/* The segment, its command word moved ahead of the redirects; 0 when that is hidden. */
int sh_command_first(sh_ctx *cx, sh_words words, sh_words *out)
{
    Py_ssize_t at = 0, start, i;
    while (at + 1 < words.n && words.v[at]->text.n == 0 && words.v[at]->quoted)
        at++;
    start = at;
    while (at + 2 < words.n && redirects(words.v[at]) && !words.v[at + 1]->op)
        at += 2;
    *out = words;
    if (words.v[at]->op && (at > start || redirects(words.v[at])))
        return at + 2 >= words.n;
    if (at == 0)
        return 1;
    if (sh_chr(words.v[at]->text, 0, '=') >= 0)
        return 0;
    if (at == start)
        *out = sh_tail(words, at);
    else {
        *out = sh_slice(words, at, at + 1);
        for (i = start; i < at; i++)
            SH_PUSH(cx, *out, words.v[i]);
        for (i = at + 1; i < words.n; i++)
            SH_PUSH(cx, *out, words.v[i]);
    }
    return 1;
}

/* A compound past the leading reserved words and outside `( … )`: no frame opens for it. */
int sh_hides_compound(sh_words words, Py_ssize_t k)
{
    Py_ssize_t depth = 0;
    if (k < words.n && !words.v[k]->op && !assigning(words.v[k]) && empty_parens(words, k + 1))
        return 1;  /* `NAME ( )`, not `x=$()` or `a=()` */
    for (; k < words.n; k++) {
        const sh_word *word = words.v[k];
        if (word->op) {
            if (sh_is(word->text, "("))
                depth++;
            else if (sh_is(word->text, ")") && depth > 0)
                depth--;
            if (depth == 0 && (sh_is(word->text, "{") || sh_is(word->text, SH_CASE_TEXT)))
                return 1;
        }
        else if (depth == 0 && !word->quoted && sh_in(word->text, "for select function"))
            return 1;
    }
    return 0;
}

/* ---- names ----------------------------------------------------------------- */

static int function_letter(Py_UCS4 c)
{
    return !Py_UNICODE_ISSPACE(c) && !sh_any(c, ";&|<>()'\"`$=\\");
}

static Py_ssize_t past_blanks(sh_str s, Py_ssize_t i)
{
    while (i < s.n && (Py_UNICODE_ISSPACE(s.p[i]) || s.p[i] == '\\'))
        i++;
    return i;
}

/* The names the headers in a quoted string give. */
static void quoted_names(sh_ctx *cx, sh_str s, sh_table *names)
{
    Py_ssize_t i = 0;
    while (i < s.n) {
        Py_ssize_t start = i, end, next, close;
        if (!function_letter(s.p[i])) {
            i++;
            continue;
        }
        for (end = i; end < s.n && function_letter(s.p[end]); end++)
            ;
        i = end;
        /* A header starts the run, or stands behind a brace in it. */
        if (start > 0 && !Py_UNICODE_ISSPACE(s.p[start - 1]) && !sh_any(s.p[start - 1], ";&|()"))
            while (start < end && !sh_any(s.p[start++], "{}"))
                ;
        if (start == end)
            continue;
        next = past_blanks(s, end);
        if (end - start >= 8 && next > end && next < s.n && function_letter(s.p[next])
            && sh_is(sh_cut(s, end - 8, end), "function") && (end - start == 8 || sh_any(s.p[end - 9], "{}"))) {
            for (i = next; i < s.n && function_letter(s.p[i]); i++)
                ;
            sh_insert(cx, names, NULL, sh_cut(s, next, i));
        }
        else if (next < s.n && s.p[next] == '(' && (close = past_blanks(s, next + 1)) < s.n && s.p[close] == ')') {
            sh_insert(cx, names, NULL, sh_cut(s, start, end));
            i = close + 1;
        }
    }
}

/* The names a function header gives, in a quoted string (`bash -c '…'`) too. */
void sh_function_names(sh_ctx *cx, sh_words tokens, sh_table *names)
{
    Py_ssize_t k, body;
    for (k = 0; k < tokens.n; k++) {
        const sh_word *word = tokens.v[k], *name;
        int paren = sh_operator(word, "(");
        if (word->quoted)
            quoted_names(cx, word->text, names);
        else if (((paren && k > 0) || sh_is(word->text, "function"))
                 && (name = sh_function_header(tokens, k - paren, &body)) != NULL)
            sh_insert(cx, names, NULL, name->text);
    }
}

/* ---- bodies ---------------------------------------------------------------- */

/* The segment where the group at segment i's k closes, or -1. */
static Py_ssize_t group_end(sh_segments segments, Py_ssize_t i, Py_ssize_t k)
{
    Py_ssize_t depth = 0, body, j;
    for (; i < segments.n; i++, k = 0) {
        sh_words words = segments.v[i].words;
        while (k < words.n) {
            int keyword = sh_keyword(words, k);
            if (keyword == SH_NO_KEYWORD) {
                if (sh_function_header(words, k, &body) == NULL) {
                    if (sh_hides_compound(words, k))
                        return -1;
                    break;
                }
                k = body;
                continue;
            }
            depth += (keyword == SH_GROUP) - (keyword == SH_GROUP_END);
            if (depth == 0)
                return i;
            if (SH_LOOPS & SH_BIT(keyword))
                for (j = k; j < words.n; j++)
                    if (sh_operator(words.v[j], "{"))
                        return -1;
            if ((SH_CLOSERS | SH_LOOPS | SH_BIT(SH_CASE)) & SH_BIT(keyword))
                break;
            k = sh_past_lead(words, k);
        }
    }
    return -1;
}

/* The segment where the body of the function headed at segment i's k ends, or -1. */
Py_ssize_t sh_function_end(sh_ctx *cx, sh_segments segments, Py_ssize_t i, Py_ssize_t k)
{
    const sh_word *name = sh_function_header(segments.v[i].words, k, &k);
    sh_words body;
    sh_redirects after;
    Py_ssize_t close;
    if (name == NULL || name->quoted || !name->literal || sh_chr(name->text, 0, '=') >= 0
        || sh_declares(name->text))
        return -1;
    if (k == segments.v[i].words.n && i + 1 < segments.n && segments.v[i + 1].op == SH_END) {
        i++;
        k = 0;
    }
    body = sh_tail(segments.v[i].words, k);
    if (body.n == 0 || !body.v[0]->op || body.v[0]->doubled)
        return -1;
    if (sh_is(body.v[0]->text, "{"))
        return group_end(segments, i, k);
    if (!sh_is(body.v[0]->text, "(") || (close = sh_matching_paren(body, 0)) < 0
        || !sh_split_redirects(cx, sh_tail(body, close + 1), &after) || after.operands.n > 0)
        return -1;
    return i;
}
