"""The catalog written as an Open Knowledge Format bundle: its files, their frontmatter and the links between them."""
import re
from pathlib import Path

import pytest

from odcl import Catalog, CatalogError, docs, joins, okf
from odcl.cli import main
from odcl.operations import operation, through_server

yaml = pytest.importorskip("yaml")

REPO = "https://github.com/example-org/knowledge-base"
COMMIT = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
ORDERS, CUSTOMERS, DAILY = "table:shop.sales.orders", "table:shop.sales.customers", "table:shop.gold.daily_totals"
QUERY = "SELECT COUNTIF(c.id IS NOT NULL) / COUNT(*)\nFROM orders o LEFT JOIN customers c ON o.customer_id = c.id"
PAGE = """---
title: "Orders [findings]"
odcl:
  kind: finding
  describes:
    - key: table:shop.gold.daily_totals
      kind: trap
      severity: high
      section: traps
      says: "Sounds like every order, but leaves out refunds"
    - key: column:shop.sales.orders.status
      kind: vocab
      says: "C = closed | X = cancelled"
    - key: project:forecast
      says: "Retrained monthly"
---
# Orders

## Traps
"""
LINK = re.compile(r"\]\(([^)\s]+)\)")


@pytest.fixture
def catalog(database, tmp_path):
    with Catalog(database, actor="ana") as c:
        c.put("table", {"path": "shop.sales.customers", "system": "bigquery", "description": "One row per customer."})
        c.put("column", {"table": "shop.sales.customers", "name": "id", "dtype": "STRING", "description": "The customer's id"})
        c.put("table", {"path": "shop.sales.orders", "system": "bigquery", "layer": "silver", "owner": "sales-eng", "tags": ["orders", "sales"],
                        "description": "One row per order.\n\nCancelled orders stay, marked by their status."})
        c.put("column", {"table": "shop.sales.orders", "name": "customer_id", "dtype": "STRING", "references": ["shop.sales.customers.id"]})
        c.put("column", {"table": "shop.sales.orders", "name": "status", "dtype": "STRING", "description": "Where the order | stands"})
        c.put("column", {"table": "shop.sales.orders", "name": "amount", "dtype": "NUMERIC", "pii": "no"})
        c.put("table", {"path": "shop.gold.daily_totals", "system": "bigquery", "type": "view", "layer": "gold", "derived_from": [ORDERS],
                        "description": "Order totals by day"})
        c.put("column", {"table": "shop.gold.daily_totals", "name": "total", "dtype": "NUMERIC", "definition": "SUM(amount)",
                         "derived_from": ["shop.sales.orders.amount"]})
        c.put("table", {"path": "index", "description": "A table whose name the format reserves"})
        c.put("table", {"path": "shop.sales.dropped"})
        c._write({**c._required_head("table:shop.sales.dropped")["body"], "retired": True, "links": []})
        c.put("domain", {"name": "sales", "description": "Selling, from quote to cash"})
        c.put("term", {"name": "net-revenue", "description": "Revenue after refunds and discounts", "synonyms": ["net sales"], "domain": "sales"})
        c.set_terms("shop.gold.daily_totals.total", ["net-revenue"])
        c.set_domain("shop.sales.orders", "sales")
        c.put("project", {"name": "forecast", "description": "Daily revenue forecast", "repository": "https://github.com/example-org/forecast"})
        c.use("forecast", ["shop.gold.daily_totals", "shop.sales.orders.amount"], purpose="training data")
        joins.record(c, ["shop.sales.orders.customer_id=shop.sales.customers.id"], match_rate="97.4%", measured="2026-11-02", query=QUERY)
        page = tmp_path / "kb" / "findings" / "orders.md"
        page.parent.mkdir(parents=True)
        page.write_text(PAGE, encoding="utf-8")
        docs.import_docs(c, [str(tmp_path / "kb")], repo_url=REPO, commit=COMMIT)
        yield c


def read(path: Path) -> tuple[dict, str]:
    """A concept file's frontmatter, as a YAML parser reads it, and its body."""
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    meta, body = text[4:].split("\n---\n", 1)
    return yaml.safe_load(meta), body


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_a_table_is_a_file_with_its_columns_as_its_schema(catalog, tmp_path):
    out = tmp_path / "bundle"
    result = okf.export(catalog, str(out))
    assert (result["tables"], result["projects"], result["glossary"], result["domains"], result["documents"]) == (4, 1, 1, 1, 1)
    assert result["written"] == result["files"] == len(tree(out)) and result["removed"] == []

    meta, body = read(out / "tables" / "shop.sales.orders.md")
    assert meta == {"type": "BigQuery Table", "title": "shop.sales.orders", "description": "One row per order.", "resource": "bigquery://shop.sales.orders",
                    "tags": ["orders", "sales"], "timestamp": meta["timestamp"], "x-odcl-key": ORDERS, "x-odcl-revision": catalog.get(ORDERS)["revision"],
                    "x-odcl-owner": "sales-eng", "x-odcl-layer": "silver", "x-odcl-system": "bigquery"}
    newest = max(c["at"] for c in map(catalog.get, ["shop.sales.orders.amount", "shop.sales.orders.customer_id", "shop.sales.orders.status", ORDERS]))
    assert meta["timestamp"].isoformat() == newest  # of the table or the column of it that changed last
    assert "Cancelled orders stay, marked by their status." in body  # the description in full, past the frontmatter's one line
    schema = body.split("# Schema\n\n")[1].split("\n\n")[0].splitlines()
    assert schema == ["| Column | Type | Description |", "|---|---|---|",
                      "| `amount` | NUMERIC |  |",
                      "| `customer_id` | STRING | References [`shop.sales.customers.id`](/tables/shop.sales.customers.md). |",
                      "| `status` | STRING | Where the order \\| stands |"]
    assert not list(out.rglob("*amount*"))  # a column is a row, not a file
    assert "- works: `shop.sales.orders.customer_id = shop.sales.customers.id`, with [`shop.sales.customers`](/tables/shop.sales.customers.md), 97.4% matched, " \
           "measured 2026-11-02" in body
    assert "# Feeds\n\n- [`shop.gold.daily_totals`](/tables/shop.gold.daily_totals.md)\n" in body
    assert "# Used by\n\n- [`forecast`](/projects/forecast.md): `amount` for training data\n" in body
    assert "- In the domain [sales](/domains/sales.md)" in body
    assert "- `shop.sales.orders.status`: vocab: C = closed | X = cancelled — [Orders \\[findings\\]](/documents/example-org/knowledge-base/findings/orders.md)" in body
    assert f"# Examples\n\nThe query that measured `shop.sales.orders.customer_id = shop.sales.customers.id`:\n\n```sql\n{QUERY}\n```\n" in body

    meta, body = read(out / "tables" / "shop.gold.daily_totals.md")
    assert meta["type"] == "BigQuery View" and meta["x-odcl-layer"] == "gold" and "x-odcl-owner" not in meta
    assert "# Definitions\n\n- `total`: `SUM(amount)`, from [`shop.sales.orders.amount`](/tables/shop.sales.orders.md)\n" in body
    assert "# Traps\n\n- **high**: Sounds like every order, but leaves out refunds — [Orders \\[findings\\]](/documents/example-org/knowledge-base/findings/orders.md)\n" in body
    assert "# Built from\n\n- [`shop.sales.orders`](/tables/shop.sales.orders.md)\n" in body
    assert "| `total` | NUMERIC | Means [net-revenue](/glossary/net-revenue.md). |" in body


def test_projects_terms_domains_and_documents_are_files_too(catalog, tmp_path):
    out = tmp_path / "bundle"
    okf.export(catalog, str(out))
    meta, body = read(out / "projects" / "forecast.md")
    assert (meta["type"], meta["resource"], meta["x-odcl-key"]) == ("Project", "https://github.com/example-org/forecast", "project:forecast")
    assert "# Uses\n\n- [`shop.sales.orders.amount`](/tables/shop.sales.orders.md) for training data\n" \
           "- [`shop.gold.daily_totals`](/tables/shop.gold.daily_totals.md) for training data\n" in body
    assert "- Retrained monthly — [Orders \\[findings\\]](/documents/example-org/knowledge-base/findings/orders.md)" in body

    meta, body = read(out / "glossary" / "net-revenue.md")
    assert (meta["type"], meta["description"], meta["x-odcl-synonyms"]) == ("Glossary Term", "Revenue after refunds and discounts", ["net sales"])
    assert "Also called: net sales." in body and "In the domain [sales](/domains/sales.md)." in body
    assert "# Meant by\n\n- [`shop.gold.daily_totals.total`](/tables/shop.gold.daily_totals.md)\n" in body

    meta, body = read(out / "domains" / "sales.md")
    assert meta["type"] == "Domain" and "# Tables\n\n- [`shop.sales.orders`](/tables/shop.sales.orders.md)\n" in body
    assert "# Terms\n\n- [net-revenue](/glossary/net-revenue.md)\n" in body

    meta, body = read(out / "documents" / "example-org" / "knowledge-base" / "findings" / "orders.md")
    assert (meta["type"], meta["title"], meta["x-odcl-doc-kind"], meta["x-odcl-commit"]) == ("Document", "Orders [findings]", "finding", COMMIT)
    assert meta["resource"] == f"{REPO}/blob/{COMMIT}/findings/orders.md"
    assert "- [`shop.gold.daily_totals`](/tables/shop.gold.daily_totals.md), trap (high): Sounds like every order, but leaves out refunds (traps)" in body
    assert "## Traps" not in body  # the page's own text stays where the page lives


def test_every_file_has_a_type_every_link_resolves_and_every_folder_has_an_index(catalog, tmp_path):
    out = tmp_path / "bundle"
    okf.export(catalog, str(out))
    files = tree(out)
    folders = {""} | {str(parent) for name in files for parent in Path(name).parents if str(parent) != "."}
    assert {f"{folder}/index.md".lstrip("/") for folder in folders} <= set(files)
    assert "documents/example-org/knowledge-base/findings/index.md" in files
    for name, content in files.items():
        text = content.decode()
        if name == "index.md":  # the one index with frontmatter: the bundle's own
            assert yaml.safe_load(text[4:].split("\n---\n")[0]) == {"okf_version": "0.3", **okf.ROOT}
        elif name.endswith("index.md"):
            assert not text.startswith("---")
        else:
            assert read(out / name)[0]["type"]
        for target in LINK.findall(text):
            if target.startswith("https://"):
                continue
            assert ((out / target[1:]) if target.startswith("/") else (out / name).parent / target).is_file(), f"{name} links to {target}"
            assert target.startswith("/") or name.endswith("index.md")  # files link from the bundle's root; an index by name
    assert "tables/index_.md" in files and "tables/shop.sales.dropped.md" not in files  # a reserved name moves aside; a retired table is left out
    index = files["tables/index.md"].decode()
    assert "# shop.sales\n\n* [shop.sales.customers](shop.sales.customers.md) - One row per customer.\n* [shop.sales.orders](shop.sales.orders.md) - One row per order.\n" in index
    assert "# Tables\n\n* [index](index_.md) - A table whose name the format reserves\n" in index
    assert "* [Tables](tables/index.md) - 4 files" in files["index.md"].decode() and "* [Glossary](glossary/index.md) - 1 file\n" in files["index.md"].decode()


def test_the_same_catalog_gives_the_same_bytes_and_a_later_export_changes_only_what_changed(catalog, tmp_path):
    out, again = tmp_path / "bundle", tmp_path / "again"
    first = okf.export(catalog, str(out))
    okf.export(catalog, str(again))
    assert tree(out) == tree(again)
    before = tree(out)
    assert okf.export(catalog, str(out)) == {**first, "written": 0, "unchanged": first["files"]} and tree(out) == before

    # a bundle keeps the frontmatter someone gave its root index, and files that are not the export's
    root = out / "index.md"
    root.write_text(root.read_text().replace('title: Data catalog', 'title: Shop analytics\nlicense: CC-BY-4.0').replace('"0.3"', '"0.2"'))
    (out / "tables" / "README.md").write_text("Notes someone keeps beside the tables.\n")
    catalog.put("term", {"name": "gross", "description": "Before refunds"})
    catalog._write({**catalog._required_head(CUSTOMERS)["body"], "retired": True, "links": []})
    catalog.put("document", {"repository": "example-org/knowledge-base", "path": "findings/orders.md", "retired": True})
    result = okf.export(catalog, str(out))
    assert result["removed"] == ["documents/example-org/knowledge-base/findings/orders.md", "tables/shop.sales.customers.md"]
    after = tree(out)
    assert not (out / "documents").exists() and "tables/README.md" in after and "glossary/gross.md" in after
    assert yaml.safe_load(after["index.md"].decode()[4:].split("\n---\n")[0]) == {"okf_version": "0.3", "title": "Shop analytics", "license": "CC-BY-4.0",
                                                                                 "description": okf.ROOT["description"]}
    assert after["glossary/net-revenue.md"] == before["glossary/net-revenue.md"] and after["tables/shop.sales.orders.md"] != before["tables/shop.sales.orders.md"]
    assert "References `shop.sales.customers.id`." in after["tables/shop.sales.orders.md"].decode()  # named, and not linked to a file that is not there


def test_a_definition_stands_for_its_copies_unless_they_are_asked_for(catalog, tmp_path):
    catalog.put("table", {"path": "core.hr.pay_lines", "description": "Pay lines, once per tenant"})
    for tenant in ("acme", "globex"):
        catalog.put("table", {"path": f"t-{tenant}.hr.pay_lines", "derived_from": [ORDERS]})
    catalog.set_instances("core.hr.pay_lines", ["t-{tenant}.hr.pay_lines"])
    okf.export(catalog, str(tmp_path / "bundle"))
    files = tree(tmp_path / "bundle")
    assert "tables/core.hr.pay_lines.md" in files and not [name for name in files if name.startswith("tables/t-")]
    assert "# Copies\n\n- 2 more, which this bundle leaves out: this file stands for them\n" in files["tables/core.hr.pay_lines.md"].decode()
    assert "- `t-acme.hr.pay_lines` (a copy of [`core.hr.pay_lines`](/tables/core.hr.pay_lines.md))" in files["tables/shop.sales.orders.md"].decode()

    okf.export(catalog, str(tmp_path / "copies"), copies=True)
    files = tree(tmp_path / "copies")
    assert "A copy of [`core.hr.pay_lines`](/tables/core.hr.pay_lines.md) for tenant acme." in files["tables/t-acme.hr.pay_lines.md"].decode()
    assert "- [`t-globex.hr.pay_lines`](/tables/t-globex.hr.pay_lines.md) (tenant globex)" in files["tables/core.hr.pay_lines.md"].decode()


def test_the_command_line_exports_and_refuses_a_folder_that_is_not_a_bundle(catalog, database, tmp_path, capsys):
    out = tmp_path / "bundle"
    assert main(["--database-url", database, "export", "okf", str(out)]) == 0
    assert capsys.readouterr().out == f"17 files in {out} (OKF 0.3): 17 written, 0 unchanged, 0 removed; 4 tables, 1 project, 1 term, 1 domain, 1 document\n"
    assert main(["--database-url", database, "export", "okf", str(out)]) == 0 and "0 written, 17 unchanged" in capsys.readouterr().out

    site = tmp_path / "site"
    site.mkdir()
    (site / "index.md").write_text("# My site\n")
    with pytest.raises(CatalogError, match="not an OKF bundle's index"):
        okf.export(catalog, str(site))
    assert tree(site) == {"index.md": b"# My site\n"}
    with pytest.raises(CatalogError, match="odcl export okf .* needs a database connection"):  # it writes files here, so not through a server
        through_server(None, operation("export_okf"), {"directory": str(out)})
