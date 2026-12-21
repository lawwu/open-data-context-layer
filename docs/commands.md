# Commands

Every `odcl` command, and how each one reaches the catalog.

## Commands

| Command | Answers |
|---|---|
| `odcl find WORDS [--kind] [--layer] [--retired] [--tenant T] [--copies]` | What data is there for this? A definition stands for its copies |
| `odcl show KEY [--tenant T]` | Everything about one entry, with its history; a definition read for one tenant with `--tenant` |
| `odcl lineage KEY` | What is it built from, and what is built from it? |
| `odcl diff KEY [--since REV\|TIME] [--until REV\|TIME]` | What changed, and does it break what uses it? |
| `odcl import --quality FILE.jsonl` or `--dbt-tests TARGET`; `odcl quality KEY [--at TIME]` | Was it passing its tests, now or then? |
| `odcl term add`, `odcl domain add`, `odcl means`, `odcl in-domain`, `odcl glossary` | What does this column mean in the business's words, and whose is it? |
| `odcl popular [--since 30d]` | Which tables are actually queried? |
| `odcl impact [--project P]` | What is each project exposed to: data that changed, is gone, or is failing a test? |
| `odcl alerts subscribe\|list\|remove\|send` | Tell the people behind a project when data it uses changes or goes |
| `odcl used-by KEY` | Which projects depend on it? |
| `odcl uses PROJECT [--upstream] [--revision REV]` | What did this project use, now or at an older revision of it? |
| `odcl use PROJECT KEY... [--for TEXT]` | Record that a project used data |
| `odcl add table\|column\|project ...` | Register by hand |
| `odcl import --dbt PATH [--select MODEL...] [--templates]` | Read a dbt project; `--templates` registers a template for models written alike once per known tenant |
| `odcl import --bigquery TABLE...` | Read tables and their columns from BigQuery |
| `odcl import --postgres URL [--schema S...]` | Read a PostgreSQL database's tables, views, view lineage and foreign keys |
| `odcl sync bigquery-jobs --project PROJECT [--since T --until T \| --pipeline-run JOB [--task T]]` | Read the query jobs a project ran since the last sync, or in one window |
| `odcl history table KEY [--since 7d] [--patterns]` | Which query jobs read or wrote this table? |
| `odcl import --dataform INVOCATION [--templates]` | Read what a Dataform run compiled and how each action ran; `--templates` registers a template for tables one file builds once per known tenant |
| `odcl handoff --invocation INVOCATION --target TABLE --snapshot SNAPSHOT` | Record that a build handed on a snapshot of its output |
| `odcl explain dataset SNAPSHOT[@TIME]` | Which build, job, file and inputs a dataset version came from |
| `odcl record dataset-files --pipeline-run JOB --task TASK --output NAME [--from-table TABLE] [--export-job P:L.JOB \| --find-export-job]` | Record the files a pipeline task exported as a dataset version, bound to the BigQuery job that wrote them |
| `odcl import --sql-definitions FILE.jsonl` | Read tables and the SELECT that builds each, from any source |
| `odcl created-by TABLE SCRIPT\|NOTEBOOK\|URL [--command] [--note]` | Say what created a table or file |
| `odcl references COLUMN TARGET...` | Say which column a column's values are drawn from (a foreign key) |
| `odcl joins list KEY [--tenant T]` | The joins someone measured on a table or through a column, those that do not work first |
| `odcl joins record LEFT=RIGHT... [--fails] [--rate] [--tenant] [--query] [--measured] [--says]` | Record a join someone measured, or one that does not work |
| `odcl joins retract JOIN` | Take back a join recorded by hand |
| `odcl flag --task T --problem missing\|wrong --detail D [--key KEY] [--page PAGE] [--suggest S] [--evidence E]... [--agent A]` | Flag what was missing from the catalog or wrong in it, for a curator to answer ([Knowledge factory](knowledge-factory.md)) |
| `odcl flags [--status S] [--key KEY]`, `odcl flags summary` | The flags, newest first; how the loop is doing |
| `odcl flag reject FLAG --why TEXT`, `odcl flag reopen FLAG` | Say a flag is not a gap; open one again |
| `odcl curate --kb PATH [--folder F] [--dry-run] [--since 7d] [--limit N] [--site-url URL]` | Propose pages that answer open flags, on a new branch of the knowledge base, for a person to approve; the model is the command in `$ODCL_CURATOR_COMMAND` |
| `odcl instances DEFINITION PATTERN... [--exclude PATTERN...]` | Say which tables are copies of a definition (`'t-{tenant}.hr.pay_lines'` names each copy's tenant), so lineage, users and what the definition says go through them |
| `odcl tenants DEFINITION [--tenant T] [--limit N]` | Which tenants have a definition's table, what differs between them summed up, then each tenant |
| `odcl tenants alias TENANT [NAME...]` | Say a tenant's key and the other names it goes by, so its copies in every layer are one tenant's |
| `odcl tenants unalias NAME...`, `odcl tenants aliases` | Take names back; list the tenants known by key, their names, and the names in table paths that are no known tenant |
| `odcl define DEFINITION [PATTERN...] [--exclude PATTERN...]` | Register a template definition: tables built once per tenant (`'features.bronze_{tenant}_pay_lines'`), with no table that is the definition |
| `odcl import --tenant-aliases FILE [--replace]` | Read tenants' keys and other names from the system that owns tenants |
| `odcl measurements TABLE [--limit N]` | What was measured of a table: its rows, size and when its data last changed, newest first |
| `odcl import --measurements FILE [--source NAME]` | Read rows, bytes and freshness of tables from JSON, or from tables as `sounding export` prints them |
| `odcl import --coverage FILE [--definition TABLE] [--replace]` | Read which tenants have a definition's table, with rows, dates and columns, without registering each copy |
| `odcl privacy set KEY... [--pii] [--data-category] [--retention] [--scrubbing]` | Say which data is personal, how it is scrubbed and kept |
| `odcl privacy export [--pii-only] [--table T]` | Every column with its privacy fields, as CSV |
| `odcl discover vertex-runs --project P` | Which pipeline runs have a model version recorded? |
| `odcl propose vertex-manifest --pipeline-run JOB [--out FILE]` | Draft a run's training manifest for review |
| `odcl rely MODEL --version V DOCUMENT...` | Record that a model version relied on documents, at the revision it was trained on |
| `odcl import --vertex-manifest PATH\|gs://...` | Check a training manifest against Vertex AI and Cloud Storage, and record the model version |
| `odcl explain model NAME --version V` | Which run, artifact, dataset version and raw columns a model version came from |
| `odcl overview` | Counts, and data that changed after a project used it |
| `odcl tables`, `odcl projects`, `odcl models`, `odcl runs`, `odcl graph KEY` | The lists and the lineage graph the web page shows |
| `odcl migrate` | Create or update the catalog's tables |
| `odcl import --openlineage FILE` | Read OpenLineage events: runs and the lineage they establish |
| `odcl import --docs PATH... [--repo-url URL] [--commit SHA] [--dry-run]` | Read Markdown pages that describe catalog entries, or say what reading them would change |
| `odcl import --docs PATH... --install-hook [--branch NAME]` | Write a git hook that imports the pages after each pull |
| `odcl docs KEY [--tenant T]` | Which documents describe this entry? |
| `odcl export okf DIR [--copies]` | Write the catalog as an [Open Knowledge Format](exporting.md#open-knowledge-format) bundle: a folder of Markdown files that diffs in git |
| `odcl serve [--accept-lineage] [--require-sign-in]` | Serve the catalog over HTTP, with a web page to browse it |
| `odcl mcp [--allow-writes] [--server URL]` | Serve all of this to an assistant |
| `odcl users list\|add\|set\|token\|tokens\|revoke\|whoami` | Who may read and write, and their API tokens |

## How `find` matches

Each word of a search matches the beginning of a word in an entry's name, description, definition, owner, tags or, for a document, its headings and text. It also matches by its English stem, so `plans` finds `plan` and `cancellations` finds `cancelled`. Every word must match. An entry whose name the words make up ranks first (`accounts` puts `table:churn.bronze.accounts` above its `account_id` columns), and a much-read table ranks a little higher.

When no entry holds every word:

- A word that is in no entry, of four letters or more, is read as the registered word nearest it: one letter off for a word of up to five letters, two for a longer one, sharing its first two letters. `odcl find tenrue` answers `Nothing found for tenrue; searched for tenure.`, and each result in `--json` and over the API says `"corrected": {"tenrue": "tenure"}`.
- If that still finds nothing, the entries holding some of the words are answered, most words first. Each says which in `matches_only`, and the text output begins `Nothing holds every word; these hold some of them.`. Stop words such as `and` are left out of this.

A document in the results says where the words are in it, in `match`: the `section` (its heading's anchor, or null for the text before the first heading), the `heading`, and an `excerpt` of that section with the matching words in `**bold**`.

Add `--json` before the command for the full result. A bare path such as `churn.bronze.accounts` works wherever a key does, when only one entry has it.

The database is one PostgreSQL database: `--database-url`, else `$ODCL_DATABASE_URL`. Run `odcl migrate` once on a new database and again after upgrading. With `$ODCL_TOKEN` set to an API token, the command signs in as that token's user, records changes under their name and checks their role (see [Users and sign-in](serving.md#users-and-sign-in)). Without one it is a direct connection, trusted because it holds the database's credentials, and changes are recorded under `--as`, else `$ODCL_USER`, else your login name.

With `--server URL` (or `$ODCL_SERVER`) the command works through an `odcl serve` instead, so a person needs no database credentials: reads and writes go over its HTTP API, signed in with `$ODCL_TOKEN`, recorded under that user and checked against their role by the server. What is worked out on your machine is worked out before it is sent, such as `odcl created-by` reading a local file's repository and commit from git. Commands that read from where the data is (`import`, `sync`, `handoff`, `record`, `discover`, `propose`, `add table`, `add column`, `privacy apply`) need a database connection and say so, as do `export`, which writes files on your machine, and options that write a local file, such as `privacy propose --write`.
