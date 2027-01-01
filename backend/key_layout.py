"""Object key to (project, session, is_main), and a transcript's sidecar.

Claude: <project-slug>/<session>/<stem>.jsonl[.xz], is_main iff stem == session, or as
Claude Code stores it <project-slug>/<session>.jsonl[.xz]. An agent-<id>.meta.json[.xz]
lies beside its agent's transcript.
Lane: sessions/<project>/<session>/wire.jsonl[.xz], a subagent's under
subagents/<id>/ with its meta.json[.xz], and sessions/<project>/project.json.

sessions/ belongs to lanes alone: another file there never falls through to the Claude
rule. No slug equals it, since a POSIX slug starts with - and a drive's with a letter
and --. Keys come without the stored bucket prefix (r2.split_key).
"""
from __future__ import annotations

import re
from typing import NamedTuple

LANE_ROOT = "sessions"
_LANE_MARKER = "project.json"
_LANE_WIRE = ("wire.jsonl", "wire.jsonl.xz")
_LANE_AGENT_META = ("meta.json", "meta.json.xz")
_AGENT_META_SUFFIXES = (".meta.json.xz", ".meta.json")
_SUBAGENT_DIR = "subagents"
# A transcript names the thread: nothing in it may leave the project's directory.
_THREAD_ID = re.compile(r"[A-Za-z0-9-]{1,64}\Z")
# .xz first: a .jsonl.xz key is no bare .jsonl.
_JSONL_SUFFIXES = (".jsonl.xz", ".jsonl")
# <project>/<session>/agent-<id>.meta.json
_CLAUDE_SIDECAR_MIN_SEGMENTS = 3
# sessions/<project>/<session>/wire.jsonl
_LANE_MIN_SEGMENTS = 4
# kimi-code's test suite archives its runs, which carry no usage, under this session name.
# classify() refuses them, so ingest skips them and deletes what it had stored.
_LANE_TEST_SESSION = "test"


class KeyInfo(NamedTuple):
    project_id: str
    session_id: str
    is_main: bool


def project_marker(key: str) -> str | None:
    """The project id when `key` is sessions/<project>/project.json.

    The marker names the directory the sessions ran in: ingest shows it as the project's
    name and derives the project's id from it (lane_project_id).
    """
    parts = key.split("/")
    if (len(parts) == 3 and parts[0] == LANE_ROOT
            and parts[2] == _LANE_MARKER):
        return parts[1]
    return None


def project_slug(path: str) -> str:
    """A directory's project slug, as Claude Code derives it: each non-alphanumeric
    character becomes '-' (/root/claudit -> -root-claudit). Lanes key projects by a hash
    instead; the slug makes one directory ONE project in every bucket (lane_project_id).
    """
    return re.sub(r"[^a-zA-Z0-9]", "-", path)


# 'C:\\' and 'C:/' both give C--. A POSIX slug starts with '-'.
_WINDOWS_SLUG = re.compile(r"^[A-Za-z]--")


def canonical_project_id(project_id: str) -> str:
    """The id with a Windows slug in lower case, any other unchanged.

    Windows paths ignore case and Claude Code takes the shell's, so one directory arrives
    as C--Users-x and c--users-x. POSIX paths must not be folded.
    """
    if _WINDOWS_SLUG.match(project_id):
        return project_id.lower()
    return project_id


def lane_project_id(project_id: str, marker_path: str | None) -> str:
    """The canonical slug of the marker's path; the hash where no marker was read, as for
    legacy Kimi, which writes none.
    """
    if not marker_path:
        return project_id
    return canonical_project_id(project_slug(marker_path))


def lane_thread_keys(key: str, thread_id: str) -> list[str]:
    """Where another thread of a lane wire's project may be stored: as a session,
    or as a subagent of the wire's session."""
    parts = key.split("/")
    if classify(key) is None or parts[0] != LANE_ROOT or not _THREAD_ID.match(thread_id):
        return []
    homes = [*parts[:2], thread_id], [*parts[:3], _SUBAGENT_DIR, thread_id]
    return ["/".join([*home, wire]) for home in homes for wire in _LANE_WIRE]


def in_lane_tree(key: str) -> bool:
    return key.split("/", 1)[0] == LANE_ROOT


def classify(key: str) -> KeyInfo | None:
    """None for a key that is no transcript."""
    parts = key.split("/")
    if parts[0] == LANE_ROOT:
        return _classify_lane(parts)
    return _classify_claude(parts)


def _classify_lane(parts: list[str]) -> KeyInfo | None:
    if len(parts) < _LANE_MIN_SEGMENTS or parts[-1] not in _LANE_WIRE:
        return None
    if parts[2] == _LANE_TEST_SESSION:
        return None
    return KeyInfo(parts[1], parts[2], _SUBAGENT_DIR not in parts)


def _classify_claude(parts: list[str]) -> KeyInfo | None:
    stem = _jsonl_stem(parts[-1])
    if stem is None or len(parts) < 2:
        return None
    if len(parts) == 2:
        # Only a directory's slug holds sessions: user-history/<hash>.jsonl is none.
        # Older Claude Code kept agent-<id>.jsonl here too: never a main session.
        if not (parts[0].startswith("-") or _WINDOWS_SLUG.match(parts[0])):
            return None
        return KeyInfo(canonical_project_id(parts[0]), stem, not stem.startswith("agent-"))
    return KeyInfo(canonical_project_id(parts[0]), parts[1], stem == parts[1])


def _jsonl_stem(basename: str) -> str | None:
    for suffix in _JSONL_SUFFIXES:
        if basename.endswith(suffix):
            return basename[:-len(suffix)]
    return None


def session_dir(key: str, session_id: str) -> str:
    """The directory, with its '/', that holds the files of the session whose
    main transcript is `key`."""
    parent = key.rsplit("/", 1)[0] + "/"
    return parent if key.count("/") > 1 else f"{parent}{session_id}/"


def transcript_stem(key: str) -> str | None:
    """The key a transcript shares with its sidecar, None for another key: a Claude key
    without its suffix, a lane wire's directory. sidecar_stem() gives the sidecar's.
    """
    parts = key.split("/")
    if classify(key) is None:
        return None
    if parts[0] == LANE_ROOT:
        return "/".join(parts[:-1])
    stem = _jsonl_stem(parts[-1])
    return "/".join(parts[:-1] + [stem]) if stem is not None else None


def sidecar_stem(key: str) -> str | None:
    """The transcript_stem() of the transcript this sidecar describes, None for another key."""
    parts = key.split("/")
    if parts[0] == LANE_ROOT:
        if len(parts) > 2 and parts[2] == _LANE_TEST_SESSION:
            return None
        if (len(parts) > _LANE_MIN_SEGMENTS + 1
                and parts[-3] == _SUBAGENT_DIR
                and parts[-1] in _LANE_AGENT_META):
            return "/".join(parts[:-1])
        return None
    if len(parts) < _CLAUDE_SIDECAR_MIN_SEGMENTS:
        return None
    for suffix in _AGENT_META_SUFFIXES:
        if parts[-1].endswith(suffix):
            return key[:-len(suffix)]
    return None
