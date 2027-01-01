"""Atomic per-file persistence, re-exported by ingest."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from typing import Any

from backend.file_timelines import ctx_columns
from backend.instruction_files import CONTEXT_FIELDS
from backend import (constants, db, dims, ingest_api_errors, ingest_identity,
                     ingest_rate_state, ingest_rows, key_layout, parse, r2, rate_fingerprint,
                     turn_flag_bits, uuid_split)
from backend.flags import CollectionPolicy
from backend.flag_registry import COLLECTION_SPECS
from backend.parse_collection import mask_collected_fields


def _strip_nul(value: Any) -> Any:
    """Strip NUL from every string: PostgreSQL refuses it in text and jsonb, and one value
    aborts the file's statement. A marker write outside _persist needs its own call.
    Identities survive: an object key cannot hold NUL.
    """
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, dict):
        for k in value:
            value[k] = _strip_nul(value[k])
        return value
    if isinstance(value, list):
        for i, v in enumerate(value):
            value[i] = _strip_nul(v)
        return value
    if isinstance(value, tuple):
        return tuple(_strip_nul(v) for v in value)
    return value


# Stored INT4. A rollup's totals are BIGINT: a corpus sum exceeds INT4.
_RECORD_INT4 = (
    "fresh_tokens", "cache_creation_tokens", "cache_read_tokens",
    "cache_write_tokens", "output_tokens", "eph5_tokens", "eph1h_tokens",
    "thinking_tokens", "text_chars", "ctx_input",
)
_TOOL_INT4 = ("lines_added", "lines_deleted", "result_chars")
_INT4_MIN = -(1 << 31)
_INT4_MAX = (1 << 31) - 1


def _int4(value, column: str):
    """The column would refuse it too, but without naming itself or the value."""
    if value is None:
        return None
    if (not isinstance(value, int) or isinstance(value, bool)
            or not _INT4_MIN <= value <= _INT4_MAX):
        raise ValueError(
            f"{column}={value!r} does not fit its INT4 column")
    return value


def _map_record_dims(cur, records, model_ids, provider_ids, stop_ids,
                     effort_ids, cli_ids) -> None:
    pricing_id = dims.dim_id(cur, "dim_pricing_version",
                             constants.PRICING_VERSION)
    fingerprints = [
        rate_fingerprint.pair_fingerprint(rec["model"], rec.get("provider"))
        for rec in records
    ]
    fp_ids = dims.dim_ids(cur, "dim_rate_fingerprint", fingerprints)
    for rec, fp in zip(records, fingerprints):
        rec["model_id"] = model_ids[rec["model"]]
        rec["provider_id"] = provider_ids.get(rec.get("provider"))
        rec["stop_reason_id"] = stop_ids.get(rec.get("stop_reason"))
        rec["effort_id"] = effort_ids.get(rec.get("effort"))
        rec["pricing_version_id"] = pricing_id
        rec["rate_fingerprint_id"] = fp_ids[fp]
        # an absent version stays NULL and gets no dim row
        rec["cli_version_id"] = cli_ids.get(rec.get("cli_version"))


def _map_tool_dims(tools, model_ids, tool_ids, error_ids, agent_type_ids,
                   agent_model_ids) -> None:
    for tu in tools:
        tu["tool_name_id"] = tool_ids[tu["tool_name"]]
        tu["model_id"] = model_ids.get(tu.get("model"))
        tu["error_kind_id"] = error_ids.get(tu.get("error_kind"))
        tu["agent_type_id"] = agent_type_ids.get(tu.get("agent_type"))
        tu["agent_model_id"] = agent_model_ids.get(tu.get("agent_model"))


def _resolve_dims(cur, parsed) -> None:
    """Resolve dim ids in place. The fingerprint is that of the rate data that priced the
    rows.
    """
    records = parsed.get("records") or []
    tools = parsed.get("tool_uses") or []
    model_ids = dims.dim_ids(
        cur, "dim_model",
        [rec["model"] for rec in records]
        + [tu.get("model") for tu in tools])
    provider_ids = dims.dim_ids(
        cur, "dim_provider", [rec.get("provider") for rec in records])
    stop_ids = dims.dim_ids(
        cur, "dim_stop_reason", [rec.get("stop_reason") for rec in records])
    effort_ids = dims.dim_ids(
        cur, "dim_effort", [rec.get("effort") for rec in records])
    tool_ids = dims.dim_ids(
        cur, "dim_tool_name", [tu["tool_name"] for tu in tools])
    error_ids = dims.dim_ids(
        cur, "dim_error_kind", [tu.get("error_kind") for tu in tools])
    agent_type_ids = dims.dim_ids(
        cur, "dim_agent_type", [tu.get("agent_type") for tu in tools])
    agent_model_ids = dims.dim_ids(
        cur, "dim_agent_model", [tu.get("agent_model") for tu in tools])
    cli_ids = dims.dim_ids(
        cur, "dim_cli_version", [rec.get("cli_version") for rec in records])
    _map_record_dims(cur, records, model_ids, provider_ids, stop_ids,
                     effort_ids, cli_ids)
    _map_tool_dims(tools, model_ids, tool_ids, error_ids, agent_type_ids,
                   agent_model_ids)


# The primary key comes first.
_TOOL_COLUMNS = {
    "file_id": "int4", "line_num": "int4", "idx": "int4", "ts": "timestamptz", "tool_name_id": "int2",
    "model_id": "int2", "tool_use_id": "text", "is_error": "bool", "error_kind_id": "int2",
    "error_text": "text", "lines_added": "int4", "lines_deleted": "int4", "agent_type_id": "int2",
    "agent_model_id": "int2", "dispatch_prompt_chars": "int4", "dispatch_brief_ref": "bool",
    "dispatch_name": "text", "result_chars": "int4", "read_kind": "bool", "read_targets": "text[]",
    "write_targets": "text[]", "is_reread": "bool", "is_replay": "bool", "is_noop": "bool",
    "patch_ids": "text[]",
}
_RECORD_COLUMNS = {
    "file_id": "int4", "line_num": "int4", "uuid_col": "uuid", "seq": "int4", "fallback": "text",
    "request_id": "text", "ts": "timestamptz", "model_id": "int2", "fresh_tokens": "int4",
    "cache_creation_tokens": "int4", "cache_read_tokens": "int4", "cache_write_tokens": "int4",
    "output_tokens": "int4", "eph5_tokens": "int4", "eph1h_tokens": "int4", "web_search_requests": "int4",
    "text_chars": "int4", "reply_latency_s": "numeric", "generation_s": "numeric",
    "output_tokens_per_s": "numeric", "stop_reason_id": "int2", "effort_id": "int2", "thinking_tokens": "int4",
    "cli_version_id": "int2", "turn_flags": "int4", "turn_tool_results": "int4", "provider_id": "int2",
    "is_replay": "bool", "ctx_input": "int4",
}
_PRICE_COLUMNS = {
    "file_id": "int4", "line_num": "int4", "cost_usd": "numeric", "long_context": "bool",
    "long_context_input_mult": "float8", "long_context_output_mult": "float8",
    "long_context_create_5m_mult": "float8", "long_context_create_1h_mult": "float8",
    "long_context_read_mult": "float8", "pricing_version_id": "int2", "rate_fingerprint_id": "int2",
}


def _write_facts(cur, parsed, file_id: int) -> None:
    if parsed.get("tool_uses"):
        # Only Codex rows carry is_replay and patch_ids; NULL is_replay ranks as an original.
        for tu in parsed["tool_uses"]:
            tu.setdefault("is_replay", None)
            tu.setdefault("patch_ids", None)
            for column in _TOOL_INT4:
                tu[column] = _int4(tu[column], f"tool_uses.{column}")
            # every reader takes NULL as empty
            tu["read_targets"] = tu["read_targets"] or None
            tu["write_targets"] = tu["write_targets"] or None
            # TRUE: the whole file went into context. An unknown kind must fail, not store FALSE.
            kind = tu["read_kind"]
            if kind is not None and kind not in ("whole", "slice"):
                raise ValueError(f"read_kind={kind!r} is not two-valued")
            tu["read_kind"] = None if kind is None else kind == "whole"
            tu["file_id"] = file_id
    ingest_rows.replace_rows(cur, "tool_uses", _TOOL_COLUMNS, parsed.get("tool_uses") or [], file_id)
    if parsed["records"]:
        # long_context is NULL, read as FALSE, where no meter applies. The multiplier pair
        # is stored with the cost, so that buckets add up while a reprice is interrupted.
        # web_search_requests is stored only where the transcript counts them.
        #
        # Cost, meter and version stamps go to records_price, a narrow table with
        # fillfactor 50: a reprice rewrites no records page. _resolve_dims takes the stamps
        # from the current constants, never from parse fields.
        for rec in parsed["records"]:
            rec.update({k: rec.get(k) for k in (
                "long_context", "provider", "web_search_requests",
                "is_replay", "generation_s", "output_tokens_per_s", "ctx_input")})
            window = (rec["fresh_tokens"] + rec["cache_creation_tokens"]
                      + rec["cache_read_tokens"])
            rec.update(ingest_rate_state.stored_meter(
                rec["model"], window if rec["ctx_input"] is None else rec["ctx_input"],
                rec["long_context"]))
            if rec["ctx_input"] == window:
                rec["ctx_input"] = None
            for column in _RECORD_INT4:
                rec[column] = _int4(rec[column], f"records.{column}")
            # NULL says collection was off: flags_to_mask(None) would store 0
            rec["turn_flags"] = (
                None if rec["turn_flags"] is None
                else turn_flag_bits.flags_to_mask(rec["turn_flags"]))
            # after the NUL strip; the parse output keeps the text, which the browser mirrors
            parts = uuid_split.split_uuid(rec.get("uuid"))
            rec["uuid_col"] = (uuid.UUID(parts.uuid_col)
                               if parts.uuid_col is not None else None)
            rec["seq"] = parts.seq
            rec["fallback"] = parts.fallback
            rec["file_id"] = file_id
    ingest_rows.replace_rows(cur, "records", _RECORD_COLUMNS, parsed["records"], file_id)
    # The FK on records_price(file_id, line_num) deletes it with a rewritten record. A row
    # whose cost stands keeps its stamps, for the run's reprice to advance.
    ingest_rows.replace_rows(cur, "records_price", _PRICE_COLUMNS, parsed["records"], file_id,
                             unread=("pricing_version_id", "rate_fingerprint_id"))


def _persist(obj, proj, parsed, parser_version) -> None:
    """Persist one file in one transaction.

    session_id and is_main come from key_layout.classify, so a subagent is never main.
    The project id is the walk's: one derived from the key would split a merged lane
    project whose marker read failed.
    """
    stamp = parsed.get('collection_flags')
    if stamp:
        # by the worker's own stamp, never the ambient CONFIG
        mask_collected_fields(parsed, CollectionPolicy(frozenset(stamp), COLLECTION_SPECS))
    info = key_layout.classify(r2.split_key(obj.key)[1])
    if info is None:
        raise ValueError(f"not a transcript key: {obj.key}")
    session_id, is_main = info.session_id, info.is_main
    project_id = proj["project_id"]
    with db.viz_conn() as c, c.cursor() as cur:
        # Before any SQL. How display_name merges is in ingest_identity.py.
        proj = {k: v for k, v in proj.items() if k != "case_counts"}
        proj["display_name_set"] = bool(proj.get("display_name_set"))
        proj = _strip_nul(proj)
        parsed = _strip_nul(parsed)
        ingest_identity.upsert_project(cur, proj)
        file_id = ingest_identity.upsert_file(cur, {
            "file_key": obj.key,
            "project_id": project_id,
            "session_id": session_id,
            "is_main": is_main,
            "r2_etag": obj.etag,
            "r2_size_bytes": obj.size,
            "r2_last_modified": obj.last_modified,
            "parsed_at": datetime.now(timezone.utc),
            "parser_version": parser_version,
            "transcript_format": parsed.get("transcript_format"),
            **ctx_columns(parsed["ctx_turns"]),
            "turn_count": parsed["turn_count"],
            "prompt_count": parsed["prompt_count"],
            "prompt_ts": parsed.get("prompt_ts", []),
            "rate_limit_hits": json.dumps(
                parsed.get("rate_limit_hits", []), default=str
            ),
            "agent_type": parsed.get("agent_type", parse.DEFAULT_AGENT_TYPE),
            "models": parsed.get("models", []),
            "teammate_name": parsed.get("teammate_name"),
            **{name: parsed.get(name) for name in CONTEXT_FIELDS},
            "collection_flags": (list(stamp)
                                 if stamp is not None else None),
        })
        _resolve_dims(cur, parsed)
        _write_facts(cur, parsed, file_id)
        ingest_api_errors.replace_rows(cur, file_id, parsed.get("api_errors"))
        c.commit()
