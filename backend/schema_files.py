"""The schema's files, which db applies at startup as one script."""
from __future__ import annotations

from pathlib import Path

_HERE = Path(__file__).resolve().parent

SCHEMA_PATH = _HERE / "schema.sql"

# The order matters. schema.sql is first, since later ALTERs need it. Files that add columns
# come before schema_dims, which rebuilds the fact and rollup tables. schema_types then
# narrows surrogate columns and drops dimension foreign keys; schema_records_price takes
# prices in the row or split off. schema_timelines follows the identity conversions,
# schema_response_sizes needs proj_id, schema_api_errors file_id and its kind dimension.
SCHEMA_PATHS = (SCHEMA_PATH, _HERE / "schema_web_metrics.sql",
                _HERE / "schema_request_fee.sql",
                _HERE / "schema_replay.sql",
                _HERE / "schema_web_search.sql",
                _HERE / "schema_cache_write.sql",
                _HERE / "schema_collection.sql",
                # Drops a derived table of another shape: after the files that add
                # columns to it, before schema_dims.sql creates it again.
                _HERE / "schema_widths.sql",
                _HERE / "schema_dims.sql",
                _HERE / "schema_types.sql",
                _HERE / "schema_records_price.sql",
                _HERE / "schema_timelines.sql",
                _HERE / "schema_response_sizes.sql",
                _HERE / "schema_rollup_pair.sql",
                _HERE / "schema_meter_components.sql",
                _HERE / "schema_api_errors.sql",
                _HERE / "schema_scale.sql",
                _HERE / "schema_limits.sql")


def read_schema() -> str:
    """All files as one script: one transaction, one lock, one stamp. A transaction per file
    could leave a database stamped as current with a table missing (SV-SCHEMA-AUTOAPPLY).
    """
    return "\n".join(path.read_text(encoding="utf-8") for path in SCHEMA_PATHS)
