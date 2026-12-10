-- One definition, many tenants. A definition table's `instance_of` link to a copy can say which tenant the copy is
-- of, taken from the `{tenant}` part of the pattern that matched it. A link of any other relation keeps it NULL.

ALTER TABLE revision_links ADD COLUMN tenant text;

CREATE OR REPLACE VIEW current_links AS
SELECT s.key AS source_key, l.relation, l.target_key, l.target_revision, l.purpose, t.head_revision AS target_head, l.section, l.says, l.claims,
       l.tenant
FROM entries s
JOIN revision_links l ON l.source_revision = s.head_revision
JOIN entries t ON t.key = l.target_key;

-- Which tenants have a definition's table, without registering each copy: one row per definition and tenant, as an
-- importer last saw it (see odcl.tenants). `path` is the copy's table path, registered or not. `columns` is the
-- copy's column names when the listing gave them, to say where a copy's schema differs from the definition's.
-- A row is the latest observation, not a revision: the catalog keeps no history of it.

CREATE TABLE tenant_coverage (
  definition_key text COLLATE "C" NOT NULL REFERENCES entries (key),
  tenant         text NOT NULL,
  path           text,
  row_count      bigint CHECK (row_count >= 0),
  first_date     date,
  last_date      date,
  columns        jsonb,
  observed_at    timestamptz NOT NULL DEFAULT now(),
  recorded_by    text NOT NULL,
  PRIMARY KEY (definition_key, tenant)
);
