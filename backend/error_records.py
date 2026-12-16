"""API error records of a Claude Code transcript, each with a kind (SV-API-ERRORS)."""
from __future__ import annotations

import json
from datetime import MAXYEAR, MINYEAR, datetime, timezone
from typing import NamedTuple

from backend.json_shape import as_dict, as_list
from backend.parse_common import _to_dt
from backend.tool_errors import ERROR_TEXT_MAX, _pg_text

ASSISTANT = "assistant"
SYSTEM = "system"
UNKNOWN = "unknown"


class _Present:
    """Any non-null value."""


PRESENT = _Present()


class Status(NamedTuple):
    """A status in lo..hi, given as a number or a string of ASCII digits."""
    lo: int
    hi: int

    def matches(self, value: object) -> bool:
        if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) < 10:  # int() refuses over 4300 digits
            value = int(value)
        return isinstance(value, int) and not isinstance(value, bool) and self.lo <= value <= self.hi


# A deny-list, so a changed cap wording still counts.
TRANSIENT_RATE_LIMIT_MARKERS = (
    "server is temporarily limiting requests",
    "request rejected (429)",
    "currently unavailable",
)
_LOST = ("connection lost mid-response", "connection closed mid-response", "the response stopped arriving",
         "server error mid-response")


class KindRow(NamedTuple):
    kind: str
    shape: str
    fields: dict[str, object]  # of the record, or its error object for system; None = absent or null
    text: tuple[str, ...] = ()  # any in the lower-cased text; () = the fields decide


KINDS = (
    # rate_limit first: no later row may name a rate_limit_hits record.
    KindRow("rate_limit_transient", ASSISTANT, {"error": "rate_limit"}, TRANSIENT_RATE_LIMIT_MARKERS),
    KindRow("rate_limit", ASSISTANT, {"error": "rate_limit"}),
    KindRow("connection_lost", ASSISTANT, {"apiError": "connection_failed"}),
    KindRow("connection_lost", ASSISTANT, {"error": "server_error", "apiError": None}, _LOST),
    KindRow("prompt_too_long", ASSISTANT, {"apiError": "prompt_too_long"}),
    KindRow("prompt_too_long", ASSISTANT, {"error": "invalid_request", "apiError": None}, ("prompt is too long",)),
    KindRow("account_mismatch", ASSISTANT, {"apiError": "stored_login_refused"}),
    KindRow("safeguard", ASSISTANT, {"error": "invalid_request", "refusingModel": PRESENT}),
    KindRow("safeguard", ASSISTANT, {"error": "invalid_request", "apiError": None}, ("safeguards flagged",)),
    KindRow("connection_error", SYSTEM, {"status": None, "message": "Connection error."}),
    KindRow("rate_limit_transient", SYSTEM, {"status": Status(429, 429)}),
    KindRow("overloaded", ASSISTANT, {"apiErrorStatus": Status(529, 529)}),
    KindRow("overloaded", SYSTEM, {"status": Status(529, 529)}),
    # After the overloaded rows, so 529 is overloaded.
    KindRow("server_error", ASSISTANT, {"apiErrorStatus": Status(500, 599)}),
    KindRow("server_error", SYSTEM, {"status": Status(500, 599)}),
    KindRow("auth", ASSISTANT, {"error": "authentication_failed"}),
    KindRow("auth", SYSTEM, {"status": Status(401, 401)}),
    KindRow("org_access_disabled", ASSISTANT, {"error": "oauth_org_not_allowed"}),
    KindRow("malformed_response", ASSISTANT, {"error": "unknown", "apiErrorStatus": None, "apiError": None}, ("empty or malformed response",)),
    KindRow("max_output_tokens", ASSISTANT, {"apiError": "max_output_tokens"}),
    KindRow("connection_error", ASSISTANT, {"error": "server_error", "apiErrorStatus": None, "apiError": None}, ("reach the api server",)),
)
_BY_SHAPE = {shape: tuple(r for r in KINDS if r.shape == shape) for shape in (ASSISTANT, SYSTEM)}


def is_account_cap(text: str) -> bool:
    """An error=rate_limit record's text is an account cap, not a transient 429."""
    low = text.lower()
    return not any(m in low for m in TRANSIENT_RATE_LIMIT_MARKERS)


def assistant_text(obj: dict) -> str:
    """The text blocks of the message, joined by a space."""
    blocks = as_list(as_dict(obj.get("message")).get("content") or [])
    return " ".join(str(c.get("text", "")) for c in blocks if isinstance(c, dict) and c.get("type") == "text")


def _nested_answer(err: dict) -> dict:
    """The API's answer, which an older client nested as error.error.error."""
    return as_dict(as_dict(err.get("error")).get("error"))


def _stored(value: object) -> str | None:
    """As JSON text unless a string, then cut."""
    if value is None:
        return None
    if not isinstance(value, str):
        value = json.dumps(value, default=str)
    return _pg_text(value)[:ERROR_TEXT_MAX]


def _fields_match(row: KindRow, src: dict) -> bool:
    for name, want in row.fields.items():
        got = src.get(name)
        if want is PRESENT:
            ok = got is not None
        elif want is None:
            ok = got is None
        elif isinstance(want, Status):
            ok = want.matches(got)
        else:
            ok = got == want
        if not ok:
            return False
    return True


def _ts(obj: dict) -> datetime | None:
    value = obj.get("timestamp")
    ts = _to_dt(value) if isinstance(value, str) else None
    # A shift of hours overflows years 1 and 9999; Postgres refuses +16:00.
    return ts.astimezone(timezone.utc) if ts is not None and MINYEAR < ts.year < MAXYEAR else None


def error_row(obj: dict, line_num: int) -> dict:
    """One error record's row; only an `unknown` kind keeps its fields."""
    uuid = obj.get("uuid")
    shape = ASSISTANT if obj.get("type") == ASSISTANT else SYSTEM
    row = {"line_num": line_num, "uuid": uuid if isinstance(uuid, str) and uuid else None, "ts": _ts(obj),
           "is_system": shape == SYSTEM, "kind": UNKNOWN, "error": None, "api_error": None,
           "api_error_status": None, "api_error_type": None, "error_text": None}
    if shape == ASSISTANT:
        src, text = obj, assistant_text(obj)
    else:
        src = err = as_dict(obj.get("error"))
        answer = _nested_answer(err)
        text = err.get("message")
        if text is None:
            text = answer.get("message")
    low = text.lower() if isinstance(text, str) else ""
    for kind_row in _BY_SHAPE[shape]:
        if _fields_match(kind_row, src) and (not kind_row.text or any(t in low for t in kind_row.text)):
            row["kind"] = kind_row.kind
            return row
    if shape == ASSISTANT:
        row["error"], row["api_error"] = _stored(obj.get("error")), _stored(obj.get("apiError"))
        row["api_error_status"], row["api_error_type"] = _stored(obj.get("apiErrorStatus")), _stored(obj.get("apiErrorType"))
        row["error_text"] = _stored(None if text == "" else text)
    else:
        row["api_error_status"] = _stored(err.get("status"))
        row["api_error_type"] = _stored(err.get("type") if err.get("type") is not None else answer.get("type"))
        row["error_text"] = _stored(None if text == "" else text)
    return row
