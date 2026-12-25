/* Lexical paths in the transcript's namespace, never the host's. */
#include "sh.h"

/* ---- Windows roots --------------------------------------------------------- */

/* How much of a root a text's parts have spelled: `C:\`, a share `\\host\share` or a device `\\?\`. */
enum { NO_ROOT, START, ONE_SLASH, TWO_SLASHES, HOST, WINDOWS, DEVICE };

static int separator(Py_UCS4 c)
{
    return c == '/' || c == '\\';
}

/* The next part of the text, up to and with a separator; the text moves past it. */
static sh_str take_part(sh_str *text)
{
    Py_ssize_t i = 0;
    sh_str part;
    while (i < text->n && !separator(text->p[i]))
        i++;
    part = sh_cut(*text, 0, i + (i < text->n));
    *text = sh_from(*text, part.n);
    return part;
}

static int root_after(int root, sh_str part)
{
    int closed = separator(part.p[part.n - 1]);
    switch (root) {
    case START:
        if (part.n == 3 && closed && part.p[1] == ':' && sh_letter(part.p[0]))
            return WINDOWS;
        return sh_is(part, "\\") ? ONE_SLASH : NO_ROOT;
    case ONE_SLASH:
        return sh_is(part, "\\") ? TWO_SLASHES : NO_ROOT;
    case TWO_SLASHES:
        if (sh_is(part, "?\\") || sh_is(part, ".\\"))
            return DEVICE;
        return closed && part.n > 1 ? HOST : NO_ROOT;
    case HOST:
        return part.n > closed ? WINDOWS : NO_ROOT;
    default:
        return root;
    }
}

static int root_of(sh_str text)
{
    int root = START;
    while (text.n > 0 && root > NO_ROOT && root < WINDOWS)
        root = root_after(root, take_part(&text));
    return root;
}

/* A drive root, a UNC share or a device path. */
int sh_windows_absolute(sh_str path)
{
    return root_of(path) >= WINDOWS;
}

int sh_on_windows(const sh_path *path)
{
    return path != NULL && path->root >= WINDOWS;
}

/* ---- path nodes ------------------------------------------------------------ */

static int ends_with(const sh_path *path, Py_UCS4 c)
{
    return path->part.n > 0 && path->part.p[path->part.n - 1] == c;
}

static sh_path *child(sh_ctx *cx, sh_targets *targets, sh_path *parent, sh_str part)
{
    sh_slot *slot;
    sh_path *path;
    sh_swap(cx, &cx->kept);
    slot = sh_insert(cx, &targets->paths, parent, part);
    path = slot->value;
    if (path == NULL) {
        path = sh_alloc(cx, 1, sizeof(sh_path));
        memset(path, 0, sizeof(sh_path));
        path->parent = parent;
        path->part = slot->name = sh_copied(cx, part);
        path->length = parent->length + part.n;
        path->above = parent->parent == NULL || ends_with(parent, '/') ? parent : parent->above;
        path->root = (unsigned char)root_after(parent->root, part);
        path->depth = parent->depth < 255 ? (unsigned char)(parent->depth + 1) : 255;
        slot->value = path;
    }
    sh_swap(cx, &cx->kept);
    return path;
}

/* The path with text behind it, no separator added. */
static sh_path *extend(sh_ctx *cx, sh_targets *targets, sh_path *path, sh_str text)
{
    while (text.n > 0)
        path = child(cx, targets, path, take_part(&text));
    return path;
}

/* The path with a separator at its end. */
static sh_path *closed(sh_ctx *cx, sh_targets *targets, sh_path *path, Py_UCS4 with)
{
    if (path->closed == NULL || !ends_with(path->closed, with)) {
        /* A separator behind another is a part of its own, as take_part() cuts it. */
        int apart = separator(path->part.p[path->part.n - 1]);
        Py_ssize_t kept = apart ? 0 : path->part.n;
        Py_UCS4 *text = sh_alloc(cx, kept + 1, sizeof(Py_UCS4));
        sh_str part = {text, kept + 1};
        memcpy(text, path->part.p, (size_t)kept * sizeof(Py_UCS4));
        text[kept] = with;
        path->closed = child(cx, targets, apart ? path : path->parent, part);
        path->closed->open = path;
    }
    return path->closed;
}

/* The path without the separator at its end. */
static sh_path *opened(sh_ctx *cx, sh_targets *targets, sh_path *path)
{
    if (path->part.n == 1)
        return path->parent;
    if (path->open == NULL)
        path->open = child(cx, targets, path->parent, sh_cut(path->part, 0, path->part.n - 1));
    return path->open;
}

sh_str sh_path_text(sh_ctx *cx, const sh_path *path)
{
    Py_ssize_t at = path->length;
    Py_UCS4 *text = sh_alloc(cx, at, sizeof(Py_UCS4));
    sh_str whole = {text, at};
    for (; path->parent != NULL; path = path->parent) {
        at -= path->part.n;
        memcpy(text + at, path->part.p, (size_t)path->part.n * sizeof(Py_UCS4));
    }
    return whole;
}

static sh_path *nowhere(sh_ctx *cx, sh_targets *targets)
{
    if (targets->empty == NULL) {
        sh_swap(cx, &cx->kept);
        targets->empty = sh_alloc(cx, 1, sizeof(sh_path));
        sh_swap(cx, &cx->kept);
        memset(targets->empty, 0, sizeof(sh_path));
        targets->empty->above = targets->empty->plain = targets->empty;
        targets->empty->root = START;
    }
    return targets->empty;
}

/* The path the text spells, as it spells it. */
sh_path *sh_spelled(sh_ctx *cx, sh_targets *targets, sh_str text)
{
    return extend(cx, targets, nowhere(cx, targets), text);
}

/* ---- ntpath ---------------------------------------------------------------- */

/* What a function of ntpath makes of one or two texts: the text, or the second one of a pair. */
static sh_str nt(sh_ctx *cx, const char *function, sh_str path, const sh_str *more)
{
    PyObject *first = sh_object(path), *second = more == NULL ? NULL : sh_object(*more), *result = NULL;
    if (first != NULL && (more == NULL || second != NULL))
        result = PyObject_CallMethod(sh_ntpath, function, more == NULL ? "(O)" : "(OO)", first, second);
    Py_XDECREF(first);
    Py_XDECREF(second);
    Py_XSETREF(cx->held, result);
    if (result == NULL)
        SH_FAIL(cx);
    if (PyTuple_Check(result) && PyTuple_GET_SIZE(result) == 2)
        result = PyTuple_GET_ITEM(result, 1);
    if (!PyUnicode_Check(result)) {
        PyErr_Format(PyExc_TypeError, "ntpath.%s() must return text, not %T", function, result);
        SH_FAIL(cx);
    }
    return sh_text(cx, result);
}

/* The Windows path the text spells, normalized; a device path stays verbatim. */
static sh_path *windows_path(sh_ctx *cx, sh_targets *targets, sh_str text)
{
    sh_path *path = sh_spelled(cx, targets, root_of(text) == DEVICE ? text : nt(cx, "normpath", text, NULL));
    if (path->root == WINDOWS)
        path->plain = path;
    return path;
}

/* ---- resolving ------------------------------------------------------------- */

/* `/`, or the `//` that POSIX keeps apart from it. */
static int posix_root(const sh_path *path)
{
    return sh_is(path->part, "/") && (path->length == 1 || (path->length == 2 && sh_is(path->parent->part, "/")));
}

/* The normalized path a component further on. */
static sh_path *step(sh_ctx *cx, sh_targets *targets, sh_path *at, sh_str name)
{
    int root = posix_root(at);
    if (name.n == 0 || sh_is(name, ".") || (root && sh_is(name, "..")))
        return at;
    if (sh_is(name, "..") && at->parent != NULL && !(sh_is(at->part, "..") && at->above == at->parent))
        return at->above->parent == NULL || posix_root(at->above) ? at->above : opened(cx, targets, at->above);
    if (at->parent != NULL && !root)
        at = closed(cx, targets, at, '/');
    return extend(cx, targets, at, name);
}

static sh_path *steps(sh_ctx *cx, sh_targets *targets, sh_path *at, sh_str text)
{
    Py_ssize_t from, end;
    for (from = 0; from < text.n; from = end + 1) {
        end = sh_chr(text, from, '/');
        if (end < 0)
            end = text.n;
        at = step(cx, targets, at, sh_cut(text, from, end));
    }
    return at;
}

/* The path normalized, the empty text standing for `.`. */
static sh_path *plain(sh_ctx *cx, sh_targets *targets, sh_path *path)
{
    if (path->plain == NULL) {
        sh_str text = sh_path_text(cx, path);
        if (path->root == WINDOWS)
            path->plain = windows_path(cx, targets, text);
        else {
            /* POSIX leaves two leading slashes, and only two, to the system. */
            Py_ssize_t slashes = sh_starts(text, "//") && !sh_starts(text, "///") ? 2 : sh_starts(text, "/");
            path->plain = steps(cx, targets, sh_spelled(cx, targets, sh_cut(text, 0, slashes)), text);
        }
    }
    return path->plain;
}

/* The normalized path as a directory has it: `.` for the empty text. */
static sh_path *settled(sh_ctx *cx, sh_targets *targets, sh_path *at)
{
    static const Py_UCS4 dot[] = {'.'};
    sh_path *path = at;
    if (at->parent == NULL) {
        const sh_str here = {dot, 1};
        path = child(cx, targets, at, here);
    }
    if (path->root < WINDOWS)
        path->plain = at;
    return path;
}

static int windows_root(const sh_path *path)
{
    return path->parent->root < WINDOWS;
}

static sh_path *windows_step(sh_ctx *cx, sh_targets *targets, sh_path *at, sh_str name)
{
    if (name.n == 0 || sh_is(name, "."))
        return at;
    if (sh_is(name, "..")) {
        if (windows_root(at))
            return at;
        return windows_root(at->parent) ? at->parent : opened(cx, targets, at->parent);
    }
    return extend(cx, targets, ends_with(at, '\\') ? at : closed(cx, targets, at, '\\'), name);
}

/* The relative text below a Windows directory. */
static sh_path *below_windows(sh_ctx *cx, sh_targets *targets, sh_str text, sh_path *base)
{
    /* `\x` and `C:x` depend on the drive. */
    int driven = sh_starts(text, "\\") || (text.n > 1 && text.p[1] == ':');
    sh_path *at;
    sh_str joined;
    if (!driven && base->root == DEVICE && base->depth > 7) {  /* `\\?\UNC\host\share\` is six parts */
        int separated = ends_with(base, '\\') || ends_with(base, '/');
        return extend(cx, targets, separated ? base : closed(cx, targets, base, '\\'), text);
    }
    if (!driven && base->root == WINDOWS && (at = plain(cx, targets, base))->root == WINDOWS) {
        if (text.n > 0 && windows_root(at) && !ends_with(at, '\\'))
            at = closed(cx, targets, at, '\\');
        while (text.n > 0) {
            sh_str part = take_part(&text);
            part.n -= separator(part.p[part.n - 1]);
            at = windows_step(cx, targets, at, part);
        }
        at->plain = at;
        return at;
    }
    joined = nt(cx, "join", sh_path_text(cx, base), &text);
    return windows_path(cx, targets, joined);
}

/* The path the text names from the directory base; NULL when that is unknown and matters. */
sh_path *sh_resolve(sh_ctx *cx, sh_targets *targets, sh_str text, sh_path *base)
{
    if (sh_starts(text, "/"))
        return sh_spelled(cx, targets, text);
    if (sh_windows_absolute(text))
        return windows_path(cx, targets, text);
    if (base == NULL)
        return NULL;
    if (base->parent == NULL)
        return sh_spelled(cx, targets, text);
    if (base->root >= WINDOWS)
        return below_windows(cx, targets, text, base);
    return settled(cx, targets, steps(cx, targets, plain(cx, targets, base), text));
}

/* ---- copies ---------------------------------------------------------------- */

static int windows_flavor(sh_str path, const sh_path *base)
{
    return !sh_starts(path, "/") && (sh_windows_absolute(path) || sh_on_windows(base));
}

/* The text alone says that it is a directory. */
int sh_directory_spelling(sh_ctx *cx, sh_str path, const sh_path *base)
{
    int windows = windows_flavor(path, base);
    if (path.n > 0 && (path.p[path.n - 1] == '/' || (windows && path.p[path.n - 1] == '\\')))
        return 1;
    if (sh_in(windows ? nt(cx, "basename", path, NULL) : sh_basename(path), ". .."))
        return 1;
    return windows && sh_windows_absolute(path) && nt(cx, "splitdrive", path, NULL).n == 0;
}

/* The name a copied source has in its directory; 0 when the text does not tell. */
int sh_source_name(sh_ctx *cx, sh_str path, const sh_path *base, sh_str *name)
{
    int windows = windows_flavor(path, base);
    if (base == NULL && !windows && sh_chr(path, 0, '\\') >= 0)
        return 0;
    while (path.n > 0 && (path.p[path.n - 1] == '/' || (windows && path.p[path.n - 1] == '\\')))
        path.n--;
    if (sh_in(path, ". .."))
        return 0;
    *name = windows ? nt(cx, "basename", path, NULL) : sh_basename(path);
    return 1;
}

sh_directory sh_directory_of(sh_ctx *cx, sh_targets *targets, sh_str text, sh_path *base)
{
    sh_directory directory;
    directory.text = text;
    directory.windows = windows_flavor(text, base);
    directory.spelled = sh_spelled(cx, targets, text);
    if (!directory.windows && !ends_with(directory.spelled, '/'))
        directory.spelled = closed(cx, targets, directory.spelled, '/');
    directory.resolved = sh_resolve(cx, targets, text, base);
    return directory;
}

/* directory/name resolved in time that the name alone sets; NULL when it is unknown or a null sink. */
sh_path *sh_resolve_child(sh_ctx *cx, sh_targets *targets, const sh_directory *directory, sh_str name,
                          sh_path *base)
{
    sh_path *joined;
    if (directory->windows) {
        sh_str text = nt(cx, "join", directory->text, &name);
        return sh_null_sink(text) ? NULL : sh_resolve(cx, targets, text, base);
    }
    joined = extend(cx, targets, directory->spelled, name);
    if (joined->length < 16 && sh_null_sink(sh_path_text(cx, joined)))
        return NULL;
    if (sh_starts(directory->text, "/"))
        return joined;
    if (joined->root >= WINDOWS)
        return windows_path(cx, targets, sh_path_text(cx, joined));
    if (base == NULL || base->parent == NULL)
        return base == NULL ? NULL : joined;
    if (directory->resolved->root >= WINDOWS)
        return sh_resolve(cx, targets, sh_path_text(cx, joined), base);
    return settled(cx, targets, step(cx, targets, plain(cx, targets, directory->resolved), name));
}

/* ---- results --------------------------------------------------------------- */

/* Each path a call books holds its directory's whole text: bounds what all of them come to. */
#define MAX_CALL_PATH_CHARS (16 * SH_MAX_COMMAND_CHARS)

/* Book the path once, first seen first. */
void sh_book(sh_ctx *cx, sh_targets *targets, sh_path *path, int access)
{
    if ((path->booked & access) || (targets->chars += path->length) > MAX_CALL_PATH_CHARS)
        return;
    path->booked |= (unsigned char)access;
    sh_swap(cx, &cx->kept);
    if (access == SH_READ)
        SH_PUSH(cx, targets->reads, path);
    else
        SH_PUSH(cx, targets->writes, path);
    sh_swap(cx, &cx->kept);
}
