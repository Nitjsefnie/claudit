/* claudit_shell: the module and its entry points. */
#include "sh.h"

PyObject *sh_urlsplit;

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
    cx.blocks = NULL;
    cx.at = cx.end = NULL;
    cx.held = NULL;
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
    Py_ssize_t n = PyUnicode_GET_LENGTH(command);
    return n == 0 || n > SH_MAX_COMMAND_CHARS;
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
    sh_command command = sh_split_heredocs(cx, sh_text(cx, args[0]));
    sh_churn churn;
    command.tokens = sh_tokens(cx, command.rest);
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
    {"churn_survives_error", (PyCFunction)(void (*)(void))m_churn_survives_error, METH_FASTCALL,
     "Whether a failed command's counted churn stands: a heredoc written to a file before\n"
     "another stage failed, the error text reporting no failure of that write."},
    {NULL, NULL, 0, NULL}};

static struct PyModuleDef moduledef = {
    PyModuleDef_HEAD_INIT, "claudit_shell",
    "claudit's reader of recorded shell commands. It estimates from the text alone: nothing is\n"
    "expanded or executed, and a command of more than 1,000,000 characters is refused.",
    -1, methods, NULL, NULL, NULL, NULL};

PyMODINIT_FUNC PyInit_claudit_shell(void)
{
    if (sh_urlsplit == NULL) {
        PyObject *parse = PyImport_ImportModule("urllib.parse");
        if (parse == NULL)
            return NULL;
        sh_urlsplit = PyObject_GetAttrString(parse, "urlsplit");
        Py_DECREF(parse);
        if (sh_urlsplit == NULL)
            return NULL;
    }
    return PyModule_Create(&moduledef);
}
