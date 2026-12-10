-- What a catalog of ten thousand tables needs to stay quick.

-- "The newest point in the order of all revisions" is asked once for every table a project uses.
CREATE INDEX revisions_seq ON revisions (seq);

-- How many top-level jobs read each table on each UTC day, and when the last of them was created. Lists and search
-- rank by reads; counting them from every job of the last month each time does not scale. `odcl.popularity.refresh`
-- keeps this current after each sync of the job history. A script that runs past midnight counts on both days.
CREATE TABLE table_reads (
  path      text COLLATE "C" NOT NULL,
  day       date NOT NULL,
  reads     integer NOT NULL,
  last_read timestamptz NOT NULL,
  PRIMARY KEY (path, day)
);

CREATE INDEX table_reads_day ON table_reads (day);

INSERT INTO table_reads (path, day, reads, last_read)
SELECT lower(t.table_key), (j.created_at AT TIME ZONE 'UTC')::date,
       count(DISTINCT (j.execution_project, coalesce(j.parent_job_id, j.job_id))), max(j.created_at)
FROM query_tables t JOIN query_jobs j USING (execution_project, location, job_id)
WHERE t.role = 'read' GROUP BY 1, 2;
