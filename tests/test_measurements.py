"""What was measured of a table (rows, size, freshness) is kept beside its entry, not in its revisions."""
import json
import threading
import urllib.request

import pytest

from odcl import Catalog, CatalogError, measurements, tenants
from odcl.cli import main
from odcl.mcp import Tools
from odcl.server import make_server

ORDERS = "table:core.sales.orders"
# a table as `sounding describe` prints it, cut down to what odcl reads and a little it does not
SOUNDING = {"snapshot_id": 17, "fqn": "t-acme.sales.orders", "type": "TABLE", "num_rows": 1200, "num_bytes": 3_400_000_000,
            "modified": "2026-12-08T06:10:00+00:00", "num_partitions": 730, "expires": None, "storage": {"total_logical": 3_400_000_000, "total_physical": 900_000_000},
            "columns": [{"path": "order_id", "type": "STRING", "mode": "REQUIRED", "scan_bytes": None}, {"path": "amount", "type": "NUMERIC", "mode": "NULLABLE"}],
            "notes": [], "source": "catalog (tables.get, free)"}


@pytest.fixture
def catalog(database):
    with Catalog(database, actor="ana") as c:
        for table in ("core.sales.orders", "core.sales.refunds"):
            c.put("table", {"path": table, "description": "Orders as placed", "system": "bigquery"})
            for column in ("order_id", "amount", "placed_on"):
                c.put("column", {"table": table, "name": column, "description": column})
        yield c


def test_a_reading_is_kept_beside_the_entry_and_only_when_the_numbers_differ(catalog):
    before = catalog.get(ORDERS)
    assert before["measured"] is None
    first = {"table": "core.sales.orders", "rows": 1000, "bytes": 2_500_000, "modified": "2026-12-01T06:00:00Z", "observed_at": "2026-12-01T07:00:00Z"}
    assert measurements.record(catalog, [first, {"table": "core.sales.gone", "rows": 1}, {"table": "core.sales.refunds"}], "nightly") == {
        "added": 1, "unchanged": 0, "empty": 1, "unresolved": ["core.sales.gone"]}
    assert measurements.record(catalog, [first | {"observed_at": "2026-12-02T07:00:00Z"}], "nightly")["unchanged"] == 1  # looked again, same numbers
    assert measurements.record(catalog, [first | {"rows": 1500, "observed_at": "2026-12-03T07:00:00Z"}], "nightly")["added"] == 1

    shown = catalog.get(ORDERS)
    assert shown["revision"] == before["revision"]  # a table that grew is not redefined
    assert shown["measured"] == {"rows": 1500, "bytes": 2_500_000, "modified": "2026-12-01T06:00:00+00:00", "partitions": None, "expires": None, "storage": None,
                                 "observed_at": "2026-12-03T07:00:00+00:00", "checked_at": "2026-12-03T07:00:00+00:00", "source": "nightly"}
    history = measurements.for_entry(catalog, "core.sales.orders.amount")  # a column answers for its table
    assert history["key"] == ORDERS and [(r["rows"], r["observed_at"][:10], r["checked_at"][:10]) for r in history["history"]] == [
        (1500, "2026-12-03", "2026-12-03"), (1000, "2026-12-01", "2026-12-02")]
    assert measurements.for_entry(catalog, "core.sales.refunds") == {"key": "table:core.sales.refunds", "measured": None, "history": [], "more": False}


def test_search_and_the_tables_list_say_how_big_and_how_fresh_a_table_is(catalog, database, capsys):
    measurements.record(catalog, [{"table": "core.sales.orders", "rows": 1204551, "bytes": 3_400_000_000, "modified": "2026-12-08T06:10:00Z"}], "nightly")
    found = {r["key"]: r.get("measured") for r in catalog.find("orders", kind="table")}
    assert found[ORDERS]["rows"] == 1204551 and found["table:core.sales.refunds"] is None
    assert {t["key"]: (t.get("measured") or {}).get("bytes") for t in catalog.tables()} == {ORDERS: 3_400_000_000, "table:core.sales.refunds": None}
    assert main(["--database-url", database, "find", "orders", "--kind", "table"]) == 0
    assert "table:core.sales.orders  1,204,551 rows · 3.4 GB · modified 2026-12-08" in capsys.readouterr().out
    assert main(["--database-url", database, "measurements", "core.sales.orders"]) == 0
    assert capsys.readouterr().out.startswith("table:core.sales.orders  1,204,551 rows · 3.4 GB · modified 2026-12-08\n")


def test_a_number_that_is_not_a_count_or_a_time_is_refused_and_nothing_is_kept(catalog):
    good = {"table": "core.sales.orders", "rows": 5}
    for bad in ({"table": "core.sales.refunds", "rows": -1}, {"table": "core.sales.refunds", "bytes": "big"}, {"table": "core.sales.refunds", "modified": "yesterday"},
                {"rows": 5}, {"table": "core.sales.refunds", "storage": {"total_logical": "3"}}):
        with pytest.raises(CatalogError):
            measurements.record(catalog, [good, bad], "nightly")
    assert catalog.get(ORDERS)["measured"] is None


def test_a_table_as_sounding_describes_it_is_a_reading_and_a_coverage_row(catalog, tmp_path, database, capsys):
    catalog.set_instances("core.sales.orders", ["t-{tenant}.sales.orders"])
    listing = tmp_path / "copies.json"  # what a shell loop of `sounding describe` leaves: one indented object after another
    globex = SOUNDING | {"fqn": "t-globex.sales.orders", "num_rows": None, "columns": [{"path": "order_id"}]}
    # Keep the order deterministic even when this test runs before the fixture dates.
    current = {"observed_at": "2026-12-10T05:00:00Z"}
    listing.write_text(json.dumps(SOUNDING | current, indent=2) + "\n" + json.dumps(globex | current, indent=2))

    assert main(["--database-url", database, "import", "--coverage", str(listing)]) == 0
    assert capsys.readouterr().out.startswith("2 tenants: 2 added")
    standing = tenants.for_definition(catalog, "core.sales.orders")
    assert [(r["tenant"], r["path"], r["rows"]) for r in standing["rows"]] == [("acme", "t-acme.sales.orders", 1200), ("globex", "t-globex.sales.orders", None)]
    assert [d["says"] for d in standing["schema"]["differences"]] == ["2 tenants lack column placed_on", "1 tenant lacks column amount"]

    # the same file measures the copies that are registered, and names the ones that are not
    catalog.put("table", {"path": "t-acme.sales.orders", "description": "acme's orders", "system": "bigquery"})
    assert main(["--database-url", database, "import", "--measurements", str(listing), "--source", "sounding"]) == 0
    assert capsys.readouterr().out == "1 table measured: 1 changed, 0 as before\n  not registered: t-globex.sales.orders\n"
    measured = catalog.get("t-acme.sales.orders")["measured"]
    # `sounding export` prints a line per table and says when it harvested each: that is when the numbers were seen
    exported = [SOUNDING | {"num_rows": 1300, "harvested_at": "2026-12-09T05:00:00+00:00"}, globex | {"harvested_at": "2026-12-09T05:00:00Z"}]
    listing.write_text("\n".join(map(json.dumps, exported)))
    measurements.record(catalog, tenants.read_listing(str(listing), "measurements"), "sounding")
    tenants.record_coverage(catalog, tenants.read_listing(str(listing)))
    readings = {r["rows"]: r["observed_at"] for r in measurements.for_entry(catalog, "t-acme.sales.orders")["history"]}
    assert readings[1300] == "2026-12-09T05:00:00+00:00" and catalog.get("t-acme.sales.orders")["measured"]["rows"] == 1200  # an older harvest is not the newest reading
    assert tenants.for_definition(catalog, "core.sales.orders", tenant="globex")["rows"][0]["observed_at"] == "2026-12-10T05:00:00+00:00"
    tenants.record_coverage(catalog, [globex | {"harvested_at": "2026-12-11T05:00:00Z"}])
    assert tenants.for_definition(catalog, "core.sales.orders", tenant="globex")["rows"][0]["observed_at"] == "2026-12-11T05:00:00+00:00"
    assert (measured["rows"], measured["bytes"], measured["partitions"], measured["storage"]["total_physical"], measured["source"]) == (
        1200, 3_400_000_000, 730, 900_000_000, "sounding")


def test_the_command_line_the_http_api_and_mcp_say_what_was_measured_alike(catalog, database, capsys):
    measurements.record(catalog, [{"table": "core.sales.orders", "rows": 7, "observed_at": "2026-12-01T07:00:00Z"}], "nightly")
    from odcl import users
    users.add(catalog, "loader", "importer")
    token = users.make_token(catalog, "loader")["token"]
    catalog.db.commit()
    server = make_server(database, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        request = urllib.request.Request(base + "/v1/measurements", data=json.dumps({"source": "nightly", "rows": [{"table": "core.sales.orders", "rows": 9}]}).encode(),
                                         method="POST", headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request) as response:
            assert json.loads(response.read())["added"] == 1
        with urllib.request.urlopen(base + "/v1/entries/core.sales.orders/measurements") as response:
            from_http = json.loads(response.read())
        with urllib.request.urlopen(base + "/v1/entries/core.sales.orders") as response:
            shown = json.loads(response.read())
    finally:
        server.shutdown()
        server.server_close()
    assert main(["--database-url", database, "--json", "measurements", "core.sales.orders"]) == 0
    assert json.loads(capsys.readouterr().out) == from_http and [r["rows"] for r in from_http["history"]] == [9, 7]
    with Catalog(database, actor="ana") as c:
        assert json.loads(json.dumps(Tools(c).call("get_entry", {"key": "core.sales.orders"}), default=str))["measured"] == shown["measured"] == from_http["measured"]
