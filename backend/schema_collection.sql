-- Optional collection storage permits NULL for fields not collected. Keep
-- types/defaults so older named-column writers still satisfy the schema.
ALTER TABLE files ADD COLUMN IF NOT EXISTS collection_flags TEXT[];
ALTER TABLE files ADD COLUMN IF NOT EXISTS transcript_format TEXT;

-- The directory a transcript started in and the instruction files it loaded
-- (context_intake): one array element per file per `instructions` attachment,
-- until = the line that ended it, NULL while still loaded at end of file.
ALTER TABLE files ADD COLUMN IF NOT EXISTS start_cwd TEXT;
ALTER TABLE files ADD COLUMN IF NOT EXISTS instruction_lines INTEGER[];
ALTER TABLE files ADD COLUMN IF NOT EXISTS instruction_until INTEGER[];
ALTER TABLE files ADD COLUMN IF NOT EXISTS instruction_paths TEXT[];
ALTER TABLE files ADD COLUMN IF NOT EXISTS instruction_chars INTEGER[];
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conrelid = 'files'::regclass AND conname = 'files_instruction_cardinality'
  ) THEN
    ALTER TABLE files ADD CONSTRAINT files_instruction_cardinality CHECK (
      cardinality(instruction_lines) = cardinality(instruction_until)
      AND cardinality(instruction_lines) = cardinality(instruction_paths)
      AND cardinality(instruction_lines) = cardinality(instruction_chars)
    );
  END IF;
END $$;
ALTER TABLE files ALTER COLUMN models DROP NOT NULL;
ALTER TABLE files ALTER COLUMN prompt_count DROP NOT NULL;
ALTER TABLE files ALTER COLUMN turn_count DROP NOT NULL;
ALTER TABLE records ALTER COLUMN turn_flags DROP NOT NULL;
ALTER TABLE records ALTER COLUMN turn_tool_results DROP NOT NULL;
ALTER TABLE records ALTER COLUMN cache_write_tokens DROP NOT NULL;

-- No app query needs records_request_idx or tool_uses_tool_idx (#958):
-- api_cache returns request_id but sorts by token counts; api_tool_panels
-- and ingest_rollup_hourly filter time/model/canonical rows and group tools.
-- Actual incidental optimizer index selection has not been measured.
DROP INDEX IF EXISTS public.records_request_idx;
DROP INDEX IF EXISTS public.tool_uses_tool_idx;
