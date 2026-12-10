-- What was measured of a table: how many rows it holds, how big it is, and when its data last changed. These change
-- with the data, not with the definition, so they are kept beside the entry rather than in its revisions: reading
-- a table that grew is not a new revision of it. One row per reading that differs from the one before; a reading
-- that finds the same numbers only moves `checked_at`, so the history is how the table changed, not how often
-- someone looked.

CREATE TABLE table_measurements (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  entry_key    text COLLATE "C" NOT NULL REFERENCES entries (key),
  source       text NOT NULL,
  row_count    bigint,
  bytes        bigint,
  modified_at  timestamptz,
  partitions   bigint,
  expires_at   timestamptz,
  storage      jsonb,
  observed_at  timestamptz NOT NULL,
  checked_at   timestamptz NOT NULL,
  recorded_by  text NOT NULL
);

CREATE INDEX table_measurements_entry ON table_measurements (entry_key, observed_at DESC, id DESC);
