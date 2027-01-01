-- a value, true from read_at to seen_at
CREATE TABLE IF NOT EXISTS limit_reading (
  account       TEXT        NOT NULL,
  window_s      INTEGER     NOT NULL,
  read_at       TIMESTAMPTZ NOT NULL,
  seen_at       TIMESTAMPTZ NOT NULL,
  used_percent  REAL        NOT NULL,
  resets_at     TIMESTAMPTZ,
  PRIMARY KEY (account, window_s, read_at)
);
