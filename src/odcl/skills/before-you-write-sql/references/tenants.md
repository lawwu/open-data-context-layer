# One definition, many tenants

Some tables are deployed once per tenant: the same definition, a copy in each tenant's schema. The catalog answers with the definition, not every copy. A result with `tenants: N` is such a definition.

## For one tenant

Pass `tenant` (its key, e.g. `acme`) to `get_entry`, `documents_for` and `joins_for`. You get what holds for every tenant plus what holds for that one, and the copy's real table path in `at_tenant`. Query that path, not the definition's.

## Across tenants

Call `tenants_for` on the definition first.

- `schema.differences` lists tenants that lack a column of the definition or have an extra one. A `UNION ALL` across tenants breaks, or silently fills nulls, on those. Leave them out or handle the column.
- `rollups` give a trap once with the tenants it holds for, and a join's match rate as a range. A join that works at most tenants and fails at some is a join that fails: check the tenants you will query.
- `coverage` says what each tenant's data spans. Tenants with no data in the question's period make a cross-tenant average wrong.

Say in the answer which tenants the query covers and which you left out, and why.
