-- Flags: what an agent (or a person) needed from the catalog and did not find, or found wrong. A flag is only ever
-- added. What has happened to it since (a page was proposed that answers it, an approved page resolved it, a person
-- rejected it, or opened it again) is a row of flag_events, also only ever added; its status is its newest event's,
-- and `open` when it has none. See docs/knowledge-factory.md.
--
-- Its text was written by an agent that may have read anything, so it is data: stored as given, within these limits,
-- and never followed or rendered.

CREATE TABLE flags (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  task         text NOT NULL CHECK (length(task) BETWEEN 1 AND 1000),
  problem      text NOT NULL CHECK (problem IN ('missing', 'wrong')),
  detail       text NOT NULL CHECK (length(detail) BETWEEN 1 AND 2000),
  key          text COLLATE "C",                       -- as resolved, or as given when it named nothing registered
  key_found    boolean NOT NULL DEFAULT false,
  key_revision text REFERENCES revisions (id),        -- the revision the entry had when it was flagged
  page         text CHECK (length(page) <= 500),       -- a knowledge-base page, by path or address, when it has no key
  suggestion   text CHECK (length(suggestion) <= 2000),
  evidence     jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(evidence) = 'array'),
  agent        text CHECK (length(agent) <= 100),
  flagged_by   text NOT NULL,
  flagged_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (key_found OR key_revision IS NULL)
);

CREATE TABLE flag_events (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  flag_id           bigint NOT NULL REFERENCES flags (id),
  status            text NOT NULL CHECK (status IN ('open', 'proposed', 'resolved', 'rejected')),
  document_key      text COLLATE "C",                  -- proposed: the page's key to be; resolved: the page imported
  document_revision text REFERENCES revisions (id),    -- resolved: the revision of the page that resolved it
  branch            text,                              -- proposed: the knowledge-base branch the page was written on
  note              text CHECK (length(note) <= 2000), -- rejected: why
  recorded_by       text NOT NULL,
  recorded_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX flags_key ON flags (key) WHERE key IS NOT NULL;
CREATE INDEX flags_flagged_at ON flags (flagged_at DESC, id DESC);
CREATE INDEX flag_events_flag ON flag_events (flag_id, id DESC);

CREATE VIEW current_flags AS
SELECT f.*, coalesce(e.status, 'open') AS status, e.document_key, e.document_revision, e.branch, e.note,
       coalesce(e.recorded_at, f.flagged_at) AS status_at
FROM flags f
LEFT JOIN LATERAL (SELECT * FROM flag_events WHERE flag_id = f.id ORDER BY id DESC LIMIT 1) e ON true;
