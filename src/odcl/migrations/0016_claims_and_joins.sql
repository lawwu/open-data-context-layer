-- Typed claims: what a page says about an entry can say what kind of statement it is (a trap, vocabulary, a statistic,
-- coverage) and how much it matters. A `describes` link keeps them as a list of {kind, severity, section, says}, so
-- one page can make several claims about one entry. A link with no typed claim keeps `claims` NULL.

ALTER TABLE revision_links ADD COLUMN claims jsonb;

CREATE OR REPLACE VIEW current_links AS
SELECT s.key AS source_key, l.relation, l.target_key, l.target_revision, l.purpose, t.head_revision AS target_head, l.section, l.says, l.claims
FROM entries s
JOIN revision_links l ON l.source_revision = s.head_revision
JOIN entries t ON t.key = l.target_key;

-- Joins someone measured: the columns two tables were joined on, whether the join works, how many of the left side's
-- rows found a match, where and when it was measured, and the query that measured it. A foreign key says a join is
-- exact; this says what a join did, and can say that one does not work.
--
-- A join said by a document belongs to the revision of the page that said it, so it is current while that revision is
-- the page's head. One recorded by hand is current until a later one of the same columns and tenant, or until it is
-- retracted. `pairs` is [{"left", "right", "left_revision", "right_revision"}]: each column pinned to the revision it
-- had when the join was recorded, so a column redefined since can be reported.

CREATE TABLE joins (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  left_table        text COLLATE "C" NOT NULL REFERENCES entries (key),
  right_table       text COLLATE "C" NOT NULL REFERENCES entries (key),
  pairs             jsonb NOT NULL,
  outcome           text NOT NULL CHECK (outcome IN ('works', 'fails')),
  match_rate        double precision CHECK (match_rate BETWEEN 0 AND 1),
  tenant            text,
  query             text,
  measured_on       date,
  says              text,
  document_key      text COLLATE "C" REFERENCES entries (key),
  document_revision text REFERENCES revisions (id),
  section           text,
  recorded_by       text NOT NULL,
  recorded_at       timestamptz NOT NULL DEFAULT now(),
  retracted_by      text,
  retracted_at      timestamptz,
  CHECK ((document_key IS NULL) = (document_revision IS NULL))
);

CREATE INDEX joins_left ON joins (left_table);
CREATE INDEX joins_right ON joins (right_table);
CREATE INDEX joins_document ON joins (document_revision) WHERE document_revision IS NOT NULL;
