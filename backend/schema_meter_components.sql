-- Stored long-context cache factors (NULL: the stored input factor) join
-- records_price and usage_rollup's grain (SV-ROLLUP); 0 there: none.
ALTER TABLE records_price
  ADD COLUMN IF NOT EXISTS long_context_create_5m_mult DOUBLE PRECISION,
  ADD COLUMN IF NOT EXISTS long_context_create_1h_mult DOUBLE PRECISION,
  ADD COLUMN IF NOT EXISTS long_context_read_mult DOUBLE PRECISION;
ALTER TABLE usage_rollup
  ADD COLUMN IF NOT EXISTS long_context_create_5m_mult DOUBLE PRECISION NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS long_context_create_1h_mult DOUBLE PRECISION NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS long_context_read_mult DOUBLE PRECISION NOT NULL DEFAULT 0;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conname = 'usage_rollup_pkey'
       AND conrelid = 'usage_rollup'::regclass
       AND pg_get_constraintdef(oid) LIKE '%long_context_read_mult%'
  ) THEN
    ALTER TABLE usage_rollup DROP CONSTRAINT IF EXISTS usage_rollup_pkey;
    ALTER TABLE usage_rollup ADD CONSTRAINT usage_rollup_pkey PRIMARY KEY
      (ses_id, hour, model_id, provider_id, is_main, long_context,
       long_context_input_mult, long_context_output_mult,
       long_context_create_5m_mult, long_context_create_1h_mult,
       long_context_read_mult);
  END IF;
END $$;
-- NULL: the token sum. Last, as schema_widths.sql lists it.
ALTER TABLE records ADD COLUMN IF NOT EXISTS ctx_input INTEGER;
