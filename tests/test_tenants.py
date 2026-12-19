"""One definition, many tenants: copies inherit from their definition, a claim can be of one tenant, reads answer the
definition first, and a definition rolls up what differs between its tenants."""
import json
import urllib.request

import pytest

from odcl import Catalog, CatalogError, docs, joins, quality, tenants
from odcl.cli import main
from odcl.mcp import Tools

pytest.importorskip("yaml")

REPO = "https://github.com/example-org/knowledge-base"
COMMIT = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
PAGE = "document:example-org/knowledge-base/pay-lines.md"
LINES, CODES = "table:core.hr.pay_lines", "table:core.hr.pay_codes"
ACME, GLOBEX = "table:t-acme.hr.pay_lines", "table:t-globex.hr.pay_lines"
CODE, AMOUNT = "column:core.hr.pay_lines.pay_code", "column:core.hr.pay_lines.amount"
EVERYWHERE = "One row per pay line, not per payslip"
TEST_CODES = "Codes below 100 are test codes"

PAY_LINES = """---
title: Pay lines
odcl:
  kind: finding
  describes:
    - key: table:core.hr.pay_lines
      kind: trap
      severity: high
      says: "One row per pay line, not per payslip"
    - key: table:core.hr.pay_lines
      kind: stat
      tenant: acme
      measure: match rate
      value: 99%
      says: "Rebuild matches the paid total in 99% of day-codes"
    - key: table:core.hr.pay_lines
      kind: stat
      tenant: Globex
      measure: match rate
      value: 83%
      says: "Rebuild matches the paid total in 83% of day-codes"
    - key: table:core.hr.pay_lines
      kind: stat
      tenant: initech
      measure: match rate
      value: 93%
      says: "Rebuild matches the paid total in 93% of day-codes"
    - key: column:core.hr.pay_lines.pay_code
      kind: trap
      tenant: acme
      says: "Codes below 100 are test codes"
    - key: column:core.hr.pay_lines.pay_code
      kind: trap
      tenant: globex
      severity: low
      says: "Codes below 100 are test codes"
    - key: column:core.hr.pay_lines.pay_code
      kind: vocab
      says: "REG = regular hours"
    - key: column:t-acme.hr.pay_lines.amount
      kind: stat
      says: "4% of amounts are negative"
    - key: column:core.hr.pay_lines.amount
      kind: stat
      tenant: globex
      says: "9% of amounts are negative"
    - key: table:core.hr.pay_codes
      says: "One row per pay code and tenant"
  joins:
    - on: core.hr.pay_lines.pay_code = core.hr.pay_codes.code
      match_rate: 0.974
      tenant: acme
      measured: 2026-11-02
    - on: core.hr.pay_lines.pay_code = core.hr.pay_codes.code
      works: false
      match_rate: 0.65
      tenant: globex
      measured: 2026-11-03
    - on:
        - core.hr.pay_lines.tenant_id = core.hr.pay_codes.tenant_id
        - core.hr.pay_lines.pay_code = core.hr.pay_codes.code
      match_rate: 1.0
      measured: 2026-11-01
---
# Pay lines
"""

COLUMNS = ["tenant_id", "pay_code", "amount", "pay_code_name"]
LISTING = [{"table": "t-acme.hr.pay_lines", "rows": 1200, "first": "2023-01-02", "last": "2026-12-08", "columns": ["tenant_id", "pay_code", "amount", "legacy_code"]},
           {"table": "t-globex.hr.pay_lines", "rows": 300, "first": "2024-06-01", "last": "2026-12-07", "columns": COLUMNS},
           {"table": "t-initech.hr.pay_lines", "rows": 50, "first": "2025-02-01", "last": "2026-12-01", "columns": ["tenant_id", "pay_code", "amount"]},
           {"table": "t-umbrella.hr.pay_lines"},
           {"table": "elsewhere.hr.pay_lines", "rows": 1}]


@pytest.fixture
def catalog(database):
    """A definition of pay lines and of pay codes, two registered copies of the first (acme's lacks a column and adds
    one) and one of the second."""
    with Catalog(database, actor="ana") as c:
        for table, columns in (("core.hr.pay_lines", COLUMNS), ("core.hr.pay_codes", ["tenant_id", "code"]),
                               ("t-acme.hr.pay_lines", ["tenant_id", "pay_code", "amount", "legacy_code"]), ("t-globex.hr.pay_lines", COLUMNS),
                               ("t-acme.hr.pay_codes", ["tenant_id", "code"])):
            c.put("table", {"path": table, "description": f"pay data as loaded: {table}", "system": "bigquery"})
            for column in columns:
                c.put("column", {"table": table, "name": column, "description": column})
        c.set_instances("core.hr.pay_lines", ["t-{tenant}.hr.pay_lines"])
        c.set_instances("core.hr.pay_codes", ["t-{tenant}.hr.pay_codes"])
        yield c


@pytest.fixture
def described(catalog, tmp_path):
    (tmp_path / "pay-lines.md").write_text(PAY_LINES)
    docs.import_docs(catalog, [str(tmp_path)], repo_url=REPO, commit=COMMIT)
    return catalog


def test_a_pattern_names_the_part_of_a_path_that_is_the_tenant(catalog, database, capsys):
    shown = catalog.get(LINES)
    assert [(t["key"], t["tenant"]) for t in shown["copies"]] == [(ACME, "acme"), (GLOBEX, "globex")]
    copy = catalog.get(ACME)
    assert copy["tenant"] == "acme" and [(d["key"], d["tenant"]) for d in copy["copy_of"]] == [(LINES, "acme")]
    assert [d["key"] for d in catalog.get("t-acme.hr.pay_lines.amount")["copy_of"]] == [AMOUNT]  # a copy's column is a copy of the definition's
    catalog.put("table", {"path": "t-initech.hr.pay_lines"})  # registered later: linked then, with its tenant
    assert [t.get("tenant") for t in catalog.get(LINES)["copies"]] == ["acme", "globex", "initech"]
    assert tenants.match("t-a.b.hr.pay_lines", ["t-{tenant}.hr.pay_lines"]) == (False, None)  # a tenant is within one level of the path
    assert tenants.match("eu.t-acme.hr.pay_lines", ["*.t-{tenant}.hr.pay_[lc]*", "eu.*"]) == (True, "acme")
    assert tenants.match("eu.orders", ["*.t-{tenant}.hr.pay_lines", "eu.*"]) == (True, None)
    with pytest.raises(CatalogError, match="named once"):
        catalog.set_instances(LINES, ["{tenant}.{tenant}.pay_lines"])
    catalog.set_instances(LINES, ["t-*.hr.pay_lines"])  # a pattern that names no tenant still links, as before
    assert all("tenant" not in t for t in catalog.get(LINES)["copies"]) and "tenant" not in catalog.get(ACME)
    assert main(["--database-url", database, "instances", "core.hr.pay_lines", "t-{tenant}.hr.pay_lines"]) == 0
    assert "copy: table:t-acme.hr.pay_lines  (tenant acme)" in capsys.readouterr().out


def test_a_copy_inherits_what_its_definition_says_and_adds_its_own(described):
    c = described
    rows = [(r["claim"], r["says"], r["through"], r.get("tenant"), r.get("from_definition", False)) for r in c.documents(ACME)]
    assert rows == [("trap", EVERYWHERE, LINES, None, True),
                    ("trap", TEST_CODES, CODE, "acme", True),                                          # its columns' claims too
                    ("stat", "Rebuild matches the paid total in 99% of day-codes", LINES, "acme", True),  # not globex's or initech's
                    ("stat", "4% of amounts are negative", "column:t-acme.hr.pay_lines.amount", "acme", False),
                    ("vocab", "REG = regular hours", CODE, None, True)]
    column = [(r["claim"], r["says"], r["through"], r.get("tenant"), r.get("from_definition", False)) for r in c.documents("t-acme.hr.pay_lines.pay_code")]
    assert column == [("trap", EVERYWHERE, LINES, None, True), ("trap", TEST_CODES, CODE, "acme", True), ("vocab", "REG = regular hours", CODE, None, True),
                      ("stat", "Rebuild matches the paid total in 99% of day-codes", LINES, "acme", True)]
    own = c.documents("t-acme.hr.pay_lines.amount")  # what a page says of the copy itself is its own, and of its tenant
    assert [(r["says"], r.get("tenant"), "from_definition" in r) for r in own if r["claim"] == "stat" and r["through"].endswith("amount")] == [
        ("4% of amounts are negative", "acme", False)]
    assert not any(r["says"] == "9% of amounts are negative" for r in own)

    copy = c.get(ACME)
    assert [(t["says"], t["on"], t.get("tenant"), t["from_definition"]) for t in copy["traps"]] == [
        (EVERYWHERE, LINES, None, True), (TEST_CODES, CODE, "acme", True)]  # the table's, and its columns'
    assert [(j["match_rate"], j["tenant"], j["from_definition"]) for j in copy["joins"]] == [(0.974, "acme", True), (1.0, None, True)]
    assert [(t["says"], t.get("tenant")) for t in c.get(GLOBEX)["traps"]] == [(EVERYWHERE, None), (TEST_CODES, "globex")]
    assert [j["works"] for j in c.get(GLOBEX)["joins"]] == [False, True]
    assert [j["match_rate"] for j in joins.for_entry(c, "t-acme.hr.pay_lines.tenant_id")] == [1.0]  # through the definition's column of the same name
    joins.record(c, ["t-acme.hr.pay_lines.pay_code=t-acme.hr.pay_codes.code"], match_rate="91%")  # a copy adds its own
    assert [(j["match_rate"], j.get("from_definition", False)) for j in c.get(ACME)["joins"]][0] == (0.91, False)


def test_a_copy_takes_terms_privacy_fields_and_quality_results_from_its_definition(catalog):
    c = catalog
    c.put("term", {"name": "pay-code", "description": "What a pay line was paid for"})
    c.put("term", {"name": "legacy", "description": "Kept for old reports"})
    c.set_terms(CODE, ["pay-code"])
    c.set_terms("t-acme.hr.pay_lines.pay_code", ["legacy"])
    c.set_privacy([LINES], data_category="financial", retention="7 years")
    c.set_privacy([AMOUNT], pii=True, scrubbing="rounded")
    c.set_privacy(["t-globex.hr.pay_lines.amount"], scrubbing="removed")
    quality.record(c, [{"entry": "core.hr.pay_lines.amount", "test": "amount_not_null", "status": "fail", "failures": 3, "observed_at": "2026-12-01T06:00:00Z"},
                       {"entry": "t-acme.hr.pay_lines", "test": "fresh", "status": "pass", "observed_at": "2026-12-01T06:00:00Z"}], "dbt")

    column = c.get("t-acme.hr.pay_lines.pay_code")
    assert [(t["key"], t.get("from_definition", False)) for t in column["terms"]] == [("term:legacy", False), ("term:pay-code", True)]
    amount = c.get("t-globex.hr.pay_lines.amount")
    assert (amount["pii"], amount["scrubbing"]) == (True, "removed") and amount["from_definition"] == {"key": AMOUNT, "fields": ["pii"]}
    table = c.get(ACME)
    assert (table["data_category"], table["retention"]) == ("financial", "7 years")
    assert table["from_definition"] == {"key": LINES, "fields": ["data_category", "retention"]}
    assert [(r["test"], r["status"], r.get("from_definition", False)) for r in table["quality"]["results"]] == [
        ("fresh", "pass", False), ("amount_not_null", "fail", True)] and table["quality"]["status"] == "fail"
    assert c.get(LINES)["quality"]["status"] == "fail" and "from_definition" not in c.get(LINES)

    exported = {r["key"]: r for r in c.privacy()}
    took = exported["column:t-globex.hr.pay_lines.amount"]
    assert (took["pii"], took["scrubbing"], took["data_category"], took["retention"]) == (True, "removed", "financial", "7 years")
    assert took["inherited"] == ["data_category", "retention"] and took["from_definition"] == ["pii", "data_category", "retention"]
    assert exported[AMOUNT]["from_definition"] == [] and exported[AMOUNT]["inherited"] == ["data_category", "retention"]
    assert "column:t-acme.hr.pay_lines.amount" in {r["key"] for r in c.privacy(pii_only=True)}


def test_a_search_answers_the_definition_once_and_a_copy_only_when_a_project_used_it(described):
    c = described
    found = c.find("pay lines", kind="table")
    assert [(r["key"], r.get("tenants")) for r in found] == [(LINES, 2)]  # acme and globex; a claim that names initech does not make it a tenant that has the table
    assert [r["key"] for r in c.find("acme", kind="table")] == [CODES, LINES]  # a copy that matches by its own path is answered as its definition, once
    assert [r["key"] for r in c.find("legacy code")] == ["column:t-acme.hr.pay_lines.legacy_code"]  # a column only that tenant has is itself
    assert "column:t-acme.hr.pay_lines.amount" not in {r["key"] for r in c.find("amount")}
    every = [r["key"] for r in c.find("pay lines", kind="table", copies=True)]
    assert every == [LINES, ACME, GLOBEX] or set(every) == {LINES, ACME, GLOBEX}
    copy = next(r for r in c.find("pay lines", kind="table", copies=True) if r["key"] == ACME)
    assert (copy["definition"], copy["tenant"]) == (LINES, "acme")

    traps = c.find("pay lines", kind="table")[0]["traps"]  # for every tenant first, then those of single tenants, said once
    assert [(t["says"], t["on"], t.get("tenants"), t.get("count")) for t in traps] == [(EVERYWHERE, LINES, None, None), (TEST_CODES, CODE, ["acme", "globex"], 2)]
    for_acme = c.find("pay lines", kind="table", tenant="ACME")[0]
    assert [(t["says"], t.get("tenant")) for t in for_acme["traps"]] == [(EVERYWHERE, None), (TEST_CODES, "acme")]
    assert for_acme["at_tenant"] == {"tenant": "acme", "copy": ACME, "path": "t-acme.hr.pay_lines", "rows": None, "first": None, "last": None}

    c.put("project", {"name": "payroll-model", "description": "Forecast pay"})
    c.use("payroll-model", ["t-globex.hr.pay_lines.amount"])  # lineage reaches the copy a project read, so it is listed
    assert [r["key"] for r in c.find("pay lines", kind="table")] == [LINES, GLOBEX]
    assert [(t["key"], t.get("tenants"), t.get("definition")) for t in c.tables()] == [
        (CODES, 1, None), (LINES, 2, None), (GLOBEX, None, LINES)]
    assert len(c.tables(copies=True)) == 5


def test_a_definition_rolls_up_what_differs_by_tenant_and_lists_tenants_on_request(described):
    c = described
    found = c.tenants(LINES)
    assert (found["tenants"], found["registered"], found["patterns"]) == (2, 2, ["t-{tenant}.hr.pay_lines"])
    assert [(r["claim"], r["says"]) for r in found["rollups"]] == [
        ("trap", f"at 2 tenants: {TEST_CODES}"),
        ("stat", "match rate 83%–99% at 3 tenants (median 93%)"),
        ("stat", "4%–9% of amounts are negative, at 2 tenants (median 6.5%)"),  # the same sentence around the number; one said of the copy itself
        ("join", "match rate 65%–97.4% at 2 tenants (median 81.2%); does not work at 1"),
        ("coverage", "in 2 tenants")]
    trap, rate, negative, join, _ = found["rollups"]
    assert (trap["tenants"], trap["severity"], trap["on"]) == (["acme", "globex"], "medium", CODE)
    assert (rate["min"], rate["max"], rate["median"], rate["unit"], rate["count"]) == (83, 99, 93, "%", 3)
    assert negative["on"] == AMOUNT and join["failing"] == ["globex"] and join["join"] == [{"left": CODE, "right": "column:core.hr.pay_codes.code"}]
    assert [r["tenant"] for r in found["rows"]] == ["acme", "globex", "initech"] and not found["more"]
    acme = found["rows"][0]
    assert (acme["copy"], acme["path"], acme["missing_columns"], acme["extra_columns"]) == (ACME, "t-acme.hr.pay_lines", ["pay_code_name"], ["legacy_code"])
    assert [(x["claim"], x["on"], x["said_of"]) for x in acme["claims"]] == [
        ("trap", CODE, CODE), ("stat", LINES, LINES), ("stat", AMOUNT, "column:t-acme.hr.pay_lines.amount")]
    assert [j["match_rate"] for j in acme["joins"]] == [0.974]
    assert found["rows"][2]["copy"] is None and found["rows"][2]["path"] is None  # initech: only a claim names it
    assert [r["tenant"] for r in c.tenants(LINES, tenant="globex")["rows"]] == ["globex"] and c.tenants(LINES, limit=1)["more"]

    column = c.tenants(CODE)  # a column answers with its own roll-ups
    assert [r["claim"] for r in column["rollups"]] == ["trap", "join", "coverage"] and column["definition"] == LINES
    with pytest.raises(CatalogError, match="nothing for tenant hooli"):
        c.tenants(LINES, tenant="hooli")
    with pytest.raises(CatalogError, match="is a copy of table:core.hr.pay_lines"):
        c.tenants(ACME)
    c.put("table", {"path": "core.ref.calendar"})
    with pytest.raises(CatalogError, match="not a definition"):
        c.tenants("core.ref.calendar")


def test_a_definition_says_the_facts_for_every_tenant_and_merges_one_tenants_on_request(described):
    c = described
    shown = c.get(LINES)
    assert [(d["claim"], d["says"], d["through"]) for d in shown["documents"]] == [  # the claims of single tenants are rolled up, not listed
        ("trap", EVERYWHERE, LINES), ("vocab", "REG = regular hours", CODE)]          # a column's claim for every tenant is
    assert [j["match_rate"] for j in shown["joins"]] == [1.0]
    assert shown["tenants"]["tenants"] == 2 and shown["tenants"]["rollups"][1]["says"] == "match rate 83%–99% at 3 tenants (median 93%)"
    assert "rows" not in shown["tenants"] and "at_tenant" not in shown

    acme = c.get(LINES, tenant="acme")
    assert [(d["claim"], d["says"], d.get("tenant")) for d in acme["documents"]] == [
        ("trap", EVERYWHERE, None), ("trap", TEST_CODES, "acme"), ("stat", "Rebuild matches the paid total in 99% of day-codes", "acme"),
        ("stat", "4% of amounts are negative", "acme"), ("vocab", "REG = regular hours", None)]
    assert "9% of amounts are negative" in {d["says"] for d in c.documents(LINES, "globex")} - {d["says"] for d in acme["documents"]}
    assert [(t["says"], t.get("tenant")) for t in acme["traps"]] == [(EVERYWHERE, None), (TEST_CODES, "acme")]
    assert [(j["match_rate"], j["tenant"]) for j in acme["joins"]] == [(0.974, "acme"), (1.0, None)]
    assert acme["at_tenant"]["copy"] == ACME and acme["at_tenant"]["missing_columns"] == ["pay_code_name"] and acme["tenants"] == {"tenants": 2, "registered": 2}
    amount = c.get(AMOUNT, tenant="acme")  # with what pages say of the tenant's registered copy
    assert ("4% of amounts are negative", "acme", "column:t-acme.hr.pay_lines.amount") in {(d["says"], d.get("tenant"), d["through"]) for d in amount["documents"]}
    assert c.get(LINES, tenant="initech")["at_tenant"]["copy"] is None  # a tenant known only by a claim

    assert c.get(ACME, tenant="acme")["key"] == ACME
    with pytest.raises(CatalogError, match="read table:core.hr.pay_lines for tenant globex"):
        c.get(ACME, tenant="globex")
    with pytest.raises(CatalogError, match="nothing for tenant hooli"):
        c.get(LINES, tenant="hooli")
    with pytest.raises(CatalogError, match="reads the same for every tenant"):
        c.get(PAGE, tenant="acme")


def test_coverage_says_which_tenants_have_a_table_without_registering_each_copy(described, tmp_path, capsys, database):
    c = described
    written = tenants.record_coverage(c, LISTING)
    assert {k: written[k] for k in ("added", "changed", "unchanged")} == {"added": 4, "changed": 0, "unchanged": 0}
    assert written["unresolved"] == ["elsewhere.hr.pay_lines (no definition names it as a copy)"]
    found = c.tenants(LINES)
    assert (found["tenants"], found["registered"]) == (4, 2) and c.find("pay lines", kind="table")[0]["tenants"] == 4
    assert found["coverage"] == {"tenants": 4, "rows": 1550, "first": "2023-01-02", "last": "2026-12-08", "observed_at": found["coverage"]["observed_at"]}
    assert found["rollups"][-1]["says"] == "in 4 tenants; data from 2023-01 to 2026-12"
    assert found["schema"]["compared"] == 3  # umbrella's columns are not known
    assert [(d["says"], d["tenants"]) for d in found["schema"]["differences"]] == [
        ("2 tenants lack column pay_code_name", ["acme", "initech"]), ("1 tenant has an extra column legacy_code", ["acme"])]
    rows = {r["tenant"]: r for r in found["rows"]}
    assert (rows["initech"]["path"], rows["initech"]["rows"], rows["initech"]["copy"]) == ("t-initech.hr.pay_lines", 50, None)
    assert rows["umbrella"]["missing_columns"] == [] and [r["tenant"] for r in found["rows"]][-1] == "umbrella"  # nothing to say: listed last
    assert c.get(LINES, tenant="umbrella")["at_tenant"]["path"] == "t-umbrella.hr.pay_lines"
    assert c.find("pay lines", kind="table", tenant="initech")[0]["at_tenant"] == {
        "tenant": "initech", "copy": None, "path": "t-initech.hr.pay_lines", "rows": 50, "first": "2025-02-01", "last": "2026-12-01"}
    assert c.history.known(["table:t-initech.hr.pay_lines"]) == set()  # still not registered

    again = tenants.record_coverage(c, [{**LISTING[0], "rows": 1300}, LISTING[1]], replace=True)  # the listing is complete: the others are gone
    assert {k: again[k] for k in ("added", "changed", "unchanged", "removed")} == {"added": 0, "changed": 1, "unchanged": 1, "removed": 2}
    assert c.tenants(LINES)["coverage"]["rows"] == 1600 and c.tenants(LINES)["tenants"] == 2
    assert [r["tenant"] for r in c.tenants(LINES)["rows"]] == ["acme", "globex", "initech"]  # initech is still named by a claim
    named = tenants.record_coverage(c, [{"tenant": "Hooli", "rows": 7}, {"table": "x.y.z"}], definition="core.hr.pay_codes")
    assert named["added"] == 1 and named["unresolved"] == ["x.y.z (no tenant: give one, or a {tenant} part in the definition's pattern)"]
    assert [r["tenant"] for r in c.tenants(CODES)["rows"]] == ["acme", "globex", "hooli"]  # globex by a join measured there
    with pytest.raises(CatalogError, match="rows is a count"):
        tenants.record_coverage(c, [{"table": "t-acme.hr.pay_lines", "rows": -1}])

    listing = tmp_path / "coverage.jsonl"
    listing.write_text("\n".join(json.dumps(r) for r in LISTING))
    assert main(["--database-url", database, "import", "--coverage", str(listing), "--replace"]) == 0
    out = capsys.readouterr().out
    assert "4 tenants: 2 added, 1 changed, 1 unchanged, 0 removed" in out and "not kept: elsewhere.hr.pay_lines" in out
    assert main(["--database-url", database, "tenants", "core.hr.pay_lines", "--limit", "2"]) == 0
    out = capsys.readouterr().out
    assert "table:core.hr.pay_lines  in 4 tenants, 2 registered; 1,550 rows" in out and "stat      match rate 83%–99% at 3 tenants (median 93%)" in out
    assert "schema    2 tenants lack column pay_code_name (acme, initech)" in out and "... and more" in out
    assert "acme  t-acme.hr.pay_lines  registered  1,200 rows  2023-01-02 to 2026-12-08  lacks pay_code_name  adds legacy_code" in out
    assert main(["--database-url", database, "find", "pay", "lines", "--kind", "table"]) == 0
    out = capsys.readouterr().out
    assert "table:core.hr.pay_lines  in 4 tenants" in out and f"trap (medium) at 2 tenants (acme, globex): {TEST_CODES}  (about core.hr.pay_lines.pay_code)" in out


def test_a_claim_names_a_tenant_only_with_a_kind_and_a_value_only_on_a_stat(catalog):
    def page(**claim):
        return catalog.put("document", {"repository": "kb", "path": "p.md", "describes": [{"key": LINES, "says": "x", **claim}]})
    with pytest.raises(CatalogError, match="Only a claim with a kind names a tenant"):
        page(tenant="acme")
    with pytest.raises(CatalogError, match="Only a stat has a value"):
        page(kind="trap", value=3)
    with pytest.raises(CatalogError, match="not a number"):
        page(kind="stat", value="most")
    page(kind="stat", tenant=7, value=0.5, measure="share of nulls")
    [claim] = catalog.get("document:kb/p.md")["describes"][0]["claims"]
    assert (claim["tenant"], claim["value"], claim["measure"], "unit" in claim) == ("7", 0.5, "share of nulls", False)
    assert catalog.tenants(LINES)["rollups"][0]["says"] == "share of nulls 0.5 at 7"
    # a table that is no definition lists a claim of one tenant as it is
    catalog.put("table", {"path": "core.ref.calendar"})
    catalog.put("document", {"repository": "kb", "path": "q.md", "describes": [{"key": "core.ref.calendar", "kind": "trap", "tenant": "acme", "says": "Fiscal weeks"}]})
    assert [(t["says"], t["tenant"]) for t in catalog.get("core.ref.calendar")["traps"]] == [("Fiscal weeks", "acme")]


@pytest.fixture
def served(described, database, serve):
    tenants.record_coverage(described, LISTING)
    return database, serve()


@pytest.mark.parametrize("tool, args, cli, url", [
    ("tenants_for", {"key": "core.hr.pay_lines", "limit": 2}, ["tenants", "core.hr.pay_lines", "--limit", "2"], "/v1/entries/core.hr.pay_lines/tenants?limit=2"),
    ("tenants_for", {"key": "core.hr.pay_lines", "tenant": "acme"}, ["tenants", "core.hr.pay_lines", "--tenant", "acme"],
     "/v1/entries/core.hr.pay_lines/tenants?tenant=acme"),
    ("get_entry", {"key": "core.hr.pay_lines", "tenant": "acme"}, ["show", "core.hr.pay_lines", "--tenant", "acme"], "/v1/entries/core.hr.pay_lines?tenant=acme"),
    ("find_data", {"query": "pay lines", "tenant": "initech"}, ["find", "pay", "lines", "--tenant", "initech"], "/v1/search?q=pay+lines&tenant=initech"),
    ("documents_for", {"key": "core.hr.pay_lines", "tenant": "globex"}, ["docs", "core.hr.pay_lines", "--tenant", "globex"],
     "/v1/entries/core.hr.pay_lines/documents?tenant=globex"),
    ("joins_for", {"key": "core.hr.pay_lines", "tenant": "globex"}, ["joins", "list", "core.hr.pay_lines", "--tenant", "globex"],
     "/v1/entries/core.hr.pay_lines/joins?tenant=globex"),
])
def test_the_command_line_the_http_api_and_mcp_answer_for_tenants_alike(served, capsys, tool, args, cli, url):
    database, base = served
    assert main(["--database-url", database, "--json", *cli]) == 0
    from_cli = json.loads(capsys.readouterr().out)
    with urllib.request.urlopen(base + url) as response:
        from_http = json.loads(response.read())
    with Catalog(database, actor="ana") as c:
        from_mcp = Tools(c).call(tool, args)
    from_mcp = next(iter(from_mcp.values())) if tool in ("find_data", "documents_for", "joins_for") else from_mcp
    assert from_cli == from_http == json.loads(json.dumps(from_mcp, default=str)) and from_cli


def test_an_importer_posts_a_coverage_listing(served):
    database, base = served
    from odcl import users
    with Catalog(database, actor="ana") as c:
        users.add(c, "loader", "importer")
        token = users.make_token(c, "loader")["token"]
    request = urllib.request.Request(base + "/v1/coverage", data=json.dumps({"rows": [{"table": "t-hooli.hr.pay_lines", "rows": 9}]}).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request) as response:
        assert json.loads(response.read())["added"] == 1
    with urllib.request.urlopen(base + "/v1/entries/core.hr.pay_lines/tenants?tenant=hooli") as response:
        assert json.loads(response.read())["rows"][0]["rows"] == 9


def test_privacy_proposals_leave_out_the_columns_of_copies(catalog):
    from odcl import pii
    for table in ("core.crm.people", "t-acme.crm.people"):
        catalog.put("table", {"path": table, "description": "People"})
        catalog.put("column", {"table": table, "name": "email", "description": "Email address", "dtype": "STRING"})
    catalog.set_instances("core.crm.people", ["t-{tenant}.crm.people"])
    assert [p["key"] for p in pii.propose(catalog) if ".crm." in p["key"]] == ["column:core.crm.people.email"]
    assert [p["key"] for p in pii.propose(catalog, table="t-acme.crm.people")] == ["column:t-acme.crm.people.email"]
