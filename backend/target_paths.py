"""Lexical target paths in the transcript's namespace, never the host's.

Drive-absolute and backslash UNC paths are Windows paths. Slash-rooted paths
are POSIX (Git-Bash /c and ambiguous // too). Device paths stay verbatim; no
mount, symlink, filesystem case or short-name lookup occurs.
"""
from __future__ import annotations

import ntpath
import posixpath
from string import ascii_letters

from claudit_shell import windows_absolute


def _drive_absolute(path: str) -> bool:
    return len(path) >= 3 and path[1] == ":" and path[2] in "/\\" and path[0] in ascii_letters


def _verbatim(path: str) -> bool:
    return path.startswith(("\\\\?\\", "\\\\.\\"))


def target_key(path: str) -> str:
    """Windows-only equivalence; callers keep their raw arrays."""
    if path.startswith("/") or not windows_absolute(path) or _verbatim(path):
        return path
    normalized = ntpath.normpath(path)
    if _drive_absolute(normalized):
        normalized = normalized[0].upper() + normalized[1:]
    return normalized


def relative_key(path: str, start: str | None) -> str:
    """target_key, or the part below the start directory (itself `.`)."""
    key = target_key(path)
    if not start:
        return key
    if path.startswith("/") and start.startswith("/"):
        target, root, sep = posixpath.normpath(path), posixpath.normpath(start), "/"
    elif windows_absolute(path) and windows_absolute(start):
        target, root, sep = key, target_key(start), "\\"
    else:
        return key
    root = root if root.endswith(sep) else root + sep
    if root in (target, target + sep):
        return "."
    # normpath keeps a leading `//`, so a path under `/` can still start with one.
    return target[len(root):].lstrip(sep) or "." if target.startswith(root) else key
