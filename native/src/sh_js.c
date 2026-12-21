/* The tokens of a Codex exec program, a JavaScript-like text: enough of the language to tell code from text. */
#include "sh.h"

/* What the next token is read as: a `/` where an operand is due starts a regex. */
enum { OPERAND, OPERATOR, MEMBER };
/* The keyword before a `(`, whose `)` ends no operand; `for await (` is a `for`. */
enum { NO_CONTROL, CONTROL, FOR };

typedef struct {
    unsigned char *v;
    Py_ssize_t n, cap;
} bytes;

typedef struct {
    sh_ctx *cx;
    sh_str src;
    int expect, control;
    bytes parens;  /* by open parenthesis, whether a control keyword stood before it */
} lexer;

static lexer start_lexer(sh_ctx *cx, sh_str src)
{
    lexer l;
    memset(&l, 0, sizeof(l));
    l.cx = cx;
    l.src = src;
    return l;
}

/* ---- characters ------------------------------------------------------------ */

static int line_end(Py_UCS4 c)
{
    return c == '\n' || c == '\r' || c == 0x2028 || c == 0x2029;
}

/* `[\w$]` */
static int name_part(Py_UCS4 c)
{
    return sh_word_char(c) || c == '$';
}

int sh_js_name_start(Py_UCS4 c)
{
    return name_part(c) && !Py_UNICODE_ISDECIMAL(c);
}

/* Past whitespace and comments, or -1 in a block comment without an end. */
static Py_ssize_t trivia_end(sh_str s, Py_ssize_t i)
{
    for (; i < s.n; i++) {
        if (Py_UNICODE_ISSPACE(s.p[i]))
            continue;
        if (s.p[i] != '/' || i + 1 == s.n || !sh_any(s.p[i + 1], "/*"))
            break;
        if (s.p[i + 1] == '*') {
            if ((i = sh_find(s, i + 2, "*/")) < 0)
                return -1;
            i++;
        }
        else
            while (i + 1 < s.n && !line_end(s.p[i]))
                i++;
    }
    return i;
}

/* ---- literals, whose ends are -1 where the text has none -------------------- */

static Py_ssize_t quoted_end(sh_str s, Py_ssize_t i)
{
    Py_UCS4 quote = s.p[i];
    for (i++; i < s.n && !line_end(s.p[i]); i++) {
        if (s.p[i] == quote)
            return i + 1;
        i += s.p[i] == '\\';
    }
    return -1;
}

/* A `/` in a character class ends nothing. */
static Py_ssize_t regex_end(sh_str s, Py_ssize_t i)
{
    int in_class = 0;
    for (i++; i < s.n && !line_end(s.p[i]); i++) {
        Py_UCS4 c = s.p[i];
        if (c == '/' && !in_class) {
            for (i++; i < s.n && name_part(s.p[i]); i++)
                ;
            return i;
        }
        in_class = c == '[' || (in_class && c != ']');
        i += c == '\\';
    }
    return -1;
}

static Py_ssize_t consume(lexer *l, Py_ssize_t i);

/* The templates and the braces nested in it are a stack, not recursion: consume() never meets a "`" here. */
static Py_ssize_t template_end(lexer *outer, Py_ssize_t i)
{
    lexer l = start_lexer(outer->cx, outer->src);
    bytes open = {NULL, 0, 0};
    sh_str s = l.src;
    SH_PUSH(l.cx, open, '`');
    for (i++; i < s.n;) {
        Py_UCS4 c;
        if (open.v[open.n - 1] == '`') {
            c = s.p[i++];
            if (c == '\\')
                i++;
            else if (c == '$' && i < s.n && s.p[i] == '{') {
                SH_PUSH(l.cx, open, '{');
                l.expect = OPERAND;
                i++;
            }
            else if (c == '`') {
                if (--open.n == 0)
                    return i;
                l.expect = OPERATOR;
            }
            continue;
        }
        i = trivia_end(s, i);
        if (i < 0 || i == s.n)
            return -1;
        c = s.p[i];
        if (c == '{' || c == '`') {
            SH_PUSH(l.cx, open, (unsigned char)c);
            l.expect = OPERAND;
            i++;
        }
        else if (c == '}') {
            open.n--;
            l.expect = OPERATOR;
            i++;
        }
        else if ((i = consume(&l, i)) < 0)
            return -1;
    }
    return -1;
}

/* ---- tokens ---------------------------------------------------------------- */

/* The length of the punctuator the text starts with, or 0. */
static Py_ssize_t punctuator(sh_str s)
{
    static const char *const longer[] = {"...", ">>>=", "===", "!==", ">>>", "**=", "<<=", ">>=", "&&=", "||=", "?" "?=",
                                         "++", "--", "**", "<<", ">>", "&&", "||", "??", "=>", NULL};
    int i;
    if (!sh_any(s.p[0], "{}()[].;,<>+-*/%&|^!~?:="))
        return 0;
    if (s.n == 1 || !sh_any(s.p[1], ".=+-*<>&|?"))
        return 1;
    if (sh_starts(s, "?.") && !(s.n > 2 && sh_digit(s.p[2])))
        return 2;
    for (i = 0; longer[i] != NULL; i++)
        if (sh_starts(s, longer[i]))
            return (Py_ssize_t)strlen(longer[i]);
    return 1 + (s.p[1] == '=' && sh_any(s.p[0], "<>!=+-*/%&|^"));
}

/* The end of the token at i, or -1; what the one behind it is read as goes to l->expect. */
static Py_ssize_t token_end(lexer *l, Py_ssize_t i)
{
    sh_str s = l->src;
    Py_UCS4 c = s.p[i];
    Py_ssize_t end = i + 1, length;
    int expect = l->expect;
    l->expect = OPERATOR;
    if (c == '`')
        return template_end(l, i);
    if (c == '"' || c == '\'')
        return quoted_end(s, i);
    if (c == '/' && expect == OPERAND)
        return regex_end(s, i);
    if (sh_digit(c)) {
        while (end < s.n && (sh_name_char(s.p[end]) || s.p[end] == '.'))
            end++;
        return end;
    }
    if (sh_js_name_start(c)) {
        while (end < s.n && name_part(s.p[end]))
            end++;
        if (expect != MEMBER
            && sh_in(sh_cut(s, i, end), "return throw case delete void typeof instanceof in of yield await new"))
            l->expect = OPERAND;
        return end;
    }
    length = punctuator(sh_from(s, i));
    if (length == 0)
        return end;
    if (sh_starts(sh_from(s, i), "++") || sh_starts(sh_from(s, i), "--"))
        l->expect = expect;
    else if ((c == '.' && length == 1) || (c == '?' && length == 2 && s.p[i + 1] == '.'))
        l->expect = MEMBER;
    else if (!sh_any(c, "}])"))
        l->expect = OPERAND;
    return i + length;
}

/* token_end(), with the `)` of a control keyword's condition ending no operand. */
static Py_ssize_t consume(lexer *l, Py_ssize_t i)
{
    int member = l->expect == MEMBER, control = l->control;
    Py_ssize_t end = token_end(l, i);
    sh_str token;
    if (end < 0)
        return end;
    token = sh_cut(l->src, i, end);
    l->control = NO_CONTROL;
    if (sh_is(token, "("))
        SH_PUSH(l->cx, l->parens, control != NO_CONTROL);
    else if (sh_is(token, ")")) {
        if (l->parens.n > 0 && l->parens.v[--l->parens.n])
            l->expect = OPERAND;
    }
    else if (sh_is(token, "for") || (control == FOR && sh_is(token, "await")))
        l->control = member ? NO_CONTROL : FOR;
    else if (!member && sh_in(token, "if while with switch catch"))
        l->control = CONTROL;
    return end;
}

/* The program's tokens without its comments; none when a literal, a comment or a bracket has no end. */
sh_js_tokens sh_js_lex(sh_ctx *cx, sh_str program)
{
    const sh_js_tokens none = {NULL, 0, 0};
    sh_js_tokens tokens = none;
    lexer l = start_lexer(cx, program);
    struct {
        Py_ssize_t *v;
        Py_ssize_t n, cap;
    } open = {NULL, 0, 0};
    Py_ssize_t i = 0, end;
    while ((i = trivia_end(program, i)) >= 0 && i < program.n) {
        sh_js_token token;
        Py_UCS4 c = program.p[i];
        if ((end = consume(&l, i)) < 0)
            return none;
        token.text = sh_cut(program, i, end);
        token.close = tokens.n;
        if (sh_any(c, "{[("))
            SH_PUSH(cx, open, tokens.n);
        else if (sh_any(c, "}])")) {
            sh_js_token *opener = open.n > 0 ? &tokens.v[open.v[--open.n]] : NULL;
            if (opener == NULL || !sh_is(opener->text, c == '}' ? "{" : c == ']' ? "[" : "("))
                return none;
            opener->close = tokens.n;
        }
        SH_PUSH(cx, tokens, token);
        i = end;
    }
    return i < 0 || open.n > 0 ? none : tokens;
}
