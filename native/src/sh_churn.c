/* A command's line churn, and whether it stands after a later stage fails. */
#include "sh.h"

PyObject *sh_python_scan;

/* ---- churn ---------------------------------------------------------------- */

/* Add times runs of a body's lines, short of an overflow. */
void sh_add_lines(Py_ssize_t *total, Py_ssize_t count, Py_ssize_t times)
{
    if (times > 0 && count > (PY_SSIZE_T_MAX - *total) / times)
        *total = PY_SSIZE_T_MAX;
    else
        *total += count * times;
}

/* The hunk lines of a diff body; `+++` and `---` name its files. */
static void count_diff(sh_str body, Py_ssize_t times, sh_churn *churn)
{
    Py_ssize_t start, end, added = 0, deleted = 0;
    for (start = 0; start < body.n; start = end + 1) {
        sh_str line;
        end = sh_chr(body, start, '\n');
        if (end < 0)
            end = body.n;
        line = sh_cut(body, start, end);
        added += sh_starts(line, "+") && !sh_starts(line, "+++");
        deleted += sh_starts(line, "-") && !sh_starts(line, "---");
    }
    sh_add_lines(&churn->added, added, times);
    sh_add_lines(&churn->deleted, deleted, times);
}

/* The bound reader's (added, deleted, paths, whether an addition has no known size), borrowed from the call. */
PyObject *sh_read_python(sh_ctx *cx, sh_str source)
{
    PyObject *text = sh_object(source), *result;
    Py_ssize_t i;
    int fits;
    if (text == NULL)
        SH_FAIL(cx);
    if (sh_python_scan == NULL)
        PyErr_SetString(PyExc_RuntimeError, "bind() registered no Python reader");
    result = sh_python_scan ? PyObject_CallOneArg(sh_python_scan, text) : NULL;
    Py_DECREF(text);
    Py_XSETREF(cx->held, result);
    if (result == NULL)
        SH_FAIL(cx);
    fits = PyTuple_Check(result) && PyTuple_GET_SIZE(result) == 4 && PyLong_Check(PyTuple_GET_ITEM(result, 0))
           && PyLong_Check(PyTuple_GET_ITEM(result, 1)) && PyTuple_Check(PyTuple_GET_ITEM(result, 2))
           && PyBool_Check(PyTuple_GET_ITEM(result, 3));
    for (i = 0; fits && i < PyTuple_GET_SIZE(PyTuple_GET_ITEM(result, 2)); i++)
        fits = PyUnicode_Check(PyTuple_GET_ITEM(PyTuple_GET_ITEM(result, 2), i));
    if (!fits) {
        PyErr_SetString(PyExc_TypeError, "the Python reader must return (int, int, tuple of str, bool)");
        SH_FAIL(cx);
    }
    return result;
}

void sh_count_python(sh_ctx *cx, sh_str source, Py_ssize_t times, sh_churn *churn)
{
    PyObject *result = sh_read_python(cx, source);
    Py_ssize_t added = PyLong_AsSsize_t(PyTuple_GET_ITEM(result, 0));
    Py_ssize_t deleted = PyLong_AsSsize_t(PyTuple_GET_ITEM(result, 1));
    if (PyErr_Occurred())
        SH_FAIL(cx);
    sh_add_lines(&churn->added, added, times);
    sh_add_lines(&churn->deleted, deleted, times);
    churn->unknown |= PyTuple_GET_ITEM(result, 3) == Py_True;
}

/* The churn of a split and tokenized command. */
sh_churn sh_count_churn(sh_ctx *cx, const sh_command *command)
{
    sh_churn churn = {0, 0, 0}, effects = {0, 0, 0};
    sh_strs scripts;
    Py_ssize_t i, k;
    for (i = 0; i < command->heredocs.n; i++) {
        const sh_heredoc *heredoc = &command->heredocs.v[i];
        Py_ssize_t lines = heredoc->body.n > 0;
        if (heredoc->kind == SH_PATCH)
            count_diff(heredoc->body, heredoc->repeats, &churn);
        else if (heredoc->kind == SH_PYTHON)
            sh_count_python(cx, heredoc->body, heredoc->repeats, &churn);
        else if (heredoc->kind == SH_FILE) {
            for (k = 0; (k = sh_chr(heredoc->body, k, '\n')) >= 0; k++)
                lines++;
            sh_add_lines(&churn.added, lines, heredoc->repeats);
        }
    }
    scripts = sh_dash_c_sources(cx, command->rest);
    for (i = 0; i < scripts.n; i++)
        sh_count_python(cx, scripts.v[i], 1, &churn);
    sh_count_effects(cx, command->tokens, &effects);
    sh_add_lines(&churn.added, effects.added, 1);
    sh_add_lines(&churn.deleted, effects.deleted, 1);
    /* A write of unknown size is one line, unless other lines are known. */
    if (churn.added == 0 && (churn.unknown || effects.unknown))
        churn.added = 1;
    return churn;
}

/* ---- churn of a failed command --------------------------------------------- */

/* A redirect as shlex leaves it: `>&2`, `2>&1`, `<<EOF`, `2<f.txt`. */
static int redirect_token(sh_str token)
{
    Py_ssize_t digits = 0, i;
    while (digits < token.n && sh_digit(token.p[digits]))
        digits++;
    if (digits == token.n || !sh_any(token.p[digits], "<>"))
        return 0;
    i = digits + 1;
    i += i < token.n && token.p[i] == (token.p[digits] == '>' ? (Py_UCS4)'>' : (Py_UCS4)'&');
    i += i < token.n && sh_any(token.p[i], "&|");
    while (i < token.n && (sh_digit(token.p[i]) || token.p[i] == '-'))
        i++;
    if (i == token.n)
        return 1;
    if (token.p[digits] != '<')
        return 0;
    /* An input target; behind `<<` a tag, which may hold any other character. */
    for (i = digits + 1; i < token.n; i++)
        if (Py_UNICODE_ISSPACE(token.p[i]) || (!sh_starts(token, "<<") && sh_any(token.p[i], ";&|")))
            return 0;
    return 1;
}

static void add_target(sh_ctx *cx, sh_strs *targets, sh_str target)
{
    if (sh_file_target(target))
        SH_PUSH(cx, *targets, target);
}

/* The files a heredoc opener's line writes its body to. */
static void add_targets(sh_ctx *cx, sh_str context, sh_strs *targets)
{
    Py_ssize_t at = 0, i;
    sh_str target;
    sh_strs tokens = {NULL, 0, 0};
    Py_UCS4 *out;
    int more, seen_tee = 0;
    while (sh_redirect_target(context, &at, &target))
        add_target(cx, targets, target);
    if (!sh_names(context, "tee"))
        return;
    out = sh_alloc(cx, context.n, sizeof(Py_UCS4));
    at = 0;
    while ((more = sh_shlex(context, &at, out, &target)) > 0) {
        SH_PUSH(cx, tokens, target);
        out += target.n;
    }
    if (more < 0)
        return;
    for (i = 0; i < tokens.n; i++) {
        target = tokens.v[i];
        if (seen_tee && target.n > 0 && target.p[0] != '-') {
            if (sh_in(target, SH_STAGE_OPERATORS))
                return;
            if (!redirect_token(target))
                add_target(cx, targets, target);
        }
        seen_tee |= sh_is(sh_basename(target), "tee");
    }
}

/* Two stages of the command do something: another one can have failed. */
static int has_other_stage(sh_str rest)
{
    Py_ssize_t i, stages = 0;
    int blank = 1;
    for (i = 0; i < rest.n; i++) {
        Py_UCS4 c = rest.p[i];
        if (c == ';' || c == '|' || c == '\n')
            blank = 1;
        else if (c == '&' && i + 1 < rest.n && rest.p[i + 1] == '&') {
            blank = 1;
            i++;
        }
        else if (blank && !Py_UNICODE_ISSPACE(c)) {
            blank = 0;
            stages++;
        }
    }
    return stages >= 2;
}

/* The directory a `cannot create directory 'x'` line names, or an empty one. */
static sh_str refused_directory(sh_str line)
{
    static const char marker[] = "cannot create directory ";
    const Py_ssize_t length = (Py_ssize_t)sizeof(marker) - 1;
    Py_ssize_t i, start, end;
    for (i = 0; (i = sh_find(line, i, marker)) >= 0; i++) {
        start = i + length + 1;
        if (start > line.n || !sh_any(line.p[start - 1], "`'\""))
            continue;
        for (end = start; end < line.n && !sh_any(line.p[end], "'`\""); end++)
            ;
        if (end > start)
            return sh_cut(line, start, end);
    }
    return sh_cut(line, 0, 0);
}

/* The error lines that report a write failing. */
static sh_strs failure_lines(sh_ctx *cx, sh_str text)
{
    sh_strs found = {NULL, 0, 0};
    Py_ssize_t start, end;
    for (start = 0; start < text.n; start = end + 1) {
        sh_str line;
        for (end = start; end < text.n && !Py_UNICODE_ISLINEBREAK(text.p[end]); end++)
            ;
        line = sh_cut(text, start, end);
        if (sh_find(line, 0, "No such file or directory") >= 0 || sh_find(line, 0, "Permission denied") >= 0
            || sh_find(line, 0, "Is a directory") >= 0 || sh_find(line, 0, "cannot create") >= 0)
            SH_PUSH(cx, found, line);
    }
    return found;
}

/* One of the lines holds name, in time linear in both (Knuth-Morris-Pratt). */
static int lines_name(sh_ctx *cx, sh_strs lines, sh_str name)
{
    Py_ssize_t *border, i, k = 0, l;
    if (name.n == 0)
        return lines.n > 0;
    border = sh_alloc(cx, name.n, sizeof(Py_ssize_t));
    border[0] = 0;
    for (i = 1; i < name.n; i++) {
        while (k > 0 && name.p[i] != name.p[k])
            k = border[k - 1];
        k += name.p[i] == name.p[k];
        border[i] = k;
    }
    for (l = 0; l < lines.n; l++)
        for (i = k = 0; i < lines.v[l].n; i++) {
            while (k > 0 && lines.v[l].p[i] != name.p[k])
                k = border[k - 1];
            k += lines.v[l].p[i] == name.p[k];
            if (k == name.n)
                return 1;
        }
    return 0;
}

static int below(sh_str path, sh_str directory)
{
    while (directory.n > 0 && directory.p[directory.n - 1] == '/')
        directory.n--;
    return path.n > directory.n && path.p[directory.n] == '/'
           && sh_same(sh_cut(path, 0, directory.n), directory);
}

/* The error text says that writing one of the targets failed. */
static int write_failed(sh_ctx *cx, sh_strs targets, sh_str text)
{
    sh_strs lines;
    Py_ssize_t i, k;
    if (sh_find(text, 0, "No space left on device") >= 0 || sh_find(text, 0, "Read-only file system") >= 0)
        return 1;
    lines = failure_lines(cx, text);
    for (i = 0; i < targets.n; i++)
        if (lines_name(cx, lines, sh_basename(targets.v[i])))
            return 1;
    for (k = 0; k < lines.n; k++) {
        sh_str directory = refused_directory(lines.v[k]);
        for (i = 0; directory.n > 0 && i < targets.n; i++)
            if (below(targets.v[i], directory))
                return 1;
    }
    return 0;
}

/* The exit status is the last stage's: a heredoc written before that stands. */
int sh_survives_error(sh_ctx *cx, sh_str command, PyObject *error_text)
{
    sh_command split = sh_split_heredocs(cx, command);
    sh_strs targets = {NULL, 0, 0};
    Py_ssize_t i, line = -1;
    for (i = 0; i < split.heredocs.n; i++) {
        const sh_heredoc *heredoc = &split.heredocs.v[i];
        if (heredoc->kind == SH_FILE && heredoc->body.n > 0 && heredoc->line != line) {
            line = heredoc->line;
            add_targets(cx, heredoc->context, &targets);
        }
    }
    return targets.n > 0 && has_other_stage(split.rest) && !write_failed(cx, targets, sh_text(cx, error_text));
}
