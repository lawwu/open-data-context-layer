"""What was measured of a table: its rows, its size and when its data last changed.

A table's definition is its entry; how much it holds and how fresh it is change with the data. So they are kept
here, beside the entry, and reading a table that grew is not a new revision of it. odcl measures nothing itself.
The BigQuery importer keeps what `tables.get` says of each table it reads (through Sounding, a free call), and
anything that can write a line of JSON per table can say the same:

    {"table": "core.sales.orders", "rows": 1204551, "bytes": 3400000000, "modified": "2026-12-08T06:10:00Z",
     "partitions": 730, "expires": null, "observed_at": "2026-12-09T07:00:00Z"}

A table as `sounding export` and `sounding describe` print it is read as it is (`fqn`, `num_rows`, `num_bytes`,
`num_partitions`, `storage`, and `harvested_at` as when it was observed). All of the numbers are optional, and one that is absent is unknown, never zero. A reading is kept when
it differs from the newest one for that table; one that finds the same only says the numbers still held
(`checked_at`). A table that is not registered is named in the result, not refused.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .store import Catalog, CatalogError, require, stamp

FIELDS = ("row_count", "bytes", "modified_at", "partitions", "expires_at", "storage")
UNITS = ("B", "KB", "MB", "GB", "TB", "PB")


def _when(value, where: str, field: str) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        when = value
    else:
        try:
            when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise CatalogError("measurements", f"{where}: {field} {value!r} is not a time") from None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _whole(value, where: str, field: str) -> int | None:
    require(value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0), "measurements", f"{where}: {field} is a count")
    return value


def _first(row: dict, *names):
    return next((row[n] for n in names if row.get(n) is not None), None)


def reading(row: dict, where: str = "a reading") -> dict:
    """One reading in the catalog's words, from a row in odcl's or in Sounding's."""
    require(isinstance(row, dict), "measurements", f"{where} is not an object")
    storage = row.get("storage")
    require(storage is None or (isinstance(storage, dict) and all(isinstance(v, int) and not isinstance(v, bool) for v in storage.values())),
            "measurements", f"{where}: storage is an object of byte counts")
    return {"entry": str(_first(row, "entry", "table", "fqn") or "").strip(),
            "row_count": _whole(_first(row, "rows", "num_rows"), where, "rows"), "bytes": _whole(_first(row, "bytes", "num_bytes"), where, "bytes"),
            "modified_at": _when(row.get("modified"), where, "modified"), "partitions": _whole(_first(row, "partitions", "num_partitions"), where, "partitions"),
            "expires_at": _when(row.get("expires"), where, "expires"), "storage": storage or None,
            "observed_at": _when(_first(row, "observed_at", "harvested_at"), where, "observed_at")}


def record(catalog: Catalog, rows: list[dict], source: str) -> dict:
    """Keep readings of tables from one source, all or none: `added` where the numbers differ from the newest kept
    for that table, `unchanged` where they are the same, `empty` where a row says no number at all."""
    from psycopg.types.json import Jsonb
    catalog.allow("importer")
    require(isinstance(source, str) and source.strip(), "source", "Name where the readings come from, such as bigquery")
    require(isinstance(rows, list), "measurements", "Readings are a list of objects, one per table")
    now, wanted, unresolved, empty = datetime.now(timezone.utc), {}, [], 0
    for n, row in enumerate(rows, 1):
        said = reading(row, f"reading {n}")
        require(said["entry"], "measurements", f"reading {n}: name its table")
        if all(said[f] is None for f in FIELDS):
            empty += 1
            continue
        try:
            key = catalog.resolve(said["entry"], ("table",))
        except CatalogError:
            unresolved.append(said["entry"])
            continue
        said["observed_at"] = said["observed_at"] or now
        wanted.setdefault(key, {})[said["observed_at"]] = {**said, "source": source.strip()[:100], "recorded_by": catalog.actor}
    out = {"added": 0, "unchanged": 0}
    db = catalog.db

    def same(a, b):
        return a is not None and all(a[f] == b[f] for f in FIELDS)

    def save(key, sample, times):
        db.execute("""INSERT INTO table_measurements (entry_key, source, row_count, bytes, modified_at, partitions, expires_at, storage,
                                                      observed_at, checked_at, recorded_by, confirmations)
                      VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                   (key, sample["source"], sample["row_count"], sample["bytes"], sample["modified_at"], sample["partitions"], sample["expires_at"],
                    Jsonb(sample["storage"]) if sample["storage"] else None, times[0], times[-1], sample["recorded_by"], times[1:-1]))

    with db.transaction():
        catalog._lock_entries(wanted)
        newest = {r["entry_key"]: r for r in db.execute(
            "SELECT DISTINCT ON (entry_key) * FROM table_measurements WHERE entry_key = ANY(%s) ORDER BY entry_key, checked_at DESC, id DESC", (sorted(wanted),))}
        for key, incoming in wanted.items():
            before = newest.get(key)
            if len(incoming) == 1 and (not before or min(incoming) > before["checked_at"]):
                when, sample = next(iter(incoming.items()))
                if before and same(before, sample):
                    db.execute("""UPDATE table_measurements SET checked_at = %s,
                                  confirmations = CASE WHEN observed_at = checked_at THEN confirmations ELSE array_append(confirmations, checked_at) END
                                  WHERE id = %s""", (when, before["id"]))
                    out["unchanged"] += 1
                else:
                    save(key, sample, [when])
                    out["added"] += 1
                continue

            # Replay the known observations in time order only for backfills, corrections and batches.
            points = {}
            for r in db.execute("SELECT * FROM table_measurements WHERE entry_key = %s ORDER BY id", (key,)):
                for at in [r["observed_at"], *r["confirmations"], r["checked_at"]]:
                    points[at] = r
            groups: list[tuple[dict, list]] = []
            changed = False
            for at in sorted(points.keys() | incoming.keys()):
                previous = groups[-1][0] if groups else None
                sample = points.get(at)
                if at in incoming:
                    repeated = same(sample, incoming[at])
                    if not repeated:
                        sample = incoming[at]
                        changed = True
                    out["unchanged" if repeated or same(previous, sample) else "added"] += 1
                assert sample is not None
                if same(previous, sample):
                    groups[-1][1].append(at)
                else:
                    groups.append((sample, [at]))
            if changed:
                db.execute("DELETE FROM table_measurements WHERE entry_key = %s", (key,))
                for sample, times in groups:
                    save(key, sample, times)
    return {**out, "empty": empty, "unresolved": sorted(set(unresolved))}


def _view(r: dict) -> dict:
    return {"rows": r["row_count"], "bytes": r["bytes"], "modified": stamp(r["modified_at"]) if r["modified_at"] else None, "partitions": r["partitions"],
            "expires": stamp(r["expires_at"]) if r["expires_at"] else None, "storage": r["storage"], "observed_at": stamp(r["observed_at"]),
            "checked_at": stamp(r["checked_at"]), "source": r["source"]}


def latest(catalog: Catalog, keys: list[str]) -> dict[str, dict]:
    """The newest reading of each of these tables that has one."""
    if not keys:
        return {}
    return {r["entry_key"]: _view(r) for r in catalog.db.execute(
        "SELECT DISTINCT ON (entry_key) * FROM table_measurements WHERE entry_key = ANY(%s) ORDER BY entry_key, checked_at DESC, id DESC", (list(keys),))}


def annotate(catalog: Catalog, summaries: list[dict]) -> list[dict]:
    """Say on each table of a list what was last measured of it (`measured`: rows, bytes, modified, observed_at)."""
    found = latest(catalog, [s["key"] for s in summaries if s.get("kind") == "table"])
    for s in summaries:
        if s["key"] in found:
            s["measured"] = {k: found[s["key"]][k] for k in ("rows", "bytes", "modified", "observed_at")}
    return summaries


def for_entry(catalog: Catalog, name: str, limit: int = 30) -> dict:
    """What was measured of a table (a column answers for its table): the newest reading, then the ones before it,
    newest first. Each reading is a time the numbers were found to differ."""
    key = catalog.resolve(name, ("table", "column"))
    table = catalog._heads([key])[key]["body"]["table"] if key.startswith("column:") else key
    limit = max(1, min(int(limit or 30), 500))
    rows = [_view(r) for r in catalog.db.execute("SELECT * FROM table_measurements WHERE entry_key = %s ORDER BY checked_at DESC, id DESC LIMIT %s", (table, limit + 1))]
    return {"key": table, "measured": rows[0] if rows else None, "history": rows[:limit], "more": len(rows) > limit}


def size(count: int | None) -> str | None:
    """A byte count for a person: 3.4 GB."""
    if count is None:
        return None
    value, unit = float(count), 0
    while value >= 1000 and unit < len(UNITS) - 1:
        value, unit = value / 1000, unit + 1
    return f"{value:.0f} {UNITS[unit]}" if unit == 0 or value >= 100 else f"{value:.1f} {UNITS[unit]}"


def line(m: dict | None) -> str:
    """One reading in a line: 1,204,551 rows · 3.4 GB · modified 2026-12-08."""
    if not m:
        return ""
    return " · ".join(x for x in (f"{m['rows']:,} rows" if m.get("rows") is not None else None, size(m.get("bytes")),
                                  f"modified {m['modified'][:10]}" if m.get("modified") else None) if x)
