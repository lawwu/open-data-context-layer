"""BigQuery into the catalog: table schemas as entries, and query-job history as evidence of use.

Every BigQuery call goes through Sounding (`sounding.source`), which uses only free calls: `tables.get` for
schemas and `jobs.list` for jobs. This module decides what the catalog keeps: one row per job however often a
window is read, what each job reported reading and writing, and a query's shape with its literals removed.

A job reading a table is evidence that the table was queried. It says nothing about which fields a model used.
"""
from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import runs, store
from .lineage import MAX_SQL, template  # noqa: F401 - the SQL shape is shared with the OpenLineage importer
from .store import Catalog, CatalogError, reference_entries, require

try:
    from sounding import source
    from sounding.errors import SoundingError, public_error
except ImportError as e:  # pragma: no cover - depends on the installation
    raise CatalogError("bigquery", "The BigQuery importer needs Sounding: install open-data-context-layer[bigquery]") from e

SOURCE = "bigquery.jobs"
EVERYWHERE = "*"  # jobs.list answers for every location of a project at once
BACKFILL = timedelta(days=7)
OVERLAP = runs.BIGQUERY_OVERLAP
HISTORY = timedelta(days=180)  # how long BigQuery keeps jobs
MONITORING_LABELS = ("sounding_action", "odcl_action")  # jobs a metadata collector ran are not use of the data
DECORATOR = re.compile(r"[@$].*$")  # table@1788314400000 reads the table as of a time; table$20260901 names one partition


def client(project: str | None = None):
    from google.cloud import bigquery
    return bigquery.Client(project=project)


@contextmanager
def reading():
    """Turn a refusal from Google or Sounding into one the catalog reports, without the request's details."""
    from google.api_core.exceptions import GoogleAPIError
    from google.auth.exceptions import GoogleAuthError
    try:
        yield
    except (SoundingError, GoogleAPIError, GoogleAuthError) as e:
        raise CatalogError("bigquery", public_error(e)[0]) from None


# ---- schemas -------------------------------------------------------------------------------------------------
def table_entries(found: dict) -> list[tuple[str, dict]]:
    """(kind, payload) entries for one table Sounding read: the table, then every field by dotted path.

    Only what defines the table is kept. Row counts, sizes and modification times change with the data and
    would make every import a new revision: `measured` keeps those beside the entry instead."""
    table = found["table"]
    snapshot = (table["resource"].get("snapshotDefinition") or {}).get("snapshotTime")
    where = {"fqn": table["fqn"], "location": table.get("location"), "base_table": table.get("base_table"),
             "base_kind": table.get("base_kind"), "snapshot_time": snapshot, "partitioning": table.get("partitioning"),
             "clustering": table.get("clustering"),
             "require_partition_filter": table.get("require_partition_filter") or None}
    entries = [("table", {"path": table["fqn"], "description": (table.get("description") or "")[:4000] or None, "system": "bigquery",
                          "type": (table.get("type") or "table").lower(), "source": {"bigquery": {k: v for k, v in where.items() if v is not None}}})]
    for column in found["columns"]:
        entries.append(("column", {"table": "table:" + table["fqn"], "name": column["path"], "dtype": column["type"],
                                   "description": (column.get("description") or "")[:4000] or None,
                                   "source": {"bigquery": {"path": column["path"], "mode": column["mode"]}}}))
    return entries


def import_tables(catalog: Catalog, tables: list[str], *, client) -> dict:
    """Register these BigQuery tables and their columns as they are defined now. All of them, or none.

    What other importers said about the same tables, such as how Dataform computes a column, is kept."""
    require(tables, "tables", "Name at least one table as project.dataset.table")
    with reading():
        found = [source.table(fqn, client=client) for fqn in tables]
    entries = [entry for table in found for entry in table_entries(table)]
    # foreign keys (BigQuery's unenforced table constraints) become references, once every column read is registered
    keys = [(t["table"]["fqn"], a, f"column:{fk['references']}.{b}".lower()) for t in found for fk in t["table"].get("foreign_keys") or []
            if fk.get("references") for a, b in fk["columns"]]
    registering = {f"{p['table'].replace('table:', 'column:', 1)}.{p['name']}".lower() for kind, p in entries if kind == "column"}
    references, unresolved = reference_entries(catalog, keys, registering)
    # a column these tables no longer have is withdrawn; other tables are not read, so no table is
    with catalog.importing("bigquery", tables=[t["table"]["fqn"] for t in found]) as imp:
        imp.extend(entries + references)
        imp.unresolved(*unresolved)
    from . import measurements
    measurements.record(catalog, measured(found), "bigquery")
    return imp.result


def measured(found: list[dict]) -> list[dict]:
    """What `tables.get` said of each table that changes with its data: rows, bytes, when it was last modified."""
    return [{"table": t["fqn"], "rows": t.get("num_rows"), "bytes": t.get("num_bytes"), "modified": t.get("modified"), "partitions": t.get("num_partitions"),
             "expires": t.get("expires"), "storage": t.get("storage")} for t in (f["table"] for f in found)]


def snapshot(fqn: str, *, client) -> dict:
    """What BigQuery says about a table snapshot, in the shape `builds.record_handoff` checks."""
    with reading():
        found = source.table(fqn, client=client)
    table = found["table"]
    return {"table": table["fqn"], "kind": table.get("base_kind") or table.get("type"), "base_table": table.get("base_table"),
            "snapshot_time": (table["resource"].get("snapshotDefinition") or {}).get("snapshotTime"),
            "schema": [c["path"] for c in found["columns"] if "." not in c["path"]]}


# ---- job history ---------------------------------------------------------------------------------------------
def _store_job(db, record: dict, shape: str | None, capture: bool) -> bool:
    """Keep one job. Answers whether it is new. A finished job is never replaced by an unfinished reading of it."""
    gaps = [] if record["referenced_tables"] else ["no_table_references"]
    pattern = None
    if capture and shape is None:
        gaps.append("template_unavailable")
    elif capture and shape is not None:
        pattern = next(db.execute("INSERT INTO query_patterns (scope, template_digest, template) VALUES (%s, %s, %s) "
                             "ON CONFLICT (scope, template_digest) DO UPDATE SET template = excluded.template RETURNING id",
                             (record["project"], hashlib.sha256(shape.encode()).hexdigest(), shape)))["id"]
    done = runs.finished_sql("bigquery")
    kept = db.execute(f"""
        INSERT INTO query_jobs (execution_project, location, job_id, parent_job_id, created_at, started_at, ended_at, state, statement_type,
                                error_reason, cache_hit, processed_bytes, billed_bytes, slot_ms, pattern_id, gaps)
        VALUES (%(project)s, %(location)s, %(job_id)s, %(parent_job_id)s, %(created)s, %(started)s, %(ended)s, %(state)s, %(statement_type)s,
                %(error_reason)s, %(cache_hit)s, %(processed_bytes)s, %(billed_bytes)s, %(slot_ms)s, %(pattern)s, %(gaps)s)
        ON CONFLICT (execution_project, location, job_id) DO UPDATE SET
          parent_job_id = excluded.parent_job_id, started_at = excluded.started_at, ended_at = excluded.ended_at, state = excluded.state,
          statement_type = excluded.statement_type, error_reason = excluded.error_reason, cache_hit = excluded.cache_hit,
          processed_bytes = excluded.processed_bytes, billed_bytes = excluded.billed_bytes, slot_ms = excluded.slot_ms,
          pattern_id = COALESCE(excluded.pattern_id, query_jobs.pattern_id), gaps = excluded.gaps, observed_at = now()
        WHERE query_jobs.state NOT IN {done} OR excluded.state IN {done}
        RETURNING (xmax = 0) AS added""", record | {"pattern": pattern, "gaps": gaps}).fetchone()
    if kept is None:
        return False
    job = (record["project"], record["location"], record["job_id"])
    # a time-travel or partition decorator is how the table was read, not another table
    tables = [(*job, table, "read", "jobs.list referencedTables") for table in sorted({DECORATOR.sub("", t) for t in record["referenced_tables"]})]
    succeeded = runs.succeeded("bigquery", record["state"], record["error_reason"])
    if succeeded and record["destination_table"] and not record["destination_temporary"]:
        tables.append((*job, DECORATOR.sub("", record["destination_table"]), "write", "jobs.list destinationTable"))
    db.execute("DELETE FROM query_tables WHERE execution_project = %s AND location = %s AND job_id = %s", job)
    with db.cursor() as cursor:
        cursor.executemany("INSERT INTO query_tables (execution_project, location, job_id, table_key, role, evidence) VALUES (%s, %s, %s, %s, %s, %s)", tables)
    return kept["added"]


def sync_jobs(catalog: Catalog, project: str, *, client, since: datetime | None = None, until: datetime | None = None,
              backfill: timedelta = BACKFILL, overlap: timedelta = OVERLAP, sql: str = "templates") -> dict:
    """Read the query jobs an execution project created since the last finished window, and keep each once.

    The first read goes back `backfill`. Later reads start `overlap` before the last finished window ended, or
    at the oldest job still unfinished, whichever is earlier. Each page of jobs is committed together. The
    window is recorded as finished only after its last page, so an interrupted read is simply read again.

    With `since`, exactly the window from `since` to `until` is read, such as the minutes a pipeline task ran. Its
    jobs and coverage are kept, but the incremental cursor stays where the last regular sync ended.

    `sql` is "templates" (keep each query's shape, without literals) or "none" (do not ask BigQuery for SQL)."""
    catalog.allow("importer")
    require(sql != "full", "sql", "Keeping original SQL text is not offered yet: it needs its own access rules. Use templates or none")
    require(sql in ("templates", "none"), "sql", "sql is templates or none")
    require(isinstance(project, str) and project.strip(), "project", "Name the project the jobs ran in")
    db, now = catalog.db, store.now()
    require(until is None or until.tzinfo is not None, "until", "until needs a time zone")
    until = min(until or now, now)  # no job is created later than now, and a later end would be recorded as read through
    explicit = since is not None
    require(not explicit or since.tzinfo is not None, "since", "since needs a time zone")
    cursor = None if explicit else db.execute("SELECT completed_until FROM sync_cursors WHERE source = %s AND execution_project = %s AND location = %s",
                        (SOURCE, project, EVERYWHERE)).fetchone()
    if cursor:
        unfinished = next(db.execute(f"SELECT min(created_at) AS oldest FROM query_jobs WHERE execution_project = %s AND state NOT IN {runs.finished_sql('bigquery')}",
                                (project,)))["oldest"]
        since = min(cursor["completed_until"] - overlap, unfinished or until)
    elif since is None:
        since = until - backfill
    since = max(since, until - HISTORY).astimezone(timezone.utc)
    require(since < until, "until", "since is not before until" if explicit else "until is before the window already read")
    counts = {"jobs": 0, "added": 0, "excluded": 0, "pages": 0}
    unreachable: set[str] = set()
    with reading():
        for page in source.job_pages(project, since, until, client=client, include_sql=sql == "templates"):
            with db.transaction():
                for record in page["jobs"]:
                    if any(label in record["labels"] for label in MONITORING_LABELS):
                        counts["excluded"] += 1
                        continue
                    counts["jobs"] += 1
                    counts["added"] += _store_job(db, record, template(record.get("sql")) if sql == "templates" else None, sql == "templates")
            counts["pages"] += 1
            unreachable.update(page["unreachable"])
    from .popularity import refresh
    refresh(catalog, since)  # the reads of each day this window touched, counted again for lists and search
    if not unreachable:
        db.execute("""INSERT INTO job_history_coverage VALUES (%s, tstzmultirange(tstzrange(%s, %s, '[)')))
                      ON CONFLICT (execution_project) DO UPDATE SET windows = job_history_coverage.windows + excluded.windows""",
                   (project, since, until))
    if not unreachable and not explicit:  # a location Google could not reach was not read, so the window is not finished
        db.execute("INSERT INTO sync_cursors (source, execution_project, location, completed_until) VALUES (%s, %s, %s, %s) "
                   "ON CONFLICT (source, execution_project, location) DO UPDATE SET "
                   "completed_until = GREATEST(sync_cursors.completed_until, excluded.completed_until), updated_at = now()",
                   (SOURCE, project, EVERYWHERE, until))
    return {"project": project, "since": store.stamp(since), "until": store.stamp(until), **counts, "sql": sql,
            "unreachable": sorted(unreachable), "finished": not unreachable, "window": "explicit" if explicit else "incremental"}
