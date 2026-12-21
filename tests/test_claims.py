"""Typed claims: what a page says about an entry can be a trap, vocabulary, a statistic or coverage, and traps come first."""
import pytest

from odcl import Catalog, CatalogError, docs

pytest.importorskip("yaml")

REPO = "https://github.com/example-org/knowledge-base"
COMMIT = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
PAGE = "document:example-org/knowledge-base/pay-codes.md"
NOTES = "document:example-org/knowledge-base/notes.md"
SUMMARY, CODES = "table:warehouse.hr.pay_summary", "table:warehouse.hr.pay_codes"
CODE = "column:warehouse.hr.pay_codes.code"

PAY_CODES = """---
title: Pay codes
odcl:
  kind: finding
  describes:
    - key: table:warehouse.hr.pay_summary
      kind: trap
      severity: high
      section: traps
      says: "Sounds like every pay line, but holds only salaried staff"
    - key: table:warehouse.hr.pay_summary
      kind: coverage
      says: "Salaried staff only: 41% of employees"
    - key: column:warehouse.hr.pay_codes.code
      kind: vocab
      says: "REG = regular hours, OT = overtime"
    - key: column:warehouse.hr.pay_codes.code
      kind: trap
      says: "Codes are reused across tenants"
    - key: column:warehouse.hr.pay_codes.code
      kind: stat
      severity: low
      says: "212 distinct codes"
    - key: table:warehouse.hr.pay_codes
      says: "One row per pay code"
---
# Pay codes

## Traps
"""

NOTES_PAGE = """---
odcl:
  describes:
    - key: column:warehouse.hr.pay_codes.code
      says: "Loaded nightly"
    - key: table:warehouse.hr.pay_codes
      kind: trap
      severity: low
      says: "Late on the first of the month"
---
# Notes
"""


@pytest.fixture
def catalog(database):
    with Catalog(database, actor="ana") as c:
        for table, columns in (("warehouse.hr.pay_summary", ["amount"]), ("warehouse.hr.pay_codes", ["code", "label"])):
            c.put("table", {"path": table, "description": f"pay data: {table}", "system": "bigquery"})
            for column in columns:
                c.put("column", {"table": table, "name": column, "description": column})
        yield c


def write(tmp_path, **pages):
    for name, content in pages.items():
        (tmp_path / f"{name.replace('_', '-')}.md").write_text(content)
    return tmp_path


def load(catalog, folder):
    return docs.import_docs(catalog, [str(folder)], repo_url=REPO, commit=COMMIT)


def test_a_page_makes_several_typed_claims_about_one_entry_and_traps_are_listed_first(catalog, tmp_path):
    load(catalog, write(tmp_path, pay_codes=PAY_CODES, notes=NOTES_PAGE))
    rows = catalog.documents(CODE)
    assert [(r["claim"], r["severity"], r["says"], r["through"]) for r in rows] == [
        ("trap", None, "Codes are reused across tenants", CODE),                    # no severity counts as medium, so before the low one
        ("trap", "low", "Late on the first of the month", CODES),                   # a trap of its table reaches the column
        (None, None, "Loaded nightly", CODE),
        ("vocab", None, "REG = regular hours, OT = overtime", CODE),
        ("stat", "low", "212 distinct codes", CODE)]                                # what Pay codes says of the table without a kind is left
                                                                                    # out: the page speaks of the column itself
    described = {d["key"]: d for d in catalog.get(PAGE)["describes"]}
    assert [c["claim"] for c in described[CODE]["claims"]] == ["vocab", "trap", "stat"] and described[CODES]["claims"] == []
    assert described[CODE]["says"] == "REG = regular hours, OT = overtime; Codes are reused across tenants; 212 distinct codes"  # as before kinds
    assert [r["claim"] for r in catalog.documents(SUMMARY)] == ["trap", "coverage"] and catalog.documents(SUMMARY)[0]["section"] == "traps"


def test_a_table_s_documents_say_what_pages_claim_of_its_columns_as_its_traps_do(catalog, tmp_path):
    load(catalog, write(tmp_path, pay_codes=PAY_CODES, notes=NOTES_PAGE))
    rows = catalog.documents(CODES)
    assert [(r["claim"], r["severity"], r["says"], r["through"], r["document"]) for r in rows] == [
        ("trap", None, "Codes are reused across tenants", CODE, PAGE),           # a column's trap reaches its table, naming the column
        ("trap", "low", "Late on the first of the month", CODES, NOTES),
        (None, None, "One row per pay code", CODES, PAGE),                       # the table's own before its columns'
        ("vocab", None, "REG = regular hours, OT = overtime", CODE, PAGE),
        ("stat", "low", "212 distinct codes", CODE, PAGE)]                       # Notes' "Loaded nightly" has no kind: it stays with the column
    assert {(r["through"], r["says"]) for r in rows if r["claim"] == "trap"} == {(t["on"], t["says"]) for t in catalog.get(CODES)["traps"]}
    assert catalog.get(CODES)["documents"] == rows
    assert {r["through"] for r in catalog.documents(SUMMARY)} == {SUMMARY}  # no page describes its columns


def test_the_command_line_and_the_web_route_name_the_column_a_table_s_claim_is_of(database, catalog, tmp_path, capsys, serve):
    import json
    import urllib.request
    from urllib.parse import quote

    from odcl.cli import main
    load(catalog, write(tmp_path, pay_codes=PAY_CODES))
    assert main(["--database-url", database, "docs", "warehouse.hr.pay_codes"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"{PAGE}  trap (medium): Codes are reused across tenants  (about {CODE})"
    with urllib.request.urlopen(f"{serve()}/v1/entries/{quote(CODES, safe='')}/documents") as response:
        assert json.loads(response.read()) == catalog.documents(CODES)


def test_an_entry_and_a_search_result_say_their_traps_first(catalog, tmp_path):
    load(catalog, write(tmp_path, pay_codes=PAY_CODES, notes=NOTES_PAGE))
    summary = catalog.get(SUMMARY)
    assert list(summary)[:4] == ["key", "kind", "title", "traps"]
    assert summary["traps"] == [{"on": SUMMARY, "severity": "high", "says": "Sounds like every pay line, but holds only salaried staff", "document": PAGE,
                                 "title": "Pay codes", "section": "traps", "changed_since": False}]
    # a table says its columns' traps too, and a column its table's: either is what a query of it meets
    assert [(t["on"], t["severity"]) for t in catalog.get(CODES)["traps"]] == [(CODE, None), (CODES, "low")]
    assert [(t["on"], t["severity"]) for t in catalog.get(CODE)["traps"]] == [(CODE, None), (CODES, "low")]
    assert catalog.get("column:warehouse.hr.pay_codes.label")["traps"][0]["on"] == CODES
    assert catalog.get("column:warehouse.hr.pay_summary.amount")["traps"][0]["severity"] == "high"

    found = {r["key"]: r for r in catalog.find("pay", kind="table")}
    assert list(found[SUMMARY])[0] == "traps" and found[SUMMARY]["traps"] == summary["traps"]
    assert "traps" not in catalog.find("pay", kind="document")[0]
    catalog.put("table", {"path": "warehouse.hr.other", "description": "pay data with no traps"})
    assert "traps" not in {r["key"]: r for r in catalog.find("pay", kind="table")}["table:warehouse.hr.other"]


def test_a_trap_taken_off_the_page_is_gone_and_one_on_a_redefined_entry_says_so(catalog, tmp_path):
    folder = write(tmp_path, pay_codes=PAY_CODES)
    load(catalog, folder)
    assert load(catalog, folder)["documents"]["unchanged"] == 1
    catalog.put("table", {"path": "warehouse.hr.pay_summary", "description": "pay data: now with hourly staff", "system": "bigquery"})
    assert catalog.get(SUMMARY)["traps"][0]["changed_since"] is True
    (folder / "pay-codes.md").write_text(PAY_CODES.replace("      kind: trap\n      severity: high\n", ""))
    assert load(catalog, folder)["documents"]["changed"] == 1
    assert catalog.get(SUMMARY)["traps"] == [] and [r["claim"] for r in catalog.documents(SUMMARY)] == [None, "coverage"]


def test_a_page_without_a_kind_is_stored_as_it_was_before_kinds(catalog, tmp_path):
    load(catalog, write(tmp_path, notes=NOTES_PAGE.replace("      kind: trap\n      severity: low\n", "")))
    links = catalog._head(NOTES)["body"]["links"]
    assert all("claims" not in link for link in links)
    assert catalog.db.execute("SELECT count(*) AS n FROM revision_links WHERE claims IS NOT NULL").fetchone()["n"] == 0


@pytest.mark.parametrize("change, code", [(("kind: vocab", "kind: gotcha"), "kind"), (("severity: low", "severity: urgent"), "severity"),
                                          (('kind: stat\n      severity: low\n      says: "212 distinct codes"', "kind: stat"), "says"),
                                          (('says: "One row per pay code"', 'severity: high\n      says: "One row per pay code"'), "severity")])
def test_a_claim_that_is_not_one_is_refused_and_nothing_is_imported(catalog, tmp_path, change, code):
    with pytest.raises(CatalogError) as refused:
        load(catalog, write(tmp_path, pay_codes=PAY_CODES.replace(*change)))
    assert refused.value.code == code and catalog.find(kind="document") == []


def test_the_command_line_and_the_mcp_tools_put_traps_first(database, catalog, tmp_path, capsys):
    pytest.importorskip("mcp")
    from odcl.cli import main
    from odcl.mcp import INSTRUCTIONS, Tools
    load(catalog, write(tmp_path, pay_codes=PAY_CODES))
    db = ["--database-url", database]
    assert main([*db, "find", "pay", "summary"]) == 0
    assert capsys.readouterr().out.splitlines()[:2] == [
        SUMMARY,
        "    ! trap (high): Sounds like every pay line, but holds only salaried staff  [example-org/knowledge-base/pay-codes.md#traps]"]
    assert main([*db, "docs", "warehouse.hr.pay_codes.code"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"{PAGE}  trap (medium): Codes are reused across tenants"
    tools = Tools(catalog)
    assert tools.call("find_data", {"query": "pay summary", "kind": "table"})["results"][0]["traps"][0]["severity"] == "high"
    assert tools.call("documents_for", {"key": CODE})["documents"][0]["claim"] == "trap"
    assert tools.call("documents_for", {"key": "warehouse.hr.pay_codes"})["documents"][0]["through"] == CODE  # the table's include its columns'
    assert list(tools.call("get_entry", {"key": SUMMARY}))[3] == "traps" and "traps" in INSTRUCTIONS
