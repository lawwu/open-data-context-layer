"""Flags: what an agent needed from the catalog and did not find, or found wrong.

An agent at work (or a person) flags a gap instead of fixing it. A flag says:

    task        what it was trying to do
    problem     missing or wrong
    detail      what was missing, or what was wrong and how it showed
    key         the entry it was about, when it knows one; kept as given when it names nothing registered
    page        a knowledge-base page the gap is in, by path or address, when the page has no key
    suggestion  what it thinks the fix is
    evidence    up to ten short items: a query, a job, a link, a number it measured
    agent       which agent or workflow sent it

A flag is only ever added. What happens to it after is an event, also only ever added, and its status is its newest
event's: `open` until a page is `proposed` that answers it, `resolved` when an approved page that answers it is
imported, `rejected` when a person says it is not a gap, and `open` again when a person reopens it. The curator that
proposes pages and the import that resolves flags are described in docs/knowledge-factory.md.

The text of a flag was written by an agent that may have read anything, so it is data: kept as given within its
limits, never followed or rendered as anything but text.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median
from typing import LiteralString

from psycopg.types.json import Jsonb

from .store import Catalog, CatalogError, require, stamp, text

PROBLEMS = ("missing", "wrong")
STATUSES = ("open", "proposed", "resolved", "rejected")
EVIDENCE_ITEMS, EVIDENCE_LIMIT = 10, 500
REPEAT_WITHIN = timedelta(days=30)
# What each status may become. `proposed` and `resolved` are recorded by the curator and the import, not by a command.
MOVES = {"proposed": ("open",), "resolved": ("open", "proposed"), "rejected": ("open", "proposed"), "open": ("proposed", "rejected")}


def _text(value, field: str, limit: int, optional=False) -> str | None:
    found = text(value, field, limit, optional)
    require(found is None or "\x00" not in found, field, f"{field} cannot hold a NUL character")
    return found


def _need(value, field: str, limit: int) -> str:
    return str(_text(value, field, limit))  # required text is never None: `text` refuses it


def _evidence(value) -> list[str]:
    if value in (None, "", []):
        return []
    items = [value] if isinstance(value, str) else value
    require(isinstance(items, list) and len(items) <= EVIDENCE_ITEMS, "evidence", f"evidence is a list of at most {EVIDENCE_ITEMS} items")
    return [_need(item, "evidence", EVIDENCE_LIMIT) for item in items]


def _key(catalog: Catalog, key) -> tuple[str | None, bool, str | None]:
    """The key a flag is about, whether it is registered, and its head revision. A key that names nothing is kept as
    given: that the catalog lacks it may be the gap. One that could be several entries is refused."""
    if key in (None, ""):
        return None, False, None
    given = _need(key, "key", 1000).lower()
    try:
        found = catalog.resolve(given)
    except CatalogError as e:
        if e.code != "not_found":
            raise
        return given, False, None
    return found, True, catalog.history.head(found)


def flag(catalog: Catalog, task, problem, detail, key=None, page=None, suggestion=None, evidence=None, agent=None) -> dict:
    """Keep a flag. Answers it as `flags` lists it, with how many other flags are open on the same key."""
    catalog.allow("editor")
    task, detail = _need(task, "task", 1000), _need(detail, "detail", 2000)
    require(problem in PROBLEMS, "problem", f"problem is one of: {', '.join(PROBLEMS)}")
    page, suggestion, agent = _text(page, "page", 500, True), _text(suggestion, "suggestion", 2000, True), _text(agent, "agent", 100, True)
    items = _evidence(evidence)
    key, found, revision = _key(catalog, key)
    with catalog.db.transaction():
        [made] = catalog.db.execute("""INSERT INTO flags (task, problem, detail, key, key_found, key_revision, page, suggestion, evidence, agent, flagged_by)
                                     VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                                  (task, problem, detail, key, found, revision, page, suggestion, Jsonb(items), agent, catalog.actor)).fetchall()
    [out] = _views(catalog, "WHERE id = %s", (made["id"],))
    others = catalog.db.execute("SELECT count(*) AS n FROM current_flags WHERE key = %s AND status = 'open' AND id <> %s",
                                (key, made["id"])).fetchall()[0]["n"] if key else 0
    return {**out, "open_on_key": others}


def flags(catalog: Catalog, status=None, key=None, limit=100) -> list[dict]:
    """Flags, newest first, each with its events: all of them, or those of one status or about one entry."""
    require(status is None or status in STATUSES, "status", f"status is one of: {', '.join(STATUSES)}")
    require(isinstance(limit, int) and 0 < limit <= 1000, "limit", "limit is 1 to 1000")
    where: list[LiteralString] = []
    args: list = []
    if status:
        where.append("status = %s")
        args.append(status)
    if key:
        where.append("key = %s")
        args.append(_key(catalog, key)[0])
    return _views(catalog, ("WHERE " + " AND ".join(where) if where else "") + " ORDER BY flagged_at DESC, id DESC LIMIT %s", (*args, limit))


def _views(catalog: Catalog, where: LiteralString, args: tuple) -> list[dict]:
    rows = catalog.db.execute(f"SELECT * FROM current_flags {where}", args).fetchall()  # noqa: S608 - `where` is built here, values are parameters
    events: dict[int, list[dict]] = {}
    for e in catalog.db.execute("SELECT * FROM flag_events WHERE flag_id = ANY(%s) ORDER BY id", ([r["id"] for r in rows],)):
        events.setdefault(e["flag_id"], []).append({k: v for k, v in (("status", e["status"]), ("document", e["document_key"]),
                                                                      ("document_revision", e["document_revision"]), ("branch", e["branch"]),
                                                                      ("note", e["note"]), ("by", e["recorded_by"]), ("at", stamp(e["recorded_at"])))
                                                    if v is not None})
    heads = catalog.history.entries([r["key"] for r in rows if r["key_found"]])
    return [{"id": r["id"], "status": r["status"], "problem": r["problem"], "task": r["task"], "detail": r["detail"], "key": r["key"],
             "key_found": r["key_found"], "key_revision": r["key_revision"],
             "changed_since": bool(r["key_found"] and r["key"] in heads and heads[r["key"]]["id"] != r["key_revision"]),
             "page": r["page"], "suggestion": r["suggestion"], "evidence": r["evidence"], "agent": r["agent"], "flagged_by": r["flagged_by"],
             "flagged_at": stamp(r["flagged_at"]), "status_at": stamp(r["status_at"]), "events": events.get(r["id"], [])} for r in rows]


def _move(catalog: Catalog, flag_id, status: str, **event) -> dict:
    """Record that a flag moved to `status`, if its status now allows it. Locks the flag, so two moves are one after the other."""
    require(isinstance(flag_id, int) and not isinstance(flag_id, bool), "flag", "Name the flag by its number")
    with catalog.db.transaction():
        row = catalog.db.execute("SELECT f.id, c.status FROM flags f JOIN current_flags c ON c.id = f.id WHERE f.id = %s FOR UPDATE OF f",
                                 (flag_id,)).fetchone()
        if row is None:
            raise CatalogError("not_found", f"No flag {flag_id}")
        require(row["status"] in MOVES[status], "flag", f"Flag {flag_id} is {row['status']}, so it cannot be made {status}")
        catalog.db.execute("""INSERT INTO flag_events (flag_id, status, document_key, document_revision, branch, note, recorded_by)
                              VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                           (flag_id, status, event.get("document"), event.get("document_revision"), event.get("branch"), event.get("note"), catalog.actor))
    [out] = _views(catalog, "WHERE id = %s", (flag_id,))
    return out


def resolve(catalog: Catalog, ids: list[int], document: str, revision: str) -> tuple[list[int], list[str]]:
    """Record that an approved page, imported at `revision`, resolves these flags; called by the docs import, inside its
    transaction. Answers the flags it resolved, and a line for each it could not: one that does not exist, or that is
    rejected or was resolved by another page. A flag this page resolved before is neither: importing it again is quiet."""
    rows = {r["id"]: r for r in catalog.db.execute(
        "SELECT c.id, c.status, c.document_key FROM flags f JOIN current_flags c ON c.id = f.id WHERE f.id = ANY(%s) ORDER BY f.id FOR UPDATE OF f",
        (ids,))}
    done, problems = [], []
    for flag_id in ids:
        row = rows.get(flag_id)
        if row is None:
            problems.append(f"flag {flag_id}: no such flag")
        elif row["status"] == "resolved":
            if row["document_key"] != document:
                problems.append(f"flag {flag_id}: already resolved by {row['document_key']}")
        elif row["status"] not in MOVES["resolved"]:
            problems.append(f"flag {flag_id}: {row['status']}, so a page cannot resolve it; reopen it first")
        else:
            catalog.db.execute("INSERT INTO flag_events (flag_id, status, document_key, document_revision, recorded_by) VALUES (%s, 'resolved', %s, %s, %s)",
                               (flag_id, document, revision, catalog.actor))
            done.append(flag_id)
    return done, problems

def reject(catalog: Catalog, flag, why) -> dict:  # noqa: A002 - the flag's number, as the command names it
    """Say a flag is not a gap, and why. An open or proposed flag can be rejected."""
    catalog.allow("editor")
    return _move(catalog, flag, "rejected", note=_text(why, "why", 2000))


def reopen(catalog: Catalog, flag) -> dict:  # noqa: A002
    """Open a flag again: its proposal was closed without being merged, or it was rejected by mistake."""
    catalog.allow("editor")
    return _move(catalog, flag, "open")


def summary(catalog: Catalog) -> dict:
    """How the loop is doing: flags by status, agent and week, the keys flagged most, flags that came back after their
    key's gap was resolved, and the pages proposed, approved, and how long approval took."""
    rows = catalog.db.execute("SELECT * FROM current_flags ORDER BY flagged_at, id").fetchall()
    events = catalog.db.execute("SELECT * FROM flag_events ORDER BY id").fetchall()
    by_status = {s: sum(r["status"] == s for r in rows) for s in STATUSES}
    agents: dict[str, int] = {}
    for r in rows:
        agents[r["agent"] or "(none)"] = agents.get(r["agent"] or "(none)", 0) + 1
    weeks: dict[str, dict] = {}

    def week(at):
        return weeks.setdefault((at - timedelta(days=at.weekday())).date().isoformat(), {"flagged": 0, "resolved": 0})
    for r in rows:
        week(r["flagged_at"])["flagged"] += 1
    for e in events:
        if e["status"] == "resolved":
            week(e["recorded_at"])["resolved"] += 1
    keys: dict[str, dict] = {}
    for r in rows:
        if r["key"]:
            k = keys.setdefault(r["key"], {"key": r["key"], "flags": 0, "open": 0})
            k["flags"] += 1
            k["open"] += r["status"] == "open"
    flagged = {r["id"]: r for r in rows}
    resolved_at: dict[str, list] = {}
    for e in events:
        if e["status"] == "resolved" and flagged[e["flag_id"]]["key"]:
            resolved_at.setdefault(flagged[e["flag_id"]]["key"], []).append(e["recorded_at"])
    repeats = [r["id"] for r in rows if r["key"] in resolved_at
               and any(at < r["flagged_at"] <= at + REPEAT_WITHIN for at in resolved_at[r["key"]])]
    proposed = {e["document_key"] for e in events if e["status"] == "proposed" and e["document_key"]}
    first_flag: dict[str, datetime] = {}
    approved: dict[str, datetime] = {}
    for e in events:
        if e["status"] == "resolved" and e["document_key"]:
            approved.setdefault(e["document_key"], e["recorded_at"])
            at = flagged[e["flag_id"]]["flagged_at"]
            first_flag[e["document_key"]] = min(first_flag.get(e["document_key"], at), at)
    days = [(approved[d] - first_flag[d]).total_seconds() / 86400 for d in approved]
    return {"flags": len(rows), "by_status": by_status, "by_agent": dict(sorted(agents.items())),
            "weeks": [{"week": w, **n} for w, n in sorted(weeks.items())],
            "keys": sorted(keys.values(), key=lambda k: (-k["flags"], k["key"]))[:20],
            "repeats": {"flags": repeats, "within_days": REPEAT_WITHIN.days},
            "pages": {"proposed": len(proposed), "approved": len(set(approved) & proposed),
                      "median_days_to_approval": round(median(days), 1) if days else None}}
