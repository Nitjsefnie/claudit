"""Claude tool-call rows, optional analytics and retained failure/churn settling."""
from __future__ import annotations

from claudit_shell import analyze, churn_survives_error

from backend.agent_types import canonical_agent_type
from backend.bash_churn import bash_churn, replace_churn
from backend.json_shape import as_dict
from backend.noop_command import SHELL_TOOLS, is_noop
from backend.parse_common import _dispatch_prompt_shape
from backend.parse_collection import ALL_PARSE_COLLECTION, ParseCollection
from backend.tool_errors import (ERROR_TEXT_MAX, _EXIT_CODE_RE,
                                 _classify_error, _flatten_result_text,
                                 _pg_text, _result_size)

WRITE_TOOLS = ("Edit", "Write")
READ_TOOLS = ("Read",)
DISPATCH_TOOLS = ("Agent", "Task")


def _line_count(s: str) -> int:
    """As git counts: "a\nb\n" and "a\nb" are both 2 lines."""
    if not s:
        return 0
    return s.count("\n") + (0 if s.endswith("\n") else 1)


def _tool_churn(name: str, tool_input: dict) -> tuple[int, int]:
    """Churn from the call's arguments. An Edit's recorded patch replaces it (_patch_churn);
    replace_all counts one occurrence. A Write does not say what it overwrote, so it
    deletes nothing.
    """
    if name == "Edit":
        return replace_churn(
            str(tool_input.get("old_string", "") or ""),
            str(tool_input.get("new_string", "") or ""),
        )
    if name == "Write":
        return (
            _line_count(str(tool_input.get("content", "") or "")),
            0,
        )
    return 0, 0


def _patch_churn(patch: list) -> tuple[int, int]:
    marks = "".join(str(line)[:1] for hunk in patch for line in as_dict(hunk).get("lines") or ())
    return marks.count("+"), marks.count("-")


def _tool_access(name: str, tool_input: dict) -> tuple[str | None, list[str], list[str]]:
    """(read_kind, read targets, write targets) of a call; Bash goes to
    `claudit_shell.analyze`. A `Read` with an offset or a limit is a slice, as `sed -n`.
    """
    if name == "NotebookEdit":
        path = tool_input.get("notebook_path")
        return None, [], [path] if isinstance(path, str) and path else []
    if name in WRITE_TOOLS:
        path = str(tool_input.get("file_path", "") or "")
        return None, [], [path] if path else []
    if name in READ_TOOLS:
        path = str(tool_input.get("file_path", "") or "")
        if not path:
            return None, [], []
        sliced = bool(tool_input.get("offset") or tool_input.get("limit"))
        return ("slice" if sliced else "whole"), [path], []
    return None, [], []


def _content_metrics(msg: dict, cwd: str = "", collect: ParseCollection = ALL_PARSE_COLLECTION) -> tuple[int, list]:
    """(text_chars, tool rows) of one assistant message.

    The characters of its text blocks measure the visible response: output_tokens include
    the thinking.
    """
    msg_content = msg.get("content")
    text_chars = 0
    msg_tool_uses: list[dict] = []
    if isinstance(msg_content, list):
        for idx, blk in enumerate(map(as_dict, msg_content)):
            btype = blk.get("type")
            if btype == "text":
                text_chars += len(str(blk.get("text", "")))
            elif btype in ("tool_use", "server_tool_use"):
                # server_tool_use: a tool Anthropic runs, such as WebSearch
                row = _tool_use_row(idx, blk, cwd, collect)
                if row is not None:
                    msg_tool_uses.append(row)
    elif isinstance(msg_content, str):
        text_chars = len(msg_content)
    return text_chars, msg_tool_uses


def _tool_use_row(idx: int, blk: dict, cwd: str, collect: ParseCollection = ALL_PARSE_COLLECTION) -> dict | None:
    """None for a block without a name."""
    name = str(blk.get("name", "") or "")
    if not name:
        return None
    args = as_dict(blk.get("input") or {})
    if name == "Bash":
        command = str(args.get("command", "") or "")
        added, deleted, r_kind, r_targets, w_targets = (
            analyze(command, cwd) if collect.context_intake else (*bash_churn(command), None, [], []))
    else:
        added, deleted = _tool_churn(name, args)
        r_kind, r_targets, w_targets = (_tool_access(name, args)
                                        if collect.context_intake else (None, [], []))
    dispatch = _dispatch_args(name, args, collect)
    return {
        "idx": idx,
        "tool_name": name,
        "tool_use_id": str(blk.get("id", "") or ""),
        "command": str(args.get("command", "") or "") if added else "",
        "lines_added": added,
        "lines_deleted": deleted,
        "agent_type": dispatch[0],
        "agent_model": dispatch[1],
        "dispatch_prompt_chars": dispatch[2],
        "dispatch_brief_ref": dispatch[3],
        "dispatch_name": _dispatch_name(name, args),
        "read_kind": r_kind,
        "read_targets": r_targets,
        "write_targets": w_targets,
        "is_noop": (is_noop(str(args.get("command", "") or ""))
                    if collect.noop_commands and name in SHELL_TOOLS else None),
    }


def _dispatch_args(name: str, args: dict, collect: ParseCollection = ALL_PARSE_COLLECTION) -> tuple:
    """(agent_type, agent_model, prompt_chars, brief_ref) a dispatching call asked for.

    `files.agent_type` says what ran. The two differ when a dispatch fails or names no
    type, and a subagent may write no transcript.
    """
    if name not in DISPATCH_TOOLS or not isinstance(args, dict):
        return None, None, None, None
    a_type = args.get("subagent_type")
    a_model = args.get("model") if collect.dispatch_analytics else None
    chars, brief_ref = (
        _dispatch_prompt_shape(args)
        if collect.dispatch_analytics else (None, None))
    return (canonical_agent_type(a_type) if isinstance(a_type, str) and a_type else None,
            str(a_model) if isinstance(a_model, str) and a_model else None,
            chars, brief_ref)


def _dispatch_name(name: str, args: dict) -> str | None:
    """A teammate's link to its role."""
    value = args.get("name") if name in DISPATCH_TOOLS and isinstance(args, dict) else None
    return value if isinstance(value, str) and value else None


def _resolve_tool_errors(tool_uses: list, tool_result_is_error: dict,
                         tool_result_text: dict | None = None,
                         tool_result_chars: dict | None = None, *,
                         error_text: bool = True, patches: dict | None = None) -> None:
    """Settle each call by its result.

    A call without one keeps is_error None, which the rates leave out, and its churn: the
    file may end before the result. An errored call wrote nothing, except a shell
    `Exit code N`, which ran: it keeps its targets, and its churn if
    `churn_survives_error` says so.
    """
    patches = patches or {}
    for tu in tool_uses:
        # ingest finds a compaction sidecar's replays by it
        tu["tool_use_id"] = tu_id = tu.get("tool_use_id") or None
        command = tu.pop("command", "")
        if tu_id:
            tu["result_chars"] = (tool_result_chars or {}).get(tu_id)
        if tu_id and tu_id in tool_result_is_error:
            tu["is_error"] = tool_result_is_error[tu_id]
            if tu["is_error"]:
                text = (tool_result_text or {}).get(tu_id, "")
                tu["error_kind"] = _classify_error(text)
                tu["error_text"] = (text[:ERROR_TEXT_MAX] or None) if error_text else None
                ran = _EXIT_CODE_RE.match(text) is not None
                if not (ran and churn_survives_error(command, text)):
                    tu["lines_added"], tu["lines_deleted"] = 0, 0
                if not ran:
                    tu["write_targets"] = []  # wrote nothing
            elif tu_id in patches and tu["tool_name"] == "Edit":
                tu["lines_added"], tu["lines_deleted"] = _patch_churn(patches[tu_id])


def note_tool_result(blk: dict, outcomes: dict, texts: dict, sizes: dict,
                     context_intake: bool, result: object, patches: dict) -> None:
    """A failure's text is kept whole: churn_survives_error reads it."""
    tu_id = blk.get("tool_use_id")
    if not tu_id:
        return
    if isinstance(result, dict) and isinstance(patch := result.get("structuredPatch"), list) and patch:
        patches[str(tu_id)] = patch
    is_err = bool(blk.get("is_error", False))
    outcomes[str(tu_id)] = is_err
    if context_intake:
        sizes[str(tu_id)] = _result_size(blk.get("content"))
    if is_err:
        texts[str(tu_id)] = _pg_text(_flatten_result_text(blk.get("content")).strip())
