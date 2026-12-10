# Exporting

The catalog written out as files, for tools and people that do not talk to it.

## Open Knowledge Format

```sh
uv run odcl export okf knowledge/            # the catalog as an OKF bundle in knowledge/
uv run odcl export okf knowledge/ --copies   # with a file for every copy of a definition too
```

writes the catalog as an [Open Knowledge Format](https://okf.md/spec/) bundle, version 0.3: a folder of Markdown files, each with YAML frontmatter that says its `type`. An agent or a person reads it with no SDK, and it diffs in git. Commit the folder beside the code it describes, and run the export again after imports.

```text
knowledge/
├── index.md                              what the bundle holds; its frontmatter says okf_version: "0.3"
├── tables/
│   ├── index.md                          every table under its database and schema, with its description
│   ├── shop.sales.orders.md
│   └── shop.gold.daily_totals.md
├── projects/forecast.md
├── glossary/net-revenue.md
├── domains/sales.md
└── documents/example-org/knowledge-base/findings/orders.md
```

There is one file for each table, project, glossary term, domain and document, and an `index.md` in every folder. A column is a row of its table's `# Schema`, not a file. A table's file:

````markdown
---
type: BigQuery Table
title: shop.sales.orders
description: One row per order.
resource: "bigquery://shop.sales.orders"
tags: [orders, sales]
timestamp: 2026-12-10T19:31:16Z
x-odcl-key: "table:shop.sales.orders"
x-odcl-revision: rev_ee17a5d2cdae482f
x-odcl-owner: sales-eng
x-odcl-layer: silver
x-odcl-system: bigquery
---

# Schema

| Column | Type | Description |
|---|---|---|
| `amount` | NUMERIC |  |
| `customer_id` | STRING | References [`shop.sales.customers.id`](/tables/shop.sales.customers.md). |

# Traps

- **high**: Sounds like every order, but leaves out refunds — [Order findings](/documents/example-org/knowledge-base/findings/orders.md)

# Joins

- works: `shop.sales.orders.customer_id = shop.sales.customers.id`, with [`shop.sales.customers`](/tables/shop.sales.customers.md), 97.4% matched, measured 2026-11-02

# Feeds

- [`shop.gold.daily_totals`](/tables/shop.gold.daily_totals.md)
````

**Frontmatter.** `type` comes from the table's system and kind (`BigQuery Table`, `PostgreSQL View`; `Table` when no system is said), and is `Project`, `Glossary Term`, `Domain` or `Document` for the rest. `title`, `description` (the description's first paragraph, on one line) and `tags` are the entry's. `resource` is `system://path` for a table, a document's link, and a project's repository when that is a web address. `timestamp` is when the entry last changed; for a table, when it or a column of it did. What OKF has no field for is under keys that start with `x-odcl-`, as the spec asks of a producer's own keys: `x-odcl-key` and `x-odcl-revision` (the entry and the revision the file was written from), `x-odcl-owner`, and for a table `x-odcl-layer`, `x-odcl-system`, `x-odcl-table-type`, `x-odcl-template` and its privacy fields.

**A table's sections**, each written only when it has something to say: `# Schema` (each column's type and description, the column it references, whether it is personal data, the glossary terms it means), `# Definitions` (how a column is computed and the columns it is computed from), `# Traps`, `# Joins`, `# Built from`, `# Feeds`, `# Used by` (the projects that use it or a column of it), `# Copies`, `# Glossary`, `# Documents` (what pages say of it that is not a trap) and `# Examples` (the queries that measured its joins).

**Links** between files are Markdown links from the bundle's root, such as `/tables/shop.sales.orders.md`, the form the spec recommends. A column links to its table's file. An index links to the files of its own folder by name. What has no file in the bundle is named and not linked.

**Stable output.** The same catalog gives the same bytes: everything is in key order and nothing says when the export ran. Running it again into the same folder leaves the files that would not change alone, and removes the files an earlier export wrote for entries that are gone (a file whose frontmatter has `x-odcl-key`), with an index and folder left holding nothing else. Files that are not the export's, such as a `README.md` someone keeps in the folder, are not touched. The frontmatter of the root `index.md` is kept as someone edited it (its `title`, `description`, `license`), with `okf_version` set. A folder whose `index.md` is not a bundle's is refused.

**Names.** A table's file is its path; a document's is its repository and path, as folders. `index.md` and `log.md` mean something in every folder of a bundle, so an entry of that name gets a `_` after it (`tables/index_.md`).

### What the bundle leaves out

The export goes one way, and a bundle holds less than the catalog. It says what the catalog says now, and has no place for:

- **History.** Older revisions, who wrote each, and `odcl diff`. No `log.md` is written.
- **Pinned revisions.** A lineage link, a project's use and a page's claim each pin the revision they saw, which is how the catalog says something changed since. A bundle's links are untyped and unpinned; the words around a link say what kind it is.
- **Tenants.** A definition stands for its copies, as in `odcl tables`: a copy has a file only when a project used it, or with `--copies`. A trap that holds for some tenants says which, and a join the tenant it was measured in, but `odcl tenants` (coverage, what differs between tenants, schema differences) and tenants' other names are not there.
- **What changes with the data.** Rows, size and freshness (`odcl measurements`), data-quality results, query history and popularity.
- **Runs and models.** Recorded runs, dataset versions, model versions and what they relied on.
- **Retired entries.** Retired tables, columns and documents.
- **A page's own text.** A document's file says where the page lives and what it says of which entries. The page stays in its repository.
- **Projects downstream.** `# Used by` lists the projects that use a table or a column of it, not those that depend on it through lineage (`odcl used-by`).
- **Users, tokens and alert subscriptions.**

Nothing reads a bundle back into the catalog yet. `x-odcl-key` and `x-odcl-revision` are in each file so that something can.

`odcl export` writes files on the machine it runs on, so it needs a database connection, not `--server`. From Python: `odcl.okf.bundle(catalog)` returns each file's path and content, and `odcl.okf.export(catalog, directory)` writes them.
