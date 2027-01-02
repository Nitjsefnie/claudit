-- '' if main, else the key in its thread's directory.
ALTER TABLE files ADD COLUMN IF NOT EXISTS copy TEXT GENERATED ALWAYS AS (
  CASE WHEN is_main THEN '' ELSE
    regexp_replace(file_key, '^[^/]*/(sessions/)?[^/]*/[^/]*/(rollouts/[^/]*/)?|[.]xz$', '', 'g') END) STORED;
CREATE INDEX IF NOT EXISTS files_copy_idx ON files (session_id, copy);
-- One request's largest (SV-ROLLUP).
ALTER TABLE usage_rollup
  ADD COLUMN IF NOT EXISTS max_output_tokens INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS max_cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS max_cache_read_tokens INTEGER NOT NULL DEFAULT 0;
-- The leading prompts and turns another transcript of the session holds (SV-CANONICAL-FLAG).
ALTER TABLE files
  ADD COLUMN IF NOT EXISTS repeated_prompts INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS repeated_turns INTEGER NOT NULL DEFAULT 0;
