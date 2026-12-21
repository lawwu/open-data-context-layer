# Describing data

What people add on top of what is imported: terms, documents and privacy.

## Glossary terms and domains

A **term** is a word the business uses, with its definition: `net-revenue`, "revenue after refunds and discounts". A **domain** is a part of the business that owns data, projects and terms: `sales`. Both are entries, with revisions and history like any other, and both can be described by documents.

```sh
uv run odcl domain add sales --description "Selling, from quote to cash" --owner ana
uv run odcl term add net-revenue --definition "Revenue after refunds and discounts" --synonym "net sales" --domain sales --status approved
uv run odcl means core.sales.daily_totals.amount net-revenue      # what a table or column means; no terms clears them
uv run odcl in-domain core.sales.daily_totals sales               # a table, project or term; no domain takes it out
uv run odcl glossary [--domain sales]
```

- A column or table `means` terms; a table, project or term is `in_domain` one domain. A term's page lists what means it; a domain's page lists its tables, projects and terms; search finds a term by its synonyms. The web page has a Glossary.
- These links are said beside what importers say, so an import, merged or not, keeps them. A change to them is `cosmetic` in `odcl diff`.
- Over HTTP: `GET /v1/glossary`, and as an editor `POST /v1/terms`, `/v1/domains`, `/v1/entries/{key}/terms`, `/v1/entries/{key}/domain`. `find_data` searches terms and domains.

## Documents

A team's knowledge-base pages, findings and runbooks can say which data they describe, so a table or column shows the pages about it. A page says so in its frontmatter, and its body stays as it is:

```markdown
---
title: "Order status codes"
owner: Data Team
odcl:
  kind: reference                # reference, finding, runbook, glossary: free text, short
  describes:
    - key: column:warehouse.sales.orders.status_code
      section: status-codes      # optional: a heading anchor in this page
      says: "Closed = status_code IN ('C', 'X')"    # optional, one line
    - key: table:warehouse.ref.status_lookup
    - pattern: "column:*-prod.sales.orders.amount*" # a glob over entry keys
---
# Order status codes
…
```

```sh
uv sync --extra docs
uv run odcl import --docs ../knowledge-base/docs
uv run odcl docs warehouse.sales.orders.status_code
```

- **When another tool owns the frontmatter**, such as a linter that allows only its own keys, put the block in an HTML comment anywhere in the page instead (outside code blocks: one shown as an example in a fence is left alone). It holds what the `odcl:` key would, and is left out of the page's text:

  ```markdown
  <!-- odcl
  kind: finding
  describes:
    - key: column:warehouse.sales.orders.amount
  -->
  ```
- **Importing.** `import --docs` reads every `*.md` file with an `odcl:` block (or `<!-- odcl -->` comment) under the folders it is given and counts the others as skipped. A page becomes a `document` entry keyed `document:<repo>/<path>`, holding its title, owner, kind, text, headings with their anchors, commit, web address and content digest.
- **Commit and web address.** They come from git when the page is in a checkout, else from `--commit` and `--repo-url`.
- **Revisions.** Importing an unchanged page changes nothing; an edited one is a new revision.
- **Search** covers the title, headings and text.
- **`describes` links.** Each one pins the revision of the table, column or project it names. Re-importing an unchanged page keeps that pin, because nobody re-read the page. So when the column is redefined later, its page, the column and `odcl overview` all say it was redefined after the page described it, until the page is edited.
- **A column** also shows the pages that describe its table, and **a table** the typed claims pages make about its columns (see [Traps and other typed claims](#traps-and-other-typed-claims)).
- **Patterns** are resolved at every import, one link per entry they match, and kept on the page, so a later import links copies added since.
- **What is not found.** A key or pattern that matches nothing, or a section the page has no heading for, is not an error. It is reported by the import and on the page.
- **Retirement.** A page imported before and now gone from the folder, or that no longer has an `odcl:` block, is retired: a new revision that describes nothing. Its links stay in its history, not as current. Importing one file never retires the others.
- **One transaction.** Every file of one import is written together.
- **Staying current.** See [Keeping documents in step with a repository](#keeping-documents-in-step-with-a-repository).
- **Proposed pages and the flags a page answers.** `status: proposed` in the block keeps a page out of the catalog until a person changes it to `approved`; `answers: [17, 21]` resolves those [flags](knowledge-factory.md) when the page is imported. Any other `status` refuses the import. See [Knowledge factory](knowledge-factory.md#3-storage-and-closing-the-loop).

The web page has a page for each document, with its links grouped by section and its Markdown drawn as a page: headings, lists, tables, code blocks, quotes and links. A link to another imported page opens that page in the catalog, and a link to a heading jumps to it. Nothing in a page runs: HTML in the file is shown as text and images are shown as links. Every entry has a "Documented in" panel, and search finds documents. The MCP server has a `documents_for` tool, and `find_data` returns documents. `Catalog.put("document", …)` and `odcl.docs.import_docs` are the Python interface.

### Keeping documents in step with a repository

An import is a snapshot: the catalog holds the pages as they were when someone last imported them. The client reads the folder and imports it; the server never reads git, so it needs no git credentials. Three things keep the snapshot current.

```sh
uv run odcl import --docs docs/kb --dry-run                       # in a pull request: what would change, and what does not resolve
uv run odcl import --docs docs/kb --repo-url https://github.com/OWNER/REPO --commit "$GITHUB_SHA"   # in CI, on each merge to the default branch
uv run odcl import --docs docs/kb --install-hook                  # or on a laptop: import after each pull
```

- **`--dry-run`** works the whole import out and writes nothing. It lists the pages it would add, change and retire, and every key, pattern, section and join that would not resolve. It exits 1 when something does not resolve, so a pull request to the pages can fail on a page that names a table or column the catalog does not have. It needs the same access as the import, since it reads the catalog the pages are checked against.
- **`--install-hook`** writes a git `post-merge` hook into the repository and imports nothing itself. After each `git pull` that merges or fast-forwards, the hook runs the same import in the background and appends to `.git/odcl-docs-import.log`. It is for teams whose CI cannot reach the catalog.
  - **Only the default branch.** The hook does nothing on any other branch, so draft pages on a feature branch stay out of a shared catalog. `--branch NAME` names another branch; it is needed when git does not know the default one (`origin/HEAD` is not set).
  - **Only committed pages.** The hook skips the import, and says so in the log, when the folder has uncommitted or untracked changes. A page read with changes not yet committed would be kept under the commit before them, so its link would show other text.
  - **Nothing secret in the hook.** It runs this `odcl` with the database it finds in the environment of the shell that pulls (`$ODCL_DATABASE_URL`, and `$ODCL_USER` or `$ODCL_TOKEN`). `--repo-url` is written into it when given.
  - **Someone else's hook is left alone.** If the repository already has a `post-merge` hook that odcl did not write, the import goes in a script beside it and the command prints the one line to add. Running `--install-hook` again rewrites odcl's own files.
  - **A shared hooks folder is never written to.** Where `core.hooksPath` points git at a folder other repositories share, the hook goes in the repository's own `.git/hooks` and the command says what the shared `post-merge` must do for it to run.
  - **A pull that rebases** does not run `post-merge`. With `pull.rebase` set, import in CI or by hand.
- **A plain import says what it read uncommitted.** `odcl import --docs` names each page it read with uncommitted changes, since its commit and link are of the page before them. It still imports them.

### Traps and other typed claims

What a page says about an entry can say what kind of statement it is. Give the `describes` item a `kind`, and a `severity` if it matters how much:

```yaml
odcl:
  describes:
    - key: table:warehouse.hr.pay_summary
      kind: trap                  # trap | vocab | stat | coverage
      severity: high              # high | medium | low; a claim that names none counts as medium
      section: traps
      says: "Sounds like every pay line, but holds only salaried staff"
    - key: column:warehouse.hr.pay_codes.code
      kind: vocab
      says: "REG = regular hours, OT = overtime"
    - key: column:warehouse.hr.pay_codes.code
      kind: trap
      says: "Codes are reused across tenants"
    - key: table:warehouse.hr.pay_lines
      kind: stat
      tenant: acme                # holds for this tenant only
      measure: rebuild match rate # optional: what was measured, so tenants' numbers roll up together
      value: 97.4%                # optional: the number, when the sentence has none or has several
      says: "Rebuild matches the paid total in 97.4% of day-codes"
```

| Kind | What it says |
|---|---|
| `trap` | Something that looks right and is not: a table that sounds like the one you want and holds something else, a code that means two things |
| `vocab` | What a value or a word means |
| `stat` | A number someone measured |
| `coverage` | How much of the data it holds: which rows, which period, which tenants |

- **Traps come first.** A table's or column's page opens with a "Known traps" panel. `odcl find` and `find_data` put a result's `traps` before everything else it says. `odcl show` and `get_entry` do the same. `odcl docs` and `documents_for` list one row per claim, traps first and the worst first. So a person or an agent meets the trap before writing the query.
- **Who a trap reaches.** A column also gets its table's traps, and a table its columns', since either is what a query of it meets. Each trap names the entry the page said it of (`on`).
- **Who a claim reaches.** `odcl docs` and `documents_for` on a table also list every typed claim pages make about its columns, each naming the column in `through`. What a page says of a column without a `kind` stays with the column, so a wide table's list stays short.
- **Several claims about one entry.** Each typed item is its own claim, with its own section and line. Items without a `kind` are still read together as one, as before.
- **A claim about one tenant.** `tenant` on a typed claim says it holds for that tenant. Said of a [definition](importing.md#copies-of-one-definition), it reaches that tenant's copy and no other, and the definition sums such claims up across tenants ("at 2 tenants: …", "match rate 65%–96% at 6 tenants (median 93%)") rather than listing each. A `stat` rolls up by its `measure`, else by its sentence with the number taken out; its number is `value`, else the one number in `says`.
- **What is checked.** A `kind` or `severity` that is not one of those, a severity or a `tenant` without a kind, a `value` or `measure` on a claim that is not a `stat`, or a typed claim that says nothing is refused, and nothing of that import is written.
- **A trap follows its page.** Edit the page and import it again to change or remove one. A trap on an entry redefined since the page said it is marked so.

### Joins with evidence

A [foreign key](importing.md#foreign-keys) says a join is exact. Most joins people rely on are measured, not declared, and some joins that look right do not work. A page records both under `joins`:

```yaml
odcl:
  joins:
    - on:
        - warehouse.hr.pay_lines.tenant_id = warehouse.hr.pay_codes.tenant_id
        - warehouse.hr.pay_lines.pay_code = warehouse.hr.pay_codes.code
      match_rate: 0.974           # the share of the left side's rows that found a match: 0 to 1, or "97.4%"
      tenant: acme                # where it was measured
      measured: 2026-11-02
      section: joins
      query: "SELECT COUNTIF(c.code IS NOT NULL) / COUNT(*) FROM pay_lines l LEFT JOIN pay_codes c USING (tenant_id, code)"
    - on: warehouse.hr.pay_lines.pay_code = warehouse.hr.pay_codes.code
      works: false                # a join that does not work
      match_rate: 31%
      says: "Codes are reused across tenants: join on tenant_id as well"
```

```sh
uv run odcl joins list warehouse.hr.pay_codes
uv run odcl joins record warehouse.hr.staff.manager_id=warehouse.hr.staff.id --rate 88% --tenant acme --query "$(cat measure.sql)"
uv run odcl joins record warehouse.hr.pay_lines.pay_code=warehouse.hr.pay_codes.code --fails --says "reused across tenants"
uv run odcl joins retract 7
```

- **What a join holds.** The column pairs (every left column of one table, every right column of another, or of the same one), whether it works, the match rate, the tenant, the query, the date and one line of `says`. A join that does not work says why, or the rate that shows it.
- **Joins on a definition.** A join between [definitions](importing.md#copies-of-one-definition) is read on their copies too, marked as from the definition; one that names a `tenant` only on that tenant's copies. The definition lists the joins measured for every tenant, and sums up the rest: the range of match rates across tenants and how many it fails at. `odcl joins list KEY --tenant acme` reads a definition for one tenant.
- **Where it shows.** On both tables and on each column of the join: a "Joins" section on the web page, `joins` in `odcl show` and `get_entry`, `odcl joins list`, `GET /v1/entries/{key}/joins` and the `joins_for` MCP tool. Joins that do not work come first, and are listed in "Known traps" as well.
- **From a page.** A page's joins are current while that revision of the page is: edit the page and import it again to change them, and a retired page's joins are gone. A column the catalog does not have is reported as not found, like a `describes` key, and that join is left out.
- **By hand, or by an agent.** `odcl joins record`, `POST /v1/joins` and the `record_join` MCP tool (with `--allow-writes`) keep one as an editor, measured today unless it says when. The newest of the same columns and tenant stands; `odcl joins retract` takes one back.
- **Redefined since.** Each column is pinned to the revision it had, so a join whose columns were redefined later says so.

**A model version can rely on a document**, such as a finding about how a field behaves. The training manifest lists it under `relied_on` (a document key, or `{"document", "digest" or "revision", "why"}`), or `odcl rely MODEL --version V DOCUMENT… --why TEXT` records it afterwards. Each is pinned at one revision: the one the manifest names or whose content digest it gives, else the one current when the training task ended. When the page is corrected later, `odcl explain model`, the model and document pages and `odcl overview` say which model versions used the old text.

## Privacy

Tables and columns can say whether they hold personal data (`pii`), how it is scrubbed (`scrubbing`: hashed, truncated, removed…), their data category (`data_category`) and how long they are kept (`retention`). A column that names no category or retention of its own takes its table's. Only what is said is kept: a column that says nothing about `pii` is unknown, not "no".

```sh
uv run odcl privacy set warehouse.crm.customers --data-category contact --retention 400d
uv run odcl privacy set warehouse.crm.customers.email --pii yes --scrubbing hashed
uv run odcl privacy export --pii-only > privacy.csv        # or --json; --table for one table
```

`odcl add table|column` take the same flags. A dbt project can say them in `meta` (directly, or under `meta.privacy`) on a source, a model or a column. Imports keep what was set, including a dbt import, which says everything else about its models; what dbt's `meta` says replaces it. The web page shows them on each entry, and `GET /v1/privacy` answers what `privacy export` does.

A copy of a [definition](importing.md#copies-of-one-definition) takes the privacy fields it does not say itself from the definition, column by column, so `pii` is set once and holds in every tenant. `odcl show` and the export name the fields that came that way (`from_definition`, a column of the CSV), and a copy's own value wins.

**Proposing privacy fields.** `odcl privacy propose` suggests `pii` and a `data_category` for columns that say nothing about `pii` yet, from the words in each column's name, the glossary terms it means and its description, with the reason and a confidence (`high`: `email`, `date_of_birth`, `passport`; `medium`: an address, an IP, `customer_id`, or `name` on a table of people; `low`: `name` elsewhere, or a term or description that mentions such a thing). It reads no rows, so it cannot tell a column of people's names from one of product names: that is what the review is for. Nothing is written until a person accepts:

```sh
uv run odcl privacy propose --min-confidence medium --write review.jsonl   # set "accept": true on the right lines, fix what is wrong
uv run odcl privacy apply review.jsonl                                     # records the accepted lines, all or none
```

Columns of a copy are left out, since they take the definition's answer; `--table` with a copy proposes for it all the same. `--all` also proposes for columns that already say, `--table` limits it to one table, and `GET /v1/privacy/proposals` returns the same. A table's page lists its columns that may hold personal data.
