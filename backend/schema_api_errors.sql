-- One row per API error record (SV-API-ERRORS).
CREATE TABLE IF NOT EXISTS api_errors (
  ts                 TIMESTAMPTZ,
  file_id            INTEGER  NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
  line_num           INTEGER  NOT NULL,
  api_error_kind_id  SMALLINT NOT NULL REFERENCES dim_api_error_kind(id),
  uuid               TEXT,
  -- Set for 'unknown' only.
  error              TEXT,
  api_error          TEXT,
  api_error_status   TEXT,
  api_error_type     TEXT,
  error_text         TEXT,
  is_system          BOOLEAN  NOT NULL,
  is_canonical       BOOLEAN  NOT NULL DEFAULT TRUE,
  PRIMARY KEY (file_id, line_num)
);
CREATE INDEX IF NOT EXISTS api_errors_ts_idx ON api_errors (ts);
