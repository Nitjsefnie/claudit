-- The stored meter pair joins usage_rollup's grain (SV-ROLLUP); 0: none.
ALTER TABLE usage_rollup
  ADD COLUMN IF NOT EXISTS long_context_input_mult DOUBLE PRECISION NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS long_context_output_mult DOUBLE PRECISION NOT NULL DEFAULT 0;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conname = 'usage_rollup_pkey'
       AND conrelid = 'usage_rollup'::regclass
       AND pg_get_constraintdef(oid) LIKE '%long_context_output_mult%'
  ) THEN
    ALTER TABLE usage_rollup DROP CONSTRAINT IF EXISTS usage_rollup_pkey;
    ALTER TABLE usage_rollup ADD CONSTRAINT usage_rollup_pkey PRIMARY KEY
      (ses_id, hour, model_id, provider_id, is_main, long_context,
       long_context_input_mult, long_context_output_mult);
  END IF;
END $$;
