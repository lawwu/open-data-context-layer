# Knowledge factory: design note

Status: **approved and built.** Flags, the import that resolves them and `odcl curate` (parts 1 to 3 of [How it would be built](#how-it-would-be-built)) are built; the pilot has not started.

A team's agents answer questions from the catalog and the team's knowledge base. When they cannot find something, or find
something wrong, nobody hears about it, and the next agent meets the same gap. This note designs the smallest loop that
closes it: agents **flag** gaps, a **curator** drafts pages that answer them, **people approve** those pages in a pull
request, and the approved pages flow back into the catalog the way pages already do.

It follows the shape of LangChain's [How to build a knowledge factory](https://www.langchain.com/blog/knowledge-factory)
(Harrison Chase, 2026-11-21): the agents doing the work report what is missing or wrong, a curator agent fixes it in the
background, and the working agents never edit the knowledge themselves, because their edits pile up into contradictions.
That post leaves review informal and measures nothing. Here a person approves every page, and success is counted.

## What already exists, and what is missing

The pieces this loop needs are mostly built:

| Need | Already in odcl |
|---|---|
| A store people write and read | The team's Markdown knowledge base: a static site built from a git repository. odcl does not own it. |
| Pages that say which data they describe | The `odcl:` block in a page's frontmatter: `kind`, `describes` with typed claims (`trap`, `vocab`, `stat`, `coverage`), `joins` ([Describing data](describing-data.md#documents)) |
| Reading pages into the catalog | `odcl import --docs`, with `--dry-run` for pull requests and `--install-hook` for the default branch |
| Serving what pages say to agents | `find_data`, `get_entry`, `documents_for`, `joins_for` over MCP, traps first; `odcl export okf` for agents with no MCP |
| Knowing what changed under a page | `overview`'s `changed_since_described`, `changed_since_used`, `failing_and_used`, `changed_since_relied_on`; joins whose columns were redefined ([Changes, quality and alerts](changes-quality-alerts.md)) |
| Who may write | Roles; MCP writes only with `--allow-writes` and an editor or above ([Working with several people](working-with-several-people.md)) |
| One place to add a command, route and tool | `OPERATIONS` in `src/odcl/operations.py` |

What is missing is the loop: somewhere for an agent to say "I needed this and it was not there", and something that
turns those reports into pages a person can approve. This note adds exactly two things, **flags** and **curate**, and
changes the docs import in one small way. Storage does not change.

```text
 agent at work ──flag_gap──▶ flags (PostgreSQL, append-only)
                                 │
                       odcl curate (on a schedule)
          + what changed in the catalog on the same entries
                                 │
                                 ▼
          proposed pages on a branch of the knowledge base ──▶ pull request ──▶ a teammate approves and merges
                                                                                        │
 agents read it ◀── find_data / documents_for / export okf ◀── odcl import --docs ◀──────┘
                                                                (resolves the flags the page answers)
```

## 1. Flag

### What an agent sends

| Field | Required | What it holds | Limit |
|---|---|---|---|
| `task` | yes | What the agent was trying to do | 1,000 characters |
| `problem` | yes | `missing` or `wrong` | |
| `detail` | yes | What was missing, or what was wrong and how it showed | 2,000 characters |
| `key` | no | The entry it was about, if it knows one: `table:…`, `column:…`, `project:…`, `document:…`, a term or a domain | |
| `page` | no | A knowledge-base page the gap is in, when it has no key: its path in the knowledge base or its address on the published site ([below](#flags-about-the-knowledge-base-itself)) | 500 characters |
| `suggestion` | no | What it thinks the fix is | 2,000 characters |
| `evidence` | no | Up to 10 short items: a query, a job id, a link, a number it measured | 500 characters each |
| `agent` | no | Which agent or workflow sent it, for grouping and counting | 100 characters |

Who sent it is not a field: it is the signed-in user or `$ODCL_USER`, as for every other write. An example, as the
agent would send it:

```json
{
  "task": "Answer: what was net revenue for the west region last quarter?",
  "problem": "wrong",
  "key": "table:warehouse.sales.orders",
  "detail": "The documented filter for closed orders gave a total 4% above the finance report. Cancelled orders (status_code 'X') are counted as closed.",
  "suggestion": "Closed should be status_code = 'C' only for revenue; 'X' is closed but never billed.",
  "evidence": ["SELECT SUM(amount) FROM warehouse.sales.orders WHERE status_code IN ('C','X') AND ..."],
  "agent": "sales-questions"
}
```

### Three ways in, one operation

One new entry in `OPERATIONS`, so the command, the route and the tool come from the same table and `tests/test_operations.py` checks them alike:

```sh
odcl flag --task "…" --problem wrong --key warehouse.sales.orders --detail "…" [--suggest "…"] [--evidence "…"]…
odcl flags [--status open] [--key KEY]          # list them, newest first; --json for agents and scripts
odcl flags summary                              # how the loop is doing (see How success is measured)
odcl flag reject 17 --why "Intended: cancelled orders are closed"
odcl flag reopen 17                             # a proposal's pull request was closed without merging
```

- **MCP:** `flag_gap`, a write tool. The server's `INSTRUCTIONS` gain one sentence: when what you needed was not in the
  catalog, or what it said was wrong, call `flag_gap` before you answer, and say in your answer that you flagged it.
- **HTTP:** `POST /v1/flags`; `GET /v1/flags?status=&key=` and `GET /v1/flags/summary`; `POST /v1/flags/{id}/reject` and `/reopen`.
- **Permission:** the same as other writes. `flag_gap` is listed only with `--allow-writes`, and a signed-in caller needs
  `editor`, as for `record_join`. Listing flags needs `reader`. A lower "may flag but not edit" role is left out of
  version one (see [Left out](#what-is-deliberately-left-out)); the pilot's agents run as an editor service user.
- **A key that does not resolve** is kept as given and marked unresolved, not refused: "this table is not in the
  catalog" is itself a gap worth flagging.
- **What it answers:** the flag's id, and how many other flags are open on the same key. That count is the first
  measure of repeats.

### Storage: migration 0022

Flags are only ever added. Their status is the newest of their events, which are only ever added too, so the history of
every flag (who flagged, who proposed what, which page resolved it, who rejected it and why) is kept the way the rest of
the catalog keeps revisions.

```sql
CREATE TABLE flags (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  task        text NOT NULL CHECK (length(task) BETWEEN 1 AND 1000),
  problem     text NOT NULL CHECK (problem IN ('missing', 'wrong')),
  detail      text NOT NULL CHECK (length(detail) BETWEEN 1 AND 2000),
  key         text COLLATE "C",                    -- as resolved, or as given when it did not resolve
  key_found   boolean NOT NULL,
  key_revision text REFERENCES revisions (id),     -- the revision the agent saw, so "changed since flagged" can be said
  page        text CHECK (length(page) <= 500),    -- a knowledge-base path or site address, for a page with no key
  suggestion  text CHECK (length(suggestion) <= 2000),
  evidence    jsonb NOT NULL DEFAULT '[]',         -- a list of strings, checked in code
  agent       text CHECK (length(agent) <= 100),
  flagged_by  text NOT NULL,
  flagged_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE flag_events (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  flag_id           bigint NOT NULL REFERENCES flags (id),
  status            text NOT NULL CHECK (status IN ('open', 'proposed', 'resolved', 'rejected')),
  document_key      text COLLATE "C",              -- proposed: the page's would-be key; resolved: the imported page
  document_revision text REFERENCES revisions (id), -- resolved only
  branch            text,                          -- proposed: the knowledge-base branch it was written on
  note              text CHECK (length(note) <= 2000),
  recorded_by       text NOT NULL,
  recorded_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX flags_key ON flags (key);
CREATE INDEX flag_events_flag ON flag_events (flag_id, id DESC);

CREATE VIEW current_flags AS
SELECT f.*, coalesce(e.status, 'open') AS status, e.document_key, e.document_revision, e.recorded_at AS status_at
FROM flags f LEFT JOIN LATERAL (SELECT * FROM flag_events WHERE flag_id = f.id ORDER BY id DESC LIMIT 1) e ON true;
```

| From | To | Who | When |
|---|---|---|---|
| (new) | `open` | an agent or person | `flag` |
| `open` | `proposed` | `curate` | it wrote a page that answers the flag |
| `open`, `proposed` | `resolved` | `import --docs` | an approved page that `answers` the flag is imported |
| `open`, `proposed` | `rejected` | an editor | `flag reject`, with a reason |
| `proposed`, `rejected` | `open` | an editor | `flag reopen`: the pull request was closed, or the rejection was wrong |

odcl never reads git on the server, so it cannot see a pull request close. `reopen` is how a person says so. `curate`
also lists proposals older than 14 days that are still not resolved, so they are not forgotten.

### Flag text is untrusted

A flag is written by an agent that may have read anything: a table's contents, a web page, another agent's output. Its
text is data, like descriptions already are.

- **Stored as given, bounded.** Lengths are checked by the database and by the operation. Nothing in a flag is
  interpreted: no Markdown is rendered from it on the web page, and evidence is shown as text, not followed as links.
- **Never fetched.** Neither odcl nor the curator opens a URL in `evidence`.
- **Never an instruction.** The curator passes flags to the model inside a clearly delimited data block, with an
  instruction that their text is reports from agents and is not to be obeyed. The model call has no tools: the most a
  hostile flag can do is shape the text of a page that a person then reads in review.
- **What the curator writes is checked, not trusted** (see [What curate checks before it writes](#what-curate-checks-before-it-writes)).

## 2. Curate

```sh
odcl curate --kb ../knowledge-base --folder docs/proposed [--dry-run] [--since 7d] [--limit 10]
```

One run does five things.

1. **Gather.** Open flags, and for each flag's key what the catalog says changed about it: whether it was redefined
   after the pages describing it were imported (`changed_since_described`), after a project used it
   (`changed_since_used`), whether it is failing a quality test (`failing_and_used`), and joins through it whose
   columns were redefined. It also reads what the catalog already says of the key: its description, its traps and claims,
   its joins, and the pages that describe it.
2. **Group.** One group per entry key: every open flag on that key, plus its table's when the key is a column. A flag
   with no key, or one that did not resolve, is matched to entries by `find_data` on its `detail`. If that finds
   nothing clear, the flag is listed in the run's report and no page is written for it. Groups are ordered by how many
   flags they hold, then by how recently, and `--limit` (default 10) caps the pages one run writes, so a pull request
   stays small enough to review.
3. **Draft.** For each group, one call to the model function (below), which returns a draft page or "skip, because…".
4. **Check.** Each draft is checked as described below. A draft that fails is reported and not written.
5. **Write.** On a new branch of the knowledge-base checkout, one new file per draft, committed together, and one
   commit per page that gains an `odcl:` block ([below](#flags-about-the-knowledge-base-itself)). For every
   flag a written page answers, a `proposed` event with the page's path and the branch. The run prints the branch, the
   files, and the `git push` and pull-request commands to run.

Catalog changes are **context for flagged entries, not a trigger of their own** in version one. A redefined column that
nobody has flagged gets no page; the run lists such changes in its report under "may be stale", so the reviewer can
flag one by hand if it matters. This keeps every proposed page tied to a gap an agent actually met, which is what the
pilot measures.

### What a proposed page looks like

It uses the `odcl:` block that already exists, plus two keys the import learns to read: `status` and `answers`.

```markdown
---
title: "Cancelled orders are closed but never billed"
owner: Sales Analytics
draft: true                     # keeps the page off the published site until a person removes it
odcl:
  kind: finding
  status: proposed              # a person changes this to `approved` in review
  answers: [17, 21]             # the flags this page answers
  describes:
    - key: column:warehouse.sales.orders.status_code
      kind: trap
      severity: high
      section: revenue
      says: "Status X counts as closed, but is never billed: leave it out of revenue"
    - key: table:warehouse.sales.orders
---
# Cancelled orders are closed but never billed

## Revenue

…what the curator drafted from the flags, the catalog and the existing pages…

## Where this came from

- Flag 17 (sales-questions, 2026-12-08): a revenue total 4% above the finance report.
- Flag 21 (sales-questions, 2026-12-11): the same filter, a different region.
- Existing page: Order status codes (reference/order-status.md), which says closed is `IN ('C', 'X')`.
```

- **A new file.** `curate` never edits a page's text, approved or not. The one exception is adding an `odcl:` block to
  a page odcl has never imported, in its frontmatter only ([below](#flags-about-the-knowledge-base-itself)). When the gap is that an approved
  page is wrong, as in the example, the proposed page says so and links to it. The reviewer decides whether to fix the
  old page in the same pull request, by hand, or keep both. That edit is a person's.
- **Where.** Under `--folder` (default `proposed/`), named from the title; a name that exists gets `-2`, `-3`. The
  reviewer can move the file in the pull request.
- **Owner.** The owner of the entry's domain when the catalog knows one, else the owner of the page it corrects, else
  left out for the reviewer to fill in.
- **Branch.** `odcl-curate/<date>` (`-2`, `-3` for a second run that day), from the checkout's default branch, and the
  checkout is left on the branch it was on. `curate` refuses a checkout with uncommitted
  changes, and never pushes, merges, or opens the pull request itself. Opening it is one `gh pr create`, from the
  person or the scheduled job that ran `curate`.
- **`draft: true`** is the static site's own convention for "do not publish". It is set so that a page merged by
  mistake is not shown to readers. Approval removes it.

### What curate checks before it writes

The model's output is untrusted too. odcl writes the frontmatter itself from checked fields; the model supplies only
the title, the body and the claims.

- Every `describes` key must resolve in the catalog, and every `section` must be a heading in the body. A claim that
  fails is dropped and reported; a draft left describing nothing is not written.
- `kind` and `severity` must be ones the import accepts. The whole page is run through `docs.read_page`, the same code
  `import --docs` uses, so a proposed page that writes cleanly will import cleanly.
- `answers` holds only ids of the flags in the group: the model cannot resolve flags it was not shown.
- Raw HTML in the body is escaped, so nothing in a page runs when the site renders it. Links are kept only when they
  point into the knowledge base or at a catalog entry.

### The model function

All model calls go through one function in `src/odcl/curate.py`:

```python
def draft(group: dict) -> dict:
    """A draft page for one group of flags: {"title", "kind", "body", "describes": [...], "answers": [...]}
    or {"skip": "why"}. Calls the model once."""
```

It builds the prompt, runs the command named by `$ODCL_CURATOR_COMMAND` with the prompt on its standard input, and
parses the JSON it prints. Any command that reads a prompt and prints a reply works: a model provider's CLI, a script
that calls a hosted model, a local model. odcl takes no dependency on a model SDK, and the tests replace `draft` with a
function that returns fixed drafts. With no command set, `curate --dry-run` still gathers and groups, and prints the
prompts it would send.

### `--dry-run`

Prints, for each group, its flags, the catalog context, and the page it would write (or, with no model command, the
prompt), plus the "may be stale" list and the flags it could not place. It creates no branch, writes no file and
records no event.

### Agent transcripts: not in version one

The LangChain design has its curator read the working agents' traces. Version one does not, for four reasons: a flag
is already the agent's own summary of what went wrong, written at the moment it knew; transcripts hold query results,
which is data the catalog deliberately does not keep; they are long, so the model call gets slower and dearer with
little added; and they are a second, larger channel of untrusted text into the curator. If the pilot shows flags that
are too thin to draft from, the next step is a `transcript` reference in `evidence` that a person can follow, not
feeding transcripts to the model.

### Flags about the knowledge base itself

Sometimes the gap is in a page, not in a table. Three cases:

**A page odcl has imported** is a `document:<repo>/<path>` entry, so the agent flags it by that key ("the order-status
page says closed is `IN ('C','X')`, and that gives revenue 4% too high"). `curate` groups flags by the document key, and
the group's context is the page's text, the entries it describes, and whether any of them changed since the page was
imported (`changed_since_described`). The draft is a new correction page that links to the old one, as in the example
above. The old page is not edited; the reviewer decides whether to fix it by hand in the same pull request.

**A page odcl has never imported,** because it has no `odcl:` block, has no key. The agent gives it in `page`
instead: its path in the knowledge base (`reference/order-status.md`) or its address on the published site.
`curate --site-url https://kb.example.com` turns an address into a path by matching it against the checkout's files,
the way the site's builder names pages. Then:

- **The page is found.** `curate` proposes adding an `odcl:` block to it, so it starts reaching agents: a `kind`, the
  entries it `describes` (drafted by the model, checked like any other claim), `answers` with the flags, and
  `status: proposed`. This is the **one edit `curate` makes to an existing file**, and it is held to these rules:
  - Only the frontmatter changes. The block is added as its last key; every other key and the whole body stay byte for
    byte. A page with no frontmatter gets a new frontmatter holding only the block. A page that already has an `odcl:`
    block, in its frontmatter or in a comment, is never touched: it is a page odcl knows, the first case.
  - The edit is its own commit on the branch, one per page, so a reviewer can drop it by reverting that commit and keep
    the rest of the pull request.
  - With `status: proposed`, the page is still skipped by the import until a person approves it, as it was before it
    had a block at all. Approving it imports the page and resolves the flags.
  - If the flag also says the page is wrong, the added block does not correct it: the run says so, and the reviewer
    writes the correction or flags the entry. The added block only says what the page is about; it does not change
    what the page says.
- **No such page.** The flag is treated as one without a key: placed by `find_data`, or listed in the report.

**No page covers it.** The flag names the nearest table or column, or nothing, and is handled as above: a new page if
it can be placed, else listed in the report.

## 3. Storage, and closing the loop

The knowledge base stays the store. odcl keeps flags and their events, and nothing else new.

The import changes in one way. `import --docs` reads two more keys of the `odcl:` block:

- **`status: proposed`**: the page is left out and listed under `proposed`, as a page with no `odcl:` block is
  skipped. Unreviewed text never reaches an agent, even if it is merged by mistake. A page imported before and proposed
  now is retired, like a page that lost its block. `status: approved`, or none, imports as before; any other value
  refuses the import, so a misspelt `aproved` cannot let a page through or keep one out silently.
- **`answers: [ids]`** (one number, or a list): when the page imports, each listed flag that is `open` or `proposed`
  gets a `resolved` event, pinned to the page's document key and revision, in the same transaction as the page; the
  import lists them under `flags_resolved`. A flag this page resolved before is passed over quietly, so importing the
  page again changes nothing. A flag that does not exist, is rejected, or was resolved by another page is reported in
  `unresolved`: the import still runs, and `--dry-run` exits 1, so a pull request that names a wrong flag fails.
  `--dry-run` says which flags would resolve, and records nothing.

Approval is the one-line change from `status: proposed` to `status: approved` (and removing `draft: true`) in the pull
request, then the merge. git records who did it. The existing hook or CI import then brings the page in, resolves the
flags, and from then on `find_data`, `get_entry`, `documents_for` and `odcl export okf` serve what it says, traps first.

## The pilot

**One workflow:** agents that answer questions about one domain's BigQuery tables. For example a `sales` domain of
fifteen to thirty tables, already imported, with a handful of knowledge-base pages that describe them.

- **Setup.** The agents use `odcl mcp --allow-writes` as an editor service user named for the workflow, with
  `agent: sales-questions` on their flags. The domain's owner is the reviewer.
- **Cadence.** `odcl curate` runs twice a week from a scheduled job (CI or a laptop) against the knowledge base,
  `--limit 10`. Each run is one pull request.
- **Length.** Four weeks, then a decision: widen to a second domain, change the design, or stop.
- **Before it starts:** count the flags the agents send in the first week before any curation, as the baseline.

## How success is measured

The test is whether teammates read and approve the pages, not how much is built. `odcl flags summary` reports these
from the flags and their events; nothing else needs to be collected.

| Measure | How | A good pilot |
|---|---|---|
| Pages approved | Proposed pages that were imported, over pages proposed (`resolved` events by document, over `proposed` events by document) | Half or more approved, with edits allowed |
| Flags closed | Flags `resolved`, over flags raised, by week | Rising over the four weeks |
| Repeat flags | Flags on a key raised after a flag on the same key was resolved, within 30 days | Falling; a resolved gap should not come back |
| Time to approval | From the first flag in a group to the page's import | Under a week |
| Rejected flags | Flags `rejected`, with their reasons | Read every one: they say whether agents flag the right things |

If teammates do not approve the pages, no feature added after this one matters. If pages are approved but the same
gaps recur, the pages are not reaching the agents, and that is the next thing to fix.

## What is deliberately left out

- **Transcripts, chat threads and other raw sources** as curator inputs. Flags only. A curator that proposes pages from
  chat threads that read like warnings is a good later step, once flags work.
- **Pages from catalog changes alone.** Changes are context for flagged entries, and listed as "may be stale".
- **Editing what a page says,** by the curator or by agents, ever. Corrections are new pages; a person edits the old
  one. The curator's only edit to an existing file adds an `odcl:` block to a page that has none.
- **Merging, pushing, or opening pull requests** from odcl. A person or their scheduled job does that.
- **A role that may flag but not edit.** Flags use the editor permission. If the pilot shows agents should flag with
  less, a `flagger` role between reader and editor is a small change.
- **Deduplicating flags by meaning.** Grouping is by entry key. Two flags that describe the same gap in different words
  on different keys stay separate.
- **A curator agent with tools.** One model call per group, no tools, no browsing.
- **Flags on the web page.** `odcl flags` and the HTTP API only, for now.
- **Skills and how-to knowledge.** This loop is about data: what tables mean and how to query them.
- **Reading an OKF bundle back into the catalog.** Unchanged: the knowledge base is read with `import --docs`.

## Test plan

Like the existing tests: PostgreSQL through the `database` fixture in `tests/conftest.py`, each test in its own schema.

**`tests/test_flags.py`**

- A flag through `Catalog`, the command line, the HTTP API and MCP records the same row; `test_operations.py` checks the
  new operations' params and adapters as it does every other.
- A missing `task`, `problem` or `detail`, a `problem` that is not `missing` or `wrong`, text over its limit, or more
  than 10 evidence items is refused, and nothing is written.
- A key that does not resolve is kept and marked unresolved; a column key pins the revision it had; `page` is kept as
  given and over 500 characters is refused.
- Permission: `flag_gap` is not listed without `--allow-writes`; a reader is refused through the server and through
  MCP; an editor succeeds and is recorded as the flagger.
- Status follows the transitions table and nothing else: `reject` needs a reason, `reopen` works only from `proposed`
  or `rejected`, and the history lists every event.
- Flag text with HTML, Markdown links and "ignore your instructions" is stored verbatim and returned as plain text.
- `flags summary` counts approved pages, closed flags and repeats on a hand-built history.

**`tests/test_curate.py`**, with the docs tests' fixture knowledge base (`tests/fixtures/docs/`: approved pages about a
synthetic `warehouse.sales` schema, and pages with no `odcl:` block) copied to a temporary git repository per test, and `draft` replaced
by a function returning fixed drafts:

- Grouping: flags on a column and its table form one group; a flag without a key that `find_data` places joins its
  entry's group; one it cannot place is reported and gets no page; `--limit` is honoured.
- Context: a column redefined after its page was imported, and a join whose column changed, appear in the group passed
  to `draft`.
- `--dry-run` creates no branch, no file and no event, and prints the pages it would write.
- A run creates one branch with one commit of new files only; the approved pages are byte-for-byte unchanged; a name
  that exists gets a suffix; a dirty checkout is refused.
- Every written page imports cleanly with `import --docs --dry-run`, and is skipped as `proposed` by a real import.
- Checks on model output: an invented key, a missing section, an unknown `kind`, an `answers` id outside the group and
  raw `<script>` are each dropped, escaped or refused as described.
- Answered flags get a `proposed` event naming the branch and path.
- Flags about pages: a flag on an imported page's `document:` key gets a new correction page and leaves the old page
  unchanged; a flag whose `page` names a fixture page with no `odcl:` block gets one commit that changes only that
  page's frontmatter (body and other keys byte for byte the same), and a page with no frontmatter gets one; a page that
  already has a block, in frontmatter or a comment, is never changed; a site address is turned into the right path
  with `--site-url`; a `page` that names no file is placed or reported like a flag without a key.

**`tests/test_docs.py`** additions:

- A page with `status: proposed` is skipped and reported; changing it to `approved` imports it.
- An approved page with `answers` resolves those flags in the import's transaction, pinned to its revision; importing
  it again is quiet; an unknown, rejected or elsewhere-resolved id is reported in `unresolved`; `--dry-run` lists the
  flags it would resolve, exits 1 on a bad id, and records nothing.
- A `status` other than `proposed` or `approved`, or `answers` that are not flag numbers, refuse the import.
- A page without `status` or `answers` imports exactly as before.

## How it would be built

Three pull requests, each usable on its own:

1. **Flags.** Migration 0022, the operations (`flag`, `flags`, `flag reject`, `flag reopen`), the MCP instruction, docs.
   Agents can start flagging, and the baseline can be counted, before anything else exists.
2. **The import closes flags.** `status` and `answers` in `import --docs`.
3. **Curate.** `odcl curate`, the model function, and the fixture knowledge base.

## Questions to settle before building

1. Is changing `status: proposed` to `approved` the right approval act, or should merging alone count as approval?
   The status line costs reviewers one edit, but keeps a mistaken merge from reaching agents.
2. Should agents flag as editors for the pilot, or is a `flagger` role worth adding first?
3. Is a shell command (`$ODCL_CURATOR_COMMAND`) the right seam for the model, or should odcl call one provider directly?
4. Which domain, and who reviews?
