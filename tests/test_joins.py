"""Joins with evidence: the columns two tables were joined on, what the join did, and the joins that do not work."""
import json
import threading
import urllib.request
from datetime import date
from urllib.parse import quote

import pytest

from odcl import Catalog, CatalogError, docs, joins

REPO = "https://github.com/example-org/knowledge-base"
COMMIT = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
PAGE = "document:example-org/knowledge-base/pay-codes.md"
LINES, CODES, STAFF = "table:warehouse.hr.pay_lines", "table:warehouse.hr.pay_codes", "table:warehouse.hr.staff"
QUERY = "SELECT COUNTIF(c.code IS NOT NULL) / COUNT(*) FROM pay_lines l LEFT JOIN pay_codes c USING (tenant_id, code)"

PAY_CODES = """---
title: Pay codes
odcl:
  joins:
    - on:
        - warehouse.hr.pay_lines.tenant_id = warehouse.hr.pay_codes.tenant_id
        - [column:warehouse.hr.pay_lines.pay_code, warehouse.hr.pay_codes.code]
      match_rate: 0.974
      tenant: acme
      measured: 2026-11-02
      section: joins
      query: "%s"
    - on: warehouse.hr.pay_lines.pay_code = warehouse.hr.pay_codes.code
      works: false
      match_rate: 31%%
      says: "Codes are reused across tenants: join on tenant_id as well"
    - on: warehouse.hr.pay_lines.staff_id = warehouse.hr.contractors.id
      says: "Not imported yet"
---
# Pay codes

## Joins
""" % QUERY


@pytest.fixture
def catalog(database):
    with Catalog(database, actor="ana") as c:
        for table, columns in (("warehouse.hr.pay_lines", ["tenant_id", "pay_code", "staff_id"]), ("warehouse.hr.pay_codes", ["tenant_id", "code"]),
                               ("warehouse.hr.staff", ["id", "manager_id"])):
            c.put("table", {"path": table, "description": table})
            for column in columns:
                c.put("column", {"table": table, "name": column})
        yield c


def load(catalog, tmp_path, page=PAY_CODES):
    (tmp_path / "pay-codes.md").write_text(page)
    return docs.import_docs(catalog, [str(tmp_path)], repo_url=REPO, commit=COMMIT)


def test_a_page_says_the_joins_it_measured_and_the_one_that_does_not_work_comes_first(catalog, tmp_path):
    result = load(catalog, tmp_path)
    assert result["unresolved"] == {PAGE: ["join warehouse.hr.pay_lines.staff_id = warehouse.hr.contractors.id (no column:warehouse.hr.contractors.id)"]}
    fails, works = catalog.get(LINES)["joins"]
    assert fails | {"id": 0, "recorded_at": ""} == {
        "id": 0, "left_table": LINES, "right_table": CODES, "on": [{"left": "column:warehouse.hr.pay_lines.pay_code", "right": "column:warehouse.hr.pay_codes.code"}],
        "works": False, "match_rate": 0.31, "tenant": None, "query": None, "measured": None, "says": "Codes are reused across tenants: join on tenant_id as well",
        "document": PAGE, "title": "Pay codes", "section": None, "recorded_by": "ana", "recorded_at": "", "changed_since": False}
    assert works["works"] and works["match_rate"] == 0.974 and works["tenant"] == "acme" and works["measured"] == "2026-11-02" and works["query"] == QUERY
    assert [p["left"].rsplit(".", 1)[1] for p in works["on"]] == ["tenant_id", "pay_code"] and works["section"] == "joins"
    assert catalog.get(CODES)["joins"] == [fails, works]                                     # the other side sees them too
    assert joins.for_entry(catalog, "warehouse.hr.pay_codes.tenant_id") == [works]            # a column: only the joins through it
    assert catalog.get("column:warehouse.hr.pay_lines.staff_id")["joins"] == [] and catalog.get(STAFF)["joins"] == []
    assert len(catalog.get(PAGE)["joins"]) == 2


def test_a_page_s_joins_follow_the_page(catalog, tmp_path):
    (tmp_path / "other.md").write_text("---\nodcl:\n  kind: reference\n---\n# Another page of the folder\n")
    load(catalog, tmp_path)
    assert load(catalog, tmp_path)["documents"]["unchanged"] == 2 and len(joins.for_entry(catalog, LINES)) == 2
    assert load(catalog, tmp_path, PAY_CODES.replace("0.974", "0.981"))["documents"]["changed"] == 1
    assert [j["match_rate"] for j in joins.for_entry(catalog, LINES)] == [0.31, 0.981]     # the page's earlier joins are history, not current
    assert catalog.db.execute("SELECT count(*) AS n FROM joins").fetchone()["n"] == 4
    (tmp_path / "pay-codes.md").unlink()
    gone = docs.import_docs(catalog, [str(tmp_path)], repo_url=REPO, commit=COMMIT)
    assert gone["documents"]["retired"] == 1 and joins.for_entry(catalog, LINES) == []


def test_a_join_recorded_by_hand_stands_until_a_later_one_or_until_it_is_retracted(catalog):
    first = joins.record(catalog, ["warehouse.hr.staff.manager_id=warehouse.hr.staff.id"], match_rate="88%", tenant="acme", measured="2026-10-01")
    assert first["works"] and first["match_rate"] == 0.88 and first["left_table"] == first["right_table"] == STAFF and first["document"] is None
    other = joins.record(catalog, [["warehouse.hr.staff.manager_id", "warehouse.hr.staff.id"]], match_rate=0.91, tenant="globex")
    assert other["measured"] == date.today().isoformat()
    again = joins.record(catalog, "warehouse.hr.staff.manager_id = warehouse.hr.staff.id", works=False, tenant="acme", says="manager_id is a badge number there")
    assert [j["id"] for j in joins.for_entry(catalog, STAFF)] == [again["id"], other["id"]]   # the newest per columns and tenant; failing first
    assert joins.retract(catalog, again["id"])["retracted"] and [j["id"] for j in joins.for_entry(catalog, STAFF)] == [other["id"], first["id"]]
    with pytest.raises(CatalogError, match="already retracted"):
        joins.retract(catalog, again["id"])
    catalog.put("column", {"table": "warehouse.hr.staff", "name": "manager_id", "description": "the manager's staff id"})
    assert all(j["changed_since"] for j in joins.for_entry(catalog, STAFF))


def test_a_join_a_page_says_is_taken_back_on_the_page(catalog, tmp_path):
    load(catalog, tmp_path)
    with pytest.raises(CatalogError, match="change the page"):
        joins.retract(catalog, joins.for_entry(catalog, LINES)[0]["id"])


@pytest.mark.parametrize("join, code", [
    ({"on": ["warehouse.hr.pay_lines.pay_code=warehouse.hr.pay_codes.code", "warehouse.hr.pay_lines.staff_id=warehouse.hr.staff.id"]}, "on"),  # three tables
    ({"on": "warehouse.hr.pay_lines.pay_code"}, "on"), ({"on": []}, "on"),
    ({"on": "warehouse.hr.pay_lines.pay_code=warehouse.hr.nothing.code"}, "not_found"),
    ({"on": "warehouse.hr.pay_lines.pay_code=warehouse.hr.pay_codes.code", "match_rate": 1.4}, "match_rate"),
    ({"on": "warehouse.hr.pay_lines.pay_code=warehouse.hr.pay_codes.code", "match_rate": "most"}, "match_rate"),
    ({"on": "warehouse.hr.pay_lines.pay_code=warehouse.hr.pay_codes.code", "measured": "last week"}, "measured"),
    ({"on": "warehouse.hr.pay_lines.pay_code=warehouse.hr.pay_codes.code", "works": False}, "says")])  # a join that fails says why, or its rate
def test_a_join_that_is_not_one_is_refused(catalog, join, code):
    with pytest.raises(CatalogError) as refused:
        joins.record(catalog, **join)
    assert refused.value.code == code and catalog.db.execute("SELECT count(*) AS n FROM joins").fetchone()["n"] == 0


def test_a_reader_cannot_record_a_join(database, catalog):
    from odcl import users
    users.add(catalog, "rae", "reader")
    token = users.make_token(catalog, "rae", "test")["token"]
    with Catalog(database, token=token) as reader, pytest.raises(CatalogError) as refused:
        joins.record(reader, "warehouse.hr.staff.manager_id=warehouse.hr.staff.id")
    assert refused.value.code == "forbidden"


def test_the_command_line_the_api_and_the_mcp_tools_record_and_read_joins(database, catalog, capsys):
    pytest.importorskip("mcp")
    from odcl import users
    from odcl.cli import main
    from odcl.mcp import Tools
    from odcl.server import make_server
    db = ["--database-url", database, "--as", "ana"]
    assert main([*db, "joins", "record", "warehouse.hr.pay_lines.pay_code=warehouse.hr.pay_codes.code", "--fails", "--rate", "31%", "--says", "reused across tenants",
                 "--measured", "2026-11-02"]) == 0
    line = "FAILS  warehouse.hr.pay_lines.pay_code = warehouse.hr.pay_codes.code  31.0% matched  measured 2026-11-02  [ana, join 1]\n    reused across tenants\n"
    assert capsys.readouterr().out == line
    assert main([*db, "joins", "list", "warehouse.hr.pay_codes"]) == 0 and capsys.readouterr().out == line
    expected = joins.for_entry(catalog, CODES)
    tools = Tools(catalog, allow_writes=True)
    assert tools.call("joins_for", {"key": CODES}) == {"joins": expected}
    made = tools.call("record_join", {"on": ["warehouse.hr.pay_lines.tenant_id = warehouse.hr.pay_codes.tenant_id"], "match_rate": "0.99", "tenant": "acme"})
    assert made["works"] and made["match_rate"] == 0.99

    users.add(catalog, "ed", "editor")
    token = users.make_token(catalog, "ed", "test")["token"]
    server = make_server(database, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request) as response:
            return json.loads(response.read())
    try:
        assert [j["id"] for j in call(f"/v1/entries/{quote(CODES, safe='')}/joins")] == [expected[0]["id"], made["id"]]
        posted = call("/v1/joins", {"on": ["warehouse.hr.staff.manager_id=warehouse.hr.staff.id"], "match_rate": "88%"})
        assert posted["recorded_by"] == "ed" and call(f"/v1/joins/{posted['id']}/retract", {}) == {"join": posted["id"], "retracted": True,
                                                                                                    "left_table": STAFF, "right_table": STAFF}
    finally:
        server.shutdown()
        server.server_close()
    assert main([*db, "joins", "retract", "1"]) == 0 and "join 1 retracted" in capsys.readouterr().out
    assert main([*db, "joins", "list", "warehouse.hr.staff"]) == 0 and "No join has been measured here." in capsys.readouterr().out
