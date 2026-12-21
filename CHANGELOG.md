# Changelog

Versions follow [semantic versioning](https://semver.org). While the version is `0.x`,
commands, the Python interface and the HTTP API may still change between minor versions,
and the entry says so when one does. The catalog's schema is migrated in place by
`odcl migrate`. [Versioning and releases](docs/developing.md#versioning-and-releases) says how a release is cut.

## Unreleased

Run `odcl migrate` after upgrading, for migration 0022.

- **Flags.** An agent, or a person, flags what it needed from the catalog and did not find, or found wrong: `odcl flag`, the `flag_gap` MCP tool (with `--allow-writes`) and `POST /v1/flags`, as an editor. `odcl flags` lists them and `odcl flags summary` counts them; `odcl flag reject` and `reopen` move one. Flags and their changes of status are only ever added. This is the first part of the [knowledge factory](docs/knowledge-factory.md).
- **Curate.** `odcl curate --kb PATH` groups the open flags by what they are about, asks a model (the command in `$ODCL_CURATOR_COMMAND`, which reads a prompt and prints JSON) for one draft page per group, checks every draft, and commits the pages that pass on a new `odcl-curate/<date>` branch of the knowledge base, with `status: proposed` and `draft: true`. Each page's flags become `proposed`. A flag about a page with no `odcl:` block gets that block added to the page's frontmatter, in a commit of its own; no other existing page is ever edited. Curate never pushes, merges or opens the pull request. `--dry-run` writes and records nothing, and with no model command it prints the prompts it would send.
- **Pages answer flags.** `odcl import --docs` reads `status` and `answers` in a page's `odcl:` block. A page with `status: proposed` is left out and listed under `proposed` until a person approves it; any status other than `proposed` or `approved` refuses the import. An imported page's `answers: [ids]` resolves those flags, pinned to its revision, in the same transaction; the import lists them under `flags_resolved`, and a flag it cannot resolve is in `unresolved`, so `--dry-run` exits 1.
- `odcl docs`, `documents_for` and `GET /v1/entries/{key}/documents` on a table also list the typed claims (trap, vocab,
  stat, coverage) that pages make about its columns, each naming the column in `through`, as `get_entry`'s `traps`
  already did. Before, a trap a page said of a column showed in the table's `traps` but its page was missing from the
  table's documents. What a page says of a column without a kind is still listed only for the column.
- The web page loads faster. Its script and style, and API answers over 1 KB, are sent gzipped when the browser accepts that. The browser keeps the script and style and checks them with an ETag, so a reload gets a 304 while they are unchanged. The page itself is still never cached.
- Muted text on the light theme has enough contrast to read (4.9:1). The command palette button's accessible name includes its shortcut. The page has a meta description.

## 0.8.0 (2026-12-12)

**Before upgrading**, back up the catalog and check that you have PostgreSQL 14 or newer.
Run `odcl migrate` after upgrading. The Docker image runs migrations on startup by default.
Migration 0021 uses PostgreSQL multiranges and permanently clears some stored expressions.

- **Upgrade effects.** The migration clears old bound export expressions that could retain literals and all field expressions for digest-only captures. Source revision pins remain. Unknown historical artifact verification methods and pre-registration quality results are labelled unknown. Existing sync cursors keep their place, but a fresh history sync covering the build window is needed to establish snapshot verification.
- Snapshot and model traces report conflicting writers, missing evidence, actual artifact checks and pinned upstream paths. SQL imports order in-file dependencies from parsed queries and declarations.
- Project impact now respects column-only acknowledgements, delayed model imports, manual and model uses of the same entry, training order and inherited quality failures. The same comparison powers reverse reads, overview warnings and alerts.
- Alert workers coordinate deliveries per subscription. Invalid preview flags are refused. Webhook retries carry an idempotency key.
- Measurement and tenant backfills preserve newer observations. Search applies filters before paging. Table graphs fold columns before limiting displayed nodes.
- Browsing adds server-side pagination, cancellable page reads, per-section retries, project-specific comparisons, accessible scroll regions and mobile navigation. Account actions and palette previews handle cancellation, errors and optional data.
- Search finds more of what was meant ([How `find` matches](docs/commands.md#how-find-matches)):
  - A word also matches by its English stem: `plans` finds `plan`, `cancellations` finds `cancelled`.
  - An entry the words name ranks above one that only mentions them: `accounts` puts the table named `accounts`
    above its `account_id` columns.
  - A misspelt word, in no entry, is read as the nearest registered word, and each result says so in `corrected`.
  - When nothing holds every word, the entries holding some of them are answered, most words first, each with the
    words it holds in `matches_only`, rather than nothing.
  - A document result says where the words are in it, in `match`: its section and an excerpt with the words in bold.
    The web page shows the excerpt in place of the page's first paragraph.
  - Added: `corrected`, `matches_only` and `match` on results of `Catalog.find`, `GET /v1/search` and `find_data`.
    Changed: a search can answer more entries than before, since a word's stem matches too (`accounts` now also finds
    `account_id`), and in a different order. The search index needs no rebuild.

## 0.7.2 (2026-12-11)

- A document's page on the web page now draws its Markdown instead of showing it as text: headings, bold, italic,
  inline code, links, nested and numbered lists, task lists, tables, quotes, rules and code blocks. A link to another
  imported page opens that page in the catalog, a link to a heading jumps to it, and the Headings list is clickable.
  HTML in a page is still shown as text, images are shown as links, and only http, https and mailto links are followed.
  A document's description, its first paragraph, no longer shows `**` and other marks in search results.

## 0.7.1 (2026-12-10)

- Small fixes to the web page:
  - The command palette no longer writes "null" under an entry with nothing more to say, leaves out "used by 0 projects",
    and lists a table or column by the end of its name, with where it is after, so long names can be told apart.
  - Each page has its own browser title, and a page that takes a moment shows that it is loading.
  - The search box no longer keeps an earlier page's search.
  - Times read as "3 hours ago" within the last week, with the exact time on hover.
  - A table's or column's page has a Copy name button, and a table with more than eight columns has a filter over them.
  - The tables list has its pager above the list as well as below, with a page number to jump to.
  - The header keeps to one line; on a narrow window the links move to a second row.

## 0.7.0 (2026-12-10)

Run `odcl migrate` after upgrading (migration 0020).

- Faster with a large catalog. Measured with 10,000 tables, 100,000 columns and 200,000 query jobs:
  - The overview and the projects list answer in about 0.7 s, from about 7 s: the order of all revisions has an index.
  - The web page's tables list shows 100 tables a page, with Previous and Next, and answers in about 0.2 s, from 8 s.
    It reads `GET /v1/tables/page?layer=&system=&sort=&limit=&offset=` (`Catalog.table_page`), which answers
    `{tables, total, layers, systems}` and counts only the tables on the page. `GET /v1/tables` and `odcl tables`
    still answer every table, in about 2.5 s, from 5.8 s: a list of more than a thousand entries counts its users
    from what projects use rather than from each entry down.
  - A table's page answers in about 0.1 s, from 1.2 s: the tables read with it are found from its own jobs.
  - Search and "most read first" rank by reads kept per table and day (`table_reads`), filled by the migration and
    kept current by `odcl sync bigquery-jobs`.
- Changed: reads are counted by whole UTC days. "The last 30 days" is today and the 30 days before it, where it was
  the last 720 hours, and a script that runs past midnight UTC counts on both days.
- `odcl export okf DIR [--copies]` writes the catalog as an [Open Knowledge Format](https://okf.md/spec/) bundle, version 0.3: a
  Markdown file with YAML frontmatter for each table (its columns under `# Schema`, its traps, joins and lineage), project,
  glossary term, domain and document, and an `index.md` in every folder. The same catalog gives the same bytes, so the folder
  diffs in git. The export goes one way, and leaves out what the format has no place for: history, pinned revisions, what
  holds for one tenant, measurements, quality results and runs. See [Exporting](docs/exporting.md).

## 0.6.0 (2026-12-10)

Run `odcl migrate` after upgrading (migration 0019).

- Tenant aliases. A tenant often has a different name in each layer (`acme-prod-4821` in its source project, `acme` in a
  feature table's name), and was counted as two tenants. See [A tenant's other names](docs/importing.md#a-tenants-other-names).
  - `odcl tenants alias TENANT [NAME...]` gives a tenant's key its other names; `odcl tenants unalias` takes names
    back and `odcl tenants aliases` lists them. `odcl import --tenant-aliases FILE [--replace]` reads them from the
    system that owns tenants.
  - A pattern's `{tenant}` match, `--tenant` and `?tenant=`, a claim's `tenant:`, a join's tenant and a coverage row are
    read as the tenant's key. Adding a name moves what was stored under it to the key.
  - Once any tenant is known by key, a match that is no known name is `unresolved` in `odcl tenants DEFINITION`, and is
    not counted as a tenant. With no keys recorded, every match is a tenant, as before.
  - A join's tenant is kept lowercased, as keys are.
- Template definitions, for tables a pipeline builds once per tenant with the tenant in the name, where no table is
  the definition. See [Templates: a definition with no table](docs/importing.md#templates-a-definition-with-no-table).
  - `odcl define DEFINITION PATTERN... [--exclude PATTERN...]` registers a table entry marked `template`, with no table
    of that name. Its columns are the columns every copy has, and its lineage is its copies' lineage with each parent
    read as its definition. An import that changes a copy reads its template again.
  - `--exclude` (also on `odcl instances`) keeps out tables a pattern matches that are no tenant's copy, such as one
    pooled across tenants. The definition lists them as `across_tenants`.
  - `odcl import --dataform … --templates` and `odcl import --dbt … --templates` register the templates among what they
    read: tables alike but for a known tenant's name, from one file or the same query.

## 0.5.0 (2026-12-09)

Run `odcl migrate` after upgrading (migrations 0017 and 0018).

- Rows, size and freshness. What was measured of a table is kept beside its entry, so a table that grew is not a new
  revision. See [What was measured of a table](docs/importing.md#what-was-measured-of-a-table).
  - `odcl import --bigquery` keeps what `tables.get` already said and odcl used to drop: rows, bytes, when the data was
    last modified, partitions, expiry and the storage breakdown.
  - `odcl show` and `get_entry` say `measured` on a table; `odcl find`, `find_data`, search and the tables list say rows,
    bytes and last modified on each table that has a reading; a table's page lists them. `odcl measurements TABLE` and
    `GET /v1/entries/{key}/measurements` list the readings, one per time the numbers differed.
  - `odcl import --measurements FILE` and `POST /v1/measurements` take readings from anything, including tables as
    `sounding export` prints them, dated when Sounding harvested them.
  - A BigQuery table that must be filtered on its partition column says so as a trap (`source: bigquery`, no document).
    Importing such a table again is one new revision of it, since `require_partition_filter` is now kept.
  - `odcl import --coverage` reads tables as `sounding export` prints them, so a Sounding harvest says which tenants
    have a definition's table. A listing can be JSON objects one after another, as well as a list or JSON Lines.

- One definition, many tenants. A table deployed once per tenant is read as its definition, and what the definition says
  holds on every copy. See [Copies of one definition](docs/importing.md#copies-of-one-definition).
  - **Tenants.** A pattern can say where the tenant is in a copy's path: `odcl instances core.hr.pay_lines
    't-{tenant}.hr.pay_lines'`. A typed claim in a page can name a `tenant` (and a `stat` a `value` and a `measure`),
    as a join already could.
  - **Inheritance.** A copy and its columns show the definition's claims, joins, glossary terms, privacy fields and
    data-quality results, marked `from_definition`, beside what the copy says itself. A fact that names a tenant
    reaches only that tenant's copy.
  - **Definition first.** `odcl find`, `find_data`, search and the tables list return a definition once, with `tenants`
    ("in 2,360 tenants"), and leave out its copies unless a project or model version used one. `--copies` lists them
    all. `find`, `show`, `docs`, `joins list` and their HTTP routes and MCP tools take `tenant` to read a definition
    for one tenant: `get_entry(key, tenant="acme")` merges the definition's facts with acme's.
  - **Roll-ups.** `odcl tenants DEFINITION`, `GET /v1/entries/{key}/tenants` and the `tenants_for` MCP tool sum up what
    differs between tenants ("match rate 65%–96% at 6 tenants (median 93%)", "at 2 tenants: codes below 100 are test
    codes", "12 tenants lack column pay_code_name") and then list each tenant. A definition's page has a "Tenants"
    section.
  - **Coverage without registering each copy.** `odcl import --coverage FILE` (`POST /v1/coverage`) reads which tenants
    have a definition's table, with rows, dates and column names, from a JSON listing such as a query of
    `INFORMATION_SCHEMA`.

  What changes for existing catalogs: search and the tables list no longer return each copy of a definition (`--copies`
  or `copies=true` does); a definition's `documents` and `joins` list what holds for every tenant, with joins that name
  a tenant summed up under `tenants`; a copy's `privacy` fields, terms, documents, joins and quality results now include
  its definition's; `odcl privacy export` has a `from_definition` column and `odcl privacy propose` leaves out columns
  of copies.

## 0.4.0 (2026-12-09)

Run `odcl migrate` after upgrading (migration 0016).

- `odcl import --docs` keeps documents in step with a git repository. `--dry-run` works the import out and writes nothing:
  it lists the pages it would add, change and retire and what would not resolve, and exits 1 when something does not, so a
  pull request to the pages can be checked. `--install-hook` writes a git `post-merge` hook that imports after each pull,
  in the background with a log, only on the default branch (or `--branch`) and only when the folder has no uncommitted
  changes. It leaves a hook it did not write alone and prints the line to add, and never writes into a hooks folder
  shared between repositories. An import now names the pages it read with uncommitted changes (`uncommitted`), whose
  commit and link are of the page before them, and lists the pages it added, changed and retired (`pages`). See
  [Keeping documents in step with a repository](docs/describing-data.md#keeping-documents-in-step-with-a-repository).

- Typed claims: a `describes` item in a page's odcl block can say its `kind` (`trap`, `vocab`, `stat` or `coverage`) and a
  `severity` (`high`, `medium`, `low`), and a page can make several claims about one entry. A trap is something that looks
  right and is not, such as a table that sounds like the one you want and holds something else. Traps come first wherever
  the entry is read: a "Known traps" panel at the top of a table's or column's page, `traps` at the front of each
  `odcl find` and `find_data` result and of `odcl show` and `get_entry`, and `odcl docs` and `documents_for` list one row
  per claim with traps first. A column gets its table's traps and a table its columns'. Each row of `documents_for`
  now has `claim` and `severity` (null for what a page says without a kind), and a page that makes typed claims about an
  entry has one row per claim instead of one row. See
  [Traps and other typed claims](docs/describing-data.md#traps-and-other-typed-claims).
- Joins with evidence: a page's odcl block can list the `joins` it measured, each with its column pairs (`on`), the
  `match_rate`, the `tenant`, the `query` and the date (`measured`), and `works: false` for a join that does not work.
  `odcl joins record` (the `record_join` MCP tool, `POST /v1/joins`) keeps one by hand, and `odcl joins retract` takes it
  back. A table and each column of a join show them, in a "Joins" section, in `odcl show` and `get_entry`, and through
  `odcl joins list`, `GET /v1/entries/{key}/joins` and the `joins_for` MCP tool, with the joins that do not work first. A
  join whose columns were redefined since says so. See [Joins with evidence](docs/describing-data.md#joins-with-evidence).

## 0.3.0 (2026-11-24)

Run `odcl migrate` after upgrading (migration 0015).

- A command palette on the web page: ⌘K (Ctrl K) or `/`. It searches the catalog as you type, answers who uses the
  entry selected and what changed without leaving it, and after `>` lists the writes your role allows, each with a
  form. The commands come from the new `GET /v1/operations`, which describes every route of the HTTP API, the role
  it needs and the fields it takes.
- Alert deliveries that keep failing back off: after three failed tries in a row a subscription waits an hour, then
  twice as long after each further failure, up to a day (`odcl alerts send` lists it under `deferred`). Each
  subscription now says whether its messages get through (`delivery`: `ok`, or `failing` with since when, the number
  of tries, the last error and the next try), in `odcl alerts list`, the API and the Account page. A delivery still
  owed about something that is no longer there to tell is dropped instead of being retried for ever.
- Whether a table or column is retired is read one way in SQL (`odcl.history.retired_sql`), the value rather than
  whether the key is present, so a document's `"retired": false` can no longer read as retired. BigQuery query jobs
  take their finished states from `odcl/runs.py` like every other run.
- Every run and query job now reports an `outcome` (`running`, `succeeded`, `failed`, `cancelled`, `skipped` or
  `unknown`) beside its system's own `state`: `odcl runs`, query history, dataset versions and Dataform imports. An
  agent no longer needs each system's state names to tell whether a run worked. A BigQuery job that ended `DONE` with
  an error is `failed`, and the web page now marks it ✕ where it showed ✓; skipped and disabled runs no longer show
  as running. What each state means, and which states a later reading cannot undo, is one table in `odcl/runs.py`
  instead of a copy in each importer. A Vertex AI task that was `NOT_TRIGGERED` now counts as finished, too.
- A Docker image for each release, `ghcr.io/lawwu/open-data-context-layer`, for amd64 and arm64: odcl with every
  extra on Debian 13 and Python 3.14, as an unprivileged user, migrating the catalog before it serves. Each one is
  started against PostgreSQL before it is published, and carries build provenance and an SBOM. See
  [In Docker](docs/serving.md#in-docker).

## 0.2.0 (2026-11-22)

The first release. odcl was installed from `main` before this, already reporting 0.2.0; what
follows is what changed since then. Run `odcl migrate` after upgrading (migrations up to 0014).

- The web page's Account page has an Alerts panel: an editor lists, adds and removes their alert
  subscriptions; an admin sees everyone's.
- The command line works through an `odcl serve` with `--server URL` or `$ODCL_SERVER`, signed in
  with `$ODCL_TOKEN`, so people read and annotate without database credentials. Commands that
  read from where the data is (imports, syncs) still need a database connection, and say so.
- **Security fixes** from a review of sign-in and the HTTP API:
  - Single sign-on counts an email only when the provider says it is verified (`email_verified`
    true, or Entra's `xms_edov`), for `ODCL_OIDC_ADMIN_EMAILS` and for taking over a user an admin
    made. A missing claim, or the string `"false"`, made an admin before.
  - Someone who did not sign in is no longer taken for a trusted direct connection: they could
    revoke anyone's token and read every alert subscription. Every HTTP write needs a signed-in
    user, and revoking says nothing of whose a token is.
  - Webhooks: a redirect is a failed delivery, an internal address is refused unless
    `$ODCL_ALERT_ALLOW_HOSTS` allows it, errors are generic, and listing shows only the host.
  - OpenLineage events without a token are refused once the first user is made.
  - `odcl mcp --server` and the CLI do not follow a server's redirects, so a token is not sent on.
  - The sign-in cookie is signed (`$ODCL_SESSION_SECRET`) and where it returns to is checked again;
    single sign-on on a public address needs an `https://` `ODCL_OIDC_REDIRECT_URI`.
  - Behind a proxy, a browser's change is checked against `$ODCL_PUBLIC_URL`, not the `Host` a
    proxy rewrites. A request the server fails on gets a 500 instead of a dropped connection, and
    a client has 30 seconds to send one.
- **One read of what projects are exposed to** (`odcl impact`, `GET /v1/impact`,
  `odcl.impact`): data a project uses that changed, is gone, or is failing a test. The overview,
  project pages and alerts all read it, so alerts now also tell of failing data-quality tests
  (run `odcl migrate` for migration 0014), and the project list counts a used table whose
  column changed, as the overview does.
- **One result shape for every import** of tables and columns: `added`, `changed`, `unchanged`,
  `retired`, `withdrawn`, `unresolved` and `skipped`, always present. This changes three:
  BigQuery's `unresolved_references` is now `unresolved`; a Dataform import's counts are at the
  top level (were under `entries`); a PostgreSQL import names keys to schemas not read, and tables
  a view reads there, in `unresolved` (were in `skipped`). Importers write through
  `Catalog.importing(importer, scope=…)` (`odcl.imports`).
- **One operation table** behind the command line, the HTTP API and the MCP tools
  (`odcl.operations`), so every command, route and tool is declared once. New commands for what
  only the API offered: `odcl tables`, `odcl projects`, `odcl models`, `odcl runs` and
  `odcl graph KEY`. Results now have one shape everywhere, which changes a few:
  `odcl privacy set --json` answers `{"changed": [...]}` (was `entries`), `odcl privacy export
  --json` and `odcl docs --json` answer a list (as their HTTP routes did),
  `GET /v1/privacy/proposals` answers `{"proposals": [...]}` and `GET /v1/popular`
  `{"since", "tables"}` (as the command line did), `odcl popular` lists 50 by default (was 20),
  and `GET /v1/projects/{name}/uses` takes `revision` like the command line.
- **Lineage explorer** on the web page (`#/lineage/KEY`): every edge around a table or column,
  by direction and steps, as columns or tables, with the projects that use them; hover to
  follow a path, click for details. `GET /v1/entries/{key}/graph` and `Catalog.graph` return
  the nodes and edges.
- **Popularity** from the synced job history: `odcl popular`, `GET /v1/popular`, a `reads`
  count (last 30 days) on every table with `sort=reads`, a table's `usage` with the tables most
  often read with it, and search lifting matches on much-read tables a little.
- `odcl privacy propose` suggests `pii` and a data category for columns that say nothing yet,
  from their names, glossary terms and descriptions, with a reason and a confidence;
  `--write` puts them in a file to review and `odcl privacy apply` records the accepted ones.
  `GET /v1/privacy/proposals`; table pages list such columns.
- **Glossary terms and domains**: two new kinds of entry. Columns and tables `means` terms;
  tables, projects and terms are `in_domain` a domain (`odcl term add`, `odcl domain add`,
  `odcl means`, `odcl in-domain`, `odcl glossary`, `/v1/glossary`, `/v1/terms`, `/v1/domains`).
  Imports keep them; search finds terms by synonym; documents can describe them; the web page
  has a Glossary. `overview` counts now include `term` and `domain`.
- **Data-quality results** (`odcl import --quality FILE.jsonl` or `--dbt-tests TARGET`,
  `odcl quality KEY [--at]`, `/v1/entries/{key}/quality`, `POST /v1/quality`): test outcomes
  kept once each and pinned to the revision current when the test ran. Entries show their
  newest results, `overview` lists `failing_and_used`, and a model version's trace lists the
  tests failing on its inputs when it was trained. Run `odcl migrate` for migration 0013.
- **Alerts** (`odcl alerts subscribe|list|remove|send`, `/v1/alerts/…`): a project's people are
  told by webhook, Slack or email when data the project uses changes after it used it, or is
  gone from its source, at or above a severity. Each change is sent once per subscription;
  failed deliveries are retried. Run `odcl migrate` for migration 0012.
- `odcl diff` (`GET /v1/entries/{key}/diff`, the `what_changed` MCP tool, `Catalog.diff`): what
  changed in a table, with its columns, or a column between two revisions or times, each change
  labelled `cosmetic`, `additive`, `semantic` or `breaking`. What a project uses carries the
  worst change since the use (`severity`), and a used table now counts as changed when one of
  its columns changed. Entry pages show what changed.
- **Users, roles and sign-in.** Users with one role each (`reader`, `editor`, `importer`,
  `admin`) and API tokens (`odcl users ...`; run `odcl migrate` for migration 0011). With
  `$ODCL_TOKEN`, the CLI and `odcl mcp` sign in as that user, record changes under their
  name and check their role; a direct connection without one is trusted as before.
  `Catalog(token=...)` does the same from Python.
- `odcl serve` takes annotations from signed-in editors (`POST /v1/projects`,
  `/v1/projects/{name}/uses`, `/v1/privacy`, `/v1/entries/{key}/created-by`, `/references`,
  `/instances`, `/v1/models/{name}/versions/{version}/relied-on`), manages users and tokens
  (`/v1/me`, `/v1/me/tokens`, `/v1/users`), and gets an Account page. `--require-sign-in`
  closes reads too. OpenLineage events also take an importer's token.
- **Single sign-on** for `odcl serve` through any OpenID Connect provider
  (`ODCL_OIDC_*`, the `sso` extra): authorization code with PKCE, first sign-in makes the
  user with a role from a claim or the admin emails, and tokens of people who stop
  signing in stop working.
- `odcl mcp --server URL` serves the tools through an `odcl serve` with `$ODCL_TOKEN`, so an
  assistant needs no database credentials. The write tools are offered only to an editor or
  above.
- Docs: [Working with several people](docs/working-with-several-people.md): importers run
  centrally under a service user, and people annotate as themselves.
- Imports retire what is gone from their source. A Postgres, SQL-definitions, Dataform, dbt or
  BigQuery import withdraws what it registered before, within what it read, and no longer saw;
  an entry nothing else still says is retired: kept with its history, left out of `find`,
  `tables` and the counts (`--retired` includes it), and listed in `overview` as
  `retired_but_used` when a project uses it. It comes back when its source has it again.
  Import results now always carry `retired` and `withdrawn` lists.
- **Breaking: Python 3.14 or later is required**, as Sounding, which the BigQuery commands
  read through, requires it.
- The tables page and column lists answer in a few queries instead of several per row
  (1,000 tables: about 95 s to 0.25 s), with the same output.
- Lineage lower-cases every name in the SQL it traces, as keys are, so `FROM Proj.DS.Orders`
  and a quoted `"CreatedAt"` match their keys, including through `SELECT *`.
- Imports take every entry lock first: an import of any size fits PostgreSQL's lock table,
  and two imports run one after the other instead of deadlocking.
- New imports: `--postgres` (tables, views, comments, view lineage and foreign keys) and
  `--sql-definitions FILE.jsonl` (SQL definitions from any source). SQL imports name the
  tables they could not resolve and the SQL they could not trace.
- New links and fields: `instance_of` from a definition table to its copies, by path pattern
  (`odcl instances`), with used-by and lineage going through copies; `references` for
  foreign keys; `created_by` for what made a table or file; `pii`, `scrubbing`,
  `data_category` and `retention` (`odcl privacy set|export`); `relied_on` documents pinned
  by a model version (`odcl rely`). Run `odcl migrate` (migrations 0009 and 0010).
- `sync bigquery-jobs --since/--until` or `--pipeline-run JOB [--task T]` reads one window.
- `odcl discover vertex-runs` and `odcl propose vertex-manifest` draft a training manifest.
- Under merge, each importer replaces only its own tags. A document's odcl block can be an
  HTML comment.
- **Breaking: the Fathom name is gone.** The `fathom` command (use `odcl`), the `fathom_data`
  package (use `odcl`; `Fathom` was `odcl.Catalog`) and `$FATHOM_USER` (use `$ODCL_USER`)
  no longer exist. `odcl import-sqlite`, which brought an old Fathom SQLite catalog across,
  is removed too: migrate such a file with an earlier version first.
- Releases: a `vX.Y.Z` tag on `main` builds the sdist and wheel, attests them and publishes
  them as a GitHub release with this changelog's notes; a `latest` tag follows the newest
  release.
- Docs: a site on GitHub Pages, https://lawwu.github.io/open-data-context-layer/, built with
  Zensical from the README, this changelog and `docs/`, and published on every push to `main`.
- Workflows: every action is locked to a commit in `.github/workflows/actions.lock`, checked
  on every pull request with zizmor.
