/* claudit_shell: the module and its entry points. */
#include "sh.h"

PyObject *sh_urlsplit, *sh_ntpath;

/* Its own frame: a local of the function calling setjmp is indeterminate after a jump. */
static PyObject *guarded(sh_ctx *cx, PyObject *(*body)(sh_ctx *cx, PyObject *const *args), PyObject *const *args)
{
    if (setjmp(cx->fail) != 0)
        return NULL;
    return body(cx, args);
}

static PyObject *run(PyObject *(*body)(sh_ctx *cx, PyObject *const *args), PyObject *const *args)
{
    sh_ctx cx;
    PyObject *result;
    memset(&cx.pool, 0, sizeof(cx.pool));
    cx.scratch = cx.scope = cx.kept = cx.pool;
    cx.held = NULL;
    cx.expanded = cx.braced = 0;
    result = guarded(&cx, body, args);
    sh_free(&cx);
    return result;
}

static int is_text(const char *function, PyObject *arg)
{
    if (PyUnicode_Check(arg))
        return 1;
    PyErr_Format(PyExc_TypeError, "%s() takes str, not %T", function, arg);
    return 0;
}

static int refused(PyObject *command)
{
    return sh_refused(PyUnicode_GET_LENGTH(command));
}

static PyObject *m_bind(PyObject *module, PyObject *python_scan)
{
    (void)module;
    if (!PyCallable_Check(python_scan)) {
        PyErr_SetString(PyExc_TypeError, "bind() takes a callable");
        return NULL;
    }
    Py_XSETREF(sh_python_scan, Py_NewRef(python_scan));
    Py_RETURN_NONE;
}

static PyObject *run_churn(sh_ctx *cx, PyObject *const *args)
{
    sh_command command = sh_read_command(cx, sh_text(cx, args[0]));
    sh_churn churn;
    sh_count_repeats(cx, &command);
    churn = sh_count_churn(cx, &command);
    return Py_BuildValue("(nn)", churn.added, churn.deleted);
}

static PyObject *m_churn(PyObject *module, PyObject *command)
{
    (void)module;
    if (!is_text("churn", command))
        return NULL;
    return refused(command) ? Py_BuildValue("(ii)", 0, 0) : run(run_churn, &command);
}

/* Give the tuple in cx->held an item, which it owns from here. */
static void put(sh_ctx *cx, Py_ssize_t at, PyObject *item)
{
    if (item == NULL)
        SH_FAIL(cx);
    PyTuple_SET_ITEM(cx->held, at, item);
}

static void put_paths(sh_ctx *cx, Py_ssize_t at, const sh_path_list *paths)
{
    PyObject *list = PyList_New(paths->n);
    Py_ssize_t i;
    put(cx, at, list);
    for (i = 0; i < paths->n; i++) {
        sh_pool mark = cx->pool;
        PyObject *text = sh_object(sh_path_text(cx, paths->v[i]));
        if (text == NULL)
            SH_FAIL(cx);
        PyList_SET_ITEM(list, i, text);
        sh_release(&cx->pool, mark);
    }
}

static PyObject *kind_name(int kind)
{
    if (kind == SH_NO_KIND)
        return Py_NewRef(Py_None);
    return PyUnicode_FromString(kind == SH_SLICE ? "slice" : "whole");
}

/* (kind, reads, writes), behind the churn's (added, deleted) when there is one. */
static PyObject *access_row(sh_ctx *cx, const sh_targets *targets, const sh_churn *churn)
{
    Py_ssize_t at = churn == NULL ? 0 : 2;
    PyObject *row = PyTuple_New(at + 3);
    Py_XSETREF(cx->held, row);
    if (row == NULL)
        SH_FAIL(cx);
    if (churn != NULL) {
        put(cx, 0, PyLong_FromSsize_t(churn->added));
        put(cx, 1, PyLong_FromSsize_t(churn->deleted));
    }
    put(cx, at, kind_name(targets->kind));
    put_paths(cx, at + 1, &targets->reads);
    put_paths(cx, at + 2, &targets->writes);
    cx->held = NULL;
    return row;
}

static PyObject *run_scan(sh_ctx *cx, PyObject *const *args)
{
    sh_command command = sh_read_command(cx, sh_text(cx, args[0]));
    sh_targets targets;
    memset(&targets, 0, sizeof(targets));
    sh_scan_targets(cx, &command, sh_text(cx, args[1]), &targets);
    return access_row(cx, &targets, NULL);
}

static PyObject *run_analyze(sh_ctx *cx, PyObject *const *args)
{
    sh_command command = sh_read_command(cx, sh_text(cx, args[0]));
    sh_targets targets;
    sh_churn churn;
    memset(&targets, 0, sizeof(targets));
    sh_count_repeats(cx, &command);
    churn = sh_count_churn(cx, &command);
    sh_scan_targets(cx, &command, sh_text(cx, args[1]), &targets);
    return access_row(cx, &targets, &churn);
}

static PyObject *m_scan(PyObject *module, PyObject *const *args, Py_ssize_t nargs)
{
    PyObject *command = nargs > 0 ? args[0] : NULL, *both[2], *result;
    (void)module;
    if (nargs < 1 || nargs > 2) {
        PyErr_SetString(PyExc_TypeError, "scan() takes one or two arguments");
        return NULL;
    }
    if (!is_text("scan", command) || (nargs == 2 && !is_text("scan", args[1])))
        return NULL;
    if (refused(command))
        return Py_BuildValue("(O[][])", Py_None);
    both[0] = command;
    both[1] = nargs == 2 ? Py_NewRef(args[1]) : PyUnicode_New(0, 0);
    if (both[1] == NULL)
        return NULL;
    result = run(run_scan, both);
    Py_DECREF(both[1]);
    return result;
}

static PyObject *m_analyze(PyObject *module, PyObject *const *args, Py_ssize_t nargs)
{
    (void)module;
    if (nargs != 2) {
        PyErr_SetString(PyExc_TypeError, "analyze() takes exactly two arguments");
        return NULL;
    }
    if (!is_text("analyze", args[0]) || !is_text("analyze", args[1]))
        return NULL;
    return refused(args[0]) ? Py_BuildValue("(iiO[][])", 0, 0, Py_None) : run(run_analyze, args);
}

static PyObject *run_program_churn(sh_ctx *cx, PyObject *const *args)
{
    sh_churn churn = sh_program_churn(cx, sh_text(cx, args[0]));
    return Py_BuildValue("(nn)", churn.added, churn.deleted);
}

static PyObject *m_program_churn(PyObject *module, PyObject *program)
{
    (void)module;
    return is_text("program_churn", program) ? run(run_program_churn, &program) : NULL;
}

static PyObject *run_program_targets(sh_ctx *cx, PyObject *const *args)
{
    sh_targets targets;
    memset(&targets, 0, sizeof(targets));
    sh_program_targets(cx, sh_text(cx, args[0]), &targets);
    return access_row(cx, &targets, NULL);
}

static PyObject *m_program_targets(PyObject *module, PyObject *program)
{
    (void)module;
    return is_text("program_targets", program) ? run(run_program_targets, &program) : NULL;
}

static PyObject *run_windows_absolute(sh_ctx *cx, PyObject *const *args)
{
    return PyBool_FromLong(sh_windows_absolute(sh_text(cx, args[0])));
}

static PyObject *m_windows_absolute(PyObject *module, PyObject *path)
{
    (void)module;
    if (path == Py_None)
        Py_RETURN_FALSE;
    return is_text("windows_absolute", path) ? run(run_windows_absolute, &path) : NULL;
}

static PyObject *run_survives(sh_ctx *cx, PyObject *const *args)
{
    return PyBool_FromLong(sh_survives_error(cx, sh_text(cx, args[0]), args[1]));
}

static PyObject *m_churn_survives_error(PyObject *module, PyObject *const *args, Py_ssize_t nargs)
{
    (void)module;
    if (nargs != 2) {
        PyErr_SetString(PyExc_TypeError, "churn_survives_error() takes exactly two arguments");
        return NULL;
    }
    if (!is_text("churn_survives_error", args[0]) || !is_text("churn_survives_error", args[1]))
        return NULL;
    return refused(args[0]) ? Py_NewRef(Py_False) : run(run_survives, args);
}

static PyMethodDef methods[] = {
    {"bind", m_bind, METH_O,
     "Register the reader of an inline Python script: source -> (lines added, lines deleted,\n"
     "written paths, whether an addition's size is unknown)."},
    {"churn", m_churn, METH_O, "The (added, deleted) lines a Bash command's text declares."},
    {"scan", (PyCFunction)(void (*)(void))m_scan, METH_FASTCALL,
     "(kind, read paths, written paths) of a Bash command run in a directory. kind is \"whole\",\n"
     "\"slice\", or None when the text names no file as read."},
    {"analyze", (PyCFunction)(void (*)(void))m_analyze, METH_FASTCALL,
     "What churn() and scan() return, as one tuple."},
    {"program_churn", m_program_churn, METH_O,
     "The (added, deleted) lines of the shell commands in a Codex exec program."},
    {"program_targets", m_program_targets, METH_O,
     "What scan() returns, for the shell commands and patches a Codex exec program's calls are given\n"
     "as literal text."},
    {"windows_absolute", m_windows_absolute, METH_O,
     "Whether a path starts at a drive root, a UNC share or a device namespace."},
    {"churn_survives_error", (PyCFunction)(void (*)(void))m_churn_survives_error, METH_FASTCALL,
     "Whether a failed command's counted churn stands: a heredoc written to a file before\n"
     "another stage failed, the error text reporting no failure of that write."},
    {NULL, NULL, 0, NULL}};

static struct PyModuleDef moduledef = {
    PyModuleDef_HEAD_INIT, "claudit_shell",
    "claudit's reader of recorded shell commands. It estimates from the text alone: nothing is\n"
    "expanded or executed, and a command of more than 1,000,000 characters is refused.",
    -1, methods, NULL, NULL, NULL, NULL};

/* The limits and names that backend.bash_churn shares. */
static int add_constants(PyObject *module)
{
    PyObject *text = PyUnicode_FromString(SH_NULL_SINKS), *list = NULL, *sinks = NULL;
    int failed;
    if (text != NULL)
        list = PyUnicode_Split(text, NULL, -1);
    if (list != NULL)
        sinks = PyList_AsTuple(list);
    failed = PyModule_AddObjectRef(module, "NULL_SINKS", sinks) < 0
             || PyModule_AddIntConstant(module, "MAX_LITERAL_CHARS", SH_MAX_LITERAL_CHARS) < 0;
    Py_XDECREF(text);
    Py_XDECREF(list);
    Py_XDECREF(sinks);
    return !failed;
}

PyMODINIT_FUNC PyInit_claudit_shell(void)
{
    PyObject *module;
    if (sh_ntpath == NULL && (sh_ntpath = PyImport_ImportModule("ntpath")) == NULL)
        return NULL;
    if (sh_urlsplit == NULL && (sh_urlsplit = PyImport_ImportModuleAttrString("urllib.parse", "urlsplit")) == NULL)
        return NULL;
    if (sh_scan_once == NULL) {
        PyObject *type = PyImport_ImportModuleAttrString("json", "JSONDecoder");
        PyObject *decoder = type == NULL ? NULL : PyObject_CallNoArgs(type);
        Py_XDECREF(type);
        if (decoder == NULL)
            return NULL;
        sh_scan_once = PyObject_GetAttrString(decoder, "scan_once");
        Py_DECREF(decoder);
        if (sh_scan_once == NULL)
            return NULL;
    }
    module = PyModule_Create(&moduledef);
    if (module != NULL && !add_constants(module))
        Py_CLEAR(module);
    return module;
}
