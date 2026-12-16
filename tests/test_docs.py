"""Documents: Markdown pages that describe catalog entries, linked to them and versioned like every other entry."""
import shutil
from pathlib import Path

import pytest

from odcl import Catalog, docs

pytest.importorskip("yaml")

FIXTURE = Path(__file__).parent / "fixtures" / "docs"
REPO = "https://github.com/example-org/knowledge-base"
COMMIT = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
PAGE = "document:example-org/knowledge-base/docs/reference/order-status.md"
GLOSSARY = "document:example-org/knowledge-base/docs/glossary/amount.md"
STATUS = "column:warehouse.sales.orders.status_code"


@pytest.fixture
def kb(tmp_path):
    root = tmp_path / "knowledge-base"
    shutil.copytree(FIXTURE, root)
    return root


@pytest.fixture
def catalog(database):
    with Catalog(database, actor="ana") as c:
        for table, columns in (("warehouse.sales.orders", ["status_code", "amount"]), ("warehouse.ref.status_lookup", ["code"]),
                               *[(f"{region}-prod.sales.orders", ["amount", "amount_usd"]) for region in ("eu", "us", "ap")]):
            c.put("table", {"path": table, "description": f"{table} as loaded", "system": "bigquery"})
            for column in columns:
                c.put("column", {"table": table, "name": column, "description": column.replace("_", " ")})
        yield c


def load(catalog, kb, *paths, **options):
    return docs.import_docs(catalog, [str(p) for p in paths] or [str(kb)], repo_url=REPO, commit=COMMIT, **options)


def test_a_page_describes_entries_by_key_with_a_section_and_what_it_says(catalog, kb):
    result = load(catalog, kb)
    assert result["documents"] == {"added": 2, "changed": 0, "unchanged": 0, "retired": 0} and result["skipped"] == 2
    page = catalog.get(PAGE)
    assert page["kind"] == "document" and page["title"] == "Order status codes" and page["owner"] == "Data Team" and page["doc_kind"] == "reference"
    assert page["commit"] == COMMIT and page["url"] == f"{REPO}/blob/{COMMIT}/docs/reference/order-status.md"
    assert [h["anchor"] for h in page["headings"]] == ["order-status-codes", "status-codes", "refund-handling"]  # a # inside code is not a heading
    described = {d["key"]: d for d in page["describes"]}
    assert described[STATUS]["section"] == "status-codes" and described[STATUS]["says"] == "Closed = status_code IN ('C', 'X')"
    assert set(described) == {STATUS, "table:warehouse.ref.status_lookup", "table:warehouse.sales.orders"}

    [documented] = catalog.get(STATUS)["documents"]
    assert documented | {} == {"document": PAGE, "title": "Order status codes", "doc_kind": "reference", "section": "status-codes",
                               "says": "Closed = status_code IN ('C', 'X')", "claim": None, "severity": None, "through": STATUS,
                               "changed_since": False}
    # a column also shows the documents that describe its table
    through_table = [d for d in catalog.get("column:warehouse.sales.orders.amount")["documents"] if d["document"] == PAGE]
    assert through_table[0]["through"] == "table:warehouse.sales.orders"


def test_a_key_the_catalog_lacks_or_a_section_the_page_lacks_is_reported_not_refused(catalog, kb):
    result = load(catalog, kb)
    assert result["unresolved"][PAGE] == ["column:warehouse.sales.orders.legacy_flag", "section shipping-windows of table:warehouse.sales.orders"]
    assert catalog.get(PAGE)["unresolved"] == result["unresolved"][PAGE]


def test_a_pattern_links_every_copy_of_a_column_and_a_later_import_picks_up_new_ones(catalog, kb):
    load(catalog, kb)
    linked = sorted(d["key"] for d in catalog.get(GLOSSARY)["describes"])
    assert linked == [f"column:{r}-prod.sales.orders.{c}" for r in ("ap", "eu", "us") for c in ("amount", "amount_usd")]
    assert catalog.get(GLOSSARY)["patterns"] == ["column:*-prod.sales.orders.amount*"]
    catalog.put("table", {"path": "sa-prod.sales.orders", "description": "South America", "system": "bigquery"})
    catalog.put("column", {"table": "sa-prod.sales.orders", "name": "amount"})
    assert load(catalog, kb)["documents"]["changed"] == 1
    assert "column:sa-prod.sales.orders.amount" in {d["key"] for d in catalog.get(GLOSSARY)["describes"]}


def test_importing_again_changes_nothing_and_an_edit_is_one_new_revision(catalog, kb):
    load(catalog, kb)
    assert load(catalog, kb)["documents"] == {"added": 0, "changed": 0, "unchanged": 2, "retired": 0}
    page = kb / "docs" / "reference" / "order-status.md"
    page.write_text(page.read_text().replace("one code per order", "one code per order line"))
    assert load(catalog, kb)["documents"] == {"added": 0, "changed": 1, "unchanged": 1, "retired": 0}
    assert len(catalog.get(PAGE)["history"]) == 2


def test_a_page_removed_is_retired_and_its_links_stay_as_history(catalog, kb):
    load(catalog, kb)
    (kb / "docs" / "reference" / "order-status.md").unlink()
    assert load(catalog, kb)["documents"]["retired"] == 1
    page = catalog.get(PAGE)
    assert page["retired"] is True and page["describes"] == [] and len(page["history"]) == 2
    assert catalog.get(STATUS)["documents"] == []  # not current any more
    assert load(catalog, kb)["documents"]["retired"] == 0  # retired once
    # a live page keeps "retired": false, and the one SQL reading of retired reads the value, not whether the key is there
    from odcl.history import retired_sql
    rows = catalog.db.execute(f"""SELECT e.key, {retired_sql()} AS retired FROM entries e JOIN revisions r ON r.id = e.head_revision
                                  WHERE e.kind = 'document' ORDER BY e.key""").fetchall()
    assert {r["key"]: r["retired"] for r in rows} == {PAGE: True, **{r["key"]: False for r in rows if r["key"] != PAGE}} and len(rows) == 2
    assert all("retired" in catalog.history.entry(r["key"])["body"] for r in rows)
    # importing one file does not retire the pages it was not asked about
    assert load(catalog, kb, kb / "docs" / "glossary" / "amount.md")["documents"]["retired"] == 0


def test_a_column_redefined_after_the_page_described_it_is_reported(catalog, kb):
    load(catalog, kb)
    catalog.put("column", {"table": "warehouse.sales.orders", "name": "status_code", "description": "Now one of O, C, X, R"})
    assert catalog.get(STATUS)["documents"][0]["changed_since"] is True
    assert {d["key"]: d["changed_since"] for d in catalog.get(PAGE)["describes"]}[STATUS] is True
    assert {"document": PAGE, "key": STATUS} in catalog.overview()["changed_since_described"]
    assert load(catalog, kb)["documents"]["unchanged"] == 2  # importing the same page again does not mean someone re-read it


def test_search_finds_a_page_by_a_word_in_its_body_or_headings(catalog, kb):
    load(catalog, kb)
    assert [r["key"] for r in catalog.find("refund reopens")] == [PAGE]
    assert PAGE in [r["key"] for r in catalog.find("order status", kind="document")]


def test_a_page_found_says_which_section_holds_the_words_with_an_excerpt(catalog, kb):
    load(catalog, kb)
    match = catalog.find("refund reopens")[0]["match"]
    assert (match["section"], match["heading"]) == ("refund-handling", "Refund handling")
    assert match["excerpt"].startswith("**refund** **reopens** an order")
    cancelled = next(r for r in catalog.find("cancellations") if r["key"] == PAGE)["match"]  # by its stem, in a table under its heading
    assert cancelled["section"] == "status-codes" and "**Cancelled**" in cancelled["excerpt"]
    assert "match" not in catalog.find("status code", kind="column")[0]  # only a document says where in it


def test_git_supplies_the_commit_and_web_address(catalog, kb):
    import subprocess
    git = lambda *a: subprocess.run(["git", "-C", str(kb), *a], check=True, capture_output=True, text=True)  # noqa: E731
    git("init", "-q")
    git("remote", "add", "origin", "git@github.com:example-org/knowledge-base.git")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "pages")
    head = git("rev-parse", "HEAD").stdout.strip()
    docs.import_docs(catalog, [str(kb / "docs")])
    page = catalog.get(PAGE)
    assert page["commit"] == head and page["url"] == f"{REPO}/blob/{head}/docs/reference/order-status.md"


def test_the_command_line_imports_and_lists_the_documents_of_an_entry(database, kb, capsys):
    from odcl.cli import main
    with Catalog(database) as c:
        c.put("table", {"path": "warehouse.sales.orders", "description": "Orders"})
        c.put("column", {"table": "warehouse.sales.orders", "name": "status_code"})
    db = ["--database-url", database]
    assert main([*db, "import", "--docs", str(kb), "--repo-url", REPO, "--commit", COMMIT]) == 0
    out = capsys.readouterr().out
    assert "2 documents: 2 added, 0 changed, 0 unchanged, 0 retired; 2 files without an odcl block skipped" in out
    assert "names 2 entries the catalog does not have" in out
    assert main([*db, "docs", "warehouse.sales.orders.status_code"]) == 0
    assert f"{PAGE}  #status-codes  Closed = status_code IN ('C', 'X')" in capsys.readouterr().out


def test_the_web_route_and_the_mcp_tool_answer_what_the_python_read_answers(database, catalog, kb):
    pytest.importorskip("mcp")
    import json
    import threading
    import urllib.request
    from urllib.parse import quote

    from odcl.mcp import Tools
    from odcl.server import make_server
    load(catalog, kb)
    expected = catalog.documents(STATUS)
    assert Tools(catalog).call("documents_for", {"key": STATUS}) == {"documents": expected}
    assert PAGE in [r["key"] for r in Tools(catalog).call("find_data", {"query": "refund reopens"})["results"]]
    server = make_server(database, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}/v1/entries"
        with urllib.request.urlopen(f"{base}/{quote(STATUS, safe='')}/documents") as response:
            assert json.loads(response.read()) == expected
        with urllib.request.urlopen(f"{base}/{quote(PAGE, safe='')}") as response:
            assert json.loads(response.read()) == json.loads(json.dumps(catalog.get(PAGE), default=str))
    finally:
        server.shutdown()
        server.server_close()


def test_a_page_whose_frontmatter_a_linter_owns_puts_the_odcl_block_in_an_html_comment(catalog, tmp_path):
    page = tmp_path / "kb" / "finding.md"
    page.parent.mkdir()
    page.write_text("---\ntitle: Refunds are booked late\nowner: Finance\n---\n# Refunds are booked late\n\n"
                    "Refunds land a day after the order closes.\n\n<!-- odcl\nkind: finding\ndescribes:\n"
                    "  - key: column:warehouse.sales.orders.amount\n    says: refunds lag by a day\n-->\n\n## Why\n\nBatch timing.\n")
    assert docs.import_docs(catalog, [str(page.parent)], repo_url=REPO, commit=COMMIT)["documents"]["added"] == 1
    found = catalog.get("document:example-org/knowledge-base/finding.md")
    assert found["doc_kind"] == "finding" and found["owner"] == "Finance" and found["title"] == "Refunds are booked late"
    assert [(d["key"], d["says"]) for d in found["describes"]] == [("column:warehouse.sales.orders.amount", "refunds lag by a day")]
    assert "odcl" not in found["text"] and "Batch timing." in found["text"]  # the comment is not part of the page's text
    page.write_text("# No frontmatter at all\n\n<!-- odcl:\ndescribes:\n  - key: table:warehouse.sales.orders\n-->\n")
    docs.import_docs(catalog, [str(page)], repo_url=REPO, commit=COMMIT)
    assert [d["key"] for d in catalog.get("document:example-org/knowledge-base/finding.md")["describes"]] == ["table:warehouse.sales.orders"]


def test_an_odcl_comment_shown_as_an_example_in_a_code_block_is_not_the_page_s_block():
    body = "# How to tag a page\n\n```markdown\n<!-- odcl\nkind: finding\n-->\n```\n\nThat is all.\n"
    block, kept = docs.odcl_block(None, body)
    assert block is None and kept == body
    block, kept = docs.odcl_block(None, body + "\n<!-- odcl\nkind: guide\n-->\n")
    assert block == {"kind": "guide"} and "kind: finding" in kept


def test_a_dry_run_says_what_an_import_would_do_and_keeps_none_of_it(database, catalog, kb, capsys):
    from odcl.cli import main
    planned = load(catalog, kb, dry_run=True)
    assert planned["dry_run"] and planned["documents"] == {"added": 2, "changed": 0, "unchanged": 0, "retired": 0}
    assert planned["pages"] == {"added": [GLOSSARY, PAGE], "changed": [], "retired": []} and PAGE in planned["unresolved"]
    assert catalog.find(kind="document") == []                                   # nothing was written
    assert {k: v for k, v in load(catalog, kb).items() if k != "dry_run"} == {k: v for k, v in planned.items() if k != "dry_run"}  # and an import does just that
    page = kb / "docs" / "reference" / "order-status.md"
    page.write_text(page.read_text().replace("Cancelled, which", "Cancelled or voided, which"))
    (kb / "docs" / "glossary" / "amount.md").unlink()
    planned = load(catalog, kb, dry_run=True)
    assert planned["pages"] == {"added": [], "changed": [PAGE], "retired": [GLOSSARY]}
    assert len(catalog.get(PAGE)["history"]) == 1 and not catalog.get(GLOSSARY)["retired"]

    db = ["--database-url", database, "--as", "ana"]
    assert main([*db, "import", "--docs", str(kb), "--repo-url", REPO, "--commit", COMMIT, "--dry-run"]) == 1  # a page names what the catalog lacks
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("(dry run) 1 documents: 0 added, 1 changed, 0 unchanged, 1 retired")
    assert out[1:3] == [f"  would change  {PAGE}", f"  would retire  {GLOSSARY}"] and "the catalog does not have" in out[3]
    page.write_text(page.read_text().replace("    - key: column:warehouse.sales.orders.legacy_flag\n", "").replace("      section: shipping-windows\n", ""))
    assert main([*db, "import", "--docs", str(kb), "--repo-url", REPO, "--commit", COMMIT, "--dry-run"]) == 0     # everything resolves
    assert main([*db, "import", "--dbt", "target", "--dry-run"]) == 1 and "go with --docs" in capsys.readouterr().err


def git(where, *argv):
    import subprocess
    done = subprocess.run(["git", "-C", str(where), "-c", "user.name=Ana", "-c", "user.email=ana@example.com", "-c", "commit.gpgsign=false", *argv],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def checkout(kb, tmp_path, monkeypatch):
    """A clone of a repository that holds the knowledge base, with main as its default branch, and a second clone to push from."""
    import os
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)  # not this machine's settings, such as a hooks folder shared by every repository
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin, clone, other = tmp_path / "origin.git", tmp_path / "clone", tmp_path / "other"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(kb, "init", "-q", "-b", "main")
    git(kb, "add", ".")
    git(kb, "commit", "-q", "-m", "pages")
    git(kb, "push", "-q", str(origin), "main")
    for path in (clone, other):
        git(tmp_path, "clone", "-q", str(origin), str(path))
    return clone, other


def test_an_import_says_which_pages_it_read_with_uncommitted_changes(catalog, checkout):
    clone, _ = checkout
    assert docs.import_docs(catalog, [str(clone / "docs")])["uncommitted"] == []
    page = clone / "docs" / "reference" / "order-status.md"
    page.write_text(page.read_text() + "\nA note not committed yet.\n")
    again = docs.import_docs(catalog, [str(clone / "docs")], dry_run=True)
    assert len(again["uncommitted"]) == 1 and again["uncommitted"] == again["pages"]["changed"]


def test_the_hook_imports_after_a_pull_on_the_default_branch_when_nothing_is_uncommitted(database, catalog, checkout, capsys, monkeypatch):
    import os
    import sys
    import time

    from odcl.cli import main
    clone, other = checkout
    assert main(["import", "--docs", str(clone / "docs"), "--install-hook"]) == 0  # no database is needed to write a hook
    assert "after each pull on main" in capsys.readouterr().out
    hook = docs.install_hook([str(clone / "docs")], command=[sys.executable, "-m", "odcl.cli"])
    assert hook["installed"] and hook["branch"] == "main" and hook["paths"] == ["docs"] and hook["runs"].endswith("import --docs docs")
    assert os.access(hook["hook"], os.X_OK) and os.access(hook["script"], os.X_OK) and database not in open(hook["script"]).read()
    monkeypatch.setenv("ODCL_DATABASE_URL", database)
    monkeypatch.setenv("ODCL_USER", "hook")
    log = clone / ".git" / "odcl-docs-import.log"

    def pull(change):
        page = other / "docs" / "reference" / "order-status.md"
        page.write_text(page.read_text() + f"\n{change}\n")
        git(other, "commit", "-q", "-am", change)
        git(other, "push", "-q", "origin", "main")
        before = log.read_text().count("\n") if log.exists() else 0
        git(clone, "pull", "-q", "--no-rebase")
        return before

    def wait(before, word):
        for _ in range(150):
            lines = log.read_text().splitlines()[before:] if log.exists() else []
            if any(word in line for line in lines):
                return lines
            time.sleep(0.2)
        raise AssertionError(log.read_text() if log.exists() else "the hook wrote no log")

    wait(pull("First change."), " done")
    page = catalog.get("document:" + [k for k in (r["key"].removeprefix("document:") for r in catalog.find(kind="document")) if k.endswith("order-status.md")][0])
    assert "First change." in page["text"] and page["commit"] == git(clone, "rev-parse", "HEAD") and page["registered_by"] == "hook"

    draft = clone / "docs" / "reference" / "draft.md"
    draft.write_text("---\nodcl:\n  kind: finding\n---\n# A draft\n")                         # an uncommitted page: the hook stands back
    assert "skipped: uncommitted changes under docs" in wait(pull("Second change."), "skipped")[-1]
    draft.unlink()
    git(clone, "switch", "-q", "-c", "feature")                                                   # not the default branch: nothing, not even a log line
    git(clone, "merge", "-q", "--no-ff", "-m", "merge", "origin/main")
    before = log.read_text()
    git(other, "commit", "-q", "--allow-empty", "-m", "empty")
    git(other, "push", "-q", "origin", "main")
    git(clone, "pull", "-q", "--no-rebase", "origin", "main")
    time.sleep(1)
    assert log.read_text() == before and "Second change." not in catalog.get(page["key"])["text"]


def test_a_hook_someone_else_wrote_is_left_alone_and_the_line_to_add_is_said(checkout, capsys):
    from odcl.cli import main
    clone, _ = checkout
    theirs = clone / ".git" / "hooks" / "post-merge"
    theirs.write_text("#!/bin/sh\nnpm install\n")
    assert main(["import", "--docs", str(clone / "docs"), "--install-hook", "--branch", "trunk"]) == 0
    out = capsys.readouterr().out
    line = 'odcl_docs="$(git rev-parse --git-common-dir)/hooks/odcl-docs-import"; [ -x "$odcl_docs" ] && "$odcl_docs"'
    assert "is a hook odcl did not write" in out and line in out
    assert theirs.read_text() == "#!/bin/sh\nnpm install\n" and "= trunk ]" in (theirs.parent / "odcl-docs-import").read_text()
    theirs.write_text(theirs.read_text() + line + "\n")
    assert docs.install_hook([str(clone / "docs")])["installed"]                                   # once the line is there, it is installed
    assert main(["import", "--docs", str(clone / "docs"), "--install-hook", "--dry-run"]) == 1 and "imports nothing" in capsys.readouterr().err
    assert main(["import", "--docs", str(clone / "docs"), "--branch", "main"]) == 1 and "--install-hook" in capsys.readouterr().err


def test_a_hooks_folder_shared_between_repositories_is_never_written_to(checkout, tmp_path, capsys):
    from odcl.cli import main
    clone, _ = checkout
    shared = tmp_path / "shared-hooks"
    shared.mkdir()
    git(clone, "config", "core.hooksPath", str(shared))
    assert main(["import", "--docs", str(clone / "docs"), "--install-hook"]) == 0
    out = capsys.readouterr().out
    assert list(shared.iterdir()) == [] and (clone / ".git" / "hooks" / "post-merge").exists() and (clone / ".git" / "hooks" / "odcl-docs-import").exists()
    assert f"git runs hooks from {shared.resolve().as_posix()} here" in out.replace(shared.as_posix(), shared.resolve().as_posix()) and "has this line:" in out


# ---- a page answers flags: proposed pages wait, approved ones resolve them -----------------------------------------
FINDING = "document:example-org/knowledge-base/findings/cancelled-orders.md"
CANCELLED = """---
title: Cancelled orders are closed but never billed
odcl:
  kind: finding
  status: {status}
  answers: {answers}
  describes:
    - key: column:warehouse.sales.orders.status_code
      kind: trap
      severity: high
      says: "Status X counts as closed, but is never billed: leave it out of revenue"
---
# Cancelled orders are closed but never billed
"""


def finding(tmp_path, status="approved", answers="[1, 2]"):
    folder = tmp_path / "kb"
    (folder / "findings").mkdir(parents=True, exist_ok=True)
    (folder / "findings" / "cancelled-orders.md").write_text(CANCELLED.format(status=status, answers=answers))
    return folder


def two_flags(catalog):
    from odcl import flags
    return [flags.flag(catalog, task="Revenue for the west region", problem="wrong", detail="Cancelled orders counted as closed", key=STATUS)["id"]
            for _ in range(2)]


def statuses(catalog):
    from odcl import flags
    return {f["id"]: f["status"] for f in flags.flags(catalog)}


def test_a_proposed_page_is_left_out_until_a_person_approves_it(catalog, tmp_path):
    two_flags(catalog)
    folder = finding(tmp_path, status="proposed")
    result = docs.import_docs(catalog, [str(folder)], repo_url=REPO, commit=COMMIT)
    assert result["proposed"] == [FINDING] and result["documents"]["added"] == 0 and result["flags_resolved"] == {}
    assert catalog.history.entry(FINDING) is None and catalog.get(STATUS)["traps"] == []     # no agent reads unreviewed text
    assert set(statuses(catalog).values()) == {"open"}
    result = docs.import_docs(catalog, [str(finding(tmp_path, status="approved"))], repo_url=REPO, commit=COMMIT)
    assert result["documents"]["added"] == 1 and result["proposed"] == [] and result["flags_resolved"] == {FINDING: [1, 2]}
    assert catalog.get(STATUS)["traps"][0]["says"].startswith("Status X counts as closed")


def test_an_approved_page_resolves_the_flags_it_answers_pinned_to_its_revision(catalog, tmp_path):
    from odcl import flags
    two_flags(catalog)
    catalog.db.execute("INSERT INTO flag_events (flag_id, status, document_key, branch, recorded_by) VALUES (2, 'proposed', %s, 'odcl-curate/x', 'curate')",
                       (FINDING,))
    folder = finding(tmp_path)
    result = docs.import_docs(catalog, [str(folder)], repo_url=REPO, commit=COMMIT)
    assert result["flags_resolved"] == {FINDING: [1, 2]} and result["unresolved"] == {}
    revision = catalog.history.head(FINDING)
    for f in flags.flags(catalog):
        assert f["status"] == "resolved" and f["events"][-1] | {"at": ""} == {
            "status": "resolved", "document": FINDING, "document_revision": revision, "by": "ana", "at": ""}
    again = docs.import_docs(catalog, [str(folder)], repo_url=REPO, commit=COMMIT)                 # importing it again is quiet
    assert again["flags_resolved"] == {} and again["unresolved"] == {} and [len(f["events"]) for f in flags.flags(catalog)] == [2, 1]
    assert flags.summary(catalog)["pages"] == {"proposed": 1, "approved": 1, "median_days_to_approval": 0.0}


def test_a_page_without_status_resolves_too_and_an_unknown_or_closed_flag_is_reported(catalog, tmp_path):
    from odcl import flags
    two_flags(catalog)
    flags.reject(catalog, 2, "Intended")
    other = "document:example-org/knowledge-base/findings/other.md"
    catalog.db.execute("INSERT INTO flag_events (flag_id, status, document_key, recorded_by) VALUES (1, 'resolved', %s, 'ana')", (other,))
    third = flags.flag(catalog, task="t", problem="missing", detail="d")["id"]
    page = CANCELLED.format(status="approved", answers=f"[1, 2, {third}, 99]").replace("  status: approved\n", "")
    folder = finding(tmp_path)
    (folder / "findings" / "cancelled-orders.md").write_text(page)
    result = docs.import_docs(catalog, [str(folder)], repo_url=REPO, commit=COMMIT)
    assert result["flags_resolved"] == {FINDING: [third]}
    assert result["unresolved"] == {FINDING: [f"flag 1: already resolved by {other}", "flag 2: rejected, so a page cannot resolve it; reopen it first",
                                              "flag 99: no such flag"]}


@pytest.mark.parametrize("status, answers", [("aproved", "[1]"), ("approved", "[one]"), ("approved", "[0]"), ("approved", "true")])
def test_a_status_or_answers_that_is_not_one_refuses_the_import(catalog, tmp_path, status, answers):
    from odcl import CatalogError
    two_flags(catalog)
    with pytest.raises(CatalogError) as refused:
        docs.import_docs(catalog, [str(finding(tmp_path, status=status, answers=answers))], repo_url=REPO, commit=COMMIT)
    assert refused.value.code == "docs" and catalog.history.entry(FINDING) is None and set(statuses(catalog).values()) == {"open"}


def test_a_dry_run_says_which_flags_would_resolve_and_resolves_none(database, catalog, tmp_path, capsys):
    from odcl.cli import main
    two_flags(catalog)
    folder = finding(tmp_path, answers="[1, 2, 99]")
    db = ["--database-url", database, "--as", "ana", "import", "--docs", str(folder), "--repo-url", REPO, "--commit", COMMIT]
    assert main([*db, "--dry-run"]) == 1                                                            # flag 99 is not one: a pull request fails
    out = capsys.readouterr().out
    assert f"  {FINDING}  would resolve flags 1, 2" in out and f"  {FINDING}  flag 99: no such flag" in out
    assert set(statuses(catalog).values()) == {"open"}
    (folder / "findings" / "cancelled-orders.md").write_text(CANCELLED.format(status="proposed", answers="[1, 2]"))
    assert main([*db, "--dry-run"]) == 0 and f"  {FINDING}  is proposed, not yet approved: left out" in capsys.readouterr().out
    (folder / "findings" / "cancelled-orders.md").write_text(CANCELLED.format(status="approved", answers="[1, 2]"))
    assert main(db) == 0 and f"  {FINDING}  resolves flags 1, 2" in capsys.readouterr().out
    assert set(statuses(catalog).values()) == {"resolved"}
