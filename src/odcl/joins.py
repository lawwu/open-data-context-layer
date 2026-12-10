"""Joins someone measured: which columns two tables were joined on, and what the join did.

A foreign key (`references`) says a join is exact. Most joins people rely on are not declared anywhere: someone ran
a query, saw that 97% of the rows matched, and wrote it on a page. And some joins that look right do not work. A
join here holds that evidence:

    on           the column pairs, left = right; every left column is of one table, every right column of another
    works        false for a join that does not work, which is worth knowing before writing it again
    match_rate   the share of the left side's rows that found a match, 0 to 1 (or "97%")
    tenant       where it was measured, when the tables are copies kept per tenant
    query        the SQL that measured it
    measured     the date it was measured
    says         one line, such as why it fails or what to join on instead

A page says its joins in its odcl block (`joins:`, see `odcl.docs`); those are current while that revision of the
page is. `record` keeps one by hand or from an agent that measured it; it is current until a later one of the same
columns and tenant, or until it is retracted. Each column is pinned to the revision it had, so a join whose columns
were redefined since says so.
"""
from __future__ import annotations

from datetime import date, datetime

from psycopg.types.json import Jsonb

from .store import Catalog, CatalogError, require, stamp, text


def _rate(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        rate = float(value.strip().rstrip("%")) / 100 if isinstance(value, str) and value.strip().endswith("%") else float(value)
    except (TypeError, ValueError):
        rate = -1
    require(not isinstance(value, bool) and 0 <= rate <= 1, "match_rate", "match_rate is the share of rows that matched: 0 to 1, or a percentage like 97%")
    return rate


def _day(value) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise CatalogError("measured", f"{value!r} is not a date: write 2026-11-02") from None


def pairs(on) -> list[tuple[str, str]]:
    """The column pairs of a join as written: "left = right" strings, [left, right] lists, or one of either."""
    if isinstance(on, str) or (isinstance(on, (list, tuple)) and len(on) == 2 and all(isinstance(x, str) and "=" not in x for x in on)):
        on = [on]
    require(isinstance(on, (list, tuple)) and 0 < len(on) <= 20, "on", "A join is on one to twenty column pairs, each written left = right")
    out = []
    for pair in on:
        if isinstance(pair, str):
            pair = [side.strip() for side in pair.split("=")]
        require(isinstance(pair, (list, tuple)) and len(pair) == 2 and all(isinstance(x, str) and x.strip() for x in pair), "on",
                "Each column pair of a join is written left = right")
        out.append((pair[0].strip(), pair[1].strip()))
    return out


def check(catalog: Catalog, join: dict) -> dict:
    """One join as given, checked: its columns resolved and pinned, its fields in the shape they are kept in. `said`
    is the part a page's revision keeps, without the pins."""
    from .tenants import named
    require(isinstance(join, dict), "joins", "A join is an object: on, works, match_rate, tenant, query, measured, says")
    resolved = [(catalog.resolve(left, ("column",)), catalog.resolve(right, ("column",))) for left, right in pairs(join.get("on"))]
    require(len(set(resolved)) == len(resolved), "on", "A join names each column pair once")
    heads = catalog._heads({k for pair in resolved for k in pair})
    sides = [{heads[pair[n]]["body"]["table"] for pair in resolved} for n in (0, 1)]
    require(all(len(side) == 1 for side in sides), "on", "A join is between two tables: every left column of one, every right column of the other")
    works = join.get("works", True)
    if isinstance(works, str):
        require(works.lower() in ("yes", "no", "true", "false"), "works", "works is yes or no")
        works = works.lower() in ("yes", "true")
    require(isinstance(works, bool), "works", "works is yes or no")
    measured = _day(join.get("measured"))
    said = {"on": [list(pair) for pair in resolved], "works": works, "match_rate": _rate(join.get("match_rate")),
            "tenant": named(catalog, text(join.get("tenant"), "tenant", 200, optional=True)), "query": text(join.get("query"), "query", 20_000, optional=True),
            "measured": measured.isoformat() if measured else None, "section": text(join.get("section"), "section", 200, optional=True),
            "says": text(join.get("says"), "says", 500, optional=True)}
    require(works or said["says"] or said["match_rate"] is not None, "says", "Say why the join does not work, or the match rate that shows it")
    return {"said": said, "left_table": sides[0].pop(), "right_table": sides[1].pop(),
            "pairs": [{"left": left, "right": right, "left_revision": heads[left]["id"], "right_revision": heads[right]["id"]} for left, right in resolved]}


def keep(catalog: Catalog, joins: list[dict], document: tuple[str, str] | None = None) -> list[int]:
    """Store checked joins, said by a revision of a document or by the caller."""
    ids = []
    for j in joins:
        said = j["said"]
        ids.append(next(catalog.db.execute(
            """INSERT INTO joins (left_table, right_table, pairs, outcome, match_rate, tenant, query, measured_on, says, document_key, document_revision,
                                  section, recorded_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (j["left_table"], j["right_table"], Jsonb(j["pairs"]), "works" if said["works"] else "fails", said["match_rate"], said["tenant"], said["query"],
             said["measured"], said["says"], *(document or (None, None)), said["section"] if document else None, catalog.actor)))["id"])
    return ids


def record(catalog: Catalog, on, *, works=True, match_rate=None, tenant=None, query=None, measured=None, says=None) -> dict:
    """Keep a join someone measured. Measured today unless it says when."""
    catalog.allow("editor")
    with catalog.db.transaction():
        join = check(catalog, {"on": on, "works": works, "match_rate": match_rate, "tenant": tenant, "query": query,
                               "measured": measured or date.today().isoformat(), "says": says})
        [made] = keep(catalog, [join])
    return next(j for j in for_entry(catalog, join["left_table"], join["said"]["tenant"]) if j["id"] == made)


def retract(catalog: Catalog, join: int) -> dict:
    """Take back a join recorded by hand. It is kept, marked as retracted, and no longer shown. A join a page says is
    taken back by changing the page."""
    catalog.allow("editor")
    require(isinstance(join, int) and not isinstance(join, bool), "join", "Name the join by its number")
    with catalog.db.transaction():
        row = catalog.db.execute("SELECT * FROM joins WHERE id = %s FOR UPDATE", (join,)).fetchone()
        if row is None:
            raise CatalogError("not_found", f"No join {join}")
        require(row["document_key"] is None, "join", f"Join {join} is said by {row['document_key']}: change the page and import it again")
        require(row["retracted_at"] is None, "join", f"Join {join} was already retracted")
        catalog.db.execute("UPDATE joins SET retracted_by = %s, retracted_at = now() WHERE id = %s", (catalog.actor, join))
    return {"join": join, "retracted": True, "left_table": row["left_table"], "right_table": row["right_table"]}


def standing(catalog: Catalog, tables: list[str]) -> list[dict]:
    """The rows of the joins on any of these tables as they stand now, newest first: a page's while that revision is
    its head, and of those recorded by hand the newest of the same columns and tenant, unless retracted."""
    rows = catalog.db.execute("""SELECT j.*, d.body ->> 'title' AS title FROM joins j
                                 LEFT JOIN entries e ON e.key = j.document_key LEFT JOIN revisions d ON d.id = e.head_revision
                                 WHERE (j.left_table = ANY(%s) OR j.right_table = ANY(%s)) AND j.retracted_at IS NULL
                                   AND (j.document_key IS NULL OR e.head_revision = j.document_revision)
                                 ORDER BY j.recorded_at DESC, j.id DESC""", (tables, tables)).fetchall()
    latest, found = set(), []
    for r in rows:
        columns = tuple((p["left"], p["right"]) for p in r["pairs"])
        if r["document_key"] is None:
            if (columns, r["tenant"]) in latest:
                continue
            latest.add((columns, r["tenant"]))
        found.append(r)
    return found


def view(catalog: Catalog, rows: list[dict]) -> list[dict]:
    """Join rows as they are answered. `changed_since`: a column of the join was redefined after it was recorded."""
    heads = catalog._heads({p[side] for r in rows for p in r["pairs"] for side in ("left", "right")})
    return [{"id": r["id"], "left_table": r["left_table"], "right_table": r["right_table"],
             "on": [{"left": p["left"], "right": p["right"]} for p in r["pairs"]], "works": r["outcome"] == "works", "match_rate": r["match_rate"],
             "tenant": r["tenant"], "query": r["query"], "measured": r["measured_on"].isoformat() if r["measured_on"] else None, "says": r["says"],
             "document": r["document_key"], "title": r["title"], "section": r["section"], "recorded_by": r["recorded_by"], "recorded_at": stamp(r["recorded_at"]),
             "changed_since": any(heads[p[side]]["id"] != p[f"{side}_revision"] for p in r["pairs"] for side in ("left", "right"))} for r in rows]


def for_entry(catalog: Catalog, name: str, tenant: str | None = None) -> list[dict]:
    """The joins measured on a table, or through a column, as they stand now: the ones that do not work first, then
    the most recently measured. `changed_since`: a column of the join was redefined after it was recorded.

    A copy of a definition also gets the definition's joins, those measured for every tenant and for its own, marked
    `from_definition`. A definition gets the joins measured for every tenant; those of single tenants are rolled up in
    its `tenants` (see `odcl.tenants`), and `tenant` adds that tenant's, with the ones on its registered copy."""
    from .tenants import clean, named, sources
    key, tenant = catalog.resolve(name, ("table", "column")), named(catalog, tenant)
    body = catalog._required_head(key)["body"]
    table = body["table"] if body["kind"] == "column" else key
    found = sources(catalog, [key, table], tenant)
    through = {s["key"]: s for s in reversed(found[table])}  # the tables whose joins count here, the entry's own last so it wins
    columns = {s["key"] for s in found[key]}
    out = []
    for j in view(catalog, standing(catalog, list(through))):
        sides = [through[t] for t in (j["left_table"], j["right_table"]) if t in through]
        source = next((side for side in sides if side["via"] is None), sides[0])
        measured_in = clean(j["tenant"])
        if source["tenants"] is not None and measured_in not in source["tenants"]:
            continue
        if body["kind"] == "column" and not any(c in (p["left"], p["right"]) for p in j["on"] for c in columns):
            continue
        out.append({**j, **({"from_definition": True} if source["via"] == "definition" else {})})
    return sorted(out, key=lambda j: (j["works"], -(date.fromisoformat(j["measured"]).toordinal() if j["measured"] else 0), -j["id"]))
