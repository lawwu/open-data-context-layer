"""Template definitions: one definition for tables a pipeline builds once per tenant, with the tenant in the name.

    features.bronze_acme_pay_lines
    features.bronze_initech_pay_lines
    features.bronze_pooled_pay_lines      <- trained across tenants, not a tenant

No table here is the definition: the definition is the template in the pipeline's code, a Dataform or dbt loop over
tenants. `define` registers it as a table entry marked `template`, with no table of that name in the warehouse:

    define(catalog, "features.bronze_pay_lines", ["features.bronze_{tenant}_pay_lines"], exclude=["features.bronze_pooled_*"])

From there it is a definition like any other (see `odcl.tenants`): lists answer it once, its copies inherit what is
said of it, and `odcl tenants` rolls its tenants up. Two things a template cannot say for itself are read from its
copies and kept on it (`sync`):

- its columns are the columns every copy has, so a copy's own columns show as schema differences;
- its lineage is its copies' lineage, each parent read as its definition: `features.bronze_pay_lines` is built from
  `core.hr.pay_lines`, not from each tenant's copy of it.

An import keeps the templates it touched in step (`refresh`). `detect` finds templates in what a Dataform or dbt
import read, by the tenants the catalog knows by key.
"""
from __future__ import annotations

import re

from .store import PATH, Catalog, CatalogError, require
from .tenants import TENANT, _compiled, places

WORDS = 4  # how many words of a table's name a tenant's name may span: acme, acme_prod, acme-prod-4821
SEPARATOR = re.compile(r"([._\-])")


def _copies(body: dict) -> list[dict]:
    return [link for link in body["links"] if link["relation"] == "instance_of"]


def define(catalog: Catalog, name: str, patterns=None, exclude=None) -> dict:
    """Register a template definition, or say its patterns again. `patterns` are globs over table paths with the
    tenant's part named, `features.bronze_{tenant}_pay_lines`; `exclude` keeps out what they match and is no tenant's
    copy. With neither, the template keeps its patterns and is read from its copies again."""
    catalog.allow("editor")
    path = str(name or "").strip().lower().removeprefix("table:")
    require(PATH.match(path), "path", "Name the definition as a table path, like features.bronze_pay_lines")
    key, said = f"table:{path}", [str(p).strip().lower() for p in patterns or []]
    with catalog.db.transaction():
        catalog._lock(key)
        head = catalog._head(key)
        prior = head["body"] if head else None
        require(not prior or prior.get("template") or prior.get("retired"), "template",
                f"{key} is a registered table: say which tables are its copies with `odcl instances {path} PATTERN...`")
        kept = (prior or {}).get("instances") or []
        instances = said or [p for p in kept if not p.startswith("!")]
        require(instances, "patterns", "Say where the copies are, with the tenant's part named: 'features.bronze_{tenant}_pay_lines'")
        instances += sorted({f"!{str(e).strip().lower().removeprefix('!')}" for e in exclude or []} | ({p for p in kept if p.startswith("!")} if not said else set()))
        written = catalog.put("table", {"path": path, "template": True, "instances": instances, "retired": False}, merge=True)
        read = sync(catalog, key)
        after = catalog._required_head(key)
        copies = [link["to"] for link in _copies(after["body"])]
        for r in catalog.db.execute("""SELECT DISTINCT l.source_key FROM current_links l JOIN entries e ON e.key = l.source_key
                                       JOIN revisions r ON r.id = e.head_revision AND r.body ? 'template'
                                       WHERE l.relation = 'derived_from' AND l.target_key = ANY(%s) AND l.source_key <> %s ORDER BY 1""", (copies, key)).fetchall():
            sync(catalog, r["source_key"])  # a template built from these copies is built from this template now
    change = written["change"] if written["change"] != "unchanged" else "changed" if read["changed"] else "unchanged"
    return {**catalog._view(after), "change": change, "columns": read["columns"], "derived_from": read["derived_from"]}


def sync(catalog: Catalog, key: str) -> dict:
    """Read a template from its copies again: its columns (those every copy has, of the copies whose columns are
    known, by a registered copy or the coverage listing) and its lineage (its copies' parents, each read as its
    definition). A column no longer shared is retired. What people said of the template and its columns is kept."""
    body = catalog._required_head(key)["body"]
    copies = [link["to"] for link in _copies(body)]
    registered: dict[str, dict[str, dict]] = {c: {} for c in copies}
    for r in catalog.db.execute("""SELECT r.body FROM entries e JOIN revisions r ON r.id = e.head_revision
                                   WHERE e.kind = 'column' AND r.body ->> 'kind' = 'column' AND r.body ->> 'table' = ANY(%s)
                                     AND NOT COALESCE((r.body ->> 'retired')::boolean, false) ORDER BY e.key""", (copies,)):
        registered[r["body"]["table"]][r["body"]["name"]] = r["body"]
    have = [set(columns) for columns in registered.values() if columns]
    have += [set(r["columns"]) for r in catalog.db.execute(
        "SELECT columns FROM tenant_coverage WHERE definition_key = %s AND columns IS NOT NULL AND NOT (path IS NOT NULL AND 'table:' || path = ANY(%s))",
        (key, copies)) if r["columns"]]
    shared = sorted(set.intersection(*have)) if have else []

    def parents(bodies) -> list[str]:
        """What these copies (or their columns of one name) are built from, each parent as its definition says it."""
        said = sorted({link["to"] for b in bodies for link in b["links"] if link["relation"] == "derived_from"})
        placed = places(catalog, said)
        out = set()
        for target in said:
            place = placed.get(target)
            up = place["definition"] if place and place["definition_table"] else target  # None: its definition has no such column yet
            if up and up != key and not up.startswith(f"column:{key[6:]}."):
                out.add(up)
        return sorted(out)

    changed = 0
    tables = [r["body"] for r in catalog._heads(copies).values()]
    built_from = parents(tables)
    changed += catalog.put("table", {"path": body["path"], "derived_from": built_from}, merge=True)["change"] != "unchanged"
    mine = {r["body"]["name"]: r["body"] for r in catalog.history.columns(key)}
    for name in shared:
        said = [columns[name] for columns in registered.values() if name in columns]
        described = next((b["description"] for b in said if b.get("description")), None)
        payload = {"table": key, "name": name, "dtype": next((b["dtype"] for b in said if b.get("dtype")), None), "derived_from": parents(said),
                   "description": described if not (mine.get(name) or {}).get("description") else None, "retired": False}
        changed += catalog.put("column", payload, merge=True)["change"] != "unchanged"
    if have:
        for name, column in mine.items():
            if name not in shared and not column.get("retired"):
                catalog._write({**column, "retired": True, "retired_by": "template", "links": []})
                changed += 1
    return {"columns": shared, "derived_from": built_from, "changed": changed}


def refresh(catalog: Catalog, touched: set[str]) -> list[str]:
    """After an import, read again each template with a copy the import wrote, or a column of one. Twice, since a
    template's lineage names the columns of the templates before it."""
    if not touched:
        return []
    found = []
    for r in catalog.db.execute("""SELECT r.body FROM revisions r JOIN entries e ON e.key = r.entry_key AND e.head_revision = r.id
                                   WHERE r.body ? 'template' AND NOT COALESCE((r.body ->> 'retired')::boolean, false) ORDER BY r.entry_key""").fetchall():
        copies = {link["to"] for link in _copies(r["body"])}
        prefixes = tuple(f"column:{c[6:]}." for c in copies)
        if copies & touched or (prefixes and any(k.startswith(prefixes) for k in touched)):
            found.append(r["body"]["key"])
    for _ in range(2 if found else 0):
        for key in found:
            sync(catalog, key)
    return found


# ---- finding templates in what an import read ---------------------------------------------------------------------
def _modulo(sql: str, names: list[str]) -> str:
    """A query with a tenant's names taken out, so the same template compiled for two tenants reads the same."""
    return " ".join(re.sub("|".join(re.escape(n) for n in names), TENANT, sql, flags=re.I).split())


def _name(pattern: str) -> str:
    """The definition's path for a pattern: the pattern without the tenant's part and one separator beside it."""
    before, _, after = pattern.partition(TENANT)
    if before[-1:] in ("_", "-"):
        return before[:-1] + after
    if after[:1] in ("_", "-") or (after[:1] == "." and before[-1:] in ("", ".")):
        return before + after[1:]
    return before + after


def detect(items: list[dict], canon: dict[str, str]) -> list[dict]:
    """The templates among the tables an import read. An item is a table's `path`, the `file` that defines it and its
    `sql`; `canon` is every name of a tenant and its key (`tenants.aliases`).

    Tables are of one template when their paths differ only where each names a known tenant, and they come from one
    file or from the same query once the tenant's names are taken out of it. A template needs two tenants. A table
    that fits the pattern with something that is no tenant, such as `pooled`, is excluded from it. Each template is
    its `definition` path, its `pattern`, what to `exclude`, and its `copies` by tenant."""
    groups: dict[str, dict[str, dict]] = {}
    for item in items:
        parts = SEPARATOR.split(item["path"])
        for i in range(0, len(parts), 2):
            for j in range(i, min(i + 2 * WORDS, len(parts)), 2):
                run = "".join(parts[i:j + 1])
                if "." in run:
                    break
                if run in canon:
                    groups.setdefault("".join(parts[:i]) + TENANT + "".join(parts[j + 1:]), {}).setdefault(canon[run], item)
    names: dict[str, list[str]] = {}
    for other, tenant in canon.items():
        names.setdefault(tenant, []).append(other)
    paths, taken, out = {item["path"] for item in items}, set(), []
    for pattern, members in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0])):
        members = {tenant: item for tenant, item in members.items() if item["path"] not in taken}
        definition = _name(pattern)
        if len(members) < 2 or not PATH.match(definition) or definition in paths:
            continue
        files = {item.get("file") for item in members.values()}
        queries = {_modulo(item["sql"], sorted(names[tenant], key=len, reverse=True)) if item.get("sql") else None for tenant, item in members.items()}
        told = files != {None} or queries != {None}  # with nothing to go by but the names, the names decide
        if told and not ((len(files) == 1 and None not in files) or (len(queries) == 1 and None not in queries)):
            continue
        taken |= {item["path"] for item in members.values()}
        fits = _compiled(pattern)
        out.append({"definition": definition, "pattern": pattern, "copies": {tenant: item["path"] for tenant, item in sorted(members.items())},
                    "exclude": sorted(p for p in paths if fits.match(p) and p not in {item["path"] for item in members.values()})})
    return sorted(out, key=lambda t: t["definition"])


def write(catalog: Catalog, found: list[dict]) -> dict:
    """Register the templates an import found, beside the patterns each already has. A template whose name is a
    registered table is left alone and named in `skipped`."""
    written, skipped = [], []
    for t in found:
        key = f"table:{t['definition']}"
        head = catalog._head(key)
        prior = head["body"] if head else {}
        if head and not prior.get("template") and not prior.get("retired"):
            skipped.append(f"{t['definition']}: a registered table, so not made the template of {t['pattern']}. Name its copies with `odcl instances`")
            continue
        kept = prior.get("instances") or []
        patterns = sorted({t["pattern"], *(p for p in kept if not p.startswith("!"))})
        exclude = sorted({*t["exclude"], *(p[1:] for p in kept if p.startswith("!"))})
        try:
            made = define(catalog, t["definition"], patterns, exclude)
        except CatalogError as e:
            skipped.append(f"{t['definition']}: {e}")
            continue
        written.append({"definition": key, "pattern": t["pattern"], "tenants": len(t["copies"]), "exclude": t["exclude"], "change": made["change"]})
    for t in written:  # again, now that every template has its columns: a template's lineage names those of the ones before it
        sync(catalog, t["definition"])
    return {"templates": written, "skipped": skipped}
