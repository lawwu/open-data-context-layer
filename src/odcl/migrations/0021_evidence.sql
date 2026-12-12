-- An incremental cursor alone gives no lower bound on the history we checked.
CREATE TABLE job_history_coverage (
    execution_project text PRIMARY KEY,
    windows tstzmultirange NOT NULL
);

-- Old manifests record the expected digest but do not say which comparison ran.
ALTER TABLE model_builds ADD COLUMN artifact_verified text CHECK (artifact_verified IN ('sha256', 'generation'));

CREATE VIEW latest_model_builds AS
SELECT DISTINCT ON (b.project_key) b.project_key, b.id, b.version, t.ended_at AS trained_at,
       count(*) OVER (PARTITION BY b.project_key) AS versions
FROM model_builds b JOIN executions t ON t.id = b.producing_execution
ORDER BY b.project_key, t.ended_at DESC NULLS LAST, b.id DESC;

-- Older bindings could keep literals in field expressions, including in digest-only mode.
-- Clear untrusted expressions while retaining source pins and plain identifiers in template mode.
UPDATE version_columns c SET expression = NULL
WHERE c.expression IS NOT NULL AND EXISTS (
    SELECT 1 FROM dataset_version_exports x WHERE x.dataset_version_id = c.dataset_version_id
    AND (x.sql_template IS NULL OR c.expression !~ '^[A-Za-z_][A-Za-z_0-9.]*$')
);

ALTER TABLE quality_results ALTER COLUMN entry_revision DROP NOT NULL;
UPDATE quality_results q SET entry_revision = NULL FROM revisions r
WHERE q.entry_revision = r.id AND r.recorded_at > q.observed_at;

-- Keep confirmation times so a backfill can split an interval of identical measurements.
ALTER TABLE table_measurements ADD COLUMN confirmations timestamptz[] NOT NULL DEFAULT '{}';
CREATE INDEX table_measurements_checked ON table_measurements (entry_key, checked_at DESC, id DESC);
