/* `case` statements: the patterns leave the tokens, marker operators show the arms. */
#include "sh.h"

/* Where no command starts: a case's WORD, a test, an array. */
enum { NOWHERE, UNTIL_IN, UNTIL_TESTED, UNTIL_PAREN };

/* An open `(` or `case`, and the state after its close. */
typedef struct {
    int is_case, lead, until;
    int tested;     /* an arm ended in `;;&`, so any later one may run after it */
    Py_ssize_t at;  /* output before it */
} opening;

typedef struct {
    sh_words tokens, out;
    Py_ssize_t i;
    struct {
        opening *v;
        Py_ssize_t n, cap;
    } opened;
    int lead;   /* a reserved word may stand here */
    int until;
    sh_word *end, *close, *start, *stop;  /* `;`, `)` and the marks around a case */
} marking;

static sh_word *mark(sh_ctx *cx, const char *text)
{
    sh_word *word = sh_new_word(cx, sh_ascii(cx, text), 1);
    word->op = 1;
    return word;
}

static int in_case(const marking *m)
{
    return m->opened.n > 0 && m->opened.v[m->opened.n - 1].is_case;
}

static void open_at(sh_ctx *cx, marking *m, int is_case, int lead, int until)
{
    opening opened;
    opened.is_case = is_case;
    opened.lead = lead;
    opened.until = until;
    opened.tested = 0;
    opened.at = m->out.n;
    SH_PUSH(cx, m->opened, opened);
}

/* A newline, or a line continuation (an empty word) before a word. */
static int blank(sh_words tokens, Py_ssize_t i)
{
    const sh_word *word = tokens.v[i];
    if (word->op)
        return sh_is(word->text, ";") && !word->arm_end;
    return word->text.n == 0 && i + 1 < tokens.n && !tokens.v[i + 1]->op;
}

/* Past the `)` of the pattern at i; -1 unless it is words and `|`. */
static Py_ssize_t past_pattern(sh_words tokens, Py_ssize_t i)
{
    if (i < tokens.n && sh_operator(tokens.v[i], "("))
        i++;
    for (;;) {
        Py_ssize_t start = i, words = 0;
        for (; i < tokens.n && (!tokens.v[i]->op || sh_operator(tokens.v[i], "{ }")); i++)
            words += tokens.v[i]->text.n > 0;
        if (i == start || words > 1 || i == tokens.n || !sh_operator(tokens.v[i], "| )"))
            return -1;
        if (sh_is(tokens.v[i++]->text, ")"))
            return i;
    }
}

static void close_case(sh_ctx *cx, marking *m)
{
    m->opened.n--;
    SH_PUSH(cx, m->out, m->end);
    SH_PUSH(cx, m->out, m->stop);
    m->until = NOWHERE;
    m->lead = 1;
}

/* The arm at i, or the `esac`; 0 at a pattern that cannot be read. */
static int take_arm(sh_ctx *cx, marking *m, const char *text)
{
    Py_ssize_t end;
    while (m->i < m->tokens.n && blank(m->tokens, m->i))
        m->i++;
    if (sh_bare(m->tokens, m->i, "esac")) {
        m->i++;
        close_case(cx, m);
        return 1;
    }
    if ((end = past_pattern(m->tokens, m->i)) < 0)
        return 0;
    m->i = end;
    m->until = NOWHERE;
    m->lead = 1;
    SH_PUSH(cx, m->out, m->end);
    SH_PUSH(cx, m->out, mark(cx, text));
    return 1;
}

/* The arm behind the `;;`, `;&` or `;;&` whose first `;` is read. */
static int next_arm(sh_ctx *cx, marking *m)
{
    opening *held = &m->opened.v[m->opened.n - 1];
    const sh_word *next = m->i < m->tokens.n ? m->tokens.v[m->i] : NULL;
    int twice = next != NULL && sh_is(next->text, ";"), falls;
    falls = m->i + twice < m->tokens.n && sh_is(m->tokens.v[m->i + twice]->text, "&") && (!twice || next->arm_end);
    if (!falls && (!twice || next->arm_end))
        return 0;
    m->i += twice + falls;
    held->tested |= twice && falls;
    return take_arm(cx, m, falls || held->tested ? SH_FALL_TEXT : SH_ARM_TEXT);
}

static const sh_word *prior(const marking *m)
{
    return m->i > 1 ? m->tokens.v[m->i - 2] : m->end;
}

static int ends_in(sh_str text, const char *set)
{
    return text.n > 0 && sh_any(text.p[text.n - 1], set);
}

static int take_group(sh_ctx *cx, marking *m, sh_word *word)
{
    const sh_word *before = prior(m);
    int runs = before->op ? ends_in(before->text, "<>") : ends_in(before->expansion, "$");
    int array = !before->op && ends_in(before->text, "=") && !m->lead;
    if (m->until == UNTIL_IN && !runs)
        return 0;
    open_at(cx, m, 0, !(runs || m->until || array), m->until);
    if (runs)
        m->until = NOWHERE;
    else if (m->until == NOWHERE && array)
        m->until = UNTIL_PAREN;
    m->lead = m->until == NOWHERE;
    SH_PUSH(cx, m->out, word);
    return 1;
}

static int take_operator(sh_ctx *cx, marking *m, sh_word *word)
{
    if (sh_is(word->text, ")")) {
        if (in_case(m))
            return 0;
        m->lead = m->until = 0;
        if (m->opened.n > 0) {
            m->opened.n--;
            m->lead = m->opened.v[m->opened.n].lead;
            m->until = m->opened.v[m->opened.n].until;
        }
    }
    else if (word->arm_end && m->until == NOWHERE && in_case(m))
        return next_arm(cx, m);
    else if (!sh_in(word->text, "{ }"))
        m->lead = m->until == NOWHERE
                  && (sh_in(word->text, SH_STAGE_OPERATORS " |& & " SH_ARM_TEXT " " SH_FALL_TEXT)
                      || sh_is(word->text, SH_ESAC_TEXT));
    SH_PUSH(cx, m->out, word);
    return 1;
}

static void take_word(sh_ctx *cx, marking *m, sh_word *word)
{
    if (word->quoted)
        m->lead = m->lead && word->text.n == 0;  /* a line continuation */
    else if (m->until != NOWHERE) {
        if (m->until == UNTIL_TESTED && sh_is(word->text, "]]")) {
            m->until = NOWHERE;
            m->lead = 1;
        }
    }
    else if (m->lead) {
        const sh_word *before = prior(m);
        if (sh_is(word->text, "case")) {
            open_at(cx, m, 1, 1, NOWHERE);
            SH_PUSH(cx, m->out, m->start);
            m->until = UNTIL_IN;
            return;
        }
        if (sh_is(word->text, "esac") && in_case(m)) {
            close_case(cx, m);
            return;
        }
        if (sh_is(word->text, "[["))
            m->until = UNTIL_TESTED;
        m->lead = ((SH_LEADS | SH_BIT(SH_FI) | SH_BIT(SH_DONE)) & SH_BIT(sh_keyword_of(word->text))) != 0
                  || sh_in(word->text, "function coproc") || sh_in(before->text, "function coproc")
                  || (sh_in(word->text, "-p --") && sh_in(before->text, "time -p --"));
    }
    SH_PUSH(cx, m->out, word);
}

/* A case's one WORD, and its `in`. */
static int take_header(sh_ctx *cx, marking *m, sh_word *word)
{
    int first = m->out.v[m->out.n - 1] == m->start;
    if (!first && blank(m->tokens, m->i - 1))
        return 1;
    if (first || prior(m)->glued) {
        SH_PUSH(cx, m->out, word);
        return !word->op || sh_in(word->text, "{ }");
    }
    return sh_bare(m->tokens, m->i - 1, "in") && take_arm(cx, m, SH_ARM_TEXT);
}

/* `case W in P) LIST ;; … esac` as `CASE W ; ARM LIST ; … ; ESAC`; any other ends the tokens before it. */
sh_words sh_mark_cases(sh_ctx *cx, sh_words tokens)
{
    marking m;
    Py_ssize_t depth, k;
    int fits = 1;
    memset(&m, 0, sizeof(m));
    m.tokens = tokens;
    m.lead = 1;
    m.end = mark(cx, ";");
    m.close = mark(cx, ")");
    m.start = mark(cx, SH_CASE_TEXT);
    m.stop = mark(cx, SH_ESAC_TEXT);
    while (fits && m.i < tokens.n) {
        sh_word *word = tokens.v[m.i++];
        if (sh_operator(word, "("))
            fits = take_group(cx, &m, word);
        else if (m.until == UNTIL_IN)
            fits = take_header(cx, &m, word);
        else if (word->op)
            fits = take_operator(cx, &m, word);
        else
            take_word(cx, &m, word);
    }
    for (depth = 0; depth < m.opened.n; depth++)
        if (m.opened.v[depth].is_case) {
            m.out.n = m.opened.v[depth].at;
            for (k = 0; k < depth; k++)
                SH_PUSH(cx, m.out, m.close);
            break;
        }
    return m.out;
}
