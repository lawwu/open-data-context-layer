# Importing

Where the catalog's tables, columns and lineage come from, and what each import records.

## Importing from dbt

`odcl import --dbt target/` reads `manifest.json` (run `dbt compile` or `dbt run` first), and `catalog.json` for column types when `dbt docs generate` has written it.

- Every source and model becomes a table, with its layer (from `meta.layer`, a bronze/silver/gold tag, or the schema name), owner (`meta.owner`) and description.
- Table lineage comes from dbt's dependency graph. Column lineage is read from each model's compiled SQL with [sqlglot](https://github.com/tobymao/sqlglot).
- Each entry records the file that defines it and the commit that last changed that file, with a link when the repository has a web address.
- Importing again changes nothing unless something changed. Redefining a table does not create new revisions of everything built from it; those entries report that their input changed.
- A column that sqlglot cannot trace fully (a row count, for example) is tagged `lineage:partial`.
- With `--templates`, models written alike once per tenant are registered as copies of one template: see [Templates: a definition with no table](#templates-a-definition-with-no-table).

## Importing from BigQuery

The BigQuery commands need the `bigquery` extra, and read through [Sounding](https://github.com/lawwu/sounding). Sign in once with `gcloud auth application-default login`. Every call is free: `tables.get` for schemas and `jobs.list` for jobs. No query is run.

```sh
uv sync --all-extras
uv run odcl import --bigquery my-project.features.shift_inputs my-project.raw.shift_totals
uv run odcl sync bigquery-jobs --project my-job-project
uv run odcl history table my-project.features.shift_inputs --since 7d --patterns
```

**Schemas.** Each table becomes a table entry and each field a column, nested fields by dotted path (`shift.hours_at_cutoff`). A snapshot records its base table and snapshot time. Row counts and sizes are left out, so importing again changes nothing unless the definition changed.

**Rows, size and freshness.** The same `tables.get` call says how many rows a table holds, how many bytes, when its data was last modified, how many partitions it has and when it expires. These change with the data, not with the definition, so they are kept beside the entry as what was [measured](#what-was-measured-of-a-table) of it: importing a table that grew records the new numbers and is not a new revision.

**A table that must be filtered on its partition column** says so as a trap, first on its page and in every search result, as [traps from documents](describing-data.md#traps-and-other-typed-claims) are: BigQuery rejects a query of it without the filter. Its columns show the trap too. No document says this one; the table does (`source: bigquery`).

**Job history.** `sync bigquery-jobs` reads the query jobs created in one project, the project the jobs ran in, which may differ from where the tables live. Reading other people's jobs needs `bigquery.jobs.listAll` on that project.

- The first sync goes back 7 days (`--backfill`, up to the 180 days BigQuery keeps). Each later sync starts 6 hours before the last finished window ended, or at the oldest job still running, and keeps every job once.
- To read one window instead, such as the minutes a pipeline task ran, give `--since` and `--until` (ISO 8601, UTC unless it says; `--since` also takes a span back from now like `12h`), or `--pipeline-run JOB` and optionally `--task NAME` to use the window that run or task reports. Its jobs are kept like any others, but the window is not recorded as read through, so the next regular sync still starts where the last one ended. An `--until` later than now is read as now, so a regular sync is never recorded as read past the present.

  ```sh
  uv run odcl sync bigquery-jobs --project my-job-project --pipeline-run projects/P/locations/L/pipelineJobs/J --task load-data
  ```
- A sync that is interrupted keeps the pages it read but does not record the window as finished, so the next sync reads it again.
- A job that finished is never replaced by an older reading that says it is still running.
- Jobs labelled as a metadata collector's own (`sounding_action`, `odcl_action`) are left out.

**What a job tells you.** A `read` is a table the job reported referencing. A `write` is recorded only for a statement that succeeded and named a lasting destination; a query's temporary result table is not one. Cache hits and failed jobs often report no tables, and are kept with a `no_table_references` gap. A script and its statements are both kept; totals count the statements, not the script as well.

A job shows that a table was queried. It does not show which fields a model was trained on.

**SQL.** By default each query is kept only as its shape: comments removed and every literal and parameter replaced by `?`, so two lookups for different employees are one example. The original SQL is not stored. A script, or SQL that cannot be read for certain, is kept without a shape (`template_unavailable`). `--sql none` does not ask BigQuery for SQL at all. Error messages and user emails are never read.

Grouping uses the catalog's own digest of the shape. BigQuery's normalized query hash is only in `INFORMATION_SCHEMA`, which costs a query to read.

### What is used most

From the synced job history, odcl counts how many query jobs read each table (a script and its statements count once) and through how many query shapes:

```sh
uv run odcl popular --since 30d            # the most read tables, registered or not
```

- The tables list has a `reads` column (last 30 days) and sorts by it (`sort=reads` over HTTP, "most read first" on the web page).
- Reads are counted by whole UTC days, into one row per table and day, when the job history is synced. "The last 30 days" is today and the
  30 days before it, and a script that runs past midnight UTC counts on both days.
- Search lifts a match on a much-read table, or a column of one, a little: by `1 + 0.1·ln(1 + reads)`, enough to order close matches and not to put a poor match on top.
- A table's page and `get` have `usage`: its reads, query shapes and last read, and the tables most often read by the same jobs ("often read with"), which is how people find what to join it to.
- The job history does not keep who ran a query, so neither does this. `GET /v1/popular?since=&limit=`.

### What was measured of a table

```sh
uv run odcl measurements my-project.features.shift_inputs        # the newest reading, then the ones before it
uv run odcl import --measurements readings.jsonl --source nightly
```

```text
table:my-project.features.shift_inputs  1,204,551 rows · 3.4 GB · modified 2026-12-08
  2026-12-09  1,204,551 rows · 3.4 GB · modified 2026-12-08  730 partitions  [bigquery]
  2026-12-02  1,150,003 rows · 3.2 GB · modified 2026-12-01  723 partitions  [bigquery]
```

- **Where it shows.** `odcl show` and `get_entry` say `measured` on a table (null when nothing was measured). `odcl find`, `find_data` and the tables list say its rows, bytes and when it was last modified on each table that has a reading. A table's page lists them with its other facts, and the tables page has Rows and Size columns.
- **Unknown is not zero.** Every number is optional. A view has no row count, and a number the source did not give stays absent.
- **History is how the table changed.** A reading is kept when it differs from the newest one for that table. One that finds the same numbers only moves `checked_at`, so importing every hour does not add a row an hour.
- **Backfills.** Identical readings keep a single history row with its first observation and last confirmation. Intermediate confirmation times allow a later import to split that interval. For example, confirming 100 rows on Monday and Wednesday and then importing Tuesday's 80 rows produces three readings and leaves Wednesday current.
- **From anything.** `--measurements FILE`, `POST /v1/measurements` (`{"source", "rows": […]}`) and `odcl.measurements.record` take one object per table, as an importer: `table`, and any of `rows`, `bytes`, `modified`, `partitions`, `expires`, `storage` (an object of byte counts) and `observed_at`. A table that is not registered is named in the result (`unresolved`) and the rest is kept.
- **From Sounding.** A table as `sounding export` prints it is read as it is (`fqn`, `num_rows`, `num_bytes`, `num_partitions`, `storage`), so a harvest someone already has fills this in without a call to BigQuery:

  ```sh
  sounding export sales > tables.jsonl
  uv run odcl import --measurements tables.jsonl --source sounding
  ```

  The reading is dated when Sounding harvested the table (`harvested_at`). `sounding export` needs a Sounding newer than 0.9.0; with an older one, print each table with `sounding describe` into one file, which is read the same way (JSON objects one after another, a JSON list and JSON Lines all are) and dated when it is imported.

## Importing from PostgreSQL

odcl reads a PostgreSQL database's own catalog: its tables (ordinary, partitioned and foreign), views and materialized views, their columns, and their foreign keys. It reads no rows.

```sh
uv run odcl import --postgres postgresql://reader@db.internal/shop --schema public sales
```

Keep the password out of the URL, where it would land in shell history: set `PGPASSWORD` or use a `~/.pgpass` file, which libpq reads.

- **Keys** are `database.schema.table` (`--database-name` to key them by another name), lower-cased, like every key. The URL, and any password in it, is not kept.
- **Descriptions** are the tables' and columns' comments; each column keeps its type, position and whether it may be null.
- **View lineage.** Each view's SQL is read with every table it reads named by its schema, and each of its columns is traced through it as a Dataform definition is, in PostgreSQL's dialect: through CTEs and `SELECT *`, from views to the tables under them, and tagged `lineage:partial` when only partly traced. Quoted mixed-case names match their lower-cased keys.
- **Foreign keys** become `references` links. A partitioned table's key is read once, not again for each partition. A key to a schema not read is named in `unresolved`. Named in `skipped`, with why: a name the catalog cannot key (and any key on such a column), and a second table or column whose name differs from another's only in case.
- **Tables in schemas not read**, that a view reads, are registered by name and named in `unresolved` on every import until something registers them. The column names a view's SQL gives them are not taken as their full list, so importing again traces the view the same way.
- Entries merge with what other importers said, under `postgres` in `source`, and are applied together. Importing again changes nothing unless the database changed.

## Importing from Dataform

```sh
uv sync --extra dataform
uv run odcl import --dataform projects/P/locations/L/repositories/R/workflowInvocations/I
```

This reads one workflow invocation and the compilation result it ran, with free Dataform calls. A definition and a run are kept apart:

- **Definitions.** Every table the compilation declares or builds becomes a table entry, with its file and the tables it reads. Every column the compiled query selects becomes a column entry with its expression and the columns it is computed from, traced by [sqlglot](https://github.com/tobymao/sqlglot). A column it cannot trace fully is tagged `lineage:partial`; SQL it cannot read marks the table's columns partial and drops their old definitions.
- **Runs.** The invocation and each action are recorded as executions: state, times, and the BigQuery job ID. The job itself is looked up in synced query history when a trace is read, so `odcl sync bigquery-jobs` may run before or after the import.
- **Shared entries.** BigQuery and Dataform describe the same physical tables and columns, so they share keys. Each import adds what it knows (BigQuery the types, Dataform the expressions) and keeps what the other said. Each keeps its own details under its name in `source`, tags included: an import replaces only the tags that importer set before, and keeps tags people and other importers added.
- **Order.** An invocation's definitions are applied only if its compilation is at least as new as the newest already imported from that repository. An older invocation imported late still has its runs recorded, without a pinned definition, and its trace says so.

Import an invocation by name for now. Discovering invocations is not built yet.

When the repository builds one table per tenant from one file, `--templates` registers the template as their definition: see [Templates: a definition with no table](#templates-a-definition-with-no-table).

## Importing SQL definitions from anywhere

A registry, a hand-kept list of views, or any tool odcl has no importer for can write its definitions as JSON Lines, one table per line, and odcl reads them the way it reads a Dataform compilation: each column is traced through the SELECT, `SELECT *` expands to what the catalog knows of the tables read, and a column traced only in part is tagged `lineage:partial`.

```json
{"target": "proj.ds.orders", "declaration": true, "description": "Orders, as the billing system loads them"}
{"target": "proj.ds.by_region", "type": "view", "file": "views/by_region.sql", "description": "Totals by region", "select": "SELECT region, SUM(amount) AS total FROM proj.ds.orders GROUP BY region", "dependencies": [], "columns": {"total": "Order amount, summed"}}
```

```sh
uv run odcl import --sql-definitions definitions.jsonl            # --dialect for SQL other than BigQuery's (--system if not the dialect's name)
```

`target` is required, and so is `select` unless the line is a `declaration` (a source table with no SQL). `dependencies` adds tables the SELECT does not name. Entries merge with what other importers said, under `sql_definitions` in `source`; the whole file is applied together, and a line that cannot be read is refused with its line number before anything is written.

The result names what could not be linked rather than failing: `unresolved`, the tables read that are neither defined in the file nor registered (registered by name only), and `untraced`, the targets whose SQL sqlglot cannot read. A Dataform import reports the same two lists.

## What every import answers

Every import of tables and columns (dbt, BigQuery, PostgreSQL, Dataform, SQL definitions) answers the same seven fields, and says its own beside them:

| Field | What it holds |
| --- | --- |
| `added`, `changed`, `unchanged` | counts of entries |
| `retired`, `withdrawn` | keys of what is gone from the source (next section) |
| `unresolved` | what the source named that the catalog does not have: a table registered by name only, or a link not made, written `from -> to` |
| `skipped` | what was read and could not be registered, each with why |

Importing the same thing again changes nothing, and an import registers all of what it read, or none.

## When something is gone from its source

An import also says what is no longer there. After it registers what it read, whatever the same importer registered before, within what it read this time, and did not see is withdrawn, in the same transaction:

| Import | What it read, so what it can retire |
| --- | --- |
| `--postgres` | the database's schemas it read (all of them, without `--schema`): tables, views and their columns |
| `--sql-definitions FILE` | the definitions from that file (or `--repository`), and their columns |
| `--dataform` | the repository's declarations and tables, when its definitions are applied |
| `--dbt` | the dbt project's models and sources; nothing with `--select`, which reads only part |
| `--bigquery TABLE…` | the columns of the tables named; never a table, since only those are read |

- **Withdrawn or retired.** Withdrawing removes the importer's part of an entry, under its name in `source`, with the tags it set. If another importer still says the entry (BigQuery and Dataform describe the same tables), that is all. If nothing else does, the entry is **retired**: a new revision marked `retired`, with no links. Tables and columns registered only because a query named them are left alone.
- **What retirement changes.** A retired table or column leaves `odcl find`, `odcl tables` and the counts (`--retired`, or `retired=1` over HTTP, includes it), and a table lists its retired columns apart. A project that used it is listed in `overview` as `retired_but_used` and flagged on the web page. Its history keeps every revision, so what a model version pinned can still be read.
- **Coming back.** When the importer sees it again, it is registered as usual and no longer retired. A hand edit, such as a description, does not revive it.
- Importing again changes nothing: what is retired stays retired, and each import's result lists what it `retired` and `withdrawn`.

## What created a table or file

Some data is made by a script or a notebook rather than a pipeline the catalog reads. A table (which in odcl also stands for a view or a file) can say what created it: its kind (`script`, `notebook`, `query`, `job`, `manual` or `other`), path, repository, commit, link, the command that ran it and a note.

```sh
uv run odcl created-by lake.cohorts.monthly notebooks/build_cohort.ipynb --note "run by hand each month"
uv run odcl created-by warehouse.ref.holidays make_holidays.py --command "python make_holidays.py --year 2027"
uv run odcl record dataset-files --uri gs://bucket/cohort/2026-10 --created-by notebooks/export.ipynb
```

Given a local file, the repository, the path in it, the commit that last changed it and a link come from git, and the kind from its extension (`.ipynb` is a notebook). A file with uncommitted changes is marked so, because that commit is not the code that ran. A link or a path in `--repo-url` works too. It is what a person said, not something odcl checked: the web page and `odcl explain` show it "as stated". For files a pipeline task did not write, `record dataset-files --created-by` fills the "written by" a URI alone leaves unknown. Imports that merge keep it; `--clear` forgets it.

## Foreign keys

A column can say which column its values are drawn from: a `references` link, pinned like every other link. It is not lineage, so it changes neither what a column is built from nor who uses it. A column lists what it references and what references it, and a table lists its foreign keys and the columns of other tables that reference it.

```sh
uv run odcl references shop.public.orders.customer_id shop.public.customers.id     # no target clears them
uv run odcl add column shop.public.orders customer_id --references shop.public.customers.id
```

A join that is measured rather than declared, or one that does not work, is a [join with evidence](describing-data.md#joins-with-evidence), not a foreign key.

Importers fill them in: BigQuery's table constraints and Postgres foreign keys. A key to a table that is neither registered nor in the same import is left out and named in the import's result as `unresolved`, for BigQuery and Postgres.

## Copies of one definition

One definition is often deployed many times: the same table in every tenant's project, say. A definition table names its copies by glob patterns over their paths, and the catalog links each match with an `instance_of` link. Write `{tenant}` where the tenant's key is in the path, and each copy knows its tenant:

```sh
uv run odcl instances core.hr.pay_lines 't-{tenant}.hr.pay_lines'
```

`{tenant}` matches one level of the path, or part of one, and a pattern names it at most once. A pattern without it (`'t-*.hr.pay_lines'`) still links the copies; they just belong to no tenant. odcl keeps only the tenant's key, lowercased: names and contacts belong in the system that owns tenants.

- **Lineage goes through copies.** A copy is read as built from its definition, and each of its columns from the definition's column of the same name. So the lineage of a model's input runs from the tenant copy it read to the definition's SQL and on to what that reads, and the definition's columns show the projects that use any copy.
- **Patterns** are kept on the definition and resolved whenever it is written. A table registered later that matches is linked when it is registered; an import links all the copies it registered at its end, in one new revision of the definition. A table that matches two definitions is a copy of both in lineage and takes its facts from the first by key.
- **A copy inherits what its definition says.** The definition's claims (traps, vocabulary, statistics, coverage), joins, glossary terms, privacy fields and data-quality results show on each copy and on its columns, marked `from_definition` ("from the definition" on the page). A copy can say its own beside them, and its own privacy field or term wins over the inherited one. Nothing is written to the copy: change the definition and every copy reads the change.
- **A fact can be about one tenant.** A claim in a page (`tenant: acme`, see [Traps and other typed claims](describing-data.md#traps-and-other-typed-claims)) and a join (`--tenant acme`) made about the definition hold for that tenant only: its copy shows them and the others do not. What a page says about a copy itself is taken as said for that copy's tenant.
- **Shown** on both: a definition lists its patterns and copies, and a copy names its definition and tenant. `Catalog.set_instances` is the Python interface; `odcl instances DEFINITION` with no patterns clears them.
- **When no table is the definition**, or a tenant goes by different names in different layers, see [Templates: a definition with no table](#templates-a-definition-with-no-table) and [A tenant's other names](#a-tenants-other-names).

### Definition first

Search, `odcl find` and `find_data`, and the tables list return a definition once, with `tenants` (how many tenants have it, "in 2,360 tenants"), instead of one result per copy. A copy still shows when a project or a model version used it, since that is something only the copy says, and it names its `definition` and `tenant`. `--copies` (`copies=true`) lists every copy as before.

| Read | For one tenant |
|---|---|
| `odcl find pay --tenant acme`, `find_data(query, tenant="acme")` | the same definitions, each with `at_tenant`: whether acme has it, its table there, its rows and dates, and acme's traps as well as everyone's |
| `odcl show core.hr.pay_lines --tenant acme`, `get_entry(key, tenant="acme")`, `GET /v1/entries/{key}?tenant=acme` | the definition's facts merged with acme's: traps, documents and joins for every tenant and for acme, each tenant fact marked with its `tenant` |
| `odcl docs KEY --tenant acme`, `odcl joins list KEY --tenant acme` | the same, for documents and joins alone |

Without a tenant, a definition's traps, documents and joins are what holds for every tenant. What holds for some is summed up under `tenants`, and listed in full by `odcl tenants`.

### Roll-ups, then tenants

```sh
uv run odcl tenants core.hr.pay_lines              # roll-ups, then each tenant
uv run odcl tenants core.hr.pay_lines --tenant acme
```

```text
table:core.hr.pay_lines  in 2,360 tenants, 2 registered; 3,011,340 rows
  trap      at 2 tenants: Codes below 100 are test codes  (about core.hr.pay_lines.pay_code)
  stat      match rate 83%–99% at 3 tenants (median 93%)
  join      match rate 65%–97.4% at 2 tenants (median 81.2%); does not work at 1  core.hr.pay_lines.pay_code = core.hr.pay_codes.code
  coverage  in 2,360 tenants; data from 2023-01 to 2026-12
  schema    2 tenants lack column pay_code_name (acme, initech)
  schema    1 tenant has an extra column legacy_code (acme)
acme  t-acme.hr.pay_lines  registered  1,200 rows  2023-01-02 to 2026-12-08  lacks pay_code_name  adds legacy_code
    …
```

- **What is rolled up.** Facts that name a tenant, grouped: a trap, vocabulary or coverage claim by its words ("at 2 tenants: …"); a statistic by its `measure`, or by its sentence with the number taken out, as a range and a median; a join by its column pairs, as the range of match rates and how many tenants it fails at. Each roll-up names the first 20 tenants and counts them all.
- **Schema differences are exceptions.** Where a copy's columns are known (from a coverage listing, or because the copy is registered with columns), they are compared with the definition's and only the differences are reported: which tenants lack a column, which have extra ones. `schema.compared` says how many tenants could be compared.
- **Each tenant** follows, 100 at a time (`--limit`), with its table, whether it is registered, its rows and dates, its schema differences and the facts about it. A tenant that only a claim or a join names is listed too, but is not counted among the tenants that have the table.
- **Elsewhere.** `Catalog.tenants`, `GET /v1/entries/{key}/tenants?tenant=&limit=` and the `tenants_for` MCP tool return the same; a definition's page has a "Tenants" section, and `#/entry/KEY?tenant=acme` reads it for one tenant.

### Which tenants have it, without registering each copy

Registering 2,000 tenants' copies of 800 tables to learn where a table exists does not scale, and is not needed. A coverage listing says which tenants have a definition's table, one row per copy, registered or not:

```json
{"table": "t-acme.hr.pay_lines", "rows": 1204551, "first": "2023-01-02", "last": "2026-12-08", "columns": ["tenant_id", "pay_code", "amount"]}
```

```sh
uv run odcl import --coverage coverage.jsonl                      # a JSON list, or JSON Lines
uv run odcl import --coverage pay_lines.jsonl --definition core.hr.pay_lines --replace
```

- **Where a row belongs.** `table` is the copy's path; its definition is the one whose pattern matches it, and its tenant what the pattern's `{tenant}` part gives. A row can name either itself (`definition`, `tenant`), and `--definition` names the definition for every row. A row whose definition or tenant cannot be told is reported as `unresolved` and the rest is kept.
- **What a row holds.** `rows`, `first` and `last` (the dates the data spans), `columns` (names) and `observed_at` are all optional: a row with none of them still says the tenant has the table. The newest observation for each definition and tenant wins, including within a single listing. An omitted timestamp means import time. To correct an observation, submit a replacement at the same timestamp. Older rows count as unchanged.
- **`--replace`** makes the listing everything there is for the definitions it names: omitted tenants are removed only through the newest observation time in the listing for that definition. Without it, tenants are only added and updated.
- **From a Sounding harvest.** A table as `sounding export` prints it is a row as it is: `fqn` is the copy's path, `num_rows` its rows, `columns` its columns (nested ones by dotted path) and `harvested_at` when it was observed. So the copies a harvest already holds become the listing, with no query and no call to BigQuery:

  ```sh
  sounding export hr.pay_lines > copies.jsonl
  uv run odcl import --coverage copies.jsonl
  ```

  It gives no `first` and `last`: no free call says which dates a table's data spans. `sounding export` needs a Sounding newer than 0.9.0.
- **Where the listing comes from.** Any query that lists the copies will do, such as one over each project's `INFORMATION_SCHEMA.TABLES` and `COLUMNS`, or a deployment tool's inventory. odcl reads the file and never queries the tenants' data itself. `POST /v1/coverage` (`{"rows": […], "definition", "replace"}`) and `odcl.tenants.record_coverage` take the same rows, as an importer.

### A tenant's other names

A tenant often has a different name in each layer: `acme-prod-4821` in its source project `t-acme-prod-4821`, `acme` in the feature table `features.bronze_acme_pay_lines`. Left alone, those are two tenants, and a trap recorded for one never reaches the other's copies. Give the tenant one key and say its other names:

```sh
uv run odcl tenants alias acme acme-prod-4821 t-acme-prod-4821 ACME
uv run odcl tenants alias initech                      # a key alone makes the tenant known
uv run odcl tenants aliases                            # every key, its names, and what is unresolved
uv run odcl import --tenant-aliases tenants.jsonl      # {"tenant": "acme", "aliases": ["acme-prod-4821", "ACME"]}
```

- **Everything goes through the names.** A pattern's `{tenant}` match, `--tenant` and `?tenant=`, a claim's `tenant:` in a page, a join's tenant and a coverage row are all read as the tenant's key, and the key is what is stored. So `t-acme-prod-4821.hr.pay_lines` and `features.bronze_acme_pay_lines` are both acme's, and `odcl show core.hr.pay_lines --tenant acme-prod-4821` reads the same as `--tenant acme`.
- **What was stored before moves to the key.** Adding a name re-resolves each definition's copies (one new revision of a definition whose copies' tenants changed), moves coverage rows and hand-recorded joins to the key, and reads a claim a page wrote under the old name as the key's. Names are kept lowercased, like keys.
- **A name is of one tenant.** `odcl tenants alias` refuses a name another tenant has; take it back first with `odcl tenants unalias NAME...`. Naming a key there removes the tenant and all its names. What was stored under the key stays there; a copy whose path says the name is of that name again.
- **Unresolved, not a new tenant.** Once any tenant is known by key, a `{tenant}` match or a coverage row that is no known name is `unresolved`: `odcl tenants DEFINITION` lists it, marked, and leaves it out of the count ("in 9 tenants"), so a table such as `features.gold_pooled_prediction` does not pass for a tenant called `pooled`. Give it to its tenant with `odcl tenants alias`, or keep the table out with `--exclude` (below). With no keys recorded, every match is a tenant, as before.
- **From the system that owns tenants.** odcl keeps keys and names only: no display names, contacts or anything else about a tenant. An import of that system's listing keeps the names current: `--tenant-aliases FILE` (a JSON list or JSON Lines) gives each name it lists to the tenant it lists it for, whoever had it, and with `--replace` removes the keys and names it leaves out. `POST /v1/tenant-aliases` (`{"rows": […], "replace"}`) and `odcl.tenants.record_aliases` take the same rows, as an importer; `POST /v1/tenants/{tenant}/aliases` (`{"aliases": […]}`), `POST /v1/tenants/unalias` and `GET /v1/tenants` are the commands above.

### Templates: a definition with no table

A pipeline often builds one table per tenant from one template, with the tenant in the table's name:

```text
features.bronze_acme_pay_lines
features.bronze_initech_pay_lines
features.bronze_pooled_pay_lines      <- across tenants, not a tenant
```

No table here is the definition: the definition is the template in the pipeline's code. `odcl define` registers it without a table of that name:

```sh
uv run odcl define features.bronze_pay_lines 'features.bronze_{tenant}_pay_lines' --exclude 'features.bronze_pooled_*'
```

```text
table:features.bronze_pay_lines  added  (revision …)
  template of 2 tables in 2 tenants
  copy: table:features.bronze_acme_pay_lines  (tenant acme)
  copy: table:features.bronze_initech_pay_lines  (tenant initech)
  columns every copy has (3): amount, pay_code, tenant_id
  built from: core.hr.pay_lines
```

- **A definition like any other.** The template is a table entry marked `template: true`. Search, the tables list and `find_data` return it once ("in 2 tenants") in place of its copies, its copies inherit what is said of it, and `odcl tenants` rolls its tenants up. Describe it, add traps and joins, and tag its columns as for any table.
- **Its columns are the columns every copy has**, of the copies whose columns are known (registered, or given by a coverage listing), with the type and description the first copy gives. A column only some copies have shows as a schema difference in `odcl tenants`. A column that stops being shared is retired, and comes back when every copy has it again. What people say of the template's columns is kept.
- **Its lineage is its copies' lineage, at the definition level.** Each parent of a copy is read as its definition: `features.bronze_acme_pay_lines` is built from `t-acme-prod-4821.hr.pay_lines`, so `features.bronze_pay_lines` is built from `core.hr.pay_lines`, column by column. A template built from another template names that template.
- **It follows its copies.** An import that registers or changes a copy, or a column of one, reads the templates it touched again at its end. `odcl define NAME` with no patterns reads one again by hand, keeping its patterns.
- **`--exclude`** keeps out tables the patterns match that are no tenant's copy. It is kept as a pattern that starts with `!` (`!features.bronze_pooled_*`), and `odcl instances` takes it too. An excluded table stays an entry of its own, and the definition lists it under `across_tenants`.
- **A name that is taken.** `odcl define` refuses the path of a registered table: say that table's copies with `odcl instances` instead. `POST /v1/templates/{name}` (`{"patterns": […], "exclude": […]}`) and `odcl.templates.define` are the same, as an editor.

**Found by an import.** With `--templates`, a Dataform or dbt import registers the templates among what it read:

```sh
uv run odcl import --dataform projects/P/locations/L/repositories/R/workflowInvocations/I --templates
uv run odcl import --dbt target --templates
```

Tables are of one template when their paths differ only where each names a known tenant, and they come from one file (a Dataform loop over tenants) or from the same query once the tenant's names are taken out of it (for dbt, the model's SQL before it was compiled, so a macro called once per tenant reads the same). A template needs two tenants. A table that fits the pattern with something that is no tenant, such as `pooled`, is excluded from it. The import says each template it wrote, and names in `skipped` any whose name is a registered table.

Detection goes by the tenants the catalog knows by key, so record them first ([A tenant's other names](#a-tenants-other-names)); with none, `--templates` is refused. Names alone are not enough to go by: a loop over entities (`stg_orders`, `stg_customers`) looks the same as a loop over tenants.
