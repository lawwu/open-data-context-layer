"""Writing the catalog as an Open Knowledge Format bundle (https://okf.md/spec/, version 0.3).

A bundle is a folder of Markdown files, each with YAML frontmatter that says its `type`. This writes one file for
each table, project, glossary term, domain and document, and an `index.md` in every folder:

    index.md                              what the bundle holds; its frontmatter says okf_version
    tables/<database.schema.name>.md      a table: its columns under # Schema, its traps, joins and lineage
    projects/<name>.md                    a project and what it uses
    glossary/<name>.md                    a term, its definition and what means it
    domains/<name>.md                     a domain and what is in it
    documents/<repository>/<path>.md      a page, where it lives and what it says of which entries

A column is a row of its table's Schema, not a file. Links between files are written from the bundle's root
(`/tables/core.sales.orders.md`), the form the spec recommends; an index links to its own folder's files by name.

The export goes one way. A bundle holds what the catalog says now, so it leaves out what OKF has no place for: older
revisions and who wrote them, the revision a link pinned (and so "changed since"), what holds for one tenant of a
definition, what was measured of a table, quality results, query history, runs, model versions and users. A copy of
a definition is left out as `odcl tables` leaves it out, unless a project used it or `copies` is asked for; retired
tables, columns and documents are left out too. A page's own text stays where the page lives: its file says where.

The same catalog gives the same bytes: everything is in key order, a file's `timestamp` is when its entry (or, for a
table, a column of it) last changed, and nothing says when the export ran. `write` leaves files that would not change
alone and removes the ones it wrote before for entries that are gone, so the folder diffs in git.
"""
from __future__ import annotations

import json
import re
from datetime import timezone
from pathlib import Path, PurePosixPath

from .history import retired_sql
from .store import Catalog, CatalogError, require

VERSION = "0.3"
FOLDERS = {"table": "tables", "project": "projects", "term": "glossary", "domain": "domains", "document": "documents"}
HEADINGS = {"tables": "Tables", "projects": "Projects", "glossary": "Glossary", "domains": "Domains", "documents": "Documents"}
RESERVED = ("index", "log")  # index.md and log.md mean something in every folder of a bundle
SYSTEMS = {"bigquery": "BigQuery", "postgres": "PostgreSQL", "postgresql": "PostgreSQL", "snowflake": "Snowflake", "redshift": "Redshift",
           "databricks": "Databricks", "duckdb": "DuckDB", "mysql": "MySQL", "sqlite": "SQLite", "trino": "Trino", "spark": "Spark", "gcs": "Cloud Storage"}
PLAIN = re.compile(r"^[A-Za-z][A-Za-z0-9 _./()-]*$")  # a YAML scalar that needs no quotes: it cannot read as a number, a date or a mapping
WORDS = {"true", "false", "null", "yes", "no", "on", "off", "y", "n"}  # what YAML reads as something other than text
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*$")
LINKABLE = re.compile(r"^https?://[^\s()<>]+$")  # an address a Markdown link can hold as it is
ROOT = {"title": "Data catalog", "description": "Tables, projects, glossary terms and documents, exported from an odcl catalog."}


# ---- Markdown and YAML, written by hand so the bytes are the same everywhere ---------------------------------------
def _scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    return text if PLAIN.match(text) and text.lower() not in WORDS and not text.endswith(" ") else json.dumps(text, ensure_ascii=False)


def _frontmatter(fields: dict) -> str:
    """A frontmatter block of the fields that say something. A list is written on one line; `timestamp` as it is."""
    lines = []
    for name, value in fields.items():
        if value in (None, "", []):
            continue
        said = value if name == "timestamp" else f"[{', '.join(map(_scalar, value))}]" if isinstance(value, list) else _scalar(value)
        lines.append(f"{name}: {said}")
    return "---\n" + "\n".join(lines) + "\n---\n"


def _line(text) -> str:
    """Text on one line."""
    return " ".join(str(text or "").split())


def _cell(text) -> str:
    return _line(text).replace("|", "\\|")


def _label(text) -> str:
    return re.sub(r"([\\\[\]])", r"\\\1", _line(text))


def _code(text) -> str:
    """Text as a code span, whatever backticks it holds."""
    text = _line(text)
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _summary(description: str) -> str:
    """The first paragraph of a description, on one line: what a frontmatter's `description` and an index say."""
    return _line((description or "").strip().split("\n\n", 1)[0])


def _when(at) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _section(heading: str, lines: list[str]) -> list[str]:
    return [f"# {heading}", "", *lines, ""] if lines else []


def _short(key: str) -> str:
    return key.split(":", 1)[1]


# ---- where each entry's file is -------------------------------------------------------------------------------------
def _place(key: str) -> str:
    kind, name = key.split(":", 1)
    if kind == "document":  # a page keeps its repository and path as folders; a part that would climb out of them does not
        parts = [p if p not in (".", "..") else "_" for p in name.split("/") if p]
        name = "/".join(parts).removesuffix(".md")
    return f"{FOLDERS[kind]}/{name}.md"


def _places(keys: list[str]) -> dict[str, str]:
    """The file of each entry, from the bundle's root. A name the format reserves, one taken already, or one that is
    also a folder gets a `_` after it."""
    wanted = {key: _place(key) for key in sorted(keys)}
    folders = {str(parent) for path in wanted.values() for parent in PurePosixPath(path).parents}
    taken: set[str] = set()
    for key, path in wanted.items():
        while path in taken or path.removesuffix(".md") in folders or PurePosixPath(path).stem in RESERVED:
            path = path.removesuffix(".md") + "_.md"
        taken.add(path)
        wanted[key] = path
    return wanted


# ---- reading the catalog --------------------------------------------------------------------------------------------
class _Read:
    """The catalog as it stands, read once: every entry's head, and the links between heads both ways."""

    def __init__(self, catalog: Catalog, copies: bool):
        from .tenants import claims, hidden_copies
        rows = catalog.db.execute(f"""SELECT e.key, r.id, r.recorded_at, r.body - 'text' AS body, {retired_sql()} AS retired
                                      FROM entries e JOIN revisions r ON r.id = e.head_revision ORDER BY e.key""").fetchall()
        self.heads = {r["key"]: r for r in sorted(rows, key=lambda r: r["key"])}
        self.out: dict[tuple[str, str], list[dict]] = {}   # (source, relation) -> links, by target
        self.into: dict[tuple[str, str], list[dict]] = {}  # (target, relation) -> links, by source
        for link in catalog.db.execute("SELECT source_key, relation, target_key, purpose, section, says, claims, tenant FROM current_links "
                                       "ORDER BY source_key, relation, target_key"):
            self.out.setdefault((link["source_key"], link["relation"]), []).append(link)
            self.into.setdefault((link["target_key"], link["relation"]), []).append(link)
        for links, end in ((self.out, "target_key"), (self.into, "source_key")):  # in key order whatever the database's collation
            for found in links.values():
                found.sort(key=lambda link: link[end])
        self.columns: dict[str, list[dict]] = {}
        for r in sorted(rows, key=lambda r: r["key"]):
            if r["body"]["kind"] == "column" and not r["retired"]:
                self.columns.setdefault(r["body"]["table"], []).append(r)
        hidden = set() if copies else hidden_copies(catalog)
        self.definition = {link["target_key"]: link for (_, relation), links in sorted(self.out.items(), reverse=True) if relation == "instance_of"
                           for link in links}  # a copy of two definitions is the copy of the first by key, as elsewhere
        self.written = [k for k, r in self.heads.items() if r["body"]["kind"] in FOLDERS and not r["retired"] and k not in hidden]
        self.place = _places(self.written)
        self.claims = claims(catalog)

    def title(self, key: str) -> str:
        return self.heads[key]["body"]["title"] if key in self.heads else _short(key)

    def table_of(self, key: str) -> str:
        return self.heads[key]["body"]["table"] if key.startswith("column:") and key in self.heads else key

    def ref(self, key: str) -> str:
        """An entry, as a link to its file. A column links to its table's file; a copy left out of the bundle names
        the definition that stands for it; anything else without a file is named and not linked."""
        table = self.table_of(key)
        name = _label(self.title(key)) if key.split(":", 1)[0] in ("document", "term", "domain") else _code(_short(key))
        if table in self.place:
            return f"[{name}](/{self.place[table]})"
        stands = self.definition.get(table)
        return f"{name} (a copy of {self.ref(stands['source_key'])})" if stands and stands["source_key"] in self.place else name

    def targets(self, key: str, relation: str) -> list[str]:
        return [link["target_key"] for link in self.out.get((key, relation), [])]

    def sources(self, key: str, relation: str) -> list[str]:
        return [link["source_key"] for link in self.into.get((key, relation), [])]


# ---- one file for each kind of entry ----------------------------------------------------------------------------------
def _meta(read: _Read, key: str, type_: str, timestamp=None, **extra) -> str:
    row = read.heads[key]
    body = row["body"]
    return _frontmatter({"type": type_, "title": body["title"], "description": _summary(body["description"]), "resource": extra.pop("resource", None),
                         "tags": body.get("tags") or [], "timestamp": _when(timestamp or row["recorded_at"]), "x-odcl-key": key, "x-odcl-revision": row["id"],
                         "x-odcl-owner": body.get("owner"), **extra})


def _described(body: dict) -> list[str]:
    """The description in full, when the frontmatter's one line is not all of it."""
    full = (body["description"] or "").strip()
    return [full, ""] if full and full != _summary(full) else []


def _table_type(body: dict) -> str:
    system, kind = (body.get("system") or "").strip(), (body.get("type") or "").lower()
    what = "Materialized View" if "materialized" in kind and "view" in kind else "View" if "view" in kind else "File" if kind == "file" else "Table"
    return f"{SYSTEMS.get(system.lower(), system[:1].upper() + system[1:])} {what}".strip()


def _trap(read: _Read, trap: dict, table: str) -> str:
    where = (f" at {trap['tenants'][0]}" if trap.get("count") == 1 else f" at {trap['count']} tenants ({', '.join(trap['tenants'])}"
             f"{', …' if trap['count'] > len(trap['tenants']) else ''})" if trap.get("count") else f" at {trap['tenant']}" if trap.get("tenant") else "")
    return (f"- **{trap['severity'] or 'medium'}**{where}: " + (f"{_code(_short(trap['on']))}: " if trap["on"] != table else "") + _line(trap["says"])
            + (f" — {read.ref(trap['document'])}" if trap["document"] else f" — {trap.get('source') or 'its source'}")
            + (" (from the definition)" if trap.get("from_definition") else ""))


def _join(read: _Read, join: dict, table: str) -> str:
    other = join["right_table"] if join["left_table"] == table else join["left_table"]
    return ("- " + ("works" if join["works"] else "**fails**") + ": " + " and ".join(_code(f"{_short(p['left'])} = {_short(p['right'])}") for p in join["on"])
            + f", with {read.ref(other)}" + (f", {join['match_rate']:.1%} matched" if join["match_rate"] is not None else "")
            + (f", tenant {join['tenant']}" if join["tenant"] else "") + (f", measured {join['measured']}" if join["measured"] else "")
            + (f". {_line(join['says'])}" if join["says"] else "") + (f" — {read.ref(join['document'])}" if join["document"] else "")
            + (" (from the definition)" if join.get("from_definition") else ""))


def _says(read: _Read, key: str, among: list[str]) -> list[str]:
    """What documents say of these entries, but for the traps, which a table lists first: a line for each claim."""
    lines = []
    for target in among:
        for link in read.into.get((target, "describes"), []):
            for claim in read.claims(link["claims"] or [{"kind": None, "severity": None, "section": link["section"], "says": link["says"]}]):
                if claim["kind"] == "trap" or link["source_key"] not in read.place:
                    continue
                lines.append("- " + (f"{_code(_short(target))}: " if target != key else "") + (f"{claim['kind']}: " if claim["kind"] else "")
                             + (_line(claim["says"]) + " — " if claim["says"] else "") + read.ref(link["source_key"])
                             + (f" ({claim['section']})" if claim["section"] else "") + (f" (tenant {claim['tenant']})" if claim.get("tenant") else ""))
    return lines


def _table(catalog: Catalog, read: _Read, key: str, traps: list[dict]) -> str:
    from .joins import for_entry
    row = read.heads[key]
    body, columns = row["body"], read.columns.get(key, [])
    system = (body.get("system") or "").lower()
    changed = max([row["recorded_at"], *(c["recorded_at"] for c in columns)])  # a table changes when a column of it does
    stands, copies = read.definition.get(key), read.out.get((key, "instance_of"), [])
    out = [_meta(read, key, _table_type(body), changed, resource=f"{system}://{body['path']}" if SCHEME.match(system) else None,
                 **{"x-odcl-layer": body.get("layer"), "x-odcl-system": body.get("system"), "x-odcl-table-type": body.get("type"),
                    "x-odcl-template": True if body.get("template") else None, "x-odcl-pii": body.get("pii"),
                    **{f"x-odcl-{f.replace('_', '-')}": body.get(f) for f in ("data_category", "retention", "scrubbing")}}), *_described(body)]
    if body.get("template"):
        out += ["A template: tables built once per tenant, with no table of this name. Its columns are the ones every copy has.", ""]
    if stands:
        out += [f"A copy of {read.ref(stands['source_key'])}" + (f" for tenant {stands['tenant']}" if stands["tenant"] else "") + ".", ""]
    if body.get("created_by"):
        made = body["created_by"]
        out += ["Created by " + " ".join(str(x) for x in (made.get("kind"), made.get("url") or made.get("path") or made.get("command"), made.get("note")) if x)
                + " (as stated).", ""]

    schema, definitions = [], []
    for c in columns:
        said, column = c["body"], c["key"]
        notes = [_line(said["description"]),
                 *("References " + read.ref(t) + "." for t in read.targets(column, "references")),
                 *(["Personal data" + (f" ({said['data_category']})" if said.get("data_category") else "") + "."] if said.get("pii") else []),
                 *("Means " + read.ref(t) + "." for t in read.targets(column, "means"))]
        schema.append(f"| {_code(said['name'])} | {_cell(said.get('dtype'))} | {_cell(' '.join(n for n in notes if n))} |")
        parents = read.targets(column, "derived_from")
        if said.get("definition") or parents:
            definitions.append(f"- {_code(said['name'])}" + (f": {_code(said['definition'])}" if said.get("definition") else "")
                               + (", from " + ", ".join(read.ref(p) for p in parents) if parents else ""))
    out += _section("Schema", ["| Column | Type | Description |", "|---|---|---|", *schema] if schema else [])
    out += _section("Definitions", definitions)
    out += _section("Traps", [_trap(read, t, key) for t in traps])
    joins = for_entry(catalog, key)
    out += _section("Joins", [_join(read, j, key) for j in joins])
    out += _section("Built from", [f"- {read.ref(k)}" for k in read.targets(key, "derived_from")])
    out += _section("Feeds", [f"- {read.ref(k)}" for k in read.sources(key, "derived_from")])
    users: dict[str, list[str]] = {}
    for target in (key, *(c["key"] for c in columns)):  # the projects that use it or a column of it; not those downstream of it
        for link in read.into.get((target, "uses"), []):
            users.setdefault(link["source_key"], []).append((_code(read.heads[target]["body"]["name"]) if target != key else "the table")
                                                            + (f" for {_line(link['purpose'])}" if link["purpose"] else ""))
    out += _section("Used by", [f"- {read.ref(project)}: {'; '.join(uses)}" for project, uses in sorted(users.items())])
    out += _section("Copies", [f"- {read.ref(link['target_key'])}" + (f" (tenant {link['tenant']})" if link["tenant"] else "") for link in copies
                               if link["target_key"] in read.place]
                    + ([f"- {sum(link['target_key'] not in read.place for link in copies)} more, which this bundle leaves out: this file stands for them"]
                       if any(link["target_key"] not in read.place for link in copies) else []))
    out += _section("Glossary", [f"- {read.ref(k)}" for k in read.targets(key, "means")] + [f"- In the domain {read.ref(k)}" for k in read.targets(key, "in_domain")])
    out += _section("Documents", _says(read, key, [key, *(c["key"] for c in columns)]))
    examples = []
    for j in joins:
        if j["query"]:
            examples += ["The query that measured " + " and ".join(_code(f"{_short(p['left'])} = {_short(p['right'])}") for p in j["on"]) + ":", "",
                         "```sql", *j["query"].strip().replace("```", "` ` `").splitlines(), "```", ""]
    out += _section("Examples", examples[:-1])
    return "\n".join(out).rstrip("\n") + "\n"


def _project(read: _Read, key: str) -> str:
    body = read.heads[key]["body"]
    repository = body.get("repository") or ""
    out = [_meta(read, key, "Project", resource=repository if LINKABLE.match(repository) else None,
                 **{"x-odcl-status": body.get("status"), "x-odcl-repository": repository}), *_described(body)]
    out += _section("Uses", [f"- {read.ref(link['target_key'])}" + (f" for {_line(link['purpose'])}" if link["purpose"] else "")
                             for link in read.out.get((key, "uses"), [])])
    out += _section("Glossary", [f"- In the domain {read.ref(k)}" for k in read.targets(key, "in_domain")])
    out += _section("Documents", _says(read, key, [key]))
    return "\n".join(out).rstrip("\n") + "\n"


def _term(read: _Read, key: str) -> str:
    body = read.heads[key]["body"]
    out = [_meta(read, key, "Glossary Term", **{"x-odcl-status": body.get("status"), "x-odcl-synonyms": body.get("synonyms") or []}), *_described(body)]
    out += [f"Also called: {', '.join(body['synonyms'])}.", ""] if body.get("synonyms") else []
    out += [f"In the domain {read.ref(k)}." for k in read.targets(key, "in_domain")] + ([""] if read.targets(key, "in_domain") else [])
    out += _section("Meant by", [f"- {read.ref(k)}" for k in read.sources(key, "means")])
    out += _section("Documents", _says(read, key, [key]))
    return "\n".join(out).rstrip("\n") + "\n"


def _domain(read: _Read, key: str) -> str:
    body = read.heads[key]["body"]
    out = [_meta(read, key, "Domain"), *_described(body)]
    members = read.sources(key, "in_domain")
    for kind, heading in (("table", "Tables"), ("project", "Projects"), ("term", "Terms")):
        out += _section(heading, [f"- {read.ref(k)}" for k in members if k.startswith(kind + ":")])
    out += _section("Documents", _says(read, key, [key]))
    return "\n".join(out).rstrip("\n") + "\n"


def _document(read: _Read, key: str) -> str:
    body = read.heads[key]["body"]
    out = [_meta(read, key, "Document", resource=body.get("url"),
                 **{"x-odcl-doc-kind": body.get("doc_kind"), "x-odcl-repository": body["repository"], "x-odcl-path": body["path"], "x-odcl-commit": body.get("commit")}),
           *_described(body)]
    if body.get("url"):
        page = f"[{_label(body['path'])}]({body['url']})" if LINKABLE.match(body["url"]) else _code(body["url"])
        out += [f"The page itself is {page}; this file says what it says of the catalog's entries.", ""]
    lines = []
    for link in read.out.get((key, "describes"), []):
        said = read.claims(link["claims"] or [{"kind": None, "severity": None, "section": link["section"], "says": link["says"]}])
        for claim in said:
            lines.append(f"- {read.ref(link['target_key'])}" + (f", {claim['kind']}" + (f" ({claim['severity']})" if claim["severity"] else "") if claim["kind"] else "")
                         + (f": {_line(claim['says'])}" if claim["says"] else "") + (f" ({claim['section']})" if claim["section"] else "")
                         + (f" (tenant {claim['tenant']})" if claim.get("tenant") else ""))
    out += _section("Describes", lines)
    return "\n".join(out).rstrip("\n") + "\n"


# ---- the bundle -----------------------------------------------------------------------------------------------------------
def _group(read: _Read, key: str) -> str:
    """The heading an entry is listed under in its folder's index: a table's database and schema, else its kind."""
    kind, name = key.split(":", 1)
    return name.rsplit(".", 1)[0] if kind == "table" and "." in name else HEADINGS[FOLDERS[kind]]


def _indexes(read: _Read) -> dict[str, str]:
    """An index.md for every folder: the folders in it, then its files under their headings, each with its description."""
    folders: dict[str, dict] = {"": {"folders": set(), "files": {}}}
    count: dict[str, int] = {}
    for key, path in read.place.items():
        parents = [str(p) if str(p) != "." else "" for p in PurePosixPath(path).parents]
        folders.setdefault(parents[0], {"folders": set(), "files": {}})["files"].setdefault(_group(read, key), []).append(key)
        for inner, outer in zip(parents, parents[1:], strict=False):
            folders.setdefault(outer, {"folders": set(), "files": {}})["folders"].add(inner)
            folders.setdefault(inner, {"folders": set(), "files": {}})
        for parent in parents:
            count[parent] = count.get(parent, 0) + 1
    out = {}
    for folder, holds in folders.items():
        lines = []
        if holds["folders"]:
            lines += ["# " + ("Contents" if not folder else "Folders"), ""]
            for inner in sorted(holds["folders"]):
                name = PurePosixPath(inner).name
                lines.append(f"* [{HEADINGS.get(inner, name)}]({name}/index.md) - {count[inner]:,} file{'' if count[inner] == 1 else 's'}")
            lines.append("")
        for heading in sorted(holds["files"]):
            lines += [f"# {heading}", ""]
            for key in sorted(holds["files"][heading]):
                body = read.heads[key]["body"]
                lines.append(f"* [{_label(body['title'])}]({PurePosixPath(read.place[key]).name})" + (f" - {_summary(body['description'])}" if body["description"] else ""))
            lines.append("")
        out[f"{folder}/index.md".lstrip("/")] = "\n".join(lines or ["# Contents", ""])
    return out


def bundle(catalog: Catalog, copies: bool = False) -> dict[str, str]:
    """The catalog as an OKF bundle: each file's path from the bundle's root, and its content. The root `index.md` is
    without its frontmatter, which `write` gives it. With `copies`, every registered copy of a definition has a file."""
    catalog.allow("reader")
    with catalog.db.transaction():  # one view of the catalog, whatever is written while it is read
        catalog.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        read = _Read(catalog, copies)
        tables = [k for k in read.written if k.startswith("table:")]
        traps = catalog._traps(tables)
        files = {}
        for key in read.written:
            kind = key.split(":", 1)[0]
            files[read.place[key]] = (_table(catalog, read, key, traps[key]) if kind == "table" else
                                      {"project": _project, "term": _term, "domain": _domain, "document": _document}[kind](read, key))
        return {**_indexes(read), **files}


def _root(existing: str | None) -> str:
    """The root index's frontmatter: what the bundle is, and the OKF version. A bundle keeps the frontmatter someone
    gave it (its title, description and license), with the version this writes."""
    lines = [f"{name}: {_scalar(value)}" for name, value in ROOT.items()]
    if existing is not None:
        lines = [line for line in existing.split("\n---", 1)[0].splitlines()[1:] if not line.startswith("okf_version:")]
    return "\n".join(["---", f'okf_version: "{VERSION}"', *lines, "---", ""])


def _ours(path: Path) -> bool:
    """Whether a file is a concept this export wrote: its frontmatter names the entry it is of."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return text.startswith("---\n") and re.search(r"^x-odcl-key: ", text.split("\n---", 1)[0], re.M) is not None


def write(directory: str, files: dict[str, str]) -> dict:
    """Make `directory` the bundle. A file that would not change is left alone. A file an earlier export wrote for an
    entry that is gone is removed, with the index and folder that held nothing else; other files are not touched."""
    root = Path(directory)
    require(not root.exists() or root.is_dir(), "export", f"{directory} is not a folder")
    index = root / "index.md"
    existing = index.read_text(encoding="utf-8") if index.is_file() else None
    marked = existing is not None and existing.startswith("---\n") and re.search(r"^okf_version:", existing.split("\n---", 1)[0], re.M) is not None
    if existing is not None and not marked:
        raise CatalogError("export", f"{index} is not an OKF bundle's index (its frontmatter says no okf_version), so it is left as it is: export to another folder")
    files = {**files, "index.md": _root(existing if marked else None) + files["index.md"]}
    out = {"written": 0, "unchanged": 0, "removed": []}
    for name, content in sorted(files.items()):
        path = root / name
        if path.is_file() and path.read_bytes() == content.encode():
            out["unchanged"] += 1
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode())
        out["written"] += 1
    for folder in sorted((root / f for f in HEADINGS), reverse=True):
        for path in sorted(folder.rglob("*.md"), reverse=True) if folder.is_dir() else []:
            name = path.relative_to(root).as_posix()
            if name not in files and path.name != "index.md" and _ours(path):
                path.unlink()
                out["removed"].append(name)
        for inner in sorted((p for p in [folder, *folder.rglob("*")] if p.is_dir()), reverse=True) if folder.is_dir() else []:
            stale = inner / "index.md"
            if stale.relative_to(root).as_posix() not in files and [p.name for p in inner.iterdir()] in ([], ["index.md"]):
                stale.unlink(missing_ok=True)
                inner.rmdir()
    out["removed"].sort()
    return out


def export(catalog: Catalog, directory: str, copies: bool = False) -> dict:
    """Write the catalog to `directory` as an OKF bundle, and say what that changed there."""
    require(isinstance(directory, str) and directory.strip(), "export", "Name the folder to write the bundle to")
    files = bundle(catalog, copies)
    counts = {heading.lower(): sum(name.startswith(folder + "/") and not name.endswith("/index.md") for name in files) for folder, heading in HEADINGS.items()}
    return {"directory": directory, "okf_version": VERSION, "files": len(files), **counts, **write(directory, files)}
