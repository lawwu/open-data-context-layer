"""How much tables are used, from the query-job history already synced (`odcl sync bigquery-jobs`).

A read is one job that reported reading the table; a script and the statements inside it count once. Popularity
says a table is queried, and how many different query shapes read it; it does not say who asked, which the job
history does not keep. Tables read by the same jobs are "read with" each other, which is how people find what to
join a table to.

Reads are counted by whole UTC days: "the last 30 days" is today and the 30 days before it. The counts come from
`table_reads`, one row for each table and day, which `refresh` rebuilds after a sync of the job history, so a list of
ten thousand tables is ranked without reading a month of jobs. A script that runs past midnight counts on both days.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from .store import Catalog, CatalogError, now, require, stamp

WINDOW = timedelta(days=30)

# One row for each table and UTC day: the top-level jobs that read it (a script and its statements are one), and the
# newest of them. Migration 0020 fills `table_reads` with the same query.
DAILY = """
    SELECT lower(t.table_key), (j.created_at AT TIME ZONE 'UTC')::date, count(DISTINCT (j.execution_project, coalesce(j.parent_job_id, j.job_id))), max(j.created_at)
    FROM query_tables t JOIN query_jobs j USING (execution_project, location, job_id)
    WHERE t.role = 'read' AND j.created_at >= %(since)s GROUP BY 1, 2"""


def boost(reads: int) -> float:
    """How much a search match is lifted by its table's reads: 4 reads lift it 16%, 100 by 46%. Enough to order
    close matches, not to put a much-read table that barely matches above one that matches well."""
    return 1 + 0.1 * math.log1p(reads)


def _since(since) -> datetime:
    """The start of the UTC day a window opens on."""
    since = now() - since if isinstance(since, timedelta) else since
    if not isinstance(since, datetime) or since.tzinfo is None:
        raise CatalogError("since", "since is a span of time or a moment with a time zone")
    return since.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def refresh(catalog: Catalog, since: datetime | None = None) -> None:
    """Count the reads again for every day from the one `since` falls on (every day, without it). The job history's
    sync calls this for the window it read; nothing else writes jobs."""
    start = _since(since) if since else datetime(1970, 1, 1, tzinfo=timezone.utc)
    with catalog.db.transaction():
        catalog.db.execute("DELETE FROM table_reads WHERE day >= %s", (start.date(),))
        catalog.db.execute("INSERT INTO table_reads (path, day, reads, last_read)" + DAILY, {"since": start})


def counts(catalog: Catalog, tables: list[str], since=WINDOW) -> dict[str, int]:
    """For each table key, how many jobs read it since `since`: what lists and search rank by."""
    paths = {t.removeprefix("table:").lower(): t for t in tables}
    out = dict.fromkeys(tables, 0)
    if paths:
        for r in catalog.db.execute("SELECT path, sum(reads)::bigint AS reads FROM table_reads WHERE day >= %s AND path = ANY(%s) GROUP BY path",
                                    (_since(since).date(), list(paths))):
            out[paths[r["path"]]] = r["reads"]
    return out


def _shapes(catalog: Catalog, paths: list[str], since: datetime) -> dict[str, int]:
    """How many query shapes read each path since `since`. Shapes do not add up over days, so they are counted from
    the jobs: for the few tables a page shows, not for a whole list."""
    return {r["path"]: r["shapes"] for r in catalog.db.execute("""
        SELECT lower(t.table_key) AS path, count(DISTINCT j.pattern_id) AS shapes
        FROM query_tables t JOIN query_jobs j USING (execution_project, location, job_id)
        WHERE t.role = 'read' AND lower(t.table_key) = ANY(%s) AND j.created_at >= %s GROUP BY 1""", (paths, since))}


def reads(catalog: Catalog, tables: list[str], since=WINDOW) -> dict[str, dict]:
    """For each table key: how many jobs read it since `since`, through how many query shapes, and when last."""
    paths = {t.removeprefix("table:").lower(): t for t in tables}
    out: dict[str, dict] = {t: {"reads": 0, "shapes": 0, "last_read": None} for t in tables}
    if not paths:
        return out
    start = _since(since)
    shapes = _shapes(catalog, list(paths), start)
    for r in catalog.db.execute("SELECT path, sum(reads)::bigint AS reads, max(last_read) AS last FROM table_reads WHERE day >= %s AND path = ANY(%s) GROUP BY path",
                                (start.date(), list(paths))):
        out[paths[r["path"]]] = {"reads": r["reads"], "shapes": shapes.get(r["path"], 0), "last_read": stamp(r["last"])}
    return out


def read_with(catalog: Catalog, table: str, since=WINDOW, limit: int = 10) -> list[dict]:
    """The tables most often read by the same jobs as this one, with how many jobs read both."""
    try:
        path = catalog.resolve(table, ("table",))[6:]
    except CatalogError:  # a table the job history knows and the catalog does not
        path = table.strip().removeprefix("table:")
    # from the jobs that read this table to everything those jobs (a script, with its statements) read: never from every job
    rows = catalog.db.execute("""
        WITH mine AS (
          SELECT DISTINCT j.execution_project, coalesce(j.parent_job_id, j.job_id) AS job
          FROM query_tables t JOIN query_jobs j USING (execution_project, location, job_id)
          WHERE t.role = 'read' AND lower(t.table_key) = %(path)s AND j.created_at >= %(since)s),
        theirs AS (
          SELECT m.execution_project, m.job, j.location, j.job_id FROM mine m
          JOIN query_jobs j ON j.execution_project = m.execution_project AND j.job_id = m.job AND j.created_at >= %(since)s
          UNION
          SELECT m.execution_project, m.job, j.location, j.job_id FROM mine m
          JOIN query_jobs j ON j.execution_project = m.execution_project AND j.parent_job_id = m.job AND j.created_at >= %(since)s)
        SELECT lower(t.table_key) AS path, count(DISTINCT (o.execution_project, o.job)) AS together
        FROM theirs o JOIN query_tables t ON t.execution_project = o.execution_project AND t.location = o.location AND t.job_id = o.job_id AND t.role = 'read'
        WHERE lower(t.table_key) <> %(path)s GROUP BY 1 ORDER BY together DESC, path LIMIT %(limit)s""",
                              {"since": _since(since), "path": path.lower(), "limit": limit}).fetchall()
    known = catalog.history.known(f"table:{r['path']}" for r in rows)
    return [{"table": r["path"], "key": f"table:{r['path']}" if f"table:{r['path']}" in known else None, "jobs": r["together"]} for r in rows]


def popular(catalog: Catalog, since=WINDOW, limit: int = 50) -> list[dict]:
    """The tables read by the most jobs since `since`, registered or not."""
    require(isinstance(limit, int) and 1 <= limit <= 1000, "limit", "limit is between 1 and 1000")
    start = _since(since)
    rows = catalog.db.execute("""SELECT path, sum(reads)::bigint AS reads, max(last_read) AS last FROM table_reads WHERE day >= %s
                                 GROUP BY path ORDER BY reads DESC, path LIMIT %s""", (start.date(), limit)).fetchall()
    shapes = _shapes(catalog, [r["path"] for r in rows], start) if rows else {}
    known = catalog.history.known(f"table:{r['path']}" for r in rows)
    return [{"table": r["path"], "key": f"table:{r['path']}" if f"table:{r['path']}" in known else None, "reads": r["reads"],
             "shapes": shapes.get(r["path"], 0), "last_read": stamp(r["last"])} for r in rows]
