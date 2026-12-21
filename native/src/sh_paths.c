/* Lexical paths in the transcript's namespace, never the host's. */
#include "sh.h"

/* A drive root, a UNC share or a device path: `C:\x`, `\\host\share`, `\\?\x`. */
int sh_windows_absolute(sh_str path)
{
    Py_ssize_t i;
    if (path.n >= 3 && path.p[1] == ':' && sh_any(path.p[2], "/\\") && sh_letter(path.p[0]))
        return 1;
    if (!sh_starts(path, "\\\\"))
        return 0;
    if (sh_starts(path, "\\\\?\\") || sh_starts(path, "\\\\.\\"))
        return 1;
    for (i = 2; i < path.n && !sh_any(path.p[i], "/\\"); i++)
        ;
    return i > 2 && i + 1 < path.n && !sh_any(path.p[i + 1], "/\\");
}
