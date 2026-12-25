/* The shell commands and patches a Codex exec program passes to its tools as literal text. */
#include "sh.h"

PyObject *sh_scan_once;

/* ---- JSON values inside a program -------------------------------------------- */

typedef struct {
    Py_ssize_t *v;
    Py_ssize_t n, cap;
} offsets;

/* Past the JSON string that opens at i; where there is none, ~ the offset that shows it. */
static Py_ssize_t past_string(sh_str s, Py_ssize_t i)
{
    int digits;
    for (i++; i < s.n && s.p[i] >= ' '; i++) {
        if (s.p[i] == '"')
            return i + 1;
        if (s.p[i] != '\\')
            continue;
        if (++i == s.n || !sh_any(s.p[i], "\"\\/bfnrtu"))
            break;
        for (digits = s.p[i] == 'u' ? 4 : 0; digits > 0; digits--)
            if (++i == s.n || !sh_any(s.p[i], "0123456789abcdefABCDEF"))
                return ~i;
    }
    return ~i;
}

static Py_ssize_t past_digits(sh_str s, Py_ssize_t i)
{
    while (i < s.n && sh_digit(s.p[i]))
        i++;
    return i;
}

/* As past_string(), for a number or a name. The Python this replaced took no integer of over 4,300 digits, nor
   the array that held one. */
static Py_ssize_t past_scalar(sh_str s, Py_ssize_t i)
{
    static const char *const names[] = {"null", "true", "false", "NaN", "Infinity", "-Infinity", NULL};
    Py_ssize_t end, k;
    for (k = 0; names[k] != NULL; k++)
        if (sh_starts(sh_from(s, i), names[k]))
            return i + (Py_ssize_t)strlen(names[k]);
    i += s.p[i] == '-';
    end = i < s.n && s.p[i] == '0' ? i + 1 : past_digits(s, i);
    if (end == i)
        return ~i;
    if (end < s.n && s.p[end] == '.' && (k = past_digits(s, end + 1)) > end + 1)
        end = k;
    if (end < s.n && sh_any(s.p[end], "eE")) {
        i = end + 1;
        i += i < s.n && sh_any(s.p[i], "+-");
        if ((k = past_digits(s, i)) > i)
            end = k;
    }
    return end;
}

/* As past_string(), for an array, with the brackets left open there; *strings when it holds strings alone.
   Nothing recurses: the Python this replaced raised at an array nested too deep for its stack. */
static Py_ssize_t past_array(sh_ctx *cx, sh_str s, Py_ssize_t i, offsets *open, int *strings)
{
    enum { OPENED, NEXT, KEY, COLON, DONE } state = COLON;
    *strings = 1;
    open->n = 0;
    while (i < s.n) {
        Py_UCS4 c = s.p[i];
        int object = open->n > 0 && s.p[open->v[open->n - 1]] == '{';
        if (sh_any(c, " \t\n\r")) {
            i++;
            continue;
        }
        if (c == ']' || c == '}') {
            if (object != (c == '}') || (state != OPENED && state != DONE))
                return ~i;
            i++;
            if (--open->n == 0)
                return i;
            state = DONE;
        }
        else if (c == ',' || c == ':') {
            if (state != (c == ',' ? DONE : KEY))
                return ~i;
            i++;
            state = c == ',' ? NEXT : COLON;
        }
        else if (state == KEY || state == DONE || (object && state != COLON && c != '"'))
            return ~i;
        else if (c == '[' || c == '{') {
            *strings &= open->n == 0;
            SH_PUSH(cx, *open, i);
            i++;
            state = OPENED;
        }
        else {
            state = object && state != COLON ? KEY : DONE;
            *strings &= c == '"';
            i = c == '"' ? past_string(s, i) : past_scalar(s, i);
            if (i < 0)
                return i;
        }
    }
    return ~i;
}

/* What `json` decodes the text to, borrowed from the call; NULL when it holds no value. */
static PyObject *decoded(sh_ctx *cx, sh_str text)
{
    PyObject *source = sh_object(text), *found;
    if (source == NULL)
        SH_FAIL(cx);
    found = PyObject_CallFunction(sh_scan_once, "On", source, (Py_ssize_t)0);
    Py_DECREF(source);
    Py_XSETREF(cx->held, found);
    if (found == NULL) {
        if (!PyErr_ExceptionMatches(PyExc_ValueError) && !PyErr_ExceptionMatches(PyExc_StopIteration))
            SH_FAIL(cx);
        PyErr_Clear();
        return NULL;
    }
    if (!PyTuple_Check(found) || PyTuple_GET_SIZE(found) != 2) {
        PyErr_Format(PyExc_TypeError, "scan_once() must return a value and its end, not %T", found);
        SH_FAIL(cx);
    }
    return PyTuple_GET_ITEM(found, 0);
}

/* The string whose JSON literal the text is, an empty one for any other text. */
static sh_str json_string(sh_ctx *cx, sh_str text)
{
    PyObject *value = NULL;
    if (text.n > 0 && text.p[0] == '"' && past_string(text, 0) == text.n)
        value = decoded(cx, text);
    return value != NULL && PyUnicode_Check(value) ? sh_text(cx, value) : sh_cut(text, 0, 0);
}

/* The script that a JSON array of strings gives a shell or, *python set, Python inline; an empty one for none. */
static sh_str inline_script(sh_ctx *cx, sh_str array, int *python)
{
    PyObject *argv = decoded(cx, array);
    const sh_str none = {NULL, 0};
    sh_str program;
    Py_ssize_t i;
    *python = 0;
    if (argv == NULL || !PyList_Check(argv))
        return none;
    for (i = 0; i < PyList_GET_SIZE(argv); i++)
        if (!PyUnicode_Check(PyList_GET_ITEM(argv, i)))
            return none;
    for (i = 1; i + 1 < PyList_GET_SIZE(argv); i++) {
        if (!sh_inline_flag(sh_text(cx, PyList_GET_ITEM(argv, i))))
            continue;
        program = sh_basename(sh_text(cx, PyList_GET_ITEM(argv, 0)));
        if (sh_is_shell(program))
            return sh_text(cx, PyList_GET_ITEM(argv, i + 1));
        /* `python3` with one newline behind it names the interpreter too. */
        program.n -= program.n > 0 && program.p[program.n - 1] == '\n';
        *python = sh_python_name(program);
        return *python ? sh_text(cx, PyList_GET_ITEM(argv, i + 1)) : none;
    }
    return none;
}

/* ---- churn ------------------------------------------------------------------- */

/* Where the next `name:` from *at has a value that starts with opener, or -1. */
static Py_ssize_t next_value(sh_str s, Py_ssize_t *at, const char *name, Py_UCS4 opener)
{
    Py_ssize_t i;
    while ((i = sh_find(s, *at, name)) >= 0) {
        *at = i += (Py_ssize_t)strlen(name);
        i += i < s.n && sh_any(s.p[i], "'\"");
        while (i < s.n && Py_UNICODE_ISSPACE(s.p[i]))
            i++;
        if (i == s.n || s.p[i] != ':')
            continue;
        for (i++; i < s.n && Py_UNICODE_ISSPACE(s.p[i]); i++)
            ;
        if (i < s.n && s.p[i] == opener)
            return i;
    }
    return -1;
}

static void count_script(sh_ctx *cx, sh_str script, int python, sh_churn *total)
{
    if (python)
        sh_count_python(cx, script, 1, total);
    else if (!sh_refused(script.n)) {
        sh_command command = sh_read_command(cx, script);
        sh_churn churn;
        sh_count_repeats(cx, &command);
        churn = sh_count_churn(cx, &command);
        sh_add_lines(&total->added, churn.added, 1);
        sh_add_lines(&total->deleted, churn.deleted, 1);
    }
}

/* The values of `cmd:` and `command:` anywhere in the text, but for those inside a value already read. */
sh_churn sh_program_churn(sh_ctx *cx, sh_str program)
{
    sh_churn total = {0, 0, 0};
    offsets open = {NULL, 0, 0}, failed = open;
    Py_ssize_t at, from, end, past = 0, reached = 0, k = 0;
    sh_pool mark;
    sh_str script;
    int python, strings;
    for (from = 0; (at = next_value(program, &from, "cmd", '"')) >= 0;) {
        if (at < past || (end = past_string(program, at)) < 0)
            continue;
        past = end;
        mark = cx->pool;
        count_script(cx, json_string(cx, sh_cut(program, at, end)), 0, &total);
        sh_release(&cx->pool, mark);
    }
    for (from = past = 0; (at = next_value(program, &from, "command", '[')) >= 0;) {
        if (at < past)
            continue;
        while (k < failed.n && failed.v[k] < at)
            k++;
        if (k < failed.n && failed.v[k] == at)
            continue;  /* it has no end either */
        end = past_array(cx, program, at, &open, &strings);
        if (end < 0) {
            if (~end > reached) {
                offsets spare = failed;
                failed = open;
                open = spare;
                reached = ~end;
                k = 0;
            }
            continue;
        }
        past = end;
        if (!strings)
            continue;
        mark = cx->pool;
        script = inline_script(cx, sh_cut(program, at, end), &python);
        count_script(cx, script, python, &total);
        sh_release(&cx->pool, mark);
    }
    return total;
}

/* ---- targets ------------------------------------------------------------------ */

enum { EXEC_COMMAND, MONITOR, APPLY_PATCH, OTHER };

/* `tools.NAME(` with a first argument, the tokens from start to stop. */
typedef struct {
    int tool;
    Py_ssize_t start, stop;
} tool_call;

typedef struct {
    tool_call *v;
    Py_ssize_t n, cap;
} tool_calls;

static int tool_of(sh_str name)
{
    return sh_is(name, "exec_command") ? EXEC_COMMAND : sh_is(name, "monitor") ? MONITOR
           : sh_is(name, "apply_patch") ? APPLY_PATCH : OTHER;
}

static int token_is(sh_js_tokens tokens, Py_ssize_t i, const char *text)
{
    return i < tokens.n && sh_is(tokens.v[i].text, text);
}

/* The first comma from i that no bracket holds, or stop. */
static Py_ssize_t next_comma(sh_js_tokens tokens, Py_ssize_t i, Py_ssize_t stop)
{
    while (i < stop && !token_is(tokens, i, ","))
        i = tokens.v[i].close + 1;
    return i;
}

static tool_calls find_calls(sh_ctx *cx, sh_js_tokens tokens)
{
    tool_calls calls = {NULL, 0, 0};
    Py_ssize_t i;
    for (i = 0; i + 4 < tokens.n; i++) {
        tool_call call;
        if (!token_is(tokens, i, "tools") || (i > 0 && sh_in(tokens.v[i - 1].text, ". ?."))
            || !token_is(tokens, i + 1, ".") || !token_is(tokens, i + 3, "("))
            continue;
        call.tool = tool_of(tokens.v[i + 2].text);
        call.start = i + 4;
        call.stop = next_comma(tokens, call.start, tokens.v[i + 3].close);
        if (call.tool != OTHER && call.start < call.stop)
            SH_PUSH(cx, calls, call);
    }
    return calls;
}

/* The text of the tokens from start to stop, which are some. */
static sh_str span(sh_js_tokens tokens, Py_ssize_t start, Py_ssize_t stop)
{
    sh_str text = tokens.v[start].text, last = tokens.v[stop - 1].text;
    text.n = last.p + last.n - text.p;
    return text;
}

/* ---- the arguments of a shell call ---- */

enum { CMD, COMMAND, WORKDIR, FIELDS };

/* Which field the key names, a string's quotes aside, or FIELDS. */
static int field_of(sh_str key, int *quotes)
{
    sh_str name = key;
    while (name.n > 0 && sh_any(name.p[0], "'\""))
        name = sh_from(name, 1);
    while (name.n > 0 && sh_any(name.p[name.n - 1], "'\""))
        name.n--;
    *quotes = key.n > name.n + 2;
    return sh_is(name, "cmd") ? CMD : sh_is(name, "command") ? COMMAND : sh_is(name, "workdir") ? WORKDIR : FIELDS;
}

/* Only whitespace, and no comment, stands before the token. */
static int follows(sh_js_tokens tokens, Py_ssize_t i)
{
    const Py_UCS4 *p = tokens.v[i - 1].text.p + tokens.v[i - 1].text.n;
    while (p < tokens.v[i].text.p && Py_UNICODE_ISSPACE(*p))
        p++;
    return p == tokens.v[i].text.p;
}

/* The literal values of the object whose brace is token start; a later spread or computed key may change any. */
static void read_fields(sh_js_tokens tokens, Py_ssize_t start, sh_str fields[FIELDS])
{
    const sh_str none = {NULL, 0};
    Py_ssize_t i, end, close = tokens.v[start].close;
    int field, quotes;
    for (field = 0; field < FIELDS; field++)
        fields[field] = none;
    for (i = start + 1; i < close; i = end + 1) {
        end = next_comma(tokens, i, close);
        if (i == end)
            continue;
        field = field_of(tokens.v[i].text, &quotes);
        if (field < FIELDS && !quotes && i + 1 < end && token_is(tokens, i + 1, ":") && follows(tokens, i + 1)) {
            fields[field] = i + 2 < end ? span(tokens, i + 2, end) : none;
            continue;
        }
        while (i < end && sh_in(tokens.v[i].text, "get set async *"))
            i++;
        if (i == end)
            continue;
        if (sh_in(tokens.v[i].text, "... ["))
            fields[CMD] = fields[COMMAND] = fields[WORKDIR] = none;
        else if ((field = field_of(tokens.v[i].text, &quotes)) < FIELDS)
            fields[field] = none;
    }
}

static void scan_call(sh_ctx *cx, sh_js_tokens tokens, tool_call call, sh_targets *targets)
{
    sh_str fields[FIELDS], script;
    offsets open = {NULL, 0, 0};
    int python, strings;
    sh_command command;
    if (!token_is(tokens, call.start, "{") || tokens.v[call.start].close != call.stop - 1)
        return;
    read_fields(tokens, call.start, fields);
    if (call.tool == EXEC_COMMAND)
        script = json_string(cx, fields[CMD]);
    else {
        script = fields[COMMAND];
        if (script.n == 0 || script.p[0] != '[' || past_array(cx, script, 0, &open, &strings) != script.n || !strings)
            return;
        script = inline_script(cx, script, &python);
    }
    if (sh_refused(script.n))
        return;
    command = sh_read_command(cx, script);
    sh_scan_targets(cx, &command, json_string(cx, fields[WORKDIR]), targets);
}

/* ---- patches ---- */

static void book_written(sh_ctx *cx, sh_targets *targets, sh_str path)
{
    if (path.n > 0)
        sh_book(cx, targets, sh_spelled(cx, targets, path), SH_WRITE);
}

/* The files the patch names; a `Move to` replaces the file of the line before it. */
static void scan_patch(sh_ctx *cx, sh_str patch, sh_targets *targets)
{
    static const char *const operations[] = {"Add File:", "Update File:", "Delete File:", "Move to:", NULL};
    sh_str path = sh_cut(patch, 0, 0);
    Py_ssize_t start, end;
    int k;
    if (!sh_starts(patch, "*** Begin Patch"))
        return;
    for (start = 0; start < patch.n; start = end + 1) {
        sh_str line;
        for (end = start; end < patch.n && !Py_UNICODE_ISLINEBREAK(patch.p[end]); end++)
            ;
        line = sh_cut(patch, start, end);
        if (!sh_starts(line, "*** "))
            continue;
        line = sh_from(line, 4);
        for (k = 0; operations[k] != NULL && !sh_starts(line, operations[k]); k++)
            ;
        if (operations[k] == NULL)
            continue;
        if (operations[k][0] != 'M')
            book_written(cx, targets, path);
        path = sh_strip(sh_from(line, (Py_ssize_t)strlen(operations[k])));
    }
    book_written(cx, targets, path);
}

/* A name declared at the top level as `const NAME = TOKEN;`. */
typedef struct {
    Py_ssize_t declared;
    sh_str literal;
    Py_ssize_t uses, arguments;  /* its tokens, and those that are a patch call's only one */
    int read;
} binding;

static binding *binding_of(const sh_table *names, sh_str name)
{
    sh_slot *slot = sh_js_name_start(name.p[0]) ? sh_lookup(names, NULL, name) : NULL;
    return slot == NULL ? NULL : slot->value;
}

static int only_argument(tool_call call)
{
    return call.tool == APPLY_PATCH && call.stop == call.start + 1;
}

/* The declared names; none where the code in a template may set one. */
static sh_table find_bindings(sh_ctx *cx, sh_js_tokens tokens, tool_calls calls)
{
    sh_table names = {NULL, 0, 0};
    const sh_table none = names;
    binding *found;
    Py_ssize_t i;
    for (i = 0; i + 4 < tokens.n; i = tokens.v[i].close + 1)
        if (sh_in(tokens.v[i].text, "const let var") && sh_js_name_start(tokens.v[i + 1].text.p[0])
            && token_is(tokens, i + 2, "=") && token_is(tokens, i + 4, ";")) {
            sh_slot *slot = sh_insert(cx, &names, NULL, tokens.v[i + 1].text);
            slot->value = found = sh_alloc(cx, 1, sizeof(binding));
            memset(found, 0, sizeof(binding));
            found->declared = i + 1;
            found->literal = tokens.v[i + 3].text;
        }
    if (names.n == 0)
        return none;
    for (i = 0; i < tokens.n; i++) {
        if (tokens.v[i].text.p[0] == '`' && sh_find(tokens.v[i].text, 0, "${") >= 0)
            return none;
        if ((found = binding_of(&names, tokens.v[i].text)) != NULL)
            found->uses++;
    }
    for (i = 0; i < calls.n; i++)
        if (only_argument(calls.v[i]) && (found = binding_of(&names, tokens.v[calls.v[i].start].text)) != NULL)
            found->arguments++;
    return names;
}

/* The literal a patch call is given, itself or by a name with no other use. */
static sh_str patch_literal(sh_js_tokens tokens, tool_call call, const sh_table *names)
{
    sh_str text = tokens.v[call.start].text;
    const sh_str none = {NULL, 0};
    binding *named;
    if (!only_argument(call))
        return none;
    if ((named = binding_of(names, text)) == NULL)
        return text;
    if (named->uses != named->arguments + 1 || named->declared > call.start || named->read)
        return none;
    named->read = 1;  /* reading it again would book nothing new */
    return named->literal;
}

/* Add what the calls in the program's code read and write to targets. */
void sh_program_targets(sh_ctx *cx, sh_str program, sh_targets *targets)
{
    sh_js_tokens tokens = sh_js_lex(cx, program);
    tool_calls calls = find_calls(cx, tokens);
    sh_table names = {NULL, 0, 0};
    Py_ssize_t i;
    for (i = 0; i < calls.n && !only_argument(calls.v[i]); i++)
        ;
    if (i < calls.n)
        names = find_bindings(cx, tokens, calls);
    for (i = 0; i < calls.n; i++) {
        sh_pool mark = cx->pool, scope = cx->scope;
        if (calls.v[i].tool == APPLY_PATCH)
            scan_patch(cx, json_string(cx, patch_literal(tokens, calls.v[i], &names)), targets);
        else
            scan_call(cx, tokens, calls.v[i], targets);
        sh_release(&cx->pool, mark);
        sh_release(&cx->scope, scope);
    }
}
