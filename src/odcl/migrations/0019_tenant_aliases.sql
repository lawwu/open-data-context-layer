-- The tenants the catalog knows by key, and the other names each goes by. A tenant often has a different name in
-- each layer: `acme-prod-4821` in its source project, `acme` in a feature table's name. Every name is a row, the
-- key itself included (alias = tenant), so the keys are the distinct values of `tenant`. A name is of one tenant.
-- The catalog keeps only keys and names: who a tenant is stays in the system that owns tenants.

CREATE TABLE tenant_aliases (
  alias       text PRIMARY KEY,
  tenant      text NOT NULL,
  recorded_by text NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX tenant_aliases_tenant ON tenant_aliases (tenant);
