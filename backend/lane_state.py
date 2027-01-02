"""Lane state."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from backend.flags import ALL_COLLECTIONS_ON, CollectionPolicy
from backend.parse_collection import ParseCollection, parse_collection

if TYPE_CHECKING:
    from backend.codex_fork import RolloutReader
    from backend.lane_generation import LaneGeneration


@dataclass
class _ParseState:
    file_key: str
    collection: CollectionPolicy = field(default=ALL_COLLECTIONS_ON, kw_only=True)
    collect: ParseCollection = field(init=False)
    lane_generation: LaneGeneration | None = field(init=False, default=None)
    records: list[dict] = field(default_factory=list)
    tool_uses: list[dict] = field(default_factory=list)
    rate_limit_hits: list[dict] = field(default_factory=list)
    api_errors: list[dict] | None = None
    tool_result_is_error: dict[str, bool] = field(default_factory=dict)
    tool_result_error_info: dict[str, tuple[str, str | None]] = field(
        default_factory=dict)
    exited_calls: set[str] = field(default_factory=set)  # failed by a command
    turns: list[dict] = field(default_factory=list)
    current_turn: dict | None = None
    current_turn_id: str | None = None
    pending_turn_begin_ts: datetime | None = None
    first_assistant_event_ts: datetime | None = None
    reply_chars: int = 0
    first_event_ts: datetime | None = None
    agent_role: str | None = None
    service_tier: str | None = None

    def __post_init__(self) -> None:
        self.collect = parse_collection(self.collection)
        if self.collection is ALL_COLLECTIONS_ON or self.collection.enabled("generation_speed"):
            from backend.lane_generation import LaneGeneration  # pylint: disable=import-outside-toplevel
            self.lane_generation = LaneGeneration()


@dataclass
class CodexCall:
    """When it waited for its output, in epoch milliseconds; `until` is None while it does."""
    program: str
    since: float
    until: float | None = None


@dataclass
class _CodexState(_ParseState):
    lines: list[bytes] = field(default_factory=list)
    prev_usage: dict | None = None
    searches: list[tuple[int, str]] = field(default_factory=list)  # pending: line, id
    owner: str | None = None  # the thread whose requests the lines hold
    # A fork's threads yet to start, youngest first: when created, id.
    lineage: list[tuple[datetime | None, str | None]] = field(default_factory=list)
    fork_line: int = 0  # a fork's first own line, past every line until it comes, else 0
    undated: bool = False  # no line carries started_at
    repeated_to: int | None = None  # None until read
    web_run_calls: set[str] = field(default_factory=set)
    calls: dict[str, CodexCall] = field(default_factory=dict)
    open_calls: dict[str, CodexCall] = field(default_factory=dict)  # without an output yet
    model: str | None = None
    patch_target: tuple[int, str | None] | None = None
    last_rl_kind: str | None = None
    session_id: str | None = None
    thread_id: str | None = None
    thread_seen: bool = False
    base: object = None  # where in another rollout, which it does not repeat, it goes on
    read_rollout: RolloutReader | None = None
    records_usage: bool = False  # has token_usage_records
    usage_record: tuple[int, datetime | None, dict, tuple[str | None, str | None]] | None = None
    cut: list[dict] = field(default_factory=list)  # usages no token_count books


@dataclass
class _KimiCodeState(_ParseState):
    """Steers awaiting delivery, counted prompts' times, API-error rows."""

    pending_steers: list[list] = field(default_factory=list)
    prompt_ts: list[datetime | None] = field(default_factory=list)
    api_errors: list[dict] | None = field(default_factory=list)
    adopt_turn_id: bool = False
