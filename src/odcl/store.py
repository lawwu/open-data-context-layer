"""Open Data Context Layer: what data exists, how it connects, and which projects use it.

Three kinds of entry, each versioned and attributed:

  table     a table, view or file in some system              table:<database>.<schema>.<name>
  column    one column of a registered table                  column:<table path>.<name>
  project   anything that uses data: an analysis, a model     project:<name>

Data is registered once and shared; it does not belong to a project. Two links, both pointing at the thing
relied on:

  derived_from   table -> tables, column -> columns it is computed from (lineage)
  uses           project -> the tables and columns it used, with what for

A `uses` link remembers the revision of the data the project saw, so a project built on a definition that has
since changed is reported, not assumed current.

The catalog holds descriptions. It does not store or serve the data itself. Everything it keeps lives in one
PostgreSQL database, named by `ODCL_DATABASE_URL`.
"""
from __future__ import annotations

from typing import LiteralString, cast

import getpass
import hashlib
import json
import os
import re
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from importlib import resources

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from . import runs
from .history import retired_sql

KINDS = ("table", "column", "project", "document", "term", "domain")
MANY_ENTRIES = 1000  # past this many, users are counted from what projects use, not from each entry down


DESCRIBED = ("table", "column", "project", "term", "domain")  # what a document can describe
# what kind of statement a page makes about an entry: something that looks right and is not, what a value or word
# means, a number someone measured, or how much of the data it holds
CLAIMS = ("trap", "vocab", "stat", "coverage")
SEVERITIES = ("high", "medium", "low")  # a claim that does not say counts as medium
DOCUMENT = re.compile(r"^[a-z0-9_][a-z0-9_.\-/@~+]{0,499}$")
PATH = re.compile(r"^[a-z0-9_][a-z0-9_.\-$]{0,299}$")
COLUMN = re.compile(r"^[a-z0-9_][a-z0-9_.\-$]{0,149}$")  # dots separate the levels of a nested field
NAME = re.compile(r"^[a-z0-9_][a-z0-9_.\-]{0,99}$")
GLOB = re.compile(r"^[a-z0-9_.\-$*?\[\]!]{1,300}$")  # a pattern over table paths, such as t-*.sales.daily_totals
TEXT = {"table": {"system": 100, "layer": 50, "owner": 200, "type": 50},
        "column": {"dtype": 200, "definition": 4000, "owner": 200},
        "project": {"owner": 200, "repository": 500, "status": 50},
        "term": {"owner": 200, "status": 50}, "domain": {"owner": 200}}
PRIVACY = {"data_category": 100, "retention": 100, "scrubbing": 200}  # with `pii`, on tables and columns: kept only when said
HOW = ("direct", "column", "table", "downstream")  # how a project comes to depend on an entry, strongest first

MIGRATIONS_LOCK = 0x6F64636C  # "odcl": one migration run at a time per database
ENTRY_LOCKS = 512  # entries are locked by stripe, so an import of any size holds at most this many locks
TOKEN = re.compile(r"[a-z0-9]+")


def migrations() -> list[tuple[int, str, LiteralString]]:
    """(version, name, sql) for every migration shipped with the package, in order."""
    files = sorted((f for f in resources.files("odcl").joinpath("migrations").iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    # Migration SQL ships inside the package, just like the SQL literals in this module.
    return [(int(f.name.split("_", 1)[0]), f.name[:-4], cast(LiteralString, f.read_text(encoding="utf-8"))) for f in files]


def database_url(dsn: str | None = None) -> str:
    dsn = dsn or os.environ.get("ODCL_DATABASE_URL")
    if not dsn:
        raise CatalogError("database", "Name the PostgreSQL database: set ODCL_DATABASE_URL or pass --database-url")
    return dsn


def connect(dsn: str | None, **options) -> psycopg.Connection[DictRow]:
    try:
        return psycopg.Connection[DictRow].connect(database_url(dsn), row_factory=dict_row, **options)
    except psycopg.OperationalError as e:
        raise CatalogError("database", f"Cannot reach the database: {str(e).strip().splitlines()[-1]}") from None


def migrate(dsn: str | None = None) -> list[str]:
    """Bring the database up to date. Every pending migration applies in one transaction, or none does."""
    with connect(dsn) as db:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATIONS_LOCK,))
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version integer PRIMARY KEY, name text NOT NULL, "
                   "applied_at timestamptz NOT NULL DEFAULT now())")
        done = {r["version"] for r in db.execute("SELECT version FROM schema_migrations")}
        applied = []
        for version, name, sql in migrations():
            if version not in done:
                db.execute(sql)
                db.execute("INSERT INTO schema_migrations (version, name) VALUES (%s, %s)", (version, name))
                applied.append(name)
    return applied


def now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def search_text(body: dict) -> str:
    """The words an entry is found by, split the same way a query is."""
    words = " ".join(str(body.get(f) or "") for f in ("title", "description", "definition", "owner", "layer", "system", "dtype", "doc_kind", "text",
                                                      "data_category"))
    words += " pii" if body.get("pii") else ""
    words += " " + " ".join(str((body.get("created_by") or {}).get(f) or "") for f in ("kind", "path", "note"))
    words += " " + " ".join(h["text"] for h in body.get("headings") or [])
    words += " " + " ".join(body.get("synonyms") or [])
    return " ".join(TOKEN.findall((words + " " + " ".join(body["tags"])).lower()))


def _edges(mine: LiteralString, other: LiteralString) -> LiteralString:
    """The lineage edges at `reach.key`, for a recursive walk: its derived_from links, found by index, and the edges
    copies of a definition add (the `copies` CTE, read once from copy_edges). `mine` is the column `reach.key` is in."""
    return (f"(SELECT c.{mine} AS near, c.{other} AS far, c.target_revision, c.target_head, false AS copy FROM current_links c "
            f"WHERE c.relation = 'derived_from' AND c.{mine} = reach.key "
            f"UNION ALL SELECT i.{mine}, i.{other}, i.target_revision, i.target_head, true FROM copies i WHERE i.{mine} = reach.key)")


def reference_entries(catalog, foreign_keys, registering: set[str]) -> tuple[list[tuple[str, dict]], list[str]]:
    """Entries that give columns their foreign keys, for an importer to apply after the tables and columns it read.
    `foreign_keys` is (table path, column name, referenced column key) for each column of each key. A referenced column
    that is neither registered nor among the keys being registered is left out and named in the second list."""
    wanted: dict[tuple[str, str], list[str]] = {}
    unresolved = []
    for table, column, target in foreign_keys:
        if target in registering or catalog._head(target):
            wanted.setdefault((table, column), []).append(target)
        else:
            unresolved.append(f"column:{table}.{column} -> {target}")
    return [("column", {"table": f"table:{t}", "name": c, "references": sorted(set(targets))}) for (t, c), targets in sorted(wanted.items())], unresolved


def _trap_order(row: dict) -> tuple[int, int]:
    """Traps before everything else a page says, the worst first; a claim that names no severity counts as medium."""
    return (0, SEVERITIES.index(row["severity"] or "medium")) if row["claim"] == "trap" else (1, 0)


def said_by(body: dict, importer: str) -> dict | None:
    """What `importer` said of an entry, from its `source`: its part under its name, or the whole source for an
    importer that keeps it flat, naming itself as `tool` (dbt)."""
    source = body.get("source") or {}
    if source.get("tool") == importer:
        return source
    mine = source.get(importer)
    return mine if isinstance(mine, dict) else None


class CatalogError(Exception):
    """A request the catalog refuses, with a short code a caller can branch on."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def require(ok, code: str, message: str) -> None:
    if not ok:
        raise CatalogError(code, message)


def text(value, field: str, limit: int, optional=False) -> str | None:
    if optional and value in (None, ""):
        return None
    require(isinstance(value, str) and value.strip() and len(value) <= limit, field, f"{field} is text of at most {limit} characters")
    return value.strip()


def names(value, field: str, limit=200) -> list[str]:
    value = [] if value is None else value
    require(isinstance(value, list) and len(value) <= limit and all(isinstance(v, str) and v.strip() for v in value), field,
            f"{field} is a list of at most {limit} keys")
    return sorted({v.strip() for v in value})


class Catalog:
    """The whole interface: `put` and `apply` register entries, `use` records what a project used, and
    `find`, `get`, `lineage`, `used_by` and `uses` answer questions. `migrate` prepares the database first."""

    def __init__(self, dsn: str | None = None, actor: str | None = None, *, token: str | None = None, user: dict | None = None):
        """Without a token this is a direct, trusted connection: its writes are recorded under `actor`, else
        `$ODCL_USER`, else the login name. With an API `token` (or a `user` the caller already authenticated, as the
        HTTP server does for a browser session) writes are recorded under that user, and their role decides what
        they may do (see `odcl.users`)."""
        self.actor = (actor or os.environ.get("ODCL_USER") or getpass.getuser())[:200]
        self.user = user
        self.anonymous = False  # set by the HTTP server for a caller who did not sign in: not a trusted direct connection
        self.db = connect(dsn, autocommit=True)
        from .history import History
        self.history = History(self.db)  # entries, their revisions and what each pinned: see odcl.history
        self._importing = 0     # > 0 inside apply(), which holds every entry lock
        self._new_tables = None  # inside apply(), tables first registered, to link to their definitions once at the end
        # Catalog reads are many short index lookups. A recursive walk's cost is estimated high enough that PostgreSQL
        # would compile it (JIT), which takes far longer than running it, so compilation is off for this connection.
        self.db.execute("SET jit = off")
        try:
            version = next(self.db.execute("SELECT max(version) AS version FROM schema_migrations"))["version"] or 0
        except psycopg.errors.UndefinedTable:
            version = 0
        latest = migrations()[-1][0]
        if version != latest:
            self.db.close()
            raise CatalogError("schema", f"The database is at schema version {version} and this release needs {latest}. "
                               + ("Run `odcl migrate`" if version < latest else "Upgrade odcl"))
        if token is not None:
            from .users import authenticate
            try:
                self.user = authenticate(self.db, token)
            except CatalogError:
                self.db.close()
                raise
        if self.user:
            self.actor = self.user["name"]

    def allow(self, role: str) -> None:
        """Refuse unless the signed-in user's role is at least `role` (reader < editor < importer < admin). A direct
        connection, with no user, may do anything: its database credentials are the gate."""
        from .users import ROLES, rank
        if self.user is None:
            require(not self.anonymous or rank(role) <= rank("reader"), "unauthorized",
                    "Sign in: send an API token as Authorization: Bearer TOKEN")
            return
        require(self.user["role"] in ROLES and rank(self.user["role"]) >= rank(role), "forbidden",
                f"{self.user['name']} is a{'n' if self.user['role'][0] in 'aeiou' else ''} {self.user['role']}; this needs {role} or above")

    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- keys ------------------------------------------------------------------------------------------------
    def resolve(self, name: str, kinds=KINDS) -> str:
        """The key for what a person typed: a full key, or a path or name that matches exactly one entry."""
        require(isinstance(name, str) and name.strip(), "key", "Name an entry")
        name = name.strip().lower()
        if name.split(":", 1)[0] in KINDS and ":" in name:
            found = [name] if self._head(name) and name.split(":", 1)[0] in kinds else []
        else:
            found = [f"{k}:{name}" for k in kinds if self._head(f"{k}:{name}")]
        require(found, "not_found", f"Nothing registered as {name}")
        require(len(found) == 1, "ambiguous", f"{name} could be {' or '.join(found)}; give the full key")
        return found[0]

    def _required_head(self, key: str) -> dict:
        head = self._head(key)
        if head is None:
            raise CatalogError("not_found", f"Nothing registered as {key}")
        return head

    def _head(self, key: str) -> dict | None:
        return self.history.entry(key)

    def _lock(self, key: str) -> None:
        """Hold an entry, registered yet or not, until the transaction ends, so its head is compared and moved by one writer at a time.

        The lock is one of ENTRY_LOCKS stripes that keys hash to, not one per key: an import writes every entry in one
        transaction, and one lock per entry would run past PostgreSQL's lock table (max_locks_per_transaction) at a few
        thousand entries. An import holds every stripe already (see `_lock_all`), so it takes none here."""
        if self._importing:
            return
        self.db.execute("SELECT pg_advisory_xact_lock(%s, (hashtextextended(%s, 0) & %s)::int)", (MIGRATIONS_LOCK, key, ENTRY_LOCKS - 1))

    def _lock_entries(self, keys) -> None:
        """Batch writers acquire the same stripes as single writes, in the order used by imports."""
        if not self._importing:
            self.db.execute("""SELECT pg_advisory_xact_lock(%s, stripe)
                               FROM (SELECT DISTINCT (hashtextextended(k, 0) & %s)::int AS stripe FROM unnest(%s::text[]) k ORDER BY stripe) locks""",
                            (MIGRATIONS_LOCK, ENTRY_LOCKS - 1, list(keys)))

    def _lock_all(self) -> None:
        """Hold every stripe, in order, until the transaction ends. An import takes them all before it writes, so two
        imports run one after the other instead of each holding stripes the other waits for (a deadlock)."""
        self.db.execute("SELECT count(pg_advisory_xact_lock(%s, s)) FROM generate_series(0, %s) AS s", (MIGRATIONS_LOCK, ENTRY_LOCKS - 1))

    @staticmethod
    def _view(row) -> dict:
        return {**row["body"], "revision": row["id"], "registered_by": row["actor"], "at": stamp(row["recorded_at"])}

    # ---- writes ----------------------------------------------------------------------------------------------
    def put(self, kind: str, payload: dict, merge: bool = False) -> dict:
        """Register an entry, or a new revision of it. Saying exactly what is already registered changes nothing.

        With `merge`, fields the payload leaves out (or sets to None) keep what the entry already says, and
        `source` objects combine, so importers that each know part of an entry do not erase one another. An
        importer keeps its own details under its name in `source`, e.g. {"bigquery": {...}}."""
        with self.db.transaction():
            require(kind in KINDS, "kind", f"An entry is one of: {', '.join(KINDS)}")
            require(isinstance(payload, dict), "payload", "An entry is described by an object of fields")
            p, links = payload, []
            if kind == "document":
                return self._document(p)
            if kind == "table":
                path = str(p.get("path") or "").lower().removeprefix("table:")
                require(PATH.match(path), "path", "A table path looks like database.schema.name (letters, digits, _ - $ and dots)")
                key, title = f"table:{path}", path
                extra = {"path": path}
            elif kind == "column":
                table = self.resolve(str(p.get("table") or ""), ("table",))
                name = str(p.get("name") or "").lower()
                require(COLUMN.match(name), "name", "A column name is letters, digits, _ - or $, with dots between the levels of a nested field")
                key, title = f"column:{table[6:]}.{name}", f"{table[6:]}.{name}"
                extra = {"table": table, "name": name}
            else:
                name = str(p.get("name") or "").strip().lower()
                require(NAME.match(name), "name", f"A {kind} name is letters, digits, _ . or -")
                key, title = f"{kind}:{name}", name
                extra = {"name": name}
            from .fields import of
            fields = of(kind)  # what an entry of this kind can say, and how each field is kept and stored: see odcl.fields
            prior = None
            if merge or kind == "project" or any(f.beside and f.name not in p for f in fields):
                self._lock(key)
                prior = self._head(key)
            if kind == "project" and prior:  # uses are recorded by `use`, so saying the project again keeps them
                links = [link for link in prior["body"]["links"] if link["relation"] == "uses"]
            if prior and merge:  # what the payload leaves out, or says as None, keeps what the entry says
                said = prior["body"]
                kept = {"description": said["description"] or None, "tags": said["tags"], **{f.name: f.said(said) for f in fields}}
                require(isinstance(payload.get("source") or {}, dict), "source", "source is a small object saying where the entry came from")
                p = {**kept, **{k: v for k, v in payload.items() if v is not None}, "source": {**said["source"], **(payload.get("source") or {})}}
            elif prior:  # a payload says the whole entry, but not what is said beside it: what it leaves out of that is kept
                kept = {f.name: f.said(prior["body"]) for f in fields if f.beside and f.name not in p}
                p = {**p, **{k: v for k, v in kept.items() if v not in (None, [])}}
            if merge:
                p = self._own_tags(p, payload, prior["body"] if prior else None)
            said_by_fields: dict = {}
            for f in fields:
                body_part, made = f.store(self, kind, key, p.get(f.name))
                said_by_fields |= body_part
                links += made
            tags = p.get("tags") or []
            require(isinstance(tags, list) and len(tags) <= 30 and all(isinstance(t, str) and 0 < len(t) <= 60 for t in tags), "tags", "Use at most 30 short tags")
            source = p.get("source") or {}
            require(isinstance(source, dict) and len(json.dumps(source)) <= 5000, "source", "source is a small object saying where the entry came from")
            body = {"key": key, "kind": kind, "title": title, **extra,
                    "description": text(p.get("description"), "description", 4000, optional=kind not in ("project", "term")) or "",
                    **said_by_fields, "tags": sorted(set(tags)), "source": source, "links": links}
            # a hand edit annotates a retired entry; only its source seeing it again revives it
            written = self._write(body, keep_retired=not payload.get("source") and payload.get("retired") is not False)
            if kind == "table" and written["change"] == "added":
                if self._new_tables is not None:
                    self._new_tables.append(key)
                else:
                    self._link_to_definitions([key])
            return written

    def _instance_links(self, key: str, patterns: list[str]) -> list[dict]:
        """`instance_of` links from a definition table to every other table whose path one of its patterns matches,
        each with the tenant the pattern's {tenant} part gives it, when it has one."""
        from .tenants import Patterns, aliases
        copies = Patterns(patterns, aliases(self))  # a tenant is kept by its key, whichever of its names the path says
        found = [(r, copies.match(r["key"][6:])) for r in self.db.execute("SELECT key, head_revision FROM entries WHERE kind = 'table' ORDER BY key")
                 if r["key"] != key]
        return [{"relation": "instance_of", "to": r["key"], "revision": r["head_revision"], **({"tenant": tenant} if tenant else {})}
                for r, (matched, tenant) in found if matched]

    def _link_to_definitions(self, keys: list[str]) -> None:
        """Tables registered for the first time may be copies of definitions; write each such definition again, once,
        to link them."""
        if not keys:
            return
        from .tenants import match
        for r in self.db.execute("""SELECT r.body FROM revisions r JOIN entries e ON e.key = r.entry_key AND e.head_revision = r.id
                                    WHERE r.body ? 'instances' ORDER BY r.entry_key""").fetchall():
            if any(key != r["body"]["key"] and match(key[6:], r["body"]["instances"])[0] for key in keys):
                self.put("table", {"path": r["body"]["path"]}, merge=True)

    @staticmethod
    def _own_tags(p: dict, payload: dict, said: dict | None) -> dict:
        """Under `merge`, the tags an importer sends are its own: kept under its name in `source`, so a later import
        by it replaces only those and keeps what people and other importers tagged. An importer is the one name in
        the payload's `source`. An entry an importer wrote before tags were kept this way records no owner, so that
        importer's next import takes its tags over; after each importer has imported once more, their tags add up."""
        source, tags = payload.get("source"), payload.get("tags")
        if tags is None or not isinstance(source, dict) or len(source) != 1 or not isinstance(next(iter(source.values())), dict):
            return p
        name = next(iter(source))
        require(isinstance(tags, list) and all(isinstance(t, str) for t in tags), "tags", "Use at most 30 short tags")
        before = (said or {}).get("source", {}).get(name)
        if not said:
            theirs, others = set(), set()
        else:  # an importer that wrote this entry before its tags were kept apart owned them all, as far as anyone can tell
            theirs = set(said["tags"]) if isinstance(before, dict) and "tags" not in before else set((before or {}).get("tags") or [])
            others = set(said["tags"]) - theirs
        return {**p, "tags": sorted(others | set(tags)), "source": {**p["source"], name: {**p["source"][name], "tags": sorted(set(tags))}}}

    def _document(self, p: dict) -> dict:
        """A document entry: a Markdown page and the entries it describes. `describes` is a list of {key, section,
        says, kind, severity, tenant}; every key must be registered (an importer reports the others as `unresolved`). A link
        pins the target's current revision, and like `derived_from` keeps that pin while the page itself is
        unchanged, so the catalog can say a target was redefined after the page described it.

        An item with a `kind` (one of CLAIMS) is a typed claim, kept on its own with its `severity`; a page can make
        several about one entry. A typed claim can name the `tenant` it holds for, when it does not hold for every one,
        and a stat the number it gives (`value`, and a `measure` naming what was measured), so the stats of many
        tenants roll up (see `odcl.tenants`). Items without a kind are read together, as one untyped claim. `joins` is a list of
        joins the page measured (see `odcl.joins`); they are current while this revision is the page's head."""
        repository, path = text(p.get("repository"), "repository", 300), text(p.get("path"), "path", 500)
        assert path is not None
        key = f"document:{repository}/{path}".lower()
        require(DOCUMENT.match(key.removeprefix("document:")), "path", "A document is named by its repository and path: letters, digits, _ - . / and @")
        from .tenants import measured, named
        links: dict[str, dict] = {}
        claims: dict[str, list[dict]] = {}
        for d in p.get("describes") or []:
            require(isinstance(d, dict) and d.get("key"), "describes", "describes is a list of {key, section, says, kind, severity}")
            target = self.resolve(str(d["key"]), DESCRIBED)
            link = links.setdefault(target, {"relation": "describes", "to": target, "revision": self._required_head(target)["id"], "section": None, "says": None})
            section, said = text(d.get("section"), "section", 200, optional=True), text(d.get("says"), "says", 500, optional=True)
            claim, severity = (str(d[f]).strip().lower() if d.get(f) else None for f in ("kind", "severity"))
            require(claim is None or claim in CLAIMS, "kind", f"A claim's kind is one of: {', '.join(CLAIMS)}")
            require(severity is None or severity in SEVERITIES, "severity", f"severity is one of: {', '.join(SEVERITIES)}")
            require(claim or not severity, "severity", "Only a claim with a kind has a severity")
            require(said or not claim, "says", f"A {claim} says what it is, in one line")
            tenant, (value, unit) = named(self, d.get("tenant")), measured(d.get("value"))
            measure = text(str(d["measure"]) if d.get("measure") else None, "measure", 100, optional=True)
            require(claim or not tenant, "tenant", "Only a claim with a kind names a tenant")
            require(claim == "stat" or (value is None and not measure), "value", "Only a stat has a value and a measure")
            link["section"] = link["section"] or section
            link["says"] = "; ".join(x for x in (link["says"], said) if x) or None
            made = claims.setdefault(target, [])
            if claim:
                made.append({"kind": claim, "severity": severity, "section": section, "says": said, **({"tenant": tenant} if tenant else {}),
                             **({"value": value} if value is not None else {}), **({"unit": unit} if unit else {}), **({"measure": measure} if measure else {})})
            elif made and made[0]["kind"] is None:  # what a page says without a kind is one claim, as it was before kinds
                made[0] = {**made[0], "section": made[0]["section"] or section, "says": "; ".join(x for x in (made[0]["says"], said) if x) or None}
            else:
                made.insert(0, {"kind": None, "severity": None, "section": section, "says": said})
        for target, made in claims.items():
            if any(c["kind"] for c in made):  # only a link with a typed claim keeps the list, so a page without one reads as before
                links[target]["claims"] = [c for c in made if c["kind"] or c["says"] or c["section"]]
        from .joins import check, keep
        joins = [check(self, j) for j in p.get("joins") or []] if not p.get("retired") else []
        retired = bool(p.get("retired"))
        body = {"key": key, "kind": "document", "title": text(p.get("title") or path.rsplit("/", 1)[-1], "title", 300),
                "repository": repository, "path": path, "description": text(p.get("description"), "description", 4000, optional=True) or "",
                "owner": text(p.get("owner"), "owner", 200, optional=True), "doc_kind": text(p.get("doc_kind"), "doc_kind", 50, optional=True),
                "text": text(p.get("text"), "text", 200_000, optional=True) or "",
                **{f: text(p.get(f), f, 500, optional=True) for f in ("url", "commit", "digest")},
                "headings": [{"text": str(h["text"])[:300], "anchor": str(h["anchor"])[:300], "level": int(h["level"])} for h in p.get("headings") or []],
                "patterns": names(p.get("patterns"), "patterns"), "unresolved": [str(u)[:600] for u in p.get("unresolved") or []][:200],
                "retired": retired, "tags": [], "source": p.get("source") or {},
                **({"joins": [j["said"] for j in joins]} if joins else {}),
                "links": [] if retired else [links[k] for k in sorted(links)]}  # a retired page describes nothing now; its history still does
        with self.db.transaction():
            written = self._write(body)
            if joins and written["change"] != "unchanged":
                keep(self, joins, document=(key, written["revision"]))
        return written

    def apply(self, entries, merge: bool = False, withdraw: dict | None = None) -> dict:
        """Register many (kind, payload) entries in order, as an importer produces them. All of them, or none.

        Every entry lock is taken first, so imports never deadlock one another. Tables first registered here that are
        copies of a definition are linked to it at the end, so a definition gets one new revision per import, not
        one per copy.

        `withdraw` names what the import read, so what it said before and no longer sees is withdrawn in the same
        transaction (see `withdraw`): {"importer": name, "scope": fn(said, body) -> bool, "tables": bool}."""
        self.allow("importer")
        counts = {"added": 0, "changed": 0, "unchanged": 0}
        seen: set[str] = set()
        touched: set[str] = set()
        outer = self._new_tables is None
        with self.db.transaction():
            self._lock_all()
            self._importing += 1
            if outer:
                self._new_tables = []
            try:
                for kind, payload in entries:
                    written = self.put(kind, payload, merge)
                    counts[written["change"]] += 1
                    seen.add(written["key"])
                    if written["change"] != "unchanged":
                        touched.add(written["key"])
                if outer:
                    self._link_to_definitions(self._new_tables)
                    from .templates import follow
                    follow(self, touched)  # a template says what its copies share, so it follows them
                if withdraw:
                    counts |= self.withdraw(withdraw["importer"], seen, withdraw["scope"], tables=withdraw.get("tables", True))
            finally:
                self._importing -= 1
                if outer:
                    self._new_tables = None
        return counts

    def importing(self, importer: str, *, scope: dict | None = None, tables=None, merge: bool = True):
        """An import session: register entries, say what could not be linked, and withdraw what the importer said
        before within `scope` (or of `tables`) and no longer does, all in one transaction. See `odcl.imports`."""
        from .imports import ImportSession
        return ImportSession(self, importer, scope=scope, tables=tables, merge=merge)

    @staticmethod
    def _use_link(key, pins):
        """One searchable edge per target. Preserve both baselines when a manual and model use overlap."""
        main = pins[0]
        return {"relation": "uses", "to": key, **main,
                **({"pins": pins, "note": ", ".join(p["note"] for p in pins if p.get("note"))} if len(pins) > 1 else {})}

    @staticmethod
    def _pins(link):
        if not link:
            return []
        return link.get("pins") or [{k: v for k, v in link.items() if k not in ("relation", "to")}]

    def use(self, project: str, keys: list[str], purpose: str | None = None) -> dict:
        """Record that a project used these tables or columns, at the revision each has now."""
        purpose = text(purpose, "purpose", 500, optional=True)
        require(keys, "keys", "Name at least one table or column")
        with self.db.transaction():
            project = self.resolve(project, ("project",))
            self._lock(project)
            body = self._required_head(project)["body"]
            kept = {link["to"]: link for link in body["links"]}
            for name in keys:
                key = self.resolve(name, ("table", "column"))
                pins = self._pins(kept.get(key))
                prior = next((p for p in pins if p.get("via") != "model"), {})
                pin = {"revision": self._required_head(key)["id"], "note": purpose if purpose is not None else prior.get("note")}
                if key.startswith("table:"):
                    pin["state"] = self.history.newest_touching(key)
                models = [p for p in pins if p.get("via") == "model"]
                kept[key] = self._use_link(key, [*models, pin])
            body["links"] = [kept[k] for k in sorted(kept)]
            return self._write(body)

    def _use_from_model(self, project: str, pins: list[tuple[str, str, str]], table_state: str | None = None) -> dict:
        """Point a project's model-derived `uses` at what a model version was trained on: (key, revision the build
        pinned, note). Links a person recorded stay; the previous version's links are replaced."""
        with self.db.transaction():
            self._lock(project)
            body = self._required_head(project)["body"]
            kept = {}
            for link in body["links"]:
                if link["relation"] != "uses":
                    kept[link["to"]] = link
                elif manual := [p for p in self._pins(link) if p.get("via") != "model"]:
                    kept[link["to"]] = self._use_link(link["to"], manual)
            for key, revision, note in pins:
                prior = self._pins(kept.get(key))
                notes = [p["note"] for p in prior if p.get("via") == "model"]
                pin = {"revision": revision, "note": ", ".join([*notes, note]), "via": "model"}
                if table_state and key.startswith("table:"):
                    pin["state"] = table_state
                kept[key] = self._use_link(key, [pin, *(p for p in prior if p.get("via") != "model")])
            body["links"] = [kept[k] for k in sorted(kept)]
            return self._write(body)

    def _write(self, body: dict, keep_retired: bool = False) -> dict:
        """Store a revision unless it says what the head says. A lineage link's pinned revision is not part of what
        an entry says, so re-registering a table does not ripple down everything built from it; a `uses` link's is,
        because recording use again means the project has seen the current definition. Returning to an older
        wording is a new revision: only the head is compared. With `keep_retired`, a retired head stays retired."""
        self.allow("editor")
        with self.db.transaction():
            self._lock(body["key"])
            head = self._head(body["key"])
            if keep_retired and head and head["body"].get("retired") and body["kind"] in ("table", "column"):
                body = {**body, "retired": True, "retired_by": head["body"].get("retired_by")}
            said = {**body, "links": [{k: v for k, v in link.items() if k != "revision" or link["relation"] == "uses"} for link in body["links"]]}
            digest = hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()
            if head and head["digest"] == digest:
                return {**self._view(head), "change": "unchanged"}
            revision, at = "rev_" + uuid.uuid4().hex[:16], datetime.now(timezone.utc).replace(microsecond=0)
            self._store(revision, body, digest, self.actor, at)
            self.db.execute("INSERT INTO entries (key, kind, head_revision, search) VALUES (%s, %s, %s, to_tsvector('simple', %s)) "
                            "ON CONFLICT (key) DO UPDATE SET head_revision = excluded.head_revision, search = excluded.search",
                            (body["key"], body["kind"], revision, search_text(body)))
        return {**self._view(self._head(body["key"])), "change": "changed" if head else "added"}

    def _store(self, revision: str, body: dict, digest: str, actor: str, at: datetime) -> None:
        """One immutable revision and the links it pins. The caller moves the head in the same transaction."""
        self.db.execute("INSERT INTO revisions (id, entry_key, body, digest, actor, recorded_at) VALUES (%s, %s, %s, %s, %s, %s)",
                        (revision, body["key"], Jsonb(body), digest, actor, at))
        with self.db.cursor() as cursor:
            cursor.executemany("INSERT INTO revision_links (source_revision, relation, target_key, target_revision, purpose, section, says, claims, "
                               "tenant) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                               [(revision, link["relation"], link["to"], link["revision"], link.get("note"), link.get("section"), link.get("says"),
                                 Jsonb(link["claims"]) if link.get("claims") else None, link.get("tenant")) for link in body["links"]])

    # ---- reads -----------------------------------------------------------------------------------------------
    def withdraw(self, importer: str, seen: set[str], scope, tables: bool = True) -> dict:
        """After an import, withdraw what `importer` said before, within what it read, and did not say this time.

        `scope(said, body)` says whether a table the importer described (`said` is its part of the table's `source`)
        is within what this import read: a database's schemas, a repository, a dbt project, the tables named. Such a
        table not in `seen` is withdrawn, unless `tables` is False, and so is each column of such a table that the
        importer described and did not see. Withdrawing removes the importer's part of an entry. An entry nothing
        else says is retired instead: a new revision marked retired, with no links, so it leaves lists and search,
        what used it shows it changed, and its history keeps what it was. An entry the importer sees again is revived.
        Entries registered only because a query named them are left alone: they say nothing about what was read."""
        out = {"retired": [], "withdrawn": []}
        rows = self.db.execute("""SELECT e.key, r.body FROM entries e JOIN revisions r ON r.id = e.head_revision
                                  WHERE e.kind = 'table' AND (r.body -> 'source' ? %s OR r.body -> 'source' ->> 'tool' = %s) ORDER BY e.key""",
                               (importer, importer)).fetchall()
        for r in rows:
            said = said_by(r["body"], importer)
            if said is None or said.get("named_by_query") or not scope(said, r["body"]):
                continue
            if tables and r["key"] not in seen and not r["body"].get("retired"):
                self._withdraw_one(r["body"], importer, out)
            for c in self.db.execute("""SELECT r.body FROM entries e JOIN revisions r ON r.id = e.head_revision
                                        WHERE e.kind = 'column' AND r.body ->> 'kind' = 'column' AND r.body ->> 'table' = %s ORDER BY e.key""",
                                     (r["key"],)).fetchall():
                column = c["body"]
                mine = said_by(column, importer)
                if mine is not None and not mine.get("named_by_query") and column["key"] not in seen and not column.get("retired"):
                    self._withdraw_one(column, importer, out)
        return out

    def _withdraw_one(self, body: dict, importer: str, out: dict) -> None:
        source = body.get("source") or {}
        others = {} if source.get("tool") == importer else {k: v for k, v in source.items() if k != importer}
        if others:  # another importer still says it: only this one's part goes, its own tags with it
            mine = said_by(body, importer) or {}
            self._write({**body, "source": others, "tags": sorted(set(body["tags"]) - set(mine.get("tags") or []))})
            out["withdrawn"].append(body["key"])
        else:
            self._write({**body, "retired": True, "retired_by": importer, "links": []})
            out["retired"].append(body["key"])

    def _columns(self, table: str, retired: bool = True) -> list[str]:
        return [r["entry_key"] for r in self.history.columns(table, retired)]

    def _summary(self, key: str, users=False) -> dict:
        return self._summaries([key], users)[0]

    def _heads(self, keys) -> dict[str, dict]:
        """The head revisions of many entries, by key, in one query."""
        return self.history.entries(keys)

    def _summaries(self, keys: list[str], users=False) -> list[dict]:
        """`_summary` of many entries, in the order given, in a few queries rather than a few per entry."""
        if not keys:
            return []
        heads = self._heads(keys)
        parents = {heads[k]["body"]["table"] for k in keys if heads[k]["body"]["kind"] == "column"}
        tables = self._heads(parents) if parents else {}
        counts = self._user_counts([k for k in keys if heads[k]["body"]["kind"] in ("table", "column")]) if users else {}
        out = []
        for key in keys:
            row = heads[key]
            body = row["body"]
            table = tables[body["table"]]["body"] if body["kind"] == "column" else body
            summary = {"key": key, "kind": body["kind"], "title": body["title"], "description": body["description"],
                       "owner": body.get("owner") or table.get("owner"), "revision": row["id"]}
            if body["kind"] == "document":
                summary |= {"doc_kind": body.get("doc_kind"), "retired": body.get("retired", False)}
            elif body["kind"] in ("table", "column"):
                summary.update(layer=table.get("layer"), system=table.get("system"), dtype=body.get("dtype"))
                if body.get("retired"):
                    summary["retired"] = True
                if users:
                    summary["used_by"] = counts[key]
            out.append(summary)
        return out

    def _user_counts(self, keys: list[str]) -> dict[str, int]:
        """How many projects depend on each table or column, counted the way `_users` finds them, for many entries
        at once. A page of entries is walked down to what uses it; a whole list is cheaper counted from what projects
        use, which is far less than what there is."""
        if not keys:
            return {}
        return self._user_counts_up(keys) if len(keys) > MANY_ENTRIES else self._user_counts_down(keys)

    def _user_counts_up(self, keys: list[str]) -> dict[str, int]:
        """Each used entry, with its table or its columns, hands its projects up its lineage: one recursive query reads
        the edges above everything used, and every entry met on the way has those projects as users."""
        using: dict[str, set[str]] = {}   # an entry whose use, or whose table's or column's use, makes a project depend on it
        whole: dict[str, set[str]] = {}   # a table used as a whole -> the projects that use it
        for u in self.db.execute("""
                SELECT DISTINCT u.source_key AS project, u.target_key AS key, CASE WHEN t.kind = 'column' THEN r.body ->> 'table' END AS tbl
                FROM current_links u JOIN entries t ON t.key = u.target_key JOIN revisions r ON r.id = t.head_revision WHERE u.relation = 'uses'"""):
            using.setdefault(u["key"], set()).add(u["project"])
            if u["tbl"]:  # a project that uses a column depends on what its table is built from
                using.setdefault(u["tbl"], set()).add(u["project"])
            else:
                whole.setdefault(u["key"], set()).add(u["project"])
        for r in self.db.execute("SELECT e.key, r.body ->> 'table' AS tbl FROM entries e JOIN revisions r ON r.id = e.head_revision "
                                 "WHERE e.kind = 'column' AND r.body ->> 'kind' = 'column' AND r.body ->> 'table' = ANY(%s)", (list(whole),)):
            using.setdefault(r["key"], set()).update(whole[r["tbl"]])  # and one that uses a table, on what each of its columns is built from
        above: dict[str, list[str]] = {}  # an entry -> what it is built from, for every entry at or above a used one
        for r in self.db.execute("""
                WITH RECURSIVE copies AS MATERIALIZED (SELECT * FROM copy_edges), reach(near, key) AS (
                  SELECT NULL::text COLLATE "C", k COLLATE "C" FROM unnest(%s::text[]) AS k
                  UNION
                  SELECT l.near, l.far FROM reach CROSS JOIN LATERAL """ + _edges("source_key", "target_key") + """ l)
                SELECT near, key AS far FROM reach WHERE near IS NOT NULL""", (list(using),)):
            above.setdefault(r["near"], []).append(r["far"])
        queue = deque(using)  # hand each entry's projects up to what it is built from, until nothing new arrives
        while queue:
            near = queue.popleft()
            for far in above.get(near, ()):
                known = using.setdefault(far, set())
                if not using[near] <= known:
                    known |= using[near]
                    queue.append(far)
        return {key: len(using.get(key, ())) for key in keys}

    def _user_counts_down(self, keys: list[str]) -> dict[str, int]:
        """One recursive query walks lineage down from all of the entries, and one more reads the uses of what it met."""
        reach: dict[str, set[str]] = {key: {key} for key in keys}
        for r in self.db.execute("""
                WITH RECURSIVE copies AS MATERIALIZED (SELECT * FROM copy_edges), reach(origin, key) AS (
                  SELECT k COLLATE "C", k COLLATE "C" FROM unnest(%s::text[]) AS k
                  UNION
                  SELECT reach.origin, l.far FROM reach CROSS JOIN LATERAL """ + _edges("target_key", "source_key") + """ l)
                SELECT origin, key FROM reach""", (list(keys),)):
            reach[r["origin"]].add(r["key"])
        nodes = set().union(*reach.values())
        table_of = {r["key"]: r["tbl"] for r in self.db.execute(
            "SELECT e.key, r.body ->> 'table' AS tbl FROM entries e JOIN revisions r ON r.id = e.head_revision "
            "WHERE e.kind = 'column' AND e.key = ANY(%s)", (list(nodes),))}
        columns_of: dict[str, list[str]] = {}
        for r in self.db.execute("SELECT e.key, r.body ->> 'table' AS tbl FROM entries e JOIN revisions r ON r.id = e.head_revision "
                                 "WHERE e.kind = 'column' AND r.body ->> 'kind' = 'column' AND r.body ->> 'table' = ANY(%s)",
                                 (list(nodes - table_of.keys()),)):
            columns_of.setdefault(r["tbl"], []).append(r["key"])
        through = {key: {t for node in found for t in ([node, table_of[node]] if node in table_of else [node, *columns_of.get(node, [])])}
                   for key, found in reach.items()}
        projects: dict[str, set[str]] = {}
        for r in self.db.execute("SELECT DISTINCT source_key, target_key FROM current_links WHERE relation = 'uses' AND target_key = ANY(%s)",
                                 (list(set().union(*through.values())),)):
            projects.setdefault(r["target_key"], set()).add(r["source_key"])
        return {key: len(set().union(*(projects.get(t, ()) for t in found))) for key, found in through.items()}

    def _linked(self, key: str, relation: str, direction: str, revision: str | None = None) -> list[dict]:
        """Entries one link away: what `key` points at (up), or what points at it (down). Up can be asked of an
        older revision of `key`; it answers with what that revision pinned."""
        if relation == "uses" and direction == "up":
            from .impact import impact
            uses = self.history.uses(key, revision)
            exposed = {i["key"]: i for i in impact(self, kinds=("changed", "retired"), uses=uses)}
            return [{**summary, "linked_revision": u["linked_revision"], "purpose": u["purpose"],
                     **({"pins": [{"via": "manual", **p} for p in u["pins"]]} if len(u["pins"]) > 1 else {}),
                     "changed_since": u["key"] in exposed, "severity": exposed.get(u["key"], {}).get("severity")}
                    for u, summary in zip(uses, self._summaries([u["key"] for u in uses]), strict=True)]
        if direction == "up":
            rows = self.db.execute("SELECT l.target_key AS other, l.target_revision, l.purpose, l.tenant, t.head_revision AS target_head FROM revision_links l "
                                   "JOIN entries t ON t.key = l.target_key WHERE l.source_revision = %s AND l.relation = %s ORDER BY l.target_key",
                                   (revision or self._required_head(key)["id"], relation)).fetchall()
        else:
            rows = self.db.execute("SELECT source_key AS other, target_revision, purpose, tenant, target_head FROM current_links "
                                   "WHERE target_key = %s AND relation = %s ORDER BY source_key", (key, relation)).fetchall()
        out = [{**summary, "linked_revision": r["target_revision"], "changed_since": r["target_revision"] != r["target_head"],
                **({"purpose": r["purpose"]} if relation == "uses" else {}), **({"tenant": r["tenant"]} if r["tenant"] else {})}
               for r, summary in zip(rows, self._summaries([r["other"] for r in rows]), strict=True)]
        return out

    def _walk_edges(self, key: str, direction: str) -> list[dict]:
        """Every lineage edge reachable from `key` going up (to what it is built from) or down, in one recursive query.
        Each row is `near` (closer to `key`) and `far`, with the pinned and head revisions and whether a copy adds it."""
        return self._walk_many([key], direction)

    def _walk_many(self, keys, direction: str, depth: int | None = None) -> list[dict]:
        """Bound recursion in SQL. Unlimited walks deduplicate by key alone to stop cycles."""
        mine, other = ("source_key", "target_key") if direction == "up" else ("target_key", "source_key")
        step = "reach.d + 1" if depth is not None else "0"
        return self.db.execute(f"""
                WITH RECURSIVE copies AS MATERIALIZED (SELECT * FROM copy_edges), reach(key, d) AS (
                  SELECT k COLLATE "C", 0 FROM unnest(%(keys)s::text[]) AS k
                  UNION
                  SELECT l.far, {step} FROM reach CROSS JOIN LATERAL {_edges(mine, other)} l
                  WHERE %(depth)s::int IS NULL OR reach.d < %(depth)s)
                SELECT l.near, l.far, l.target_revision, l.target_head, l.copy
                FROM (SELECT DISTINCT key FROM reach) reach CROSS JOIN LATERAL {_edges(mine, other)} l
                ORDER BY l.far""", {"keys": keys, "depth": depth}).fetchall()

    def _walk(self, key: str, direction: str) -> list[dict]:
        """Every entry reachable along lineage from `key`, nearest first. One recursive query reads the edges."""
        edges: dict[str, list[dict]] = {}
        for r in self._walk_edges(key, direction):
            edges.setdefault(r["near"], []).append(r)
        seen, found, queue = {key}, [], deque([(key, 0)])
        while queue:
            current, depth = queue.popleft()
            for r in edges.get(current, []):
                if r["far"] not in seen:
                    seen.add(r["far"])
                    found.append((r["far"], {"depth": depth + 1, "via": current, "changed_since": r["target_revision"] != r["target_head"]}))
                    queue.append((r["far"], depth + 1))
        return [{**summary, **how} for (_, how), summary in zip(found, self._summaries([k for k, _ in found]), strict=True)]

    def _users(self, key: str) -> list[dict]:
        """Projects that depend on a table or column, each once, by the strongest way it does."""
        kind = key.split(":", 1)[0]
        table = self._required_head(key)["body"]["table"] if kind == "column" else key
        reach = [(key, "direct")]
        if kind == "column":
            reach.append((table, "table"))
        else:
            reach += [(column, "column") for column in self._columns(key)]
        nodes = self._walk(key, "down")
        heads = self._heads(n["key"] for n in nodes if n["kind"] == "column")
        children: dict[str, list[str]] = {}
        for row in self.db.execute("""SELECT e.key, r.body->>'table' AS parent FROM entries e JOIN revisions r ON r.id = e.head_revision
                                      WHERE e.kind = 'column' AND r.body->>'table' = ANY(%s) ORDER BY e.key""",
                                   ([n["key"] for n in nodes if n["kind"] == "table"],)):
            children.setdefault(row["parent"], []).append(row["key"])
        for node in nodes:
            k = node["key"]
            reach.append((k, "downstream"))
            if node["kind"] == "column":
                reach.append((heads[k]["body"]["table"], "downstream"))
            else:
                reach += [(column, "downstream") for column in children.get(k, [])]
        from .impact import impact
        uses = self.history.uses(targets={through for through, _ in reach})
        changed = {(i["project"], i["key"]) for i in impact(self, kinds=("changed", "retired"), uses=uses)}
        using: dict[str, list[dict]] = {}
        for u in uses:
            using.setdefault(u["key"], []).append(u)
        found: dict[str, dict] = {}
        for through, how in reach:
            for u in using.get(through, []):
                project = u["project"]
                if project not in found or HOW.index(how) < HOW.index(found[project]["how"]):
                    found[project] = {"project": project, "how": how, "through": through, "purpose": u["purpose"],
                                      "changed_since": (project, through) in changed}
        return [found[k] for k in sorted(found, key=lambda k: (HOW.index(found[k]["how"]), k))]

    def find(self, query: str = "", kind: str | None = None, layer: str | None = None, limit: int = 50, retired: bool = False,
             tenant: str | None = None, copies: bool = False, offset: int = 0) -> list[dict]:
        """Entries whose name, description, definition, owner or tags hold every word, best match first. Retired
        tables and columns only with `retired`.

        A word matches the beginning of a word, or of its English stem's (`plans` finds `plan`), and an entry named by
        every word ranks above one that only mentions them. When nothing holds every word, a word that is in no entry
        is read as the registered word nearest it, and every result says so in `corrected` ({typed: read as}). When
        nothing holds every word still, the entries that hold some of them are answered, most words first, each with
        the words it holds in `matches_only`. A document says where the words are in it, in `match` (`search.py`).

        A definition stands for its copies: a copy that matches is answered as its definition, once, which says how
        many tenants have it (`tenants`). A copy is listed as itself only when a project used it, or with `copies`;
        it then names its `definition` and `tenant`. With `tenant`, each definition also says what that tenant has of
        it (`at_tenant`), and its traps are the ones for that tenant."""
        from . import tenants as of_tenants
        require(kind is None or kind in KINDS, "kind", f"kind is one of: {', '.join(KINDS)}")
        require(isinstance(query, str) and len(query) <= 300, "query", "Search with at most 300 characters")
        tenant = of_tenants.named(self, tenant)
        from . import search
        words = TOKEN.findall(query.lower())
        stemmed = search.stems(self.db, words)
        hits: LiteralString = ("SELECT e.key, e.kind, e.head_revision, ts_rank(e.search, q) AS rank FROM entries e, to_tsquery('simple', %(words)s) q "
                               "WHERE e.search @@ q AND (%(kind)s::text IS NULL OR e.kind = %(kind)s)" if words else
                               "SELECT e.key, e.kind, e.head_revision, 0::real AS rank FROM entries e WHERE (%(kind)s::text IS NULL OR e.kind = %(kind)s)")
        require(isinstance(limit, int) and limit > 0 and isinstance(offset, int) and offset >= 0, "limit", "Use a positive limit and a nonnegative offset")
        if copies:
            matching = hits
        else:  # a hit on a copy counts for its definition: the copy's table, or its column of the same name
            matching = of_tenants.HIDDEN + ", hits AS (" + hits + """), placed AS (
                SELECT h.rank, CASE WHEN c.copy_key IS NULL OR c.copy_key IN (SELECT tbl FROM used) THEN h.key
                                    WHEN h.kind = 'table' THEN c.definition ELSE coalesce(d.key, h.key) END AS shown
                FROM (SELECT h.*, CASE h.kind WHEN 'table' THEN h.key WHEN 'column' THEN (r.body ->> 'table') COLLATE "C" END AS tbl, r.body ->> 'name' AS name
                      FROM hits h LEFT JOIN revisions r ON h.kind = 'column' AND r.id = h.head_revision) h
                LEFT JOIN copies c ON c.copy_key = h.tbl
                LEFT JOIN entries d ON h.kind = 'column' AND d.key = ('column:' || substr(c.definition, 7) || '.' || h.name) COLLATE "C")
                SELECT shown AS key, max(rank) AS rank FROM placed GROUP BY shown"""

        def ranked(joined: str) -> list:
            # Filter the displayed entry after folding copies. Keep all matching keys for word ranking
            # so the last page cannot switch to a different spelling or partial matches.
            return self.db.execute(f"""
                WITH matched AS ({matching})
                SELECT m.key, m.rank FROM matched m JOIN entries e ON e.key = m.key JOIN revisions r ON r.id = e.head_revision
                LEFT JOIN entries parent ON e.kind = 'column' AND parent.key = r.body->>'table'
                LEFT JOIN revisions t ON t.id = parent.head_revision
                WHERE (%(layer)s::text IS NULL OR coalesce(t.body, r.body)->>'layer' = %(layer)s)
                  AND (%(retired)s OR NOT {retired_sql()})
                ORDER BY m.key LIMIT %(limit)s OFFSET %(offset)s""",
                {"words": joined.join(search.part(w, stemmed) for w in words), "kind": kind, "layer": layer, "retired": retired,
                 "limit": None if words else limit, "offset": 0 if words else offset}).fetchall()

        rows, corrected, some = ranked(" & "), {}, None
        if words and not rows:  # a word in no entry is read as the nearest word that is in one
            corrected = search.corrections(self.db, search.missing(self.db, words, stemmed))
            if corrected:
                typed, words = words, [corrected.get(w, w) for w in words]
                stemmed = search.stems(self.db, words)
                rows = ranked(" & ")
                corrected = {w: corrected[w] for w in typed if w in corrected}
        if len(words) > 1 and not rows and [w for w in words if w in stemmed]:  # nothing holds every word: what holds some, most first
            words = [w for w in words if w in stemmed]  # a stop word (one with no stem), such as `and`, is too common to answer
            rows = ranked(" | ")
            some = search.matched(self.db, [r["key"] for r in rows], words, stemmed)
        if words:
            from .popularity import boost, counts  # a match on a much-read table (or a column of one) ranks a little higher
            tables = {r["key"]: (r["key"] if r["key"].startswith("table:") else
                                 "table:" + r["key"][7:].rsplit(".", 1)[0] if r["key"].startswith("column:") else None) for r in rows}
            used = counts(self, sorted({t for t in tables.values() if t}))
            # most words first when only some match; then an entry its words name ranks above one that only mentions them
            rows = sorted(rows, key=lambda r: (-len((some or {}).get(r["key"], ())), -r["rank"] * boost(used.get(tables[r["key"]], 0))
                                               * search.named(r["key"], words, stemmed), r["key"]))
            rows = rows[offset:offset + limit]
        found = self._summaries([r["key"] for r in rows], users=True)
        traps = self._traps([s["key"] for s in found if s["kind"] in ("table", "column")], tenant)
        found = [{"traps": traps[s["key"]], **s} if traps.get(s["key"]) else s for s in found]  # a result with traps says them first
        found = [{**s, **({"corrected": corrected} if corrected else {}), **({"matches_only": some.get(s["key"], [])} if some is not None else {})}
                 for s in found]
        found = search.document_matches(self.db, found, words, stemmed)
        from .measurements import annotate
        return annotate(self, of_tenants.annotate(self, found, tenant))

    def get(self, name: str, tenant: str | None = None) -> dict:
        """One entry in full: what it says, what it is built from, what is built from it, who uses it, and its history.

        A copy of a definition also says what its definition says of it: the claims, joins, glossary terms, privacy
        fields and quality results, each marked `from_definition`. A definition says how its tenants stand in
        `tenants`: how many have it, what differs between them rolled up, and where their columns differ. With
        `tenant`, a definition is read for that tenant: its own facts for every tenant and for that one, merged with
        those of the tenant's copy when it is registered, and `at_tenant` says what the tenant has of it."""
        from . import tenants as of_tenants
        key, tenant = self.resolve(name), of_tenants.named(self, tenant)
        out = self._view(self._head(key))
        del out["links"]
        out["history"] = [{"revision": r["id"], "registered_by": r["actor"], "at": stamp(r["recorded_at"])} for r in self.db.execute(
            "SELECT id, actor, recorded_at FROM revisions WHERE entry_key = %s ORDER BY recorded_at DESC, seq DESC", (key,))]
        place = of_tenants.places(self, [key]).get(key) or {"definition_table": None, "definition": None, "tenant": None, "is_definition": False}
        if tenant and place["definition_table"]:  # a copy is of one tenant already
            require(tenant == place["tenant"], "tenant", f"{key} is the copy of {place['definition_table']} for "
                    + (f"tenant {place['tenant']}" if place["tenant"] else "no named tenant") + f": read {place['definition_table']} for tenant {tenant}")
            tenant = None
        require(not tenant or place["is_definition"], "tenant", f"{key} is not a definition with copies, so it reads the same for every tenant")
        standing = of_tenants.for_definition(self, key, tenant, rows=bool(tenant)) if place["is_definition"] and not place["definition_table"] else None
        if out["kind"] == "document":
            out["describes"] = self._described(out["revision"])
            out["relied_on_by"] = [{"model": r["project_key"].removeprefix("project:"), "version": r["version"], "revision": r["document_revision"],
                                    "pinned_by": r["pinned_by"], "why": r["why"], "changed_since": r["document_revision"] != out["revision"]}
                                   for r in self.db.execute("""SELECT b.project_key, b.version, d.* FROM build_documents d JOIN model_builds b ON b.id = d.build_id
                                                               WHERE d.document_key = %s ORDER BY b.recorded_at DESC, b.id DESC""", (key,))]
            return out
        out["documents"] = self.documents(key, tenant)
        if out["kind"] in ("table", "column"):  # what to know before querying it comes first
            from .joins import for_entry as joins_for
            out = {**{f: out[f] for f in ("key", "kind", "title")}, "traps": self._traps([key], tenant)[key], **out, "joins": joins_for(self, key, tenant)}
        if out["kind"] == "term":
            out["domain"] = self._linked(key, "in_domain", "up")
            out["meant_by"] = self._linked(key, "means", "down")  # the tables and columns that mean it
            return out
        if out["kind"] == "domain":
            out["members"] = self._linked(key, "in_domain", "down")  # its tables, projects and terms
            return out
        if out["kind"] in ("table", "project"):
            out["domain"] = self._linked(key, "in_domain", "up")
        if out["kind"] == "project":
            out["uses"] = self._linked(key, "uses", "up")
            out["model_versions"] = self.models(key)
            return out
        out.update(derived_from=self._linked(key, "derived_from", "up"), feeds=self._linked(key, "derived_from", "down"), used_by=self._users(key))
        if out["kind"] == "table":
            columns = self._summaries(self._columns(key))
            out["columns"] = [c for c in columns if not c.get("retired")]
            out["retired_columns"] = [c for c in columns if c.get("retired")]
            out["copies"] = self._linked(key, "instance_of", "up")         # what this definition is copied to, each with its tenant
            out["copy_of"] = self._linked(key, "instance_of", "down")      # the definitions this table is a copy of
            out["foreign_keys"], out["referenced_by"] = self._foreign_keys(key)
            from .popularity import read_with, reads
            out["usage"] = {**reads(self, [key])[key], "window_days": 30, "read_with": read_with(self, key, limit=5)}
            from .measurements import latest
            out["measured"] = latest(self, [key]).get(key)  # rows, size and freshness: what changes with the data, not the definition
        out["terms"] = self._linked(key, "means", "up")
        if out["kind"] in ("table", "column"):
            from .quality import for_entry
            found = for_entry(self, key, tenant=tenant)
            out["quality"] = {"status": found["status"], "results": found["results"]}
        if out["kind"] == "column":
            out["references"] = self._linked(key, "references", "up")
            out["referenced_by"] = self._linked(key, "references", "down")
        if place["definition_table"]:  # a copy: its tenant, and what its definition says that it does not say itself
            out |= {"tenant": place["tenant"]} if place["tenant"] else {}
            if out["kind"] == "column":
                out["copy_of"] = self._summaries([place["definition"]]) if place["definition"] else []
            if place["definition"]:
                said = self._required_head(place["definition"])["body"]
                taken = [f for f in ("pii", *PRIVACY) if out.get(f) is None and said.get(f) is not None]
                mine = {t["key"] for t in out["terms"]}
                out |= {f: said[f] for f in taken}
                out["terms"] += [{**t, "from_definition": True} for t in self._linked(place["definition"], "means", "up") if t["key"] not in mine]
                out["from_definition"] = {"key": place["definition"], "fields": taken}
        elif standing and tenant:
            at = standing["rows"][0]
            out["at_tenant"] = {k: v for k, v in at.items() if k not in ("claims", "joins")}
            out["tenants"] = {"tenants": standing["tenants"], "registered": standing["registered"]}
        elif standing:
            out["tenants"] = {k: v for k, v in standing.items() if k not in ("key", "kind", "title", "definition")}
        return out

    def _foreign_keys(self, table: str) -> tuple[list[dict], list[dict]]:
        """A table's foreign keys, column by column, and the columns of other tables that reference its columns."""
        columns = self._columns(table)
        out = self.db.execute("SELECT source_key, target_key, target_revision <> target_head AS changed FROM current_links "
                              "WHERE relation = 'references' AND source_key = ANY(%s) ORDER BY source_key, target_key", (columns,)).fetchall()
        into = self.db.execute("SELECT source_key, target_key FROM current_links WHERE relation = 'references' AND target_key = ANY(%s) "
                               "ORDER BY source_key, target_key", (columns,)).fetchall()
        tables = {r["entry_key"]: r["body"]["table"] for r in self._heads({r["target_key"] for r in out} | {r["source_key"] for r in into}).values()}
        return ([{"column": r["source_key"], "references": r["target_key"], "table": tables[r["target_key"]], "changed_since": r["changed"]} for r in out],
                [{"column": r["source_key"], "table": tables[r["source_key"]], "references": r["target_key"]} for r in into
                 if tables[r["source_key"]] != table])

    def set_created_by(self, table: str, created_by: dict | None) -> dict:
        """Say what created a table or file (a script, a notebook, a query), keeping everything else it says. None clears it."""
        body = self._required_head(self.resolve(table, ("table",)))["body"]
        return self.put("table", {"path": body["path"], "created_by": created_by or {}}, merge=True)  # {} says it outright: nothing

    def set_references(self, column: str, targets: list[str]) -> dict:
        """Say which columns a column's values are drawn from (a foreign key), keeping everything else it says. No
        targets clears them."""
        body = self._required_head(self.resolve(column, ("column",)))["body"]
        return self.put("column", {"table": body["table"], "name": body["name"], "references": targets}, merge=True)

    def _described(self, revision: str) -> list[dict]:
        rows = self.db.execute("""SELECT l.target_key, l.target_revision, l.section, l.says, l.claims, t.head_revision FROM revision_links l
                                  JOIN entries t ON t.key = l.target_key WHERE l.source_revision = %s AND l.relation = 'describes'
                                  ORDER BY l.section NULLS FIRST, l.target_key""", (revision,)).fetchall()
        return [{**summary, "linked_revision": r["target_revision"], "changed_since": r["target_revision"] != r["head_revision"],
                 "section": r["section"], "says": r["says"], "claims": [{"claim": c["kind"], **{f: c[f] for f in ("severity", "section", "says")},
                                                                         **{f: c[f] for f in ("tenant", "value", "unit", "measure") if c.get(f) is not None}}
                                                                        for c in r["claims"] or [] if c["kind"]]}
                for r, summary in zip(rows, self._summaries([r["target_key"] for r in rows]), strict=True)]

    def documents(self, name: str, tenant: str | None = None) -> list[dict]:
        """What documents say about an entry now, traps first: one row for each claim a page makes about it, with the
        part of the page, what it says, and the claim's kind (`claim`: trap, vocab, stat or coverage; None for what a
        page says without one) and `severity`. A column also gets what pages say about its table: every typed claim,
        and what a page says without a kind when it says nothing of the column itself. A table also gets the typed
        claims pages make about its columns, as `get_entry`'s traps do, but not what they say of a column without a
        kind, so a wide table stays readable. `through` is the entry the page said it of. `changed_since`: that entry
        was redefined after the page described it.

        A claim that holds for one tenant names it (`tenant`). A copy of a definition also gets what pages say about
        its definition, for every tenant and for its own, marked `from_definition`. A definition gets the claims for
        every tenant; those of single tenants are rolled up in its `tenants`, and `tenant` adds that tenant's, with
        what pages say about its registered copy."""
        from . import tenants as of_tenants
        key, tenant = self.resolve(name, DESCRIBED), of_tenants.named(self, tenant)
        body = self._required_head(key)["body"]
        around = [key] + ([body["table"]] if body["kind"] == "column" else [])
        found = of_tenants.sources(self, around, tenant)
        through = [s for k in around for s in found.get(k) or [{"key": k, "via": None, "tenants": None, "tenant": None}]]
        order = [s["key"] for s in through]
        rows = self.db.execute("""SELECT l.*, d.body ->> 'title' AS title, d.body ->> 'doc_kind' AS doc_kind FROM current_links l
                                  JOIN entries e ON e.key = l.source_key JOIN revisions d ON d.id = e.head_revision
                                  WHERE l.relation = 'describes' AND l.target_key = ANY(%s) ORDER BY l.source_key""", (order,)).fetchall()
        rows = [{**r, "of": r["target_key"]} for r in rows]  # `of`: the source the link is read through
        if body["kind"] == "table":  # a table's sources are tables: what pages claim about their columns comes in through them
            rows += self.db.execute("""SELECT l.*, d.body ->> 'title' AS title, d.body ->> 'doc_kind' AS doc_kind, tr.body ->> 'table' AS of
                                       FROM current_links l JOIN entries e ON e.key = l.source_key JOIN revisions d ON d.id = e.head_revision
                                       JOIN entries t ON t.key = l.target_key JOIN revisions tr ON tr.id = t.head_revision
                                       WHERE l.relation = 'describes' AND l.claims IS NOT NULL AND t.kind = 'column' AND tr.body ->> 'table' = ANY(%s)
                                       ORDER BY l.source_key, l.target_key""", (order,)).fetchall()
        own = {r["source_key"] for r in rows if r["target_key"] == key}  # the pages that describe the entry itself
        out, read = [], of_tenants.claims(self)
        for r in rows:
            source = through[order.index(r["of"])]
            for c in read(r["claims"] or [{"kind": None, "severity": None, "section": r["section"], "says": r["says"]}]):
                if source["tenants"] is not None and c["tenant"] not in source["tenants"]:
                    continue
                if c["kind"] or (r["target_key"] == r["of"] and (r["target_key"] == key or r["source_key"] not in own)):
                    out.append({"document": r["source_key"], "title": r["title"], "doc_kind": r["doc_kind"], "section": c["section"], "says": c["says"],
                                "claim": c["kind"], "severity": c["severity"], "through": r["target_key"],
                                "changed_since": r["target_revision"] != r["target_head"], **of_tenants.marks(source, c["tenant"]),
                                "_at": (order.index(r["of"]), r["target_key"] != r["of"], r["target_key"])})
        return [{k: v for k, v in d.items() if k != "_at"}
                for d in sorted(out, key=lambda d: (*_trap_order(d), d["_at"], d.get("tenant") or "", d["document"]))]

    def _traps(self, keys: list[str], tenant: str | None = None) -> dict[str, list[dict]]:
        """The traps documents record for each of these tables and columns, worst first: what looks right and is not.
        A table gets its columns' traps too, and a column its table's, since either is what a query of it meets.
        `on` is the entry the page said it of.

        A trap that holds for one tenant names it (`tenant`). A copy also gets its definition's traps, for every
        tenant and its own, marked `from_definition`. A definition gets the traps for every tenant, then those of
        single tenants rolled up: one row for each thing said, with the `tenants` that say it and their `count`.
        With `tenant`, it gets that tenant's instead, and those of the tenant's registered copy."""
        if not keys:
            return {}
        from . import tenants as of_tenants
        heads = self._heads(keys)
        table_of = {k: heads[k]["body"]["table"] for k in keys if heads[k]["body"]["kind"] == "column"}
        found = of_tenants.sources(self, sorted({*keys, *table_of.values()}), tenant)
        spots = {key: [*found[key], *(found[table_of[key]] if key in table_of else [])] for key in keys}
        entries = sorted({s["key"] for among in spots.values() for s in among})
        rows = self.db.execute("""SELECT l.source_key, l.target_key, l.claims, l.target_revision <> l.target_head AS changed, d.body ->> 'title' AS title,
                                         CASE WHEN t.kind = 'column' THEN tr.body ->> 'table' END AS tbl
                                  FROM current_links l JOIN entries e ON e.key = l.source_key JOIN revisions d ON d.id = e.head_revision
                                  JOIN entries t ON t.key = l.target_key JOIN revisions tr ON tr.id = t.head_revision
                                  WHERE l.relation = 'describes' AND l.claims IS NOT NULL
                                    AND (l.target_key = ANY(%s) OR (t.kind = 'column' AND tr.body ->> 'table' = ANY(%s)))
                                  ORDER BY l.target_key, l.source_key""", (entries, [k for k in entries if k.startswith("table:")])).fetchall()
        own: dict[str, list[dict]] = {}
        of_columns: dict[str, list[dict]] = {}
        read = of_tenants.claims(self)
        for r in rows:
            traps = [{"on": r["target_key"], "severity": c["severity"], "says": c["says"], "document": r["source_key"], "title": r["title"],
                      "section": c["section"], "changed_since": r["changed"], "tenant": c["tenant"]} for c in read(r["claims"]) if c["kind"] == "trap"]
            own.setdefault(r["target_key"], []).extend(traps)
            if r["tbl"]:
                of_columns.setdefault(r["tbl"], []).extend(traps)
        out: dict[str, list[dict]] = {}
        for key in keys:
            out[key] = []
            for source in spots[key]:  # a table's sources are tables, and give their columns' traps too
                said = own.get(source["key"], []) + (of_columns.get(source["key"], []) if key not in table_of else [])
                out[key] += [{**{k: v for k, v in t.items() if k != "tenant"}, **of_tenants.marks(source, t["tenant"])} for t in said
                             if source["tenants"] is None or t["tenant"] in source["tenants"]]
        rolled = {key: table_of.get(key, key) for key in keys if found[key][0]["tenants"] == {None}}  # definitions read for no one tenant
        claims = of_tenants.tenant_claims(self, sorted(set(rolled.values())))
        for key, table in rolled.items():
            out[key] += [{"on": r["on"], "severity": r["severity"], "says": r["said"], "document": r["document"], "title": r["title"], "section": r["section"],
                          "changed_since": r["changed_since"], "tenants": r["tenants"], "count": r["count"]}
                         for r in of_tenants.rollups([c for c in claims[table] if c["claim"] == "trap" and (key == table or c["on"] in (key, table))])]
        # what the source itself refuses: a table that must be filtered on its partition column. No document says it, the table does
        tables = self._heads(sorted(set(table_of.values())))
        for key in keys:
            row = tables[table_of[key]] if key in table_of else heads[key]
            where = (row["body"].get("source") or {}).get("bigquery") or {}
            if where.get("require_partition_filter"):
                column = (where.get("partitioning") or "").partition(":")[2]
                out[key].append({"on": row["body"]["key"], "severity": "medium", "document": None, "title": None, "section": None, "changed_since": False,
                                 "says": f"Queries must filter on the partition column{f' {column}' if column else ''}: BigQuery rejects them otherwise",
                                 "source": "bigquery"})
        return {key: sorted(traps, key=lambda t: (SEVERITIES.index(t["severity"] or "medium"), t["on"] != key, "count" in t, t["on"], t["document"] or "",
                                                   t.get("tenant") or "")) for key, traps in out.items()}

    def lineage(self, name: str, direction: str = "both") -> dict:
        """Upstream: what a table or column is built from. Downstream: what a change to it reaches."""
        require(direction in ("up", "down", "both"), "direction", "direction is up, down or both")
        key = self.resolve(name, ("table", "column"))
        out = self._summary(key)
        if direction in ("up", "both"):
            out["upstream"] = self._walk(key, "up")
        if direction in ("down", "both"):
            out["downstream"] = self._walk(key, "down")
        return out

    def graph(self, name: str, direction: str = "both", depth: int | None = None, projects: bool = False, level: str = "column") -> dict:
        """Lineage around an entry as a graph: every node and every edge, for the explorer. See `odcl.graph`."""
        from .graph import graph
        return graph(self, name, direction, depth, projects, level)

    def used_by(self, name: str) -> dict:
        """Which projects depend on a table or column: directly, through its table or columns, or through data built from it."""
        key = self.resolve(name, ("table", "column"))
        users = self._users(key)
        projects = [{**u, "title": summary["title"], "owner": summary["owner"]}
                    for u, summary in zip(users, self._summaries([u["project"] for u in users]), strict=True)]
        return {**self._summary(key), "projects": projects}

    def uses(self, name: str, upstream: bool = False, revision: str | None = None) -> dict:
        """What a project used. With `upstream`, also everything that data is built from. With `revision`, what an
        older revision of the project had pinned; `changed_since` still compares with the data as it is now."""
        key = self.resolve(name, ("project",))
        used = self._linked(key, "uses", "up", revision)
        out = {**self._summary(key), **({"at_revision": revision} if revision else {}), "uses": used}
        if upstream and revision:
            roots = {p["revision"] for u in used for p in u.get("pins", [{"revision": u["linked_revision"]}])}
            past = {}
            for edge in self.history.upstream(roots):
                body = edge["body"]
                if edge["revision"] not in roots:
                    past[edge["revision"]] = {**{k: body.get(k) for k in ("key", "kind", "title", "owner", "description", "dtype", "layer", "system")},
                                              "revision": edge["revision"]}
            out["built_from"] = sorted(past.values(), key=lambda n: (n["key"], n["revision"]))
        elif upstream:
            seen, reached = {u["key"] for u in used}, []
            for u in used:
                for node in self._walk(u["key"], "up"):
                    if node["key"] not in seen:
                        seen.add(node["key"])
                        reached.append({k: v for k, v in node.items() if k not in ("depth", "via", "changed_since")})
            out["built_from"] = sorted(reached, key=lambda n: n["key"])
        return out

    def diff(self, name: str, since=None, until=None) -> dict:
        """What changed in an entry, and a table's columns, between two revisions or times, each change labelled
        cosmetic, additive, semantic or breaking. See `odcl.changes`."""
        from .changes import diff
        return diff(self, name, since, until)

    def rely(self, name: str, version: str, documents: list[str], why: str | None = None) -> dict:
        """Record that a model version relied on these documents, each at the revision current when it was trained."""
        from .vertex import rely
        return rely(self, name, version, documents, why)

    def tenants(self, name: str, tenant: str | None = None, limit: int = 100, offset: int = 0) -> dict:
        """A definition's tenants: how many have it, what differs between them rolled up, where their columns differ,
        and a row per tenant. See `odcl.tenants`."""
        from .tenants import for_definition
        return for_definition(self, name, tenant, limit, offset=offset)

    def explain_model(self, name: str, version: str) -> dict:
        """One model version traced from its training task back to the raw column behind each input field."""
        from .vertex import explain_model
        return explain_model(self, name, version)

    # ---- query history ---------------------------------------------------------------------------------------
    @staticmethod
    def _job(row: dict) -> dict:
        return {"project": row["execution_project"], "location": row["location"], "job_id": row["job_id"], "parent_job_id": row["parent_job_id"],
                "created": stamp(row["created_at"]), "ended": stamp(row["ended_at"]) if row["ended_at"] else None, "state": row["state"],
                "outcome": runs.outcome("bigquery", row["state"], row["error_reason"]),
                "statement_type": row["statement_type"], "error_reason": row["error_reason"], "cache_hit": row["cache_hit"],
                "processed_bytes": row["processed_bytes"], "billed_bytes": row["billed_bytes"], "slot_ms": row["slot_ms"],
                "pattern_id": row["pattern_id"], "gaps": row["gaps"]}

    def table_history(self, name: str, since: datetime | timedelta = timedelta(days=7), patterns: bool = False, limit: int = 100) -> dict:
        """The query jobs that reported reading or writing a table since a time, newest first, from the job
        history already synced. `name` is the table's key or its BigQuery path; it need not be registered.

        A job is where and when a query ran. It shows the table was used, not which of its fields mattered.
        With `patterns`, the jobs are also grouped by query shape, most run first."""
        require(isinstance(name, str) and name.strip(), "key", "Name a table")
        require(isinstance(limit, int) and 1 <= limit <= 1000, "limit", "limit is between 1 and 1000")
        table = name.strip().removeprefix("table:")
        since = now() - since if isinstance(since, timedelta) else since
        require(isinstance(since, datetime) and since.tzinfo is not None, "since", "since is a span of time or a moment with a time zone")
        rows = self.db.execute("""
            SELECT j.*, array_agg(DISTINCT t.role ORDER BY t.role) AS roles
            FROM query_tables t JOIN query_jobs j USING (execution_project, location, job_id)
            WHERE lower(t.table_key) = lower(%s) AND j.created_at >= %s
            GROUP BY j.execution_project, j.location, j.job_id ORDER BY j.created_at DESC, j.job_id""", (table, since)).fetchall()
        # a script and its statements both carry the bytes: count the statements where both matched
        parents = {(r["execution_project"], r["parent_job_id"]) for r in rows if r["parent_job_id"]}
        counted = [r for r in rows if (r["execution_project"], r["job_id"]) not in parents]
        out = {"table": table, "since": stamp(since), "jobs": [{**self._job(r), "roles": r["roles"]} for r in rows[:limit]],
               "totals": {"jobs": len(rows), "billed_bytes": sum(r["billed_bytes"] or 0 for r in counted), "slot_ms": sum(r["slot_ms"] or 0 for r in counted)},
               "more": len(rows) > limit,
               "synced": [{"project": r["execution_project"], "until": stamp(r["until"])} for r in self.db.execute(
                   "SELECT execution_project, max(completed_until) AS until FROM sync_cursors WHERE source = 'bigquery.jobs' "
                   "GROUP BY execution_project ORDER BY execution_project")]}
        if patterns:
            groups: dict[int, dict] = {}
            for r in rows:  # newest first, so the first job seen for a shape is its latest run
                if r["pattern_id"] is not None:
                    group = groups.setdefault(r["pattern_id"], {"pattern_id": r["pattern_id"], "executions": 0, "last_run": stamp(r["created_at"]),
                                                                "example_job": {"project": r["execution_project"], "location": r["location"], "job_id": r["job_id"]}})
                    group["executions"] += 1
            for r in self.db.execute("SELECT id, template FROM query_patterns WHERE id = ANY(%s)", (list(groups),)):
                groups[r["id"]]["template"] = r["template"]
            out["patterns"] = sorted(groups.values(), key=lambda g: (-g["executions"], g["pattern_id"]))
        return out

    def query_jobs(self, project: str, since: datetime | None = None, limit: int = 1000) -> list[dict]:
        """Every job synced for an execution project, newest first, with the tables each reported reading and writing."""
        rows = self.db.execute("""
            SELECT j.*,
              ARRAY(SELECT t.table_key FROM query_tables t WHERE (t.execution_project, t.location, t.job_id) = (j.execution_project, j.location, j.job_id)
                    AND t.role = 'read' ORDER BY t.table_key) AS reads,
              ARRAY(SELECT t.table_key FROM query_tables t WHERE (t.execution_project, t.location, t.job_id) = (j.execution_project, j.location, j.job_id)
                    AND t.role = 'write' ORDER BY t.table_key) AS writes
            FROM query_jobs j WHERE j.execution_project = %s AND (%s::timestamptz IS NULL OR j.created_at >= %s)
            ORDER BY j.created_at DESC, j.job_id LIMIT %s""", (project, since, since, limit)).fetchall()
        return [{**self._job(r), "reads": r["reads"], "writes": r["writes"]} for r in rows]

    # ---- runs and models -------------------------------------------------------------------------------------
    def runs(self, system: str | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
        """Recorded runs, newest first: Dataform invocations and actions, Vertex AI pipeline tasks, and runs
        reported over OpenLineage. `job` is what ran; `inputs` and `outputs` are table keys when the run said."""
        require(isinstance(limit, int) and 1 <= limit <= 1000, "limit", "limit is between 1 and 1000")
        require(isinstance(offset, int) and offset >= 0, "offset", "offset must be nonnegative")
        rows = self.db.execute("""
            SELECT e.*, p.native_key AS parent_key FROM executions e LEFT JOIN executions p ON p.id = e.parent_id
            WHERE %(system)s::text IS NULL OR e.system = %(system)s
            ORDER BY COALESCE(e.ended_at, e.started_at, e.observed_at) DESC, e.id DESC LIMIT %(limit)s OFFSET %(offset)s""",
            {"system": system, "limit": limit, "offset": offset}).fetchall()
        out = []
        for r in rows:
            ev = r["evidence"]
            job = ev.get("job") or ev.get("target") or (f"{ev['pipeline_run'].rsplit('/', 1)[-1]} / {ev['task']}" if ev.get("task") else None) or r["native_key"]
            outputs = ev.get("outputs") or ([f"table:{ev['target']}"] if ev.get("target") else [])
            out.append({"system": r["system"], "kind": r["kind"], "run": r["native_key"], "job": job, "state": r["state"], "outcome": runs.outcome(r["system"], r["state"]),
                        "started": stamp(r["started_at"]) if r["started_at"] else None, "ended": stamp(r["ended_at"]) if r["ended_at"] else None,
                        "inputs": ev.get("inputs") or [], "outputs": outputs, "parent": r["parent_key"] or ev.get("parent"), "sql": ev.get("sql"),
                        "bigquery_job": {"project": r["job_project"], "location": r["job_location"], "job_id": r["job_id"]} if r["job_id"] else None})
        return out

    def models(self, project: str | None = None) -> list[dict]:
        """Recorded model versions, newest first, with the dataset version each read; with `project`, only its own."""
        key = f"project:{project.strip().lower().removeprefix('project:')}" if project else None
        return [{"model": r["project_key"].removeprefix("project:"), "version": r["version"], "dataset_version": r["reference"],
                 "artifact": r["artifact_uri"], "trained_at": stamp(r["trained_at"]) if r["trained_at"] else None,
                 "recorded_by": r["recorded_by"], "recorded_at": stamp(r["recorded_at"])}
                for r in self.db.execute("SELECT b.*, d.reference, t.ended_at AS trained_at FROM model_builds b JOIN dataset_versions d ON d.id = b.dataset_version_id "
                                         "JOIN executions t ON t.id = b.producing_execution "
                                         "WHERE %(key)s::text IS NULL OR b.project_key = %(key)s ORDER BY b.recorded_at DESC, b.id DESC", {"key": key})]

    # ---- lists -----------------------------------------------------------------------------------------------
    def tables(self, layer: str | None = None, system: str | None = None, retired: bool = False, sort: str = "key", copies: bool = False,
               limit: int | None = None, offset: int = 0) -> list[dict]:
        """Every table, by key: its layer and system, how many columns it has, how many projects depend on it, and
        when it last changed. Retired tables only with `retired`; retired columns are not counted. Each also says how many
        query jobs read it in the last 30 days (`reads`), and `sort="reads"` puts the most read first. A definition stands
        for its copies and says how many tenants have it (`tenants`); a copy is listed only when a project used it, or
        with `copies`, and names its `definition` and `tenant`."""
        return self.table_page(layer, system, retired, sort, copies, limit=limit, offset=offset)["tables"]

    def table_page(self, layer: str | None = None, system: str | None = None, retired: bool = False, sort: str = "key", copies: bool = False,
                   limit: int | None = 100, offset: int = 0) -> dict:
        """`limit` of the tables `tables` lists, from the `offset`th on: {tables, total, layers, systems}. `total` is how
        many match, and `layers` and `systems` are the ones there are to choose from, whatever was chosen. Only the
        tables on the page are counted and summarised, so a page of a large catalog costs what a page of a small one does."""
        require(sort in ("key", "reads"), "sort", "sort is key or reads")
        require(limit is None or (isinstance(limit, int) and 1 <= limit <= 1000), "limit", "limit is between 1 and 1000")
        require(isinstance(offset, int) and offset >= 0, "offset", "offset is 0 or more")
        from . import tenants as of_tenants
        from .measurements import annotate
        from .popularity import counts
        hidden = set() if copies else of_tenants.hidden_copies(self)
        rows = [r for r in self.db.execute(f"""
            SELECT e.key, r.recorded_at, r.body ->> 'layer' AS layer, r.body ->> 'system' AS system
            FROM entries e JOIN revisions r ON r.id = e.head_revision
            WHERE e.kind = 'table' AND (%(retired)s OR NOT {retired_sql()}) ORDER BY e.key""", {"retired": retired}) if r["key"] not in hidden]
        choices = {field: sorted({r[field] for r in rows if r[field]}) for field in ("layer", "system")}
        rows = [r for r in rows if (not layer or r["layer"] == layer) and (not system or r["system"] == system)]
        used = None
        if sort == "reads":  # the order needs every table's reads; by key, only the page's
            used = counts(self, [r["key"] for r in rows])
            rows.sort(key=lambda r: (-used[r["key"]], r["key"]))
        total = len(rows)
        rows = rows[offset:] if limit is None else rows[offset:offset + limit]
        keys = [r["key"] for r in rows]
        used = used or counts(self, keys)
        columns = {r["tbl"]: r["n"] for r in self.db.execute(f"""
            SELECT cr.body ->> 'table' AS tbl, count(*) AS n FROM entries c JOIN revisions cr ON cr.id = c.head_revision
            WHERE c.kind = 'column' AND cr.body ->> 'kind' = 'column' AND NOT {retired_sql('cr')}
              AND (%(keys)s::text[] IS NULL OR cr.body ->> 'table' = ANY(%(keys)s)) GROUP BY 1""", {"keys": None if limit is None else keys})}
        out = [{**summary, "columns": columns.get(r["key"], 0), "changed": stamp(r["recorded_at"]), "reads": used[r["key"]]}
               for r, summary in zip(rows, self._summaries(keys, users=True), strict=True)]
        return {"tables": annotate(self, of_tenants.annotate(self, out)), "total": total, "layers": choices["layer"], "systems": choices["system"]}

    def set_terms(self, name: str, terms: list[str]) -> dict:
        """Say which glossary terms a table or column means, keeping everything else it says. No terms clears them."""
        body = self._required_head(self.resolve(name, ("table", "column")))["body"]
        where = {"path": body["path"]} if body["kind"] == "table" else {"table": body["table"], "name": body["name"]}
        return self.put(body["kind"], {**where, "terms": [self.resolve(t, ("term",)) for t in terms]}, merge=True)

    def set_domain(self, name: str, domain: str | None) -> dict:
        """Put a table, project or term in a domain, keeping everything else it says. None takes it out."""
        key = self.resolve(name, ("table", "project", "term"))
        body = self._required_head(key)["body"]
        where = {"path": body["path"]} if body["kind"] == "table" else {"name": body["name"]}
        written = self.put(body["kind"], {**where, "domain": self.resolve(domain, ("domain",)) if domain else ""}, merge=True)
        return written

    def glossary(self, domain: str | None = None) -> list[dict]:
        """Every glossary term, with its domain, synonyms and how many tables and columns mean it."""
        domain = self.resolve(domain, ("domain",)) if domain else None
        rows = self.db.execute("""
            SELECT e.key, r.body, (SELECT target_key FROM revision_links WHERE source_revision = r.id AND relation = 'in_domain' LIMIT 1) AS domain,
                   (SELECT count(*) FROM current_links c WHERE c.target_key = e.key AND c.relation = 'means') AS meant_by
            FROM entries e JOIN revisions r ON r.id = e.head_revision WHERE e.kind = 'term' ORDER BY e.key""").fetchall()
        return [{"key": r["key"], "title": r["body"]["title"], "definition": r["body"]["description"], "owner": r["body"].get("owner"),
                 "status": r["body"].get("status"), "synonyms": r["body"].get("synonyms") or [], "domain": r["domain"], "meant_by": r["meant_by"]}
                for r in rows if domain is None or r["domain"] == domain]

    def set_instances(self, definition: str, patterns: list[str], exclude: list[str] | None = None) -> dict:
        """Say which tables are copies of a definition table, by glob patterns over their paths (t-*.sales.orders).
        Each match is linked now, and a table registered later that matches is linked then. A pattern can name the part
        of the path that is the tenant, t-{tenant}.sales.orders, so each copy knows its tenant. `exclude` keeps out
        what the patterns match and is no tenant's copy; it is kept as a pattern that starts with `!`. No patterns
        clears them."""
        from .templates import settle
        from .tenants import Patterns
        body = self._required_head(self.resolve(definition, ("table",)))["body"]
        written = self.put("table", {"path": body["path"], "instances": Patterns.spell(patterns, exclude)}, merge=True)
        if body.get("template"):
            settle(self, [written["key"]])
        return written

    def set_privacy(self, keys: list[str], **fields) -> list[dict]:
        """Say whether tables or columns hold personal data, how they are scrubbed, their data category or how long they
        are kept (`pii`, `scrubbing`, `data_category`, `retention`), keeping everything else they say. All, or none."""
        unknown = set(fields) - {"pii", *PRIVACY}
        require(not unknown, "privacy", f"Privacy fields are pii, {', '.join(PRIVACY)}")
        said = {k: v for k, v in fields.items() if v is not None}
        require(said, "privacy", "Say at least one of pii, data_category, retention or scrubbing")
        require(keys, "keys", "Name at least one table or column")
        out = []
        with self.db.transaction():
            for name in keys:
                body = self._required_head(self.resolve(name, ("table", "column")))["body"]
                where = {"path": body["path"]} if body["kind"] == "table" else {"table": body["table"], "name": body["name"]}
                out.append(self.put(body["kind"], {**where, **said}, merge=True))
        return out

    def privacy(self, pii_only: bool = False, table: str | None = None) -> list[dict]:
        """Every column with what the catalog says about its privacy: whether it holds personal data, how it is
        scrubbed, its data category and how long it is kept. A column that names no category or retention of its own
        takes its table's, and says which it took (`inherited`). A column of a copy takes what it does not say from
        its definition's column, and its table from the definition's table, and says which (`from_definition`). With
        `pii_only`, only columns marked as personal data."""
        table = self.resolve(table, ("table",)) if table else None
        rows = self.db.execute("""
                SELECT c.key, cr.body AS col, tr.body AS tbl FROM entries c JOIN revisions cr ON cr.id = c.head_revision
                JOIN entries t ON t.key = cr.body ->> 'table' JOIN revisions tr ON tr.id = t.head_revision
                WHERE c.kind = 'column' AND cr.body ->> 'kind' = 'column' AND (%(table)s::text IS NULL OR cr.body ->> 'table' = %(table)s)
                ORDER BY c.key""", {"table": table}).fetchall()
        copy_of = {r["target_key"]: r["source_key"] for r in self.db.execute(
            "SELECT source_key, target_key FROM current_links WHERE relation = 'instance_of' AND target_key = ANY(%s) ORDER BY source_key DESC",
            (sorted({r["col"]["table"] for r in rows}),))}
        defined = self._heads({*copy_of.values(), *(f"column:{copy_of[r['col']['table']][6:]}.{r['col']['name']}" for r in rows if r["col"]["table"] in copy_of)})
        out = []
        for r in rows:
            col, tbl = r["col"], r["tbl"]
            definition = copy_of.get(col["table"])
            def_col = defined.get(f"column:{definition[6:]}.{col['name']}", {}).get("body", {}) if definition else {}
            def_tbl = defined[definition]["body"] if definition else {}
            mine = {f: col.get(f) if col.get(f) is not None else def_col.get(f) for f in ("pii", *PRIVACY)}
            table_says = {f: tbl.get(f) if tbl.get(f) is not None else def_tbl.get(f) for f in ("pii", "data_category", "retention")}
            if pii_only and not mine["pii"]:
                continue
            inherited = [f for f in ("data_category", "retention") if mine[f] is None and table_says[f] is not None]
            taken = [f for f in ("pii", "scrubbing", "data_category", "retention")
                     if (col.get(f) is None and def_col.get(f) is not None) or (f in inherited and tbl.get(f) is None)]
            out.append({"key": r["key"], "table": col["table"], "column": col["name"], "dtype": col.get("dtype"), "pii": mine["pii"],
                        "scrubbing": mine["scrubbing"], **{f: mine[f] if mine[f] is not None else table_says[f] for f in ("data_category", "retention")},
                        "owner": col.get("owner") or tbl.get("owner"), "table_pii": table_says["pii"], "inherited": inherited, "from_definition": taken})
        return out

    def projects(self) -> list[dict]:
        """Every project: how much data it uses, how much of that changed after it was used, and its latest model version."""
        from .impact import impact
        out, stale = [], {}
        for i in impact(self, kinds=("changed", "retired")):  # counted as the overview lists them: a used table changes when its columns do
            stale[i["project"]] = stale.get(i["project"], 0) + 1
        rows = self.db.execute("""
                SELECT e.key, r.recorded_at, m.version AS latest, coalesce(m.versions, 0) AS versions,
                       (SELECT count(*) FROM current_links l WHERE l.source_key = e.key AND l.relation = 'uses') AS uses
                FROM entries e JOIN revisions r ON r.id = e.head_revision LEFT JOIN latest_model_builds m ON m.project_key = e.key
                WHERE e.kind = 'project' ORDER BY e.key""").fetchall()
        for r, summary in zip(rows, self._summaries([r["key"] for r in rows]), strict=True):
            out.append({**summary, "uses": r["uses"], "changed_since_used": stale.get(r["key"], 0), "model_versions": r["versions"],
                        "latest_version": r["latest"], "changed": stamp(r["recorded_at"])})
        return out

    def overview(self) -> dict:
        counts = {kind: 0 for kind in KINDS}
        counts.update({r["kind"]: r["n"] for r in self.db.execute(
            "SELECT e.kind, COUNT(*) AS n FROM entries e JOIN revisions r ON r.id = e.head_revision "
            f"WHERE NOT ({retired_sql()} AND e.kind IN ('table', 'column')) "
            "GROUP BY e.kind")})
        retired = next(self.db.execute("SELECT COUNT(*) AS n FROM entries e JOIN revisions r ON r.id = e.head_revision "
                                            f"WHERE e.kind IN ('table', 'column') AND {retired_sql()}"))["n"]
        from .impact import impact
        exposed = impact(self)  # what each project is exposed to through what it uses: see odcl.impact
        stale = [{"project": i["project"], "key": i["key"], "severity": i["severity"]} for i in exposed if i["kind"] == "changed"]
        gone = [{"project": i["project"], "key": i["key"]} for i in exposed if i["kind"] == "retired"]
        failing = [{"project": i["project"], "key": i["key"], "failing": t["entry"], "test": t["test"], "status": t["status"]} for i in exposed if i["kind"] == "failing"
                   for t in i["failing"]]
        described = [{"document": r["source_key"], "key": r["target_key"]} for r in self.db.execute(
            "SELECT source_key, target_key FROM current_links WHERE relation = 'describes' AND target_revision <> target_head ORDER BY source_key, target_key")]
        relied = [{"model": r["project_key"].removeprefix("project:"), "version": r["version"], "document": r["document_key"]} for r in self.db.execute(
            """SELECT b.project_key, b.version, d.document_key FROM build_documents d JOIN model_builds b ON b.id = d.build_id
               JOIN entries e ON e.key = d.document_key WHERE e.head_revision <> d.document_revision ORDER BY b.project_key, b.version, d.document_key""")]
        info = self.db.info
        return {"counts": counts, "retired": retired, "changed_since_used": stale, "retired_but_used": gone, "failing_and_used": failing,
                "changed_since_described": described, "changed_since_relied_on": relied,
                "database": f"{info.host}:{info.port}/{info.dbname}"}
