"""One definition, many tenants: the definition is the entry, and a tenant is a detail to drill into.

A warehouse often deploys one table definition many times, the same schema in each tenant's project or dataset. The
definition table names its copies by patterns over their paths (`odcl instances`), and a pattern can say which part
of the path is the tenant: `t-{tenant}.hr.pay_lines` makes `t-acme.hr.pay_lines` the copy for tenant `acme`. This
module is the one place that knows what follows from that:

- **Inheritance.** What is said of a definition also holds for each copy: claims, joins, glossary terms, privacy
  fields and quality results. `sources` answers, for an entry, where the facts about it come from: itself, its
  definition (for a copy), or the copy of one tenant (for a definition read with `tenant=`). The reads in `store`,
  `joins` and `quality` ask it, so each inherits the same way.
- **Facts of one tenant.** A claim or a join can name the `tenant` it was measured in, and whatever is said of a
  registered copy is of that copy's tenant. A copy gets its definition's facts for every tenant and for its own. A
  definition read without a tenant gets only the facts for every tenant, with the rest rolled up (`rollups`): a
  number as a range, the same sentence once with the tenants that say it.
- **Coverage without registering each copy.** `record_coverage` keeps which tenants have a definition's table, with
  the row count, the dates its data spans and the copy's column names, from a listing such as a query of
  INFORMATION_SCHEMA. A copy needs registering only when something names it: a project or a model version that
  read it, or a fact about that one copy.
- **Schema differences.** Where a copy's columns are known (from the listing, or because it is registered), the
  definition says which tenants lack one of its columns and which have others.

- **Other names.** A tenant often goes by a different name in each layer. `alias` gives a tenant's key its other
  names, and everything that names a tenant goes through them: a pattern's match, `tenant=` on a read, a claim, a
  join, a coverage listing. Once any key is known, a match that is no known name is `unresolved`, not a new tenant.
- **Exclusions.** A pattern that starts with `!` keeps out what the others match and is no tenant's copy, such as
  a table pooled across tenants. `for_definition` lists those as `across_tenants`.

The catalog keeps only a tenant's key and its other names, lower case. Who a tenant is belongs in the system that
owns tenants.
"""
from __future__ import annotations

import json
import re
import statistics
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path

from psycopg.types.json import Jsonb

from .store import CLAIMS, PATH, SEVERITIES, Catalog, CatalogError, require, stamp

TENANT = "{tenant}"  # the part of an instance pattern that is the tenant's key: one level of the path, or part of one
SHOWN = 20           # how many tenants a roll-up names; `count` says how many there are
NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*(?:\s?%|(?!\w))")  # a number in a sentence, with its percent sign


def clean(tenant) -> str | None:
    """A tenant's key as the catalog keeps it: lower case, as paths are."""
    if tenant in (None, ""):
        return None
    said = str(tenant).strip().lower()
    require(not isinstance(tenant, (bool, dict, list)) and 0 < len(said) <= 200, "tenant", "A tenant is named by a key of at most 200 characters")
    return said


@lru_cache(maxsize=2048)
def _compiled(pattern: str) -> re.Pattern:
    """An instance pattern with a {tenant} part as a regular expression: a glob as fnmatch reads it, with the tenant
    as a group that does not cross a dot."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith(TENANT, i):
            out, i = out + "(?P<tenant>[^.]+)", i + len(TENANT)
            continue
        c = pattern[i]
        end = pattern.find("]", i + 2) if c == "[" else -1
        if c == "*":
            out += ".*"
        elif c == "?":
            out += "."
        elif end > 0:
            inner = pattern[i + 1:end]
            out, i = out + "[" + ("^" + inner[1:] if inner.startswith("!") else inner) + "]", end
        else:
            out += re.escape(c)
        i += 1
    return re.compile(out + r"\Z", re.S)


class Patterns:
    """A definition's patterns over table paths, as it keeps them: globs, one of which may name the tenant's part
    (`t-{tenant}.hr.pay_lines`), and exclusions, written with a leading `!`, that keep out what the globs match and
    is no tenant's copy. This is the one place that knows that spelling.

    `names` is every name of a tenant and its key (`aliases`): given it, `match` answers the tenant's key, whichever
    of its names the path says. Without it, the name as the path says it."""

    def __init__(self, said=(), names: dict[str, str] | None = None):
        self.said = list(said or ())
        self.globs = [p for p in self.said if not p.startswith("!")]
        self.exclusions = [p[1:] for p in self.said if p.startswith("!")]
        self.names = names or {}

    @staticmethod
    def spell(globs=(), exclude=()) -> list[str]:
        """Patterns as a definition keeps them, from globs and what to exclude from them."""
        return sorted({str(g).strip().lower() for g in globs or ()} | {"!" + str(e).strip().lower().removeprefix("!") for e in exclude or ()})

    def excluded(self, path: str) -> bool:
        return any(fnmatchcase(path, e) for e in self.exclusions)

    def _fits(self, path: str) -> tuple[bool, str | None]:
        matched = False
        for glob in self.globs:
            if TENANT in glob:
                found = _compiled(glob).match(path)
                if found:
                    return True, self.names.get(found["tenant"], found["tenant"])
            elif fnmatchcase(path, glob):
                matched = True
        return matched, None

    def match(self, path: str) -> tuple[bool, str | None]:
        """Whether a table path is a copy, and its tenant: what the first glob that names one gives it."""
        return (False, None) if self.excluded(path) else self._fits(path)

    def across(self, paths) -> list[str]:
        """The paths that fit a glob and are excluded: tables across tenants, such as a pooled one."""
        return sorted(p for p in paths if self.exclusions and self.excluded(p) and self._fits(p)[0])


def match(path: str, patterns) -> tuple[bool, str | None]:
    """Whether a table path is a copy by a definition's patterns, and the tenant's name as the path says it."""
    return Patterns(patterns).match(path)


def claims(catalog: Catalog):
    """A reader of the claims a `describes` link keeps. A page keeps the name it wrote for a tenant, so every read of
    claims goes through this: each claim comes back with its `tenant` as the tenant's key (None when it names none)."""
    names = aliases(catalog)

    def read(kept) -> list[dict]:
        return [{**c, "tenant": names.get(c.get("tenant"), c.get("tenant"))} for c in kept or ()]
    return read


# ---- a tenant's other names ---------------------------------------------------------------------------------------
def aliases(catalog: Catalog) -> dict[str, str]:
    """Every name the catalog knows a tenant by, and the tenant's key: its other names, and the key itself."""
    return {r["alias"]: r["tenant"] for r in catalog.db.execute("SELECT alias, tenant FROM tenant_aliases")}


def named(catalog: Catalog, tenant) -> str | None:
    """The key of the tenant someone named, by its key or any other name. A name the catalog does not know is its
    own key."""
    said = clean(tenant)
    if said is None:
        return None
    row = catalog.db.execute("SELECT tenant FROM tenant_aliases WHERE alias = %s", (said,)).fetchone()
    return row["tenant"] if row else said


def _settle(catalog: Catalog) -> None:
    """After a tenant's names changed, make what is stored by tenant say its key: each definition's links to its
    copies (one new revision of a definition whose copies' tenants changed), the coverage listing, and the joins
    measured in one tenant. A claim in a page keeps the name the page wrote, and is read through the names."""
    canon = aliases(catalog)
    for r in catalog.db.execute("SELECT * FROM tenant_coverage WHERE tenant = ANY(%s) ORDER BY definition_key, observed_at",
                                ([a for a, t in canon.items() if a != t],)).fetchall():
        key = canon[r["tenant"]]
        other = catalog.db.execute("SELECT observed_at FROM tenant_coverage WHERE definition_key = %s AND tenant = %s", (r["definition_key"], key)).fetchone()
        if other and other["observed_at"] >= r["observed_at"]:  # the key's own row is as new: it stands
            catalog.db.execute("DELETE FROM tenant_coverage WHERE definition_key = %s AND tenant = %s", (r["definition_key"], r["tenant"]))
            continue
        catalog.db.execute("DELETE FROM tenant_coverage WHERE definition_key = %s AND tenant = %s", (r["definition_key"], key))
        catalog.db.execute("UPDATE tenant_coverage SET tenant = %s WHERE definition_key = %s AND tenant = %s", (key, r["definition_key"], r["tenant"]))
    for alias, key in canon.items():
        if alias != key:
            catalog.db.execute("UPDATE joins SET tenant = %s WHERE lower(btrim(tenant)) = %s", (key, alias))
    for r in catalog.db.execute("""SELECT r.body FROM revisions r JOIN entries e ON e.key = r.entry_key AND e.head_revision = r.id
                                   WHERE r.body ? 'instances' ORDER BY r.entry_key""").fetchall():
        if any(TENANT in p for p in r["body"]["instances"]):
            catalog.put("table", {"path": r["body"]["path"]}, merge=True)


def _unchained(catalog: Catalog) -> None:
    """Refuse names that lead to a name: every name is of a tenant's key."""
    chained = catalog.db.execute("""SELECT a.alias, a.tenant, t.tenant AS of FROM tenant_aliases a JOIN tenant_aliases t ON t.alias = a.tenant
                                    WHERE t.tenant <> a.tenant ORDER BY a.alias LIMIT 1""").fetchone()
    if chained:
        raise CatalogError("tenant", f"{chained['tenant']} is another name of {chained['of']}, so {chained['alias']} cannot be a name of it: name {chained['of']}")


def alias(catalog: Catalog, tenant: str, names=()) -> dict:
    """Say a tenant's key, and the other names it goes by. Naming a key alone makes it known. A name that was a
    tenant of its own, with no other names, becomes this tenant's: its copies, coverage and joins move to the key."""
    catalog.allow("editor")
    key = clean(tenant)
    require(key, "tenant", "Name the tenant's key")
    assert key is not None
    require(isinstance(names, (list, tuple)) and len(names) <= 500, "aliases", "Other names are a list of at most 500")
    others = sorted({a for a in (clean(n) for n in names) if a and a != key})
    with catalog.db.transaction():
        catalog._lock("tenant_aliases")
        known = aliases(catalog)
        owner = known.get(key, key)
        require(owner == key, "tenant", f"{key} is another name of {owner}: name {owner}")
        # a name that is its own key may still become this tenant's; one that is another tenant's may not
        taken = [f"{a} (of {known[a]})" for a in others if a in known and known[a] not in (key, a)]
        require(not taken, "aliases", f"Already another tenant's name: {', '.join(taken)}. Take it back first with `odcl tenants unalias`")
        for a in (key, *others):
            catalog.db.execute("""INSERT INTO tenant_aliases (alias, tenant, recorded_by) VALUES (%s, %s, %s)
                                  ON CONFLICT (alias) DO UPDATE SET tenant = excluded.tenant, recorded_by = excluded.recorded_by, recorded_at = now()
                                  WHERE tenant_aliases.tenant <> excluded.tenant""", (a, key, catalog.actor))
        _unchained(catalog)
        _settle(catalog)
        return {"tenant": key, "aliases": sorted(a for a, t in aliases(catalog).items() if t == key and a != key),
                "added": sorted(a for a in (key, *others) if known.get(a) != key)}


def unalias(catalog: Catalog, names) -> dict:
    """Take names back. A name that is a tenant's key takes the key and all its names. What was stored under the key
    stays under it; a copy whose path says the name is of that name again."""
    catalog.allow("editor")
    said = sorted({a for a in (clean(n) for n in names or ()) if a})
    require(said, "aliases", "Name at least one")
    with catalog.db.transaction():
        catalog._lock("tenant_aliases")
        known = aliases(catalog)
        missing = [a for a in said if a not in known]
        require(not missing, "not_found", f"Not a tenant's name: {', '.join(missing)}")
        gone = [r["alias"] for r in catalog.db.execute("DELETE FROM tenant_aliases WHERE alias = ANY(%s) OR tenant = ANY(%s) RETURNING alias", (said, said))]
        _settle(catalog)
    return {"removed": sorted(gone)}


def record_aliases(catalog: Catalog, rows: list[dict], replace: bool = False) -> dict:
    """Keep tenants' keys and other names from a listing, as the system that owns tenants prints it:

        {"tenant": "acme", "aliases": ["acme-prod-4821", "ACME"]}

    The listing wins: a name it gives a tenant is that tenant's, whoever had it. With `replace`, the listing is every
    tenant there is, and the keys and names it leaves out are removed. All of it, or none."""
    catalog.allow("importer")
    require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), "tenant_aliases", "A listing of tenants is a list of objects, one per tenant")
    wanted: dict[str, str] = {}
    for n, r in enumerate(rows, 1):
        key, others = clean(r.get("tenant") or r.get("key")), r.get("aliases") or []
        require(key, "tenant_aliases", f"row {n}: name the tenant's key as `tenant`")
        assert key is not None
        require(isinstance(others, list) and len(others) <= 500, "tenant_aliases", f"row {n}: aliases is a list of names")
        for a in (key, *(clean(x) for x in others)):
            if a:
                require(wanted.setdefault(a, key) == key, "tenant_aliases", f"row {n}: {a} is a name of {wanted[a]} and of {key}")
    with catalog.db.transaction():
        catalog._lock("tenant_aliases")
        before = aliases(catalog)
        for a, key in wanted.items():
            if before.get(a) != key:
                catalog.db.execute("""INSERT INTO tenant_aliases (alias, tenant, recorded_by) VALUES (%s, %s, %s)
                                      ON CONFLICT (alias) DO UPDATE SET tenant = excluded.tenant, recorded_by = excluded.recorded_by, recorded_at = now()""",
                                   (a, key, catalog.actor))
        removed = sorted(a for a in before if a not in wanted) if replace else []
        catalog.db.execute("DELETE FROM tenant_aliases WHERE alias = ANY(%s)", (removed,))
        _unchained(catalog)
        _settle(catalog)
    return {"tenants": len(set(wanted.values())), "names": len(wanted), "added": sum(a not in before for a in wanted),
            "changed": sum(a in before and before[a] != key for a, key in wanted.items()), "removed": len(removed)}


def listed(catalog: Catalog) -> dict:
    """The tenants the catalog knows by key, each with its other names, and the names that definitions' patterns and
    coverage listings give that are no known tenant (`unresolved`), with how many definitions say each."""
    known: dict[str, list[str]] = {}
    for a, key in sorted(aliases(catalog).items()):
        known.setdefault(key, [])
        if a != key:
            known[key].append(a)
    found = catalog.db.execute("""SELECT tenant, count(DISTINCT definition) AS definitions, min(path) AS path FROM (
          SELECT tenant, source_key AS definition, substr(target_key, 7) AS path FROM current_links WHERE relation = 'instance_of' AND tenant IS NOT NULL
          UNION ALL SELECT tenant, definition_key, path FROM tenant_coverage) t GROUP BY tenant ORDER BY tenant""").fetchall()
    return {"tenants": [{"tenant": key, "aliases": others} for key, others in sorted(known.items())],
            "unresolved": [{"tenant": r["tenant"], "definitions": r["definitions"], "example": r["path"]} for r in found if r["tenant"] not in known] if known else []}


def measured(value) -> tuple[float | None, str | None]:
    """A stat's value as written, and its unit: a number, or a percentage like 97% or "97.4 %"."""
    if value in (None, ""):
        return None, None
    said = str(value).strip()
    try:
        require(not isinstance(value, bool), "value", "")
        return float(said.rstrip("%").strip().replace(",", "")), "%" if said.endswith("%") else None
    except (CatalogError, ValueError):
        raise CatalogError("value", f"{value!r} is not a number: a stat's value is a number, or a percentage like 97%") from None


# ---- where an entry stands, and where the facts about it come from ------------------------------------------------
def places(catalog: Catalog, keys) -> dict[str, dict]:
    """Where each of these tables and columns stands: its `table`, the column's `name`, the `definition` it is a copy
    of (the definition table, or its column of the same name; None when it is no copy, or the definition has no such
    column), the `definition_table`, the copy's `tenant`, and whether it `is_definition` (it names copies, or a
    listing says which tenants have it). A table that matches two definitions' patterns is a copy of the first by
    key. Other kinds of entry are left out."""
    heads = catalog._heads([k for k in keys if k.split(":", 1)[0] in ("table", "column")])
    where = {k: (h["body"]["table"], h["body"]["name"]) if h["body"]["kind"] == "column" else (k, None) for k, h in heads.items()}
    tables = sorted({t for t, _ in where.values()})
    if not tables:
        return {}
    named = {k for k, h in catalog._heads(tables).items() if h["body"].get("instances")}
    covered = {r["definition_key"] for r in catalog.db.execute("SELECT DISTINCT definition_key FROM tenant_coverage WHERE definition_key = ANY(%s)", (tables,))}
    copy_of = {r["target_key"]: (r["source_key"], r["tenant"]) for r in catalog.db.execute(
        "SELECT source_key, target_key, tenant FROM current_links WHERE relation = 'instance_of' AND target_key = ANY(%s) ORDER BY source_key DESC", (tables,))}
    wanted = {k: f"column:{copy_of[t][0][6:]}.{name}" for k, (t, name) in where.items() if name and t in copy_of}
    known = catalog.history.known(wanted.values()) if wanted else set()
    out = {}
    for k, (t, name) in where.items():
        definition, tenant = copy_of.get(t, (None, None))
        out[k] = {"table": t, "name": name, "definition_table": definition, "tenant": tenant, "is_definition": t in named or t in covered,
                  "definition": definition if name is None else wanted[k] if definition and wanted[k] in known else None}
    return out


def sources(catalog: Catalog, keys, tenant: str | None = None) -> dict[str, list[dict]]:
    """Where the facts about each table or column come from, nearest first. Each source is an entry's `key`, how it
    comes in (`via`: None for the entry itself, "definition" for what a copy inherits, "copy" for one tenant's copy of
    a definition), which tenants' facts count there (`tenants`: None for all, else a set that always holds None, the
    facts for every tenant) and the `tenant` its facts are of when they do not say.

    A copy: itself, then its definition for every tenant and its own. A definition: itself for every tenant only, or
    with `tenant` for that tenant too, then that tenant's copy when it is registered. Anything else: itself."""
    placed = places(catalog, keys)
    at: dict[str, str] = {}
    if tenant:
        definitions = sorted({p["table"] for p in placed.values() if p["is_definition"] and not p["definition_table"]})
        at = {r["source_key"]: r["target_key"] for r in catalog.db.execute(
            "SELECT source_key, target_key FROM current_links WHERE relation = 'instance_of' AND source_key = ANY(%s) AND tenant = %s "
            "ORDER BY target_key DESC", (definitions, tenant))}
    columns = {k: f"column:{at[p['table']][6:]}.{p['name']}" for k, p in placed.items() if p["name"] and p["table"] in at}
    known = catalog.history.known(columns.values()) if columns else set()
    out = {}
    for key, p in placed.items():
        own = {"key": key, "via": None, "tenants": None, "tenant": p["tenant"]}
        out[key] = [own]
        if p["definition_table"]:
            if p["definition"]:
                out[key].append({"key": p["definition"], "via": "definition", "tenants": {None, p["tenant"]}, "tenant": None})
        elif p["is_definition"]:
            own["tenants"] = {None, tenant} if tenant else {None}
            copy = at.get(p["table"]) if p["name"] is None else columns[key] if columns.get(key) in known else None
            if copy:
                out[key].append({"key": copy, "via": "copy", "tenants": None, "tenant": tenant})
    return out


def marks(source: dict, tenant: str | None = None) -> dict:
    """What a fact read through a source says about where it comes from: `tenant` when it is of one tenant, and
    `from_definition` when a copy inherits it."""
    tenant = tenant or source["tenant"]
    return {**({"tenant": tenant} if tenant else {}), **({"from_definition": True} if source["via"] == "definition" else {})}


def hidden_copies(catalog: Catalog) -> set[str]:
    """The copy tables a list leaves out, since their definition stands for them: every copy but those a project (or a
    model version, through its project) used, itself or a column of it."""
    return {r["copy_key"] for r in catalog.db.execute(HIDDEN + " SELECT copy_key FROM copies WHERE copy_key NOT IN (SELECT tbl FROM used)")}


# `copies`: each copy table and its definition. `used`: the tables a project uses, or uses a column of.
HIDDEN = """WITH copies AS MATERIALIZED (
  SELECT l.target_key AS copy_key, min(l.source_key) AS definition FROM current_links l WHERE l.relation = 'instance_of' GROUP BY l.target_key),
used AS MATERIALIZED (
  SELECT DISTINCT (CASE WHEN t.kind = 'column' THEN tr.body ->> 'table' ELSE t.key END) COLLATE "C" AS tbl
  FROM current_links u JOIN entries t ON t.key = u.target_key JOIN revisions tr ON tr.id = t.head_revision WHERE u.relation = 'uses')"""


def counts(catalog: Catalog, definitions) -> dict[str, dict]:
    """For each definition table, how many tenants have it (`tenants`: by a registered copy or the coverage listing;
    a copy whose pattern names no tenant counts as one; once tenants are known by key, only those) and how many copies
    are `registered`."""
    return {r["definition"]: {"tenants": r["tenants"] + r["unnamed"], "registered": r["registered"]} for r in catalog.db.execute("""
        SELECT d AS definition,
               (SELECT count(*) FROM (SELECT tenant FROM current_links WHERE relation = 'instance_of' AND source_key = d AND tenant IS NOT NULL
                                      UNION SELECT tenant FROM tenant_coverage WHERE definition_key = d) t
                WHERE NOT EXISTS (SELECT 1 FROM tenant_aliases) OR t.tenant IN (SELECT tenant FROM tenant_aliases)) AS tenants,
               (SELECT count(*) FROM current_links WHERE relation = 'instance_of' AND source_key = d AND tenant IS NULL) AS unnamed,
               (SELECT count(*) FROM current_links WHERE relation = 'instance_of' AND source_key = d) AS registered
        FROM unnest(%s::text[]) AS d""", (sorted(set(definitions)),))}


def at(catalog: Catalog, definitions, tenant: str) -> dict[str, dict]:
    """What one tenant has of each of these definition tables, for those it has: its registered `copy`, its `path`,
    and the row count and dates of the coverage listing."""
    definitions = sorted(set(definitions))
    out = {r["source_key"]: {"tenant": tenant, "copy": r["target_key"], "path": r["target_key"][6:], "rows": None, "first": None, "last": None}
           for r in catalog.db.execute("SELECT source_key, target_key FROM current_links WHERE relation = 'instance_of' AND source_key = ANY(%s) "
                                       "AND tenant = %s ORDER BY target_key DESC", (definitions, tenant))}
    for r in catalog.db.execute("SELECT * FROM tenant_coverage WHERE definition_key = ANY(%s) AND tenant = %s", (definitions, tenant)):
        row = out.setdefault(r["definition_key"], {"tenant": tenant, "copy": None, "path": None})
        row |= {"path": r["path"] or row["path"], "rows": r["row_count"], "first": r["first_date"].isoformat() if r["first_date"] else None,
                "last": r["last_date"].isoformat() if r["last_date"] else None}
    return out


def annotate(catalog: Catalog, summaries: list[dict], tenant: str | None = None) -> list[dict]:
    """Say of each table and column in a list where it stands: a definition how many `tenants` have it, a copy its
    `definition` and `tenant`. With `tenant`, a definition that tenant has also says what it has of it (`at_tenant`)."""
    placed = places(catalog, [s["key"] for s in summaries])
    definitions = [p["table"] for p in placed.values() if p["is_definition"] and not p["definition_table"]]
    counted = counts(catalog, definitions) if definitions else {}
    has = at(catalog, definitions, tenant) if tenant and definitions else {}
    out = []
    for s in summaries:
        p = placed.get(s["key"])
        if p and p["definition_table"]:
            s = {**s, "definition": p["definition"] or p["definition_table"], **({"tenant": p["tenant"]} if p["tenant"] else {})}
        elif p and p["is_definition"]:
            s = {**s, "tenants": counted[p["table"]]["tenants"], **({"at_tenant": has[p["table"]]} if p["table"] in has else {})}
        out.append(s)
    return out


# ---- the facts of one tenant, and their roll-ups ------------------------------------------------------------------
def tenant_claims(catalog: Catalog, definitions: list[str]) -> dict[str, list[dict]]:
    """The typed claims that are of one tenant, for each definition table: those said of the definition or one of
    its columns with a `tenant`, and those said of a registered copy or one of its columns. `on` is the definition's
    entry the claim is about; `said_of` is the entry the page named."""
    out: dict[str, list[dict]] = {d: [] for d in definitions}
    if not definitions:
        return out
    copies = {r["target_key"]: (r["source_key"], r["tenant"]) for r in catalog.db.execute(
        "SELECT source_key, target_key, tenant FROM current_links WHERE relation = 'instance_of' AND source_key = ANY(%s) AND tenant IS NOT NULL "
        "ORDER BY source_key DESC", (definitions,))}
    tables, read = [*definitions, *copies], claims(catalog)
    for r in catalog.db.execute("""
            SELECT l.source_key, l.target_key, l.claims, l.target_revision <> l.target_head AS changed, d.body ->> 'title' AS title,
                   t.kind, tr.body ->> 'table' AS tbl, tr.body ->> 'name' AS name
            FROM current_links l JOIN entries e ON e.key = l.source_key JOIN revisions d ON d.id = e.head_revision
            JOIN entries t ON t.key = l.target_key JOIN revisions tr ON tr.id = t.head_revision
            WHERE l.relation = 'describes' AND l.claims IS NOT NULL
              AND (l.target_key = ANY(%s) OR (t.kind = 'column' AND tr.body ->> 'table' = ANY(%s)))
            ORDER BY l.target_key, l.source_key""", (tables, tables)):
        table = r["tbl"] if r["kind"] == "column" else r["target_key"]
        definition, implied = copies.get(table, (table, None))
        if definition not in out:
            continue
        on = f"column:{definition[6:]}.{r['name']}" if r["kind"] == "column" else definition
        out[definition] += [{"on": on, "said_of": r["target_key"], "tenant": c["tenant"] or implied, "claim": c["kind"], "severity": c["severity"],
                             "says": c["says"], "section": c["section"], "document": r["source_key"], "title": r["title"], "changed_since": r["changed"],
                             **{f: c[f] for f in ("value", "unit", "measure") if c.get(f) is not None}}
                            for c in read(r["claims"]) if c["kind"] and (c["tenant"] or implied)]
    return out


def _span(values: list[float], unit: str | None, where: str) -> tuple[str, str]:
    """A range of numbers as text, and what follows it: "65%–96%", "at 6 tenants (median 93%)"."""
    def said(v):
        return f"{v:,.10g}{unit or ''}"
    low, high = min(values), max(values)
    return (said(low) if low == high else f"{said(low)}–{said(high)}"), where + (f" (median {said(statistics.median(values))})" if low != high else "")


def _number(claim: dict) -> tuple[float, str | None, str | None] | None:
    """The number a stat gives, its unit, and the sentence around it: its `value`, else the one number in what it says."""
    if claim.get("value") is not None:
        return claim["value"], claim.get("unit"), None
    found = NUMBER.findall(claim["says"] or "") if claim["claim"] == "stat" else []
    if len(found) != 1:
        return None
    value, unit = measured(found[0])
    assert value is not None
    return value, unit, NUMBER.sub("#", claim["says"])


def rollups(claims: list[dict]) -> list[dict]:
    """Claims of single tenants as one row per thing said, traps first. Stats that give a number roll up to its range
    and median, together when they name the same `measure` or say the same sentence around the number. Anything else
    rolls up when tenants say the same words. `says` is the roll-up as a sentence, `said` the words rolled up,
    `count` how many tenants, and `tenants` the first of them."""
    groups: dict[tuple, list[tuple[dict, tuple | None]]] = {}
    for c in claims:
        number = _number(c)
        about = ("measure", c["measure"].lower()) if c.get("measure") else ("says", number[2] if number and number[2] else c["says"])
        groups.setdefault((c["on"], c["claim"], about), []).append((c, number))
    out = []
    for (on, claim, _), members in groups.items():
        tenants = sorted({c["tenant"] for c, _ in members})
        where = f"at {tenants[0]}" if len(tenants) == 1 else f"at {len(tenants):,} tenants"
        first, numbers = members[0][0], [n for _, n in members if n]
        row = {"claim": claim, "on": on, "count": len(tenants), "tenants": tenants[:SHOWN], "documents": sorted({c["document"] for c, _ in members}),
               "document": first["document"], "title": first["title"], "section": first["section"],
               "severity": min((c["severity"] or "medium" for c, _ in members), key=SEVERITIES.index) if claim == "trap" else None,
               "changed_since": any(c["changed_since"] for c, _ in members)}
        if len(numbers) == len(members) and len({n[1] for n in numbers}) == 1:
            unit = numbers[0][1]
            span, after = _span([n[0] for n in numbers], unit, where)
            sentence = numbers[0][2]
            row |= {"says": f"{first['measure']} {span} {after}" if first.get("measure") or not sentence else f"{sentence.replace('#', span)}, {after}",
                    "said": None, "min": min(n[0] for n in numbers), "max": max(n[0] for n in numbers),
                    "median": statistics.median(n[0] for n in numbers), "unit": unit}
            if not first.get("measure") and not sentence:  # a value with no measure and several sentences: the first stands for them
                row["says"] = f"{span} {after}: {first['says']}"
        else:
            row |= {"says": f"{where}: {first['says']}", "said": first["says"]}
        out.append(row)
    return sorted(out, key=lambda r: (r["claim"] != "trap", SEVERITIES.index(r["severity"] or "medium"), CLAIMS.index(r["claim"]),
                                      not r["on"].startswith("table:"), r["on"], r["says"]))


def tenant_joins(catalog: Catalog, definition: str) -> list[dict]:
    """The joins measured in one tenant on a definition table: those recorded on it with a `tenant`, and those
    recorded on a registered copy. Each column is named by the definition's column, when the copy's has one."""
    from .joins import standing, view
    copies = {r["target_key"]: r["tenant"] for r in catalog.db.execute(
        "SELECT target_key, tenant FROM current_links WHERE relation = 'instance_of' AND source_key = %s AND tenant IS NOT NULL", (definition,))}
    found: list[dict] = []
    for j in view(catalog, standing(catalog, [definition, *copies])):
        tenant = clean(j["tenant"]) or copies.get(j["left_table"]) or copies.get(j["right_table"])
        if tenant:
            found.append({**j, "tenant": tenant})
    placed = places(catalog, {p[side] for j in found for p in j["on"] for side in ("left", "right")})
    for j in found:
        j["on"] = [{"left": placed[p["left"]]["definition"] or p["left"], "right": placed[p["right"]]["definition"] or p["right"]} for p in j["on"]]
    return found


def join_rollups(joins: list[dict]) -> list[dict]:
    """Joins measured in single tenants, one row per set of column pairs: how many tenants it works and fails in, and
    the range of its match rate."""
    groups: dict[tuple, list[dict]] = {}
    for j in joins:
        groups.setdefault(tuple((p["left"], p["right"]) for p in j["on"]), []).append(j)
    out = []
    for pairs, members in sorted(groups.items()):
        tenants = sorted({j["tenant"] for j in members})
        failing = sorted({j["tenant"] for j in members if not j["works"]})
        where = f"at {tenants[0]}" if len(tenants) == 1 else f"at {len(tenants):,} tenants"
        rates = [round(j["match_rate"] * 100, 4) for j in members if j["match_rate"] is not None]
        says = "match rate " + " ".join(_span(rates, "%", where)) if rates else f"measured {where}"
        out.append({"claim": "join", "on": pairs[0][0], "join": [{"left": left, "right": right} for left, right in pairs], "count": len(tenants), "tenants": tenants[:SHOWN],
                    "says": says + (f"; does not work at {len(failing)}" if failing else ""), "said": None, "fails": len(failing), "failing": failing[:SHOWN],
                    **({"min": min(rates), "max": max(rates), "median": statistics.median(rates), "unit": "%"} if rates else {})})
    return sorted(out, key=lambda r: (not r["fails"], r["says"]))


# ---- a definition's tenants: coverage, roll-ups, schema differences -----------------------------------------------
def _month(day) -> str:
    return day.isoformat()[:7]


def for_definition(catalog: Catalog, name: str, tenant: str | None = None, limit: int = 100, rows: bool = True, offset: int = 0) -> dict:
    """A definition's tenants. Roll-ups first: how many tenants have it (`tenants`: by a registered copy or the
    coverage listing) and what their data spans (`coverage`), the
    facts that differ by tenant as one row each (`rollups`), and where copies' columns differ from the definition's
    (`schema`). Then one row per tenant (`rows`, the ones with something to say first, `limit` of them): its copy
    when registered, its path, row count and dates, the columns it lacks or adds, and the claims and joins that are
    of it. With `tenant`, only that tenant's row. A column answers with its table's tenants and its own roll-ups."""
    key = catalog.resolve(name, ("table", "column"))
    place = places(catalog, [key])[key]
    table, tenant = place["table"], named(catalog, tenant)
    require(isinstance(offset, int) and offset >= 0, "offset", "offset must be nonnegative")
    require(isinstance(limit, int) and 1 <= limit <= 5000, "limit", "limit is between 1 and 5000")
    if not place["is_definition"]:
        raise CatalogError("tenant", f"{key} is a copy of {place['definition_table']}: ask about that" if place["definition_table"] else
                           f"{key} is not a definition: nothing says it has copies. Name them with `odcl instances`, or import a coverage listing")
    body = catalog._required_head(table)["body"]
    copies = catalog.db.execute("SELECT target_key, tenant FROM current_links WHERE relation = 'instance_of' AND source_key = %s ORDER BY target_key",
                                (table,)).fetchall()
    listed = {r["tenant"]: r for r in catalog.db.execute("SELECT * FROM tenant_coverage WHERE definition_key = %s ORDER BY tenant", (table,))}
    claims = sorted((c for c in tenant_claims(catalog, [table])[table] if key == table or c["on"] == key),
                    key=lambda c: (c["claim"] != "trap", CLAIMS.index(c["claim"]), not c["on"].startswith("table:"), c["on"], c["document"]))
    joins = [j for j in tenant_joins(catalog, table) if key == table or any(key in (p["left"], p["right"]) for p in j["on"])]

    # each tenant's columns, where known: from the listing, else from a registered copy that has columns
    defined = {r["body"]["name"] for r in catalog.history.columns(table, retired=False)}
    registered: dict[str, set[str]] = {}
    for r in catalog.db.execute("""SELECT r.body ->> 'table' AS tbl, r.body ->> 'name' AS name FROM entries e JOIN revisions r ON r.id = e.head_revision
                                   WHERE e.kind = 'column' AND r.body ->> 'kind' = 'column' AND r.body ->> 'table' = ANY(%s)
                                     AND NOT COALESCE((r.body ->> 'retired')::boolean, false)""", ([c["target_key"] for c in copies],)):
        registered.setdefault(r["tbl"], set()).add(r["name"])
    found: dict[tuple, dict] = {}
    for c in copies:  # a copy whose pattern names no tenant is a row of its own
        found[(c["tenant"], None if c["tenant"] else c["target_key"])] = {"tenant": c["tenant"], "copy": c["target_key"], "path": c["target_key"][6:]}
    for name_, r in listed.items():
        row = found.setdefault((name_, None), {"tenant": name_, "copy": None, "path": None})
        row |= {"path": r["path"] or row["path"], "rows": r["row_count"], "first": r["first_date"].isoformat() if r["first_date"] else None,
                "last": r["last_date"].isoformat() if r["last_date"] else None, "observed_at": stamp(r["observed_at"])}
    for fact in (*claims, *joins):
        found.setdefault((fact["tenant"], None), {"tenant": fact["tenant"], "copy": None, "path": None})
    differences: dict[tuple[str, str], list[str]] = {}
    compared = 0
    for (name_, _), row in found.items():
        has = set((listed[name_]["columns"] if name_ in listed else None) or registered.get(row["copy"] or "", ()))
        row |= {"rows": row.get("rows"), "first": row.get("first"), "last": row.get("last"), "observed_at": row.get("observed_at"),
                "missing_columns": sorted(defined - has) if has and defined else [], "extra_columns": sorted(has - defined) if has and defined else [],
                "claims": [{k: v for k, v in c.items() if k != "tenant"} for c in claims if c["tenant"] == name_ and name_],
                "joins": [{k: j[k] for k in ("id", "on", "works", "match_rate", "measured", "says", "document")} for j in joins if j["tenant"] == name_ and name_]}
        compared += bool(has and defined)
        for difference in ("missing", "extra"):
            for column in row[f"{difference}_columns"]:
                differences.setdefault((difference, column), []).append(name_ or row["path"])
    if key != table:
        differences = {k: v for k, v in differences.items() if k[1] == place["name"]}
    schema = [{"column": column, "difference": difference, "count": len(where), "tenants": sorted(where)[:SHOWN],
               "says": f"{len(where):,} tenant{'s lack' if len(where) != 1 else ' lacks'} column {column}" if difference == "missing" else
                       f"{len(where):,} tenant{'s have' if len(where) != 1 else ' has'} an extra column {column}"}
              for (difference, column), where in sorted(differences.items(), key=lambda d: (d[0][0] != "missing", -len(d[1]), d[0][1]))]

    keys = set(aliases(catalog).values())  # once tenants are known by key, a name that is none of theirs is no tenant
    for row in found.values():
        row["unresolved"] = bool(keys and row["tenant"] and row["tenant"] not in keys)
    unresolved = sorted(r["tenant"] for r in found.values() if r["unresolved"])
    patterns = Patterns(body.get("instances"))
    across = [f"table:{p}" for p in patterns.across(k[6:] for k in catalog.history.keys(("table",)) if k != table)] if patterns.exclusions else []
    rolled = rollups(claims) + join_rollups(joins)
    firsts, lasts = [r["first_date"] for r in listed.values() if r["first_date"]], [r["last_date"] for r in listed.values() if r["last_date"]]
    counted = [r["row_count"] for r in listed.values() if r["row_count"] is not None]
    coverage = {"tenants": len(listed), "rows": sum(counted) if counted else None, "first": min(firsts).isoformat() if firsts else None,
                "last": max(lasts).isoformat() if lasts else None, "observed_at": stamp(max(r["observed_at"] for r in listed.values()))} if listed else None
    having = sorted(r["tenant"] or r["path"] for r in found.values()  # a fact alone can name a tenant without it
                    if (r["copy"] or r["tenant"] in listed) and not r["unresolved"])
    if having:
        spans = (f"; data from {_month(min(firsts))}" + (f" to {_month(max(lasts))}" if lasts else "")) if coverage and coverage["first"] else ""
        rolled.append({"claim": "coverage", "on": table, "count": len(having), "tenants": having[:SHOWN],
                       "says": f"in {len(having):,} tenant{'' if len(having) == 1 else 's'}" + spans, "said": None})
    out = {"key": key, "kind": "column" if key != table else "table", "title": key.split(":", 1)[1], "definition": table, "patterns": patterns.said,
           **({"template": True} if body.get("template") else {}),
           "tenants": len(having), "registered": len(copies), "coverage": coverage, "rollups": rolled, "schema": {"compared": compared, "differences": schema},
           "unresolved": unresolved, "across_tenants": across}
    if not rows:
        return out
    ordered = sorted(found.values(), key=lambda r: (not (r["unresolved"] or r["claims"] or r["joins"] or r["missing_columns"] or r["extra_columns"]),
                                                    r["tenant"] or "~", r["path"] or ""))
    if tenant:
        ordered = [r for r in ordered if r["tenant"] == tenant]
        if not ordered:
            raise CatalogError("not_found", f"{key} has nothing for tenant {tenant}: no copy, no coverage and no fact names it")
    return {**out, "rows": ordered[offset:offset + limit], "more": len(ordered) > offset + limit}


# ---- coverage: which tenants have a definition's table ------------------------------------------------------------
def read_listing(path: str, what: str = "coverage") -> list[dict]:
    """A listing from a file: a JSON list of rows, JSON Lines, or JSON objects one after another, as a loop of
    `sounding describe` prints them. `sounding export` prints JSON Lines."""
    file = Path(path).expanduser()
    require(file.is_file(), what, f"{path} is not a file")
    content = file.read_text(encoding="utf-8")
    out, decoder, at = [], json.JSONDecoder(), 0
    try:  # one value after another, however they are laid out: a list, a line each, or objects printed one after the other
        while (at := len(content) - len(content[at:].lstrip())) < len(content):
            value, at = decoder.raw_decode(content, at)
            out += value if isinstance(value, list) else [value]
    except json.JSONDecodeError as e:
        raise CatalogError(what, f"{file.name} is not a JSON list, JSON Lines or JSON objects one after another: {e.msg} at line {e.lineno}") from None
    require(out, what, f"{path} lists nothing")
    return out


def _column_names(value, where: str) -> list[str] | None:
    """A copy's column names as a listing gives them: names, or objects with a name (or a `path`, as Sounding says
    it), or an object keyed by name."""
    if value is None:
        return None
    if isinstance(value, dict):
        value = list(value)
    require(isinstance(value, list) and len(value) <= 5000 and all(isinstance(c, str) or (isinstance(c, dict) and (c.get("name") or c.get("path"))) for c in value),
            "coverage", f"{where}: columns is a list of column names")
    return sorted({str((c.get("name") or c["path"]) if isinstance(c, dict) else c).strip().lower() for c in value})


def record_coverage(catalog: Catalog, rows: list[dict], definition: str | None = None, replace: bool = False) -> dict:
    """Keep which tenants have a definition's table, from a listing: one row per copy, registered or not.

        {"table": "t-acme.hr.pay_lines", "rows": 1204551, "first": "2023-01-02", "last": "2026-12-08", "columns": ["tenant_id", "pay_code"]}

    A table as `sounding export` prints it is a row too (`fqn`, `num_rows`, `columns` with a `path` each,
    `harvested_at`), so a harvest fills the listing in. `table` is the copy's path. The definition is the one whose pattern matches it, and the tenant what the
    pattern's {tenant} part gives; a row can name either itself (`definition`, `tenant`), and `definition` here
    names it for every row. `rows`, `first` and `last` (the dates the data spans), `columns` and `observed_at` are
    all optional. A row is the latest observation of that definition and tenant. A row whose definition or tenant
    cannot be told is named in `unresolved`, not refused. With `replace`, the listing is everything there is for
    the definitions it names: their tenants it leaves out are removed. All of it, or none."""
    from .joins import _day
    catalog.allow("importer")
    require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), "coverage", "A coverage listing is a list of objects, one per copy")
    names = aliases(catalog)
    patterns = {r["body"]["key"]: Patterns(r["body"]["instances"], names) for r in catalog.db.execute(
        "SELECT r.body FROM revisions r JOIN entries e ON e.key = r.entry_key AND e.head_revision = r.id WHERE r.body ? 'instances'")}
    wanted, unresolved = {}, []
    for n, r in enumerate(rows, 1):
        where = f"row {n}"
        path = str(r.get("table") or r.get("path") or r.get("fqn") or "").strip().lower().removeprefix("table:") or None
        require(path is None or PATH.match(path), "coverage", f"{where}: {path} is not a table path")
        definition_named, tenant = r.get("definition") or definition, clean(r.get("tenant"))
        if definition_named:
            try:
                key = catalog.resolve(str(definition_named), ("table",))
            except CatalogError:
                unresolved.append(f"{definition_named} (not a registered table)")
                continue
            tenant = tenant or (patterns[key].match(path)[1] if path and key in patterns else None)
        else:
            require(path, "coverage", f"{where}: name the copy's table, or its definition and tenant")
            assert path is not None
            matching = [(k, p.match(path)[1]) for k, p in sorted(patterns.items()) if p.match(path)[0] and k != f"table:{path}"]
            if len(matching) != 1:
                unresolved.append(f"{path} ({'no definition names it as a copy' if not matching else 'a copy of ' + ' and '.join(k[6:] for k, _ in matching)})")
                continue
            key, tenant = matching[0][0], tenant or matching[0][1]
        if not tenant:
            unresolved.append(f"{path or definition_named} (no tenant: give one, or a {TENANT} part in the definition's pattern)")
            continue
        tenant = names.get(tenant, tenant)
        count = r["rows"] if r.get("rows") is not None else r.get("num_rows")
        require(count is None or (isinstance(count, int) and not isinstance(count, bool) and count >= 0), "coverage", f"{where}: rows is a count")
        first, last = _day(r.get("first")), _day(r.get("last"))
        require(not (first and last) or first <= last, "coverage", f"{where}: first is after last")
        seen = r.get("observed_at") or r.get("harvested_at")
        try:
            seen = datetime.fromisoformat(str(seen).replace("Z", "+00:00")) if seen else None
        except ValueError:
            raise CatalogError("coverage", f"{where}: observed_at {seen!r} is not a time") from None
        at = (seen if seen.tzinfo else seen.replace(tzinfo=timezone.utc)) if seen else datetime.now(timezone.utc)
        if (key, tenant) in wanted and wanted[key, tenant]["observed_at"] > at:
            continue
        wanted[(key, tenant)] = {"path": path, "row_count": count, "first_date": first, "last_date": last, "columns": _column_names(r.get("columns"), where),
                                 "observed_at": at}
    out = {"added": 0, "changed": 0, "unchanged": 0, "removed": 0}
    with catalog.db.transaction():
        catalog._lock_entries({k for k, _ in wanted})
        kept = {(r["definition_key"], r["tenant"]): r for r in catalog.db.execute(
            "SELECT * FROM tenant_coverage WHERE definition_key = ANY(%s) FOR UPDATE", (sorted({k for k, _ in wanted}),))}
        for (key, tenant), said in wanted.items():
            before = kept.get((key, tenant))
            if before and before["observed_at"] > said["observed_at"]:
                out["unchanged"] += 1
                continue
            same = before is not None and all(before[f] == said[f] for f in ("path", "row_count", "first_date", "last_date", "columns"))
            out["added" if before is None else "unchanged" if same else "changed"] += 1
            catalog.db.execute("""
                INSERT INTO tenant_coverage (definition_key, tenant, path, row_count, first_date, last_date, columns, observed_at, recorded_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, coalesce(%s, now()), %s)
                ON CONFLICT (definition_key, tenant) DO UPDATE SET path = excluded.path, row_count = excluded.row_count, first_date = excluded.first_date,
                  last_date = excluded.last_date, columns = excluded.columns, observed_at = excluded.observed_at, recorded_by = excluded.recorded_by
                WHERE excluded.observed_at >= tenant_coverage.observed_at""",
                               (key, tenant, said["path"], said["row_count"], said["first_date"], said["last_date"],
                                Jsonb(said["columns"]) if said["columns"] is not None else None, said["observed_at"], catalog.actor))
        if replace:
            through = {}
            for (definition_key, _), sample in wanted.items():
                through[definition_key] = max(sample["observed_at"], through.get(definition_key, sample["observed_at"]))
            gone = [pair for pair in kept if pair not in wanted and kept[pair]["observed_at"] <= through[pair[0]]]
            for key, tenant in gone:
                catalog.db.execute("DELETE FROM tenant_coverage WHERE definition_key = %s AND tenant = %s", (key, tenant))
            out["removed"] = len(gone)
    return {**out, "unresolved": sorted(set(unresolved))}
