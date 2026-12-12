"""A transcript's start directory and loaded instruction files, by path and length only."""
from __future__ import annotations

from backend.line_decoders import JSONDecodeError, claude_loads

CONTEXT_FIELDS = ("start_cwd", "instruction_lines", "instruction_until",
                  "instruction_paths", "instruction_chars")


def start_cwd(blob: bytes) -> str | None:
    pos = blob.find(b'"cwd"')
    while pos >= 0:
        # shortcut: LF-only lines, so a CR-separated transcript yields None.
        end = blob.find(b"\n", pos)
        if end < 0:
            end = len(blob)
        try:
            obj = claude_loads(blob[blob.rfind(b"\n", 0, pos) + 1:end])
        except JSONDecodeError:
            obj = None
        cwd = obj.get("cwd") if isinstance(obj, dict) else None
        if isinstance(cwd, str) and cwd:
            return cwd
        pos = blob.find(b'"cwd"', end)
    return None


class InstructionFiles:
    def __init__(self) -> None:
        self.rows: list[list] = []  # [line, until, path, chars], CONTEXT_FIELDS order
        self._open: dict[str, list] = {}

    def observe(self, obj: dict, line_num: int) -> None:
        att = obj.get("attachment")
        if not isinstance(att, dict) or att.get("type") != "instructions" or not isinstance(att.get("files"), list):
            return
        listed = {item["path"]: len(item["content"]) for item in att["files"]
                  if isinstance(item, dict) and isinstance(item.get("path"), str)
                  and isinstance(item.get("content"), str)}
        # A changed attachment lists only what changed, a full one the whole set.
        for path in list(self._open):
            if att.get("changed") is not True or path in listed:
                self._open.pop(path)[1] = line_num
        for path, size in listed.items():
            self._open[path] = row = [line_num, None, path, size]
            self.rows.append(row)


def context_fields(blob: bytes, files: InstructionFiles | None) -> dict:
    if files is None:
        return dict.fromkeys(CONTEXT_FIELDS)
    columns = map(list, zip(*files.rows)) if files.rows else (None,) * 4
    return dict(zip(CONTEXT_FIELDS, (start_cwd(blob), *columns)))
