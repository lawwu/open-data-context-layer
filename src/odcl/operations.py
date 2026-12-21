"""Every operation odcl offers, once: what it takes, what it does, and how each way in names it.

The command line (`odcl.cli`), the HTTP API (`odcl.server`) and the MCP tools (`odcl.mcp`) are adapters over this
table. Each `Operation` says what it runs, the `Param`s it takes, and where it appears: a command, an HTTP route,
an MCP tool, any of them. Each `Param` says how each adapter spells it: a positional argument or a flag, a query or
body field, an MCP argument. A new operation is one entry here; the adapters find it.

`run(catalog, **params)` does the work and returns plain data: what `--json`, the HTTP API and the MCP tools return.
`text(result, params)` is what a person reads on the command line. `role` is what the HTTP API requires of the
caller before running; the functions behind it check their own rights as well, which is what guards a direct
database connection.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from .store import CatalogError, require
from .times import moment, span

ROLES = ("anyone", "reader", "editor", "importer", "admin")


@dataclass(frozen=True)
class Param:
    """One input of an operation.

    `kind`: str, int, bool, list, words (a list of words on the command line, one string elsewhere), or any (JSON).
    `cli`: "" for a flag named after the param, "positional", an explicit flag such as "--for", or None for none.
    `http`: the query or body field's name ("" for the param's own), or None for none; a {name} in the route's path
    takes the param of that name. `mcp`: the MCP argument's name, or None. `group`: command-line flags that exclude
    each other; a name ending in ! means one of them is required."""
    name: str
    help: str = ""
    kind: str = "str"
    required: bool = False
    default: Any = None
    choices: tuple | None = None
    cli: str | None = ""
    nargs: str | None = None
    metavar: str | None = None
    append: bool = False
    group: str | None = None
    http: str | None = ""
    mcp: str | None = None
    mcp_help: str | None = None
    mcp_schema: dict = field(default_factory=dict)

    @property
    def flag(self) -> str:
        return self.cli or "--" + self.name.replace("_", "-")

    @property
    def field(self) -> str:
        return self.http or self.name


@dataclass(frozen=True)
class Operation:
    name: str
    help: str
    run: Callable[..., Any]
    params: tuple[Param, ...] = ()
    role: str = "reader"
    cli: str | None = None      # "alerts subscribe": a command, or a group and a command
    http: str | None = None     # "GET /v1/entries/{key}/diff"
    mcp: str | None = None      # the tool's name
    mcp_help: str | None = None
    mcp_wrap: str | None = None  # the key an MCP result is put under, for a result that is a list
    text: Callable[[Any, dict], list[str]] | None = None
    remote: Callable[[dict], tuple[str, dict]] | None = None  # through a server: the operation and params to send, worked out here
    here: Callable[[dict], Any] | None = None  # the command line asks this first: an answer that needs no catalog, or None to run as usual
    failed: Callable[[Any, dict], bool] | None = None  # whether a result makes the command exit 1, such as a check that found something


    def lines(self, result, params: dict) -> list[str]:
        return self.text(result, params) if self.text else [json.dumps(result, indent=2, default=str)]


def through_server(remote, op: Operation, params: dict):
    """Run an operation through an `odcl serve` (`odcl.mcp.Remote`) rather than the database. An operation whose
    params need working out on this machine first, such as a local file read from git, says how in `remote`. One
    that reads from somewhere only this machine reaches (an import, a sync) cannot go through a server."""
    sent, what = op, params
    if op.remote:
        name, what = op.remote(params)
        sent = BY_NAME[name]
    require(sent.http, "server", f"odcl {op.cli} reads from where the data is, so it needs a database connection, not --server")
    left = [p.name.upper() if p.cli == "positional" else p.flag for p in sent.params
            if p.http is None and p.cli is not None and what.get(p.name) not in (None, False, [], p.default)]
    require(not left, "server", f"{', '.join(left)} cannot go through a server")
    return remote.call(sent, what)


def prepare(op: Operation, given: dict) -> dict:
    """The keyword arguments for `op.run` from what an adapter read, by param name: defaults filled in, words
    joined, and strings that say an int or a bool turned into one."""
    out = {}
    for p in op.params:
        value = given.get(p.name)
        if value is None or (p.kind == "list" and value == [] and p.default is not None):
            value = p.default
        if p.kind == "words" and isinstance(value, list):
            value = " ".join(value)
        elif p.kind == "int" and isinstance(value, str):
            require(value.isdigit(), p.name, f"{p.name} is a whole number")
            value = int(value)
        elif p.kind == "bool" and value is not None:
            if isinstance(value, str):
                word = value.strip().lower()
                require(word in ("1", "true", "yes", "0", "false", "no"), p.name, f"{p.name} must be true or false")
                value = word in ("1", "true", "yes")
            require(isinstance(value, bool), p.name, f"{p.name} must be true or false")
        if p.choices and value is not None and not isinstance(value, bool):
            require(value in p.choices, p.name, f"{p.name} is one of: {', '.join(map(str, p.choices))}")
        out[p.name] = value
    return out


# ---- small things the text views share -------------------------------------------------------------------------
def short(key: str) -> str:
    return key.split(":", 1)[-1]


def _count(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _flag(entry) -> str:
    return "  (changed since)" if entry.get("changed_since") else ""


def _defined(defined: dict) -> str:
    return f"{defined['file']} at commit {defined['commit']}" if defined.get("commit") else f"{defined['file']} (no git commit)"


def _created(c: dict | None) -> str:
    if not c:
        return "unknown"
    where = c.get("path") or c.get("url") or c.get("command") or ""
    return (f"{c['kind']} {where}" + (f" at {c['commit'][:12]}" if c.get("commit") else "") + (" (with uncommitted changes)" if c.get("uncommitted") else "")
            + (f" in {c['repository']}" if c.get("repository") else "") + "  (as stated)")


def _relied(documents: list[dict]) -> list[str]:
    return [f"  {d['document']} at {d['revision']} ({d['pinned_by'].replace('_', ' ')})" + (f"  for: {d['why']}" if d["why"] else "")
            + ("  (corrected since)" if d["changed_since"] else "") for d in documents]


def _was(change: dict) -> str:
    """Before -> after, for a field whose values are short enough to read on one line."""
    if change.get("added") is not None:
        return "".join([f"  +{', '.join(map(short, change['added']))}" if change["added"] else "",
                        f"  -{', '.join(map(short, change['removed']))}" if change["removed"] else ""])
    before, after = change.get("before"), change.get("after")
    if change["field"] is None or len(f"{before}{after}") > 120:
        return ""
    return f": {before if before not in (None, '') else '(none)'} -> {after if after not in (None, '') else '(none)'}"


def _revision(result, params=None) -> list[str]:
    return [f"{result['key']}  {result['change']}  ({result['revision']})"]


def _user(u: dict) -> str:
    return (f"{u['name']}  {u['role']}" + (f"  {u['display_name']}" if u.get("display_name") else "") + (f"  <{u['email']}>" if u.get("email") else "")
            + ("  single sign-on" if u.get("single_sign_on") else "") + ("  DISABLED" if u.get("disabled") else "")
            + (f"  {_count(u['tokens'], 'token')}" if "tokens" in u else ""))


# ---- what each operation does, where it needs more than one call ----------------------------------------------
def _module(name: str):
    from importlib import import_module
    return import_module(f"odcl.{name}")


def _put(kind: str, merge: bool = False, **fields):
    def run(catalog, **given):
        return catalog.put(kind, {**fields, **{k: v for k, v in given.items() if v not in (None, [])}}, merge=merge)
    return run


def _subscribe(catalog, project=None, owner=None, all=False, channel=None, address=None, min_severity="semantic", webhook=None, slack=None, email=None):  # noqa: A002
    alerts = _module("alerts")
    said = [(c, v) for c, v in (("webhook", webhook), ("slack", slack), ("email", email)) if v]
    if said:  # the command line names the channel by its flag
        channel, address = said[0]
    require(channel, "channel", f"Send alerts somewhere: a channel ({', '.join(alerts.CHANNELS)}) and its address")
    return alerts.subscribe(catalog, project=project, owner=owner, everything=bool(all), channel=channel, address=address or "", min_severity=min_severity)


def _set_user(catalog, name, role=None, disabled=None, disable=False, enable=False):
    if disabled is None:
        disabled = True if disable else False if enable else None
    return _module("users").update(catalog, name, role, disabled)


def _created_by(catalog, key, what=None, kind=None, command_line=None, note=None, repo_url=None, commit=None, clear=False, created_by=None):
    if created_by is None and not clear and (what or command_line or note):
        created_by = _module("provenance").describe(what, kind=kind, command=command_line, note=note, repo_url=repo_url, commit=commit)
    return catalog.set_created_by(key, None if clear else created_by)


def _created_by_remote(p: dict) -> tuple[str, dict]:
    said = p.get("created_by")
    if said is None and not p.get("clear") and (p.get("what") or p.get("command_line") or p.get("note")):
        said = _module("provenance").describe(p.get("what"), kind=p.get("kind"), command=p.get("command_line"), note=p.get("note"),
                                              repo_url=p.get("repo_url"), commit=p.get("commit"))
    return "created_by", {"key": p["key"], "created_by": None if p.get("clear") else said}


def _subscribe_remote(p: dict) -> tuple[str, dict]:
    said = [(c, p.get(c)) for c in ("webhook", "slack", "email") if p.get(c)]
    channel, address = said[0] if said else (p.get("channel"), p.get("address"))
    return "alerts_subscribe", {**{k: v for k, v in p.items() if k not in ("webhook", "slack", "email")}, "channel": channel, "address": address}


def _proposals(catalog, table=None, all=False, min_confidence="low", write=None):  # noqa: A002
    pii = _module("pii")
    found = pii.propose(catalog, table, bool(all), min_confidence)
    return {"proposals": found, **({"written_to": pii.write_review(found, write)} if write else {})}


def _popular(catalog, since="30d", limit=50):
    return {"since": since, "tables": _module("popularity").popular(catalog, span(since), limit)}


def _history(catalog, table, since="7d", patterns=False, limit=100):
    return catalog.table_history(table, span(since), bool(patterns), limit)


IMPORT_FROM = ("dbt", "bigquery", "postgres", "dataform", "vertex_manifest", "openlineage", "docs", "sql_definitions", "quality", "dbt_tests", "coverage", "measurements",
               "tenant_aliases")


def _import_here(a: dict):
    """What `import` answers without a catalog: installing the git hook that keeps documents imported."""
    require(a["docs"] or not (a["dry_run"] or a["install_hook"] or a["branch"]), "import", "--dry-run, --install-hook and --branch go with --docs")
    require(a["install_hook"] or not a["branch"], "branch", "--branch names the branch the hook of --install-hook imports on")
    if not a["install_hook"]:
        return None
    require(not (a["dry_run"] or a["commit"]), "import", "--install-hook writes the hook and imports nothing: leave out --dry-run and --commit")
    return _module("docs").install_hook(a["docs"], branch=a["branch"], repo_url=a["repo_url"])


def _import(catalog, **a):
    require(not a["install_hook"], "import", "--install-hook is run from the command line, in the repository")
    _import_here(a)  # the same checks of what goes with what
    require(sum(map(bool, (a[k] for k in IMPORT_FROM))) == 1,
            "import", "Import from one place: --dbt PATH, --bigquery TABLE..., --postgres URL, --dataform INVOCATION, --vertex-manifest PATH, "
                      "--openlineage FILE, --docs PATH..., --sql-definitions FILE, --quality FILE, --dbt-tests PATH, --coverage FILE, --measurements FILE "
                      "or --tenant-aliases FILE")
    require(a["coverage"] or not a["definition"], "import", "--definition goes with --coverage")
    require(a["coverage"] or a["tenant_aliases"] or not a["replace"], "import", "--replace goes with --coverage or --tenant-aliases")
    require(a["dbt"] or a["dataform"] or not a["templates"], "import", "--templates goes with --dbt or --dataform")
    if a["templates"]:
        require(_module("tenants").aliases(catalog), "templates", "--templates finds templates by the tenants the catalog knows by key, and it knows none: "
                                                                  "say them first with `odcl tenants alias TENANT` or `odcl import --tenant-aliases FILE`")
    if a["tenant_aliases"]:
        tenants = _module("tenants")
        return tenants.record_aliases(catalog, tenants.read_listing(a["tenant_aliases"], "tenant_aliases"), replace=bool(a["replace"]))
    if a["coverage"]:
        tenants = _module("tenants")
        return tenants.record_coverage(catalog, tenants.read_listing(a["coverage"]), definition=a["definition"], replace=bool(a["replace"]))
    if a["measurements"]:
        return _module("measurements").record(catalog, _module("tenants").read_listing(a["measurements"], "measurements"), a["source"] or "measurements")
    if a["quality"] or a["dbt_tests"]:
        quality = _module("quality")
        return quality.record(catalog, quality.read_jsonl(a["quality"]) if a["quality"] else quality.dbt_results(a["dbt_tests"]),
                              a["source"] or ("dbt" if a["dbt_tests"] else "quality"))
    if a["postgres"]:
        return _module("postgres").import_database(catalog, a["postgres"], schemas=a["schema"], database=a["database_name"])
    if a["sql_definitions"]:
        return _module("sqldefs").import_definitions(catalog, a["sql_definitions"], dialect=a["dialect"], system=a["system"])
    if a["docs"]:
        return _module("docs").import_docs(catalog, a["docs"], repo_url=a["repo_url"], commit=a["commit"], dry_run=bool(a["dry_run"]))
    if a["openlineage"]:
        openlineage = _module("openlineage")
        return {"events": [openlineage.ingest(catalog, e) for e in openlineage.read_events(a["openlineage"])]}
    if a["dataform"]:
        dataform = _module("dataform")
        return dataform.import_invocation(catalog, a["dataform"], client=dataform.client(), templates=bool(a["templates"]))
    if a["vertex_manifest"]:
        vertex = _module("vertex")
        manifest = vertex.read_manifest(a["vertex_manifest"], vertex.client("us-central1") if a["vertex_manifest"].startswith("gs://") else None)
        location = vertex.JOB.match(manifest.get("pipeline_run") or "")
        require(location, "manifest", "The manifest's pipeline_run is not a Vertex AI pipeline job name")
        return vertex.import_build(catalog, manifest, client=vertex.client(location.group(2)))
    if a["bigquery"]:
        bigquery = _module("bigquery")
        client = bigquery.client(a["project"])
        try:
            return bigquery.import_tables(catalog, a["bigquery"], client=client)
        finally:
            client.close()
    return _module("dbt").import_project(catalog, a["dbt"], a["select"], templates=bool(a["templates"]))


def _sync(catalog, project, backfill="7d", since=None, until=None, pipeline_run=None, task=None, sql="templates"):
    bigquery = _module("bigquery")
    since = moment(since, "since") if since else None
    until = moment(until, "until") if until else None
    require(not task or pipeline_run, "task", "--task names a task of the --pipeline-run")
    if pipeline_run:
        vertex = _module("vertex")
        require(not (since or until), "since", "Give --pipeline-run or --since/--until, not both")
        location = vertex.JOB.match(pipeline_run)
        require(location, "pipeline_run", "--pipeline-run is a Vertex AI pipeline job: projects/P/locations/L/pipelineJobs/J")
        since, until = vertex.run_window(vertex.client(location.group(2)).get(pipeline_run), pipeline_run, task)
    client = bigquery.client(project)
    try:
        return bigquery.sync_jobs(catalog, project, client=client, since=since, until=until, backfill=span(backfill), sql=sql)
    finally:
        client.close()


def _handoff(catalog, invocation, target, snapshot, project=None):
    bigquery = _module("bigquery")
    client = bigquery.client(project)
    try:
        facts = bigquery.snapshot(snapshot, client=client)
    finally:
        client.close()
    return _module("builds").record_handoff(catalog, invocation, target, facts)


def _record_files(catalog, pipeline_run=None, task=None, output=None, uri=None, from_table=None, export_job=None, find_export_job=False, sql="templates",
                  created_by=None, created_by_note=None):
    vertex = _module("vertex")
    location = vertex.JOB.match(pipeline_run or "")
    require(location or not pipeline_run, "files", "--pipeline-run is a Vertex AI pipeline job: projects/P/locations/L/pipelineJobs/J")
    created = _module("provenance").describe(created_by, note=created_by_note) if created_by or created_by_note else None
    return _module("filesets").record(catalog, client=vertex.client(location.group(2) if location else "us-central1"), pipeline_run=pipeline_run,
                                      task=task, output=output, uris=uri, from_table=from_table, export_jobs=export_job,
                                      find_export_job=bool(find_export_job), sql=sql, created_by=created)


def _discover(catalog, project, location="us-central1", since="7d"):
    return {"runs": _module("discover").runs(catalog, _module("vertex").client(location), project, moment(since, "since"))}


def _propose_manifest(catalog, pipeline_run, trainer=None, loader=None, loader_output=None, model=None, version=None, out=None):
    vertex = _module("vertex")
    location = vertex.JOB.match(pipeline_run or "")
    require(location, "pipeline_run", "--pipeline-run is a Vertex AI pipeline job: projects/P/locations/L/pipelineJobs/J")
    found = _module("discover").propose(catalog, vertex.client(location.group(2)), pipeline_run, trainer=trainer, loader=loader,
                                         loader_output=loader_output, model=model, version=version)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(found["manifest"], f, indent=2)
            f.write("\n")
    return {**found, "written_to": out}


# ---- what a person reads on the command line --------------------------------------------------------------------
def _at(t: dict) -> str:
    """Which tenants a fact is of, and whether a copy has it from its definition."""
    if t.get("count"):
        named = ", ".join(t["tenants"]) + (", …" if t["count"] > len(t["tenants"]) else "")
        return f" at {named}" if t["count"] == 1 else f" at {t['count']:,} tenants ({named})"
    return f" at {t['tenant']}" if t.get("tenant") else ""


def _trap(t: dict, asked: str | None = None) -> str:
    return (f"trap ({t['severity'] or 'medium'}){_at(t)}: {t['says']}" + (f"  (about {short(t['on'])})" if asked and t["on"] != asked else "")
            + (f"  [{short(t['document'])}" + (f"#{t['section']}" if t["section"] else "") + "]" if t["document"] else f"  [{t.get('source') or 'its source'}]")
            + ("  (from the definition)" if t.get("from_definition") else ""))


def _stands(r: dict) -> str:
    """Where a table or column stands among tenants, for a list: a definition's count, a copy's definition."""
    if "tenants" in r:
        has = r.get("at_tenant")
        return f"  in {_count(r['tenants'], 'tenant')}" + (f" ({has['tenant']}: {has['path'] or 'listed'})" if has else "")
    return f"  (copy of {short(r['definition'])}" + (f" for {r['tenant']}" if r.get("tenant") else "") + ")" if r.get("definition") else ""


def _measured(m) -> str:
    return _module("measurements").line(m)


def _measurements_text(result, params):
    if not result["measured"]:
        return [f"{result['key']}  nothing measured yet: `odcl import --bigquery` keeps it, or `odcl import --measurements FILE`"]
    return [f"{result['key']}  {_measured(result['measured'])}"] + [
        f"  {r['observed_at'][:10]}  {_measured(r) or 'nothing known'}" + (f"  {_count(r['partitions'], 'partition')}" if r["partitions"] is not None else "")
        + (f"  expires {r['expires'][:10]}" if r["expires"] else "") + f"  [{r['source']}]" for r in result["history"]] + (
        ["  ... and earlier: --limit shows more"] if result["more"] else [])


def _find_text(result, params):
    corrected = result[0].get("corrected") if result else None
    head = ["Nothing found for " + ", ".join(corrected) + "; searched for " + ", ".join(corrected.values()) + "."] if corrected else []
    head += ["Nothing holds every word; these hold some of them."] if result and "matches_only" in result[0] else []
    return head + [f"{r['key']}" + (f"  [{r['layer']}]" if r.get("layer") else "") + (f"  used by {r['used_by']}" if r.get("used_by") else "")
                   + _stands(r) + ("  (retired)" if r.get("retired") else "") + (f"  {_measured(r['measured'])}" if r.get("measured") else "")
                   + (f"  (only {', '.join(r['matches_only'])})" if r.get("matches_only") else "")
                   + "".join(f"\n    ! {_trap(t, r['key'])}" for t in r.get("traps") or [])
                   + (f"\n    {r['description']}" if r["description"] else "")
                   + (f"\n    #{r['match']['section'] or ''} {r['match']['excerpt']}" if r.get("match") else "") for r in result] or ["Nothing found."]


def _lineage_text(result, params):
    out = [result["key"]]
    for direction in ("upstream", "downstream"):
        if direction in result:
            out += [direction + ":"] + ([f"  {'  ' * (n['depth'] - 1)}{n['key']}" + _flag(n) for n in result[direction]] or ["  nothing"])
    return out


def _documents_text(result, params):
    asked = short(params["key"]).lower()
    return [f"{d['document']}" + (f"  #{d['section']}" if d["section"] else "")
            + (f"  {d['claim']}" + (f" ({d['severity'] or 'medium'})" if d["claim"] == "trap" or d["severity"] else "") + ":" if d["claim"] else "")
            + (f"{' ' if d['claim'] else '  '}{d['says']}" if d["says"] else "") + (f"  (tenant {d['tenant']})" if d.get("tenant") else "")
            + (f"  (about {d['through']})" if short(d["through"]) != asked else "") + ("  (from the definition)" if d.get("from_definition") else "")
            + ("  (redefined since the page described it)" if d["changed_since"] else "")
            for d in result] or ["No document describes this."]


def _join_line(j: dict) -> str:
    return (f"{'works' if j['works'] else 'FAILS'}  " + " and ".join(f"{short(p['left'])} = {short(p['right'])}" for p in j["on"])
            + (f"  {j['match_rate']:.1%} matched" if j["match_rate"] is not None else "") + (f"  tenant {j['tenant']}" if j["tenant"] else "")
            + (f"  measured {j['measured']}" if j["measured"] else "") + (f"  [{short(j['document'])}]" if j["document"] else f"  [{j['recorded_by']}, join {j['id']}]")
            + ("  (a column was redefined since)" if j["changed_since"] else "") + ("  (from the definition)" if j.get("from_definition") else "")
            + (f"\n    {j['says']}" if j["says"] else ""))


def _flag_line(f: dict) -> str:
    about = f["key"] or (f"page {f['page']}" if f["page"] else "(no key)")
    return (f"flag {f['id']}  {f['status']}  {f['problem']}  {about}" + ("" if f["key_found"] or not f["key"] else "  (not registered)")
            + ("  (changed since flagged)" if f["changed_since"] else "") + f"  [{f['flagged_by']}" + (f", {f['agent']}" if f["agent"] else "")
            + f", {f['flagged_at'][:10]}]\n    {f['detail'][:200]}")


def _flags_text(result, params):
    return [_flag_line(f) for f in result] or ["No flag."]


def _flag_text(result, params):
    return [_flag_line(result)] + ([f"  {_count(result['open_on_key'], 'other flag')} open on it"] if result.get("open_on_key") else [])


def _flags_summary_text(r, params):
    out = [f"{_count(r['flags'], 'flag')}: " + ", ".join(f"{n} {s}" for s, n in r["by_status"].items())]
    out += [f"  {w['week']}  flagged {w['flagged']}  resolved {w['resolved']}" for w in r["weeks"]]
    out += ["Most flagged:"] + [f"  {k['key']}  {k['flags']} ({k['open']} open)" for k in r["keys"][:10]] if r["keys"] else []
    out.append(f"Repeats within {r['repeats']['within_days']} days of a resolved flag on the same key: {len(r['repeats']['flags'])}")
    pages = r["pages"]
    out.append(f"Pages proposed {pages['proposed']}, approved {pages['approved']}"
               + (f", median {pages['median_days_to_approval']} days from first flag to approval" if pages["median_days_to_approval"] is not None else ""))
    return out


def _curate_text(r, params):
    out = []
    for g in r["prompts"]:
        out += [f"{g['type']} {g['about']}  flags {', '.join(map(str, g['flags']))}: the prompt it would send", g["prompt"], ""]
    verb = "would write" if r["dry_run"] else "wrote"
    for p in r["pages"]:
        out.append(f"{verb} {p['path']}  ({p['title']})  answers flags {', '.join(map(str, p['answers']))}")
        out += [f"    {x}" for x in p["problems"]]
        if r["dry_run"]:
            out += ["    " + line for line in p["text"].splitlines()]
    for b in r["blocks"]:
        out.append(f"{verb} an odcl block in {b['path']}  answers flags {', '.join(map(str, b['answers']))}")
        out += [f"    {x}" for x in b["problems"]]
        if b["also_wrong"]:
            out.append(f"    flags {', '.join(map(str, b['also_wrong']))} also say the page is wrong: the block does not correct it")
    for s in r["skipped"]:
        out.append(f"no page for {s['about']}  (flags {', '.join(map(str, s['flags']))})")
        out += [f"    {x}" for x in s["why"]]
    out += [f"could not place flag {f['id']}: {f['detail'][:150]}" for f in r["unplaced"]]
    if r["left_for_later"]:
        out.append(f"left for a later run (--limit): {', '.join(r['left_for_later'])}")
    out += [f"may be stale: {c['document']} describes {c['key']}, redefined since" for c in r["may_be_stale"]]
    if r["branch"]:
        out += [f"On branch {r['branch']} of {r['kb']}; flags {', '.join(map(str, r['proposed']))} are now proposed. To open the pull request:"]
        out += [f"  {c}" for c in r["commands"]]
    elif not r["dry_run"] and not (r["pages"] or r["blocks"]):
        out.append("Nothing to propose: no branch made.")
    return out or ["No open flag."]


def _joins_text(result, params):
    return [_join_line(j) for j in result] or ["No join has been measured here."]


def _define_text(result, params):
    copies = [link for link in result["links"] if link["relation"] == "instance_of"]
    tenants = {link.get("tenant") for link in copies} - {None}
    return _revision(result) + [
        f"  template of {_count(len(copies), 'table')} in {_count(len(tenants), 'tenant')}" if copies else "  no table matches yet",
        *(f"  copy: {link['to']}" + (f"  (tenant {link['tenant']})" if link.get("tenant") else "") for link in copies[:50]),
        *([f"  … and {len(copies) - 50} more"] if len(copies) > 50 else []),
        f"  columns every copy has ({len(result['columns'])}): {', '.join(result['columns']) or 'none known'}",
        *([f"  built from: {', '.join(short(k) for k in result['derived_from'])}"] if result["derived_from"] else [])]


def _aliases_text(result, params):
    if not result["tenants"]:
        return ["No tenant is known by key. Say one with `odcl tenants alias TENANT [NAME...]`."]
    known = [t["tenant"] + (f"  also {', '.join(t['aliases'])}" if t["aliases"] else "") for t in result["tenants"]]
    unresolved = [f"unresolved: {u['tenant']}  in {_count(u['definitions'], 'definition')}" + (f", e.g. {u['example']}" if u["example"] else "")
                  for u in result["unresolved"]]
    return known + unresolved


def _tenants_text(result, params):
    """A definition's tenants: the roll-ups first, then a line per tenant."""
    covered = result["coverage"]
    out = [f"{result['key']}{'  (template)' if result.get('template') else ''}  in {_count(result['tenants'], 'tenant')}, {result['registered']} registered"
           + (f"; {covered['rows']:,} rows" if covered and covered["rows"] is not None else "")]
    out += [f"  {r['claim']:<9} {r['says']}" + (f"  (about {short(r['on'])})" if r["claim"] not in ("join", "coverage") and r["on"] != result["key"] else "")
            + ("  " + " and ".join(f"{short(p['left'])} = {short(p['right'])}" for p in r["join"]) if r["claim"] == "join" else "") for r in result["rollups"]]
    out += [f"  schema    {d['says']} ({', '.join(d['tenants'])}{', …' if d['count'] > len(d['tenants']) else ''})" for d in result["schema"]["differences"]]
    if result.get("unresolved"):
        out.append(f"  unresolved  {_count(len(result['unresolved']), 'name')} of no known tenant: {', '.join(result['unresolved'][:20])}"
                   f"{', …' if len(result['unresolved']) > 20 else ''}. Give each to its tenant with `odcl tenants alias TENANT NAME`, or keep its table out with "
                   f"`--exclude`")
    out += [f"  across tenants  {short(k)}" for k in result.get("across_tenants") or []]
    for r in result.get("rows") or []:
        spans = " to ".join(x for x in (r["first"], r["last"]) if x)
        out.append(f"{r['tenant'] or '(no tenant named)'}{' (unresolved)' if r.get('unresolved') else ''}  {r['path'] or '(path not listed)'}"
                   + ("  registered" if r["copy"] else "")
                   + (f"  {r['rows']:,} rows" if r["rows"] is not None else "") + (f"  {spans}" if spans else "")
                   + (f"  lacks {', '.join(r['missing_columns'])}" if r["missing_columns"] else "") + (f"  adds {', '.join(r['extra_columns'])}" if r["extra_columns"] else ""))
        out += [f"    {c['claim']}" + (f" ({c['severity']})" if c["severity"] else "") + f": {c['says']}  [{short(c['document'])}]" for c in r["claims"]]
        out += [f"    join {'works' if j['works'] else 'FAILS'}  " + " and ".join(f"{short(p['left'])} = {short(p['right'])}" for p in j["on"])
                + (f"  {j['match_rate']:.1%} matched" if j["match_rate"] is not None else "") for j in r["joins"]]
    return out + ([f"... and more: --limit {params.get('limit') or 100} shows the first"] if result.get("more") else [])


def _used_by_text(result, params):
    return [f"{result['key']} is used by {len(result['projects'])} project(s)"] + [
        f"  {p['project']}  {p['how']}" + (f" through {p['through']}" if p["how"] != "direct" else "")
        + (f"  for: {p['purpose']}" if p["purpose"] else "") + _flag(p) for p in result["projects"]]


def _uses_text(result, params):
    out = [f"{result['key']} uses {len(result['uses'])} table(s) or column(s)"] + [
        f"  {u['key']}" + (f"  for: {u['purpose']}" if u.get("purpose") else "") + _flag(u) for u in result["uses"]]
    return out + (["built from:"] + [f"  {n['key']}" for n in result["built_from"]] if "built_from" in result else [])


def _diff_text(result, params):
    head = (f"{result['key']}: {result['severity'] or 'no change'}"
            + f"  ({result['from']['revision'] if result['from'] else 'not registered'} -> {result['to']['revision']})")
    return [head] + [f"  {c['severity']:<9} {short(c['key'])}: {c['change']}" + _was(c) for c in result["changes"]]


def _quality_text(result, params):
    return [f"{result['key']}: {result['status'] or 'no results'}" + (f" (as of {result['at']})" if result["at"] else "")] + [
        f"  {r['status']:<5} {short(r['entry'])}  {r['test']}" + (f"  {r['failures']} failing" if r["failures"] else "")
        + f"  ({r['observed_at']}, {r['source']})"
        + ("" if r.get("current", True) else "  (definition at test time unknown)" if r["current"] is None else "  (before its latest revision)")
        for r in result["results"]]


def _history_text(result, params):
    totals = result["totals"]
    out = [f"{result['table']}: {totals['jobs']} job(s) since {result['since']}, {totals['billed_bytes']} bytes billed"]
    out += [f"  {j['created']}  {'+'.join(j['roles']):<10}  {j['statement_type'] or '?':<24}  {j['project']}/{j['location']}/{j['job_id']}"
            + (f"  failed: {j['error_reason']}" if j["error_reason"] else "") + ("" if j["state"] == "DONE" else f"  {j['state']}") for j in result["jobs"]]
    if result["more"]:
        out.append(f"  ... and {totals['jobs'] - len(result['jobs'])} more")
    for p in result.get("patterns", []):
        out += [f"run {p['executions']} time(s), last {p['last_run']}, e.g. {p['example_job']['job_id']}:", f"  {p['template']}"]
    if not result["synced"]:
        out.append("No job history has been synced yet: run `odcl sync bigquery-jobs --project PROJECT`")
    return out


def _upstream(result):
    return [f"  upstream  {short(edge['via'])} from {short(edge['key'])} at {edge['revision']}"
            for item in result.get("inputs", result.get("columns", [])) for edge in item.get("upstream", [])]


def _verification(trace):
    writers = trace.get("checks", {}).get("written_by", [])
    return [f"  snapshot verification  {trace['verification']}" + (f"  conflicting writes by {', '.join(writers)}" if writers else "")] if "verification" in trace else []


def _explain_dataset_text(result, params):
    if result.get("kind") == "gcs_files":
        produced, exported = result["produced_by"], result["exported_from"]
        out = [result["reference"], f"  files         {result['uri']}  ({_count(len(result['objects']), 'object')}, generations pinned)",
               "  written by    " + (f"{produced['pipeline_run']} / task {produced['task']}  {produced['state']}" if produced
                                    else _created(result.get("created_by"))),
               "  exported from " + (f"{exported['table']}" + ("  (changed since)" if exported["changed_since"] else "") if exported else "not recorded")]
        for j in result.get("exported_by") or []:
            out.append(f"  exported by   BigQuery job ({j['job']})  {j['statement_type']}" + (f"  {j['rows']:,} rows" if j["rows"] is not None else ""))
        if result.get("row_filter"):
            out.append(f"  row filter    {result['row_filter']['expression'] or ', '.join(result['row_filter']['columns'])}")
        out += [f"  {c['field']} = {c.get('expression') or '?'}" + (f"  from {', '.join(d['column'] for d in c['derived_from'])}" if c["derived_from"] else "")
                + ("" if c["lineage"] == "resolved" else f"  ({c['lineage']})") if "derived_from" in c else f"  {c['field']}  {c['dtype'] or '?'}"
                for c in result["columns"]]
        return out + _upstream(result) + [f"missing: {m}" for m in result["missing"]]
    produced, job, defined = result["produced_by"], result["executed_as"], result["defined_in"]
    out = [result["reference"], *_verification(result), f"  snapshot of   {result['snapshot_of']}",
           f"  produced by   {produced['dataform_invocation']} / {produced['target']}  {produced['state']}",
           "  executed as   " + (f"BigQuery job ({job['project']}, {job['location']}, {job['job_id']})  {job['statement_type']}" if job else "unknown"),
           f"  defined in    {_defined(defined)}"]
    for c in result["columns"]:
        out.append(f"  {c['field']} = {c['expression'] or '?'}" + (f"  from {', '.join(d['column'] for d in c['derived_from'])}" if c["derived_from"] else "")
                   + ("" if c["lineage"] == "resolved" else f"  ({c['lineage']})"))
    return out + _upstream(result) + [f"missing: {m}" for m in result["missing"]]


def _explain_model_text(result, params):
    produced, artifact, read = result["produced_by"], result["artifact"], result["read"]
    out = [f"{result['model']} / {result['version']}", *_verification(read), f"  produced by   {produced['pipeline_run']} / task {produced['task']}",
           f"  artifact      {artifact['uri']}#{artifact['generation']}  sha256 {artifact['sha256'][:12]}…  verification {artifact['verified_by'] or 'unknown'}"]
    if read.get("kind") == "gcs_files":
        out += [f"  read          {read['uri']}  ({_count(read['objects'], 'object')}, generations pinned)",
                "  written by    " + (f"{read['produced_by']['pipeline_run']} / task {read['produced_by']['task']}" if read["produced_by"]
                                     else _created(read.get("created_by"))),
                "  exported from " + (f"{read['exported_from']['table']}" + ("  (changed since)" if read["exported_from"]["changed_since"] else "")
                                      if read["exported_from"] else "not recorded")]
        for j in read.get("exported_by") or []:
            out.append(f"  exported by   BigQuery job ({j['job']})  {j['statement_type']}" + (f"  {j['rows']:,} rows" if j["rows"] is not None else ""))
        if read.get("row_filter"):
            out.append(f"  row filter    {read['row_filter']['expression'] or ', '.join(read['row_filter']['columns'])}")
        out += [f"  {i['role']:<8} {i['field']} = {i['expression'] or '?'}  from {', '.join(i['derived_from']) or '?'}" if "derived_from" in i
                else f"  {i['role']:<8} {i['field']}  {i['dtype'] or '?'}  (lineage not claimed)" for i in result["inputs"]]
    else:
        out.append(f"  read          {read['dataset_version']}, snapshot of {read['snapshot_of']}")
        for i in result["inputs"]:
            out += [f"  {i['role']:<8} {i['field']} = {i['expression'] or '?'}" + ("" if i["lineage"] == "resolved" else f"  ({i['lineage']})"),
                    f"           built by {i['produced_by']['dataform_invocation']}" if i["produced_by"]["dataform_invocation"] else "           built by ?",
                    "           as " + (f"BigQuery job ({i['executed_as']['project']}, {i['executed_as']['location']}, {i['executed_as']['job_id']})"
                                        if i["executed_as"] else "an unknown job") + f", from {_defined(i['defined_in'])}",
                    f"           from {', '.join(i['derived_from']) or '?'}"]
    out += (["  relied on"] + _relied(result["relied_on"])) if result.get("relied_on") else []
    return out + _upstream(result) + [f"missing: {m}" for m in result["missing"]]


def _import_text(result, params):
    """What an import did. Each importer says it in its own words, told apart by where it read from."""
    if params.get("coverage"):
        return [f"{_count(result['added'] + result['changed'] + result['unchanged'], 'tenant')}: {result['added']} added, {result['changed']} changed, "
                f"{result['unchanged']} unchanged" + (f", {result['removed']} removed" if params.get("replace") else "")] + [
            f"  not kept: {u}" for u in result["unresolved"]]
    if params.get("tenant_aliases"):
        return [f"{_count(result['tenants'], 'tenant')}, {_count(result['names'], 'name')}: {result['added']} added, {result['changed']} changed"
                + (f", {result['removed']} removed" if params.get("replace") else "")]
    if params.get("measurements"):
        return [f"{_count(result['added'] + result['unchanged'], 'table')} measured: {result['added']} changed, {result['unchanged']} as before"
                + (f", {result['empty']} with nothing known" if result["empty"] else "")] + [f"  not registered: {u}" for u in result["unresolved"]]
    if params.get("quality") or params.get("dbt_tests"):
        return [f"{result['added']} results added, {result['unchanged']} already kept"] + [f"  not registered: {u}" for u in result["unresolved"]]
    if params.get("install_hook"):
        r = result
        return ([f"Imports {', '.join(r['paths'])} after each pull on {r['branch']}, when it has no uncommitted changes", f"  hook    {r['hook']}"] if r["installed"]
                else [f"{r['hook']} is a hook odcl did not write, so it is left as it is. Add this line to it:", f"  {r['add']}"]) + [
            f"  script  {r['script']}", f"  runs    {r['runs']}", f"  log     {r['log']}"] + ([
            f"git runs hooks from {r['shared_hooks']} here (core.hooksPath), a folder other repositories share, so nothing was written there.",
            "The hook runs only if its post-merge runs each repository's own hooks, or has this line:", f"  {r['line']}"] if r["shared_hooks"] else []) + [
            "The hook uses the database in $ODCL_DATABASE_URL (and $ODCL_USER or $ODCL_TOKEN) of the shell that pulls."]
    if params.get("docs"):
        c = result["documents"]
        dry = result.get("dry_run")
        out = [("(dry run) " if dry else "") + f"{c['added'] + c['changed'] + c['unchanged']} documents: {c['added']} added, {c['changed']} changed, "
               f"{c['unchanged']} unchanged, {c['retired']} retired; {result['skipped']} files without an odcl block skipped"]
        if dry:
            out += [f"  would {how}  {key}" for how, change in (("add   ", "added"), ("change", "changed"), ("retire", "retired")) for key in result["pages"][change]]
        out += [f"  {key}  has uncommitted changes: its commit and link are of the page before them" for key in result.get("uncommitted") or []]
        out += [f"  {key}  is proposed, not yet approved: left out" for key in result.get("proposed") or []]
        out += [f"  {key}  {'would resolve' if dry else 'resolves'} flag{'s' if len(ids) > 1 else ''} {', '.join(map(str, ids))}"
                for key, ids in (result.get("flags_resolved") or {}).items()]
        for key, items in result["unresolved"].items():
            out += [f"  {key}  {i}" for i in items if i.startswith("flag ")]
            items = [i for i in items if not i.startswith("flag ")]
            entries = [i for i in items if not i.startswith("section ")]
            sections = [i.removeprefix("section ") for i in items if i.startswith("section ")]
            if entries:
                out.append(f"  {key}  names {len(entries)} {'entry' if len(entries) == 1 else 'entries'} the catalog does not have: {', '.join(entries)}")
            if sections:
                out.append(f"  {key}  names a section the page has no heading for: {', '.join(sections)}")
        return out
    if params.get("openlineage"):
        events = result["events"]
        recorded = sum(e["change"] == "recorded" for e in events)
        runs = {e["run"]: e for e in events if e["run"]}  # each run once, as it stands after its last event
        return [f"{len(events)} events: {recorded} recorded, {len(events) - recorded} duplicate"] + [f"  {e['job']}  {e['state']}" for e in runs.values()]
    if params.get("vertex_manifest"):
        checked = ("already recorded, so the artifact was not read again" if result["artifact_verified"] == "recorded"
                   else f"artifact checked by {result['artifact_verified']}")
        return [f"{result['model']} {result['version']}  {result['change']}  ({result['inputs']} input(s), {checked})"]
    # the importers of tables and columns: each says its own first line, and all say the rest alike
    counts = f"{result['added']} added, {result['changed']} changed, {result['unchanged']} unchanged"
    if params.get("dataform"):
        head = [f"{counts} from {result['compilation_result']}"] + (
            ["Definitions not applied: a newer compilation of this repository was imported before"] if result["definitions"] != "applied" else []) + [
            f"  {a['target']}  {a['state']}" + (f"  job {a['job_id']}" if a["job_id"] else "") for a in result["actions"]]
    elif params.get("postgres"):
        head = [f"{result['relations']} relations from {result['database']}: {result['added']} entries added, {result['changed']} changed, "
                f"{result['unchanged']} unchanged; {result['views_traced']} views traced, {result['foreign_keys']} foreign keys"]
    elif params.get("sql_definitions"):
        head = [f"{result['definitions']} definitions: {result['added']} entries added, {result['changed']} changed, {result['unchanged']} unchanged; "
                f"{result['columns_traced']} columns traced, {result['columns_partial']} in part"]
    else:
        head = [counts]
    return head + _import_rest(result)


def _import_rest(result: dict) -> list[str]:
    """What every import of tables and columns says after its first line: what it could not link, trace or register,
    and what is gone from its source."""
    return ([f"  not linked, its target is not registered: {u}" if " -> " in u else f"  not defined or registered, so registered by name only: {u}"
             for u in result.get("unresolved") or []]
            + [f"  SQL not traced (sqlglot could not read its columns): {t}" for t in result.get("untraced") or []]
            + [f"  template {short(t['definition'])}  {t['change']}  {t['pattern']}  in {_count(t['tenants'], 'tenant')}"
               + (f", without {', '.join(t['exclude'])}" if t["exclude"] else "") for t in result.get("templates") or []]
            + [f"  skipped: {x}" for x in result.get("skipped") or []]
            + [f"  retired (no longer there): {k}" for k in result.get("retired") or []]
            + [f"  withdrawn (another source still says it): {k}" for k in result.get("withdrawn") or []])


def _sync_text(result, params):
    return [f"{result['jobs']} jobs read, {result['added']} new, from {result['since']} to {result['until']}"
            + (" (this window only: the next sync starts where the last one ended)" if result.get("window") == "explicit" else "")
            + (f" ({result['excluded']} monitoring jobs left out)" if result["excluded"] else "")
            + ("" if result["finished"] else f"\nNot recorded as finished: Google could not reach {', '.join(result['unreachable'])}")]


def _record_text(result, params):
    return [f"{result['reference']}  {result['change']}  ({_count(result['objects'], 'object')}, {_count(result['fields'], 'field')})"] + (
        [f"fields not known: {result['schema']}"] if result["schema"] != "read" else []) + (
        [f"exported by {', '.join(result['exported_by'])}"] if result.get("exported_by") else [])


def _export_text(result, params):
    kinds = ", ".join(_count(result[k], k[:-1] if k != "glossary" else "term") for k in ("tables", "projects", "glossary", "domains", "documents") if result[k])
    return [f"{_count(result['files'], 'file')} in {result['directory']} (OKF {result['okf_version']}): {result['written']} written, {result['unchanged']} unchanged, "
            f"{len(result['removed'])} removed" + (f"; {kinds}" if kinds else "")] + [f"  removed {name}" for name in result["removed"]]


def _privacy_export_text(result, params):
    import csv
    import io
    out = io.StringIO()
    fields = ["key", "table", "column", "dtype", "pii", "scrubbing", "data_category", "retention", "owner", "table_pii", "inherited", "from_definition"]
    writer = csv.DictWriter(out, fields, lineterminator="\n")
    writer.writeheader()
    for c in result:
        writer.writerow({**c, **{f: {True: "yes", False: "no", None: ""}[c[f]] for f in ("pii", "table_pii")}, "inherited": " ".join(c["inherited"]),
                         "from_definition": " ".join(c["from_definition"])})
    return [out.getvalue().rstrip("\n")]


def _proposals_text(result, params):
    return ([f"{p['confidence']:<6} {short(p['key'])}  {p['data_category']}: {p['reason']}" for p in result["proposals"]] or ["Nothing to propose."]) + (
        [f"Written to {result['written_to']}: set accept to true on the right ones, then odcl privacy apply {result['written_to']}"]
        if result.get("written_to") else [])


def _alerts_send_text(result, params):
    out = [("Would send" if result["dry_run"] else "Sent") + f" {len(result['sent'])} message(s)" + (f"; {len(result['failed'])} failed" if result["failed"] else "")]
    for m in result["sent"]:
        out += [f"  subscription {m['subscription']} ({m['channel']}): {len(m['alerts'])} alert(s)"] + (
            ["    " + line for line in m["text"].splitlines()] if result["dry_run"] else [])
    return (out + [f"  subscription {m['subscription']} failed: {m['error']}" for m in result["failed"]]
            + [f"  subscription {m['subscription']} waits until {m['next_attempt']} after {m['attempts']} failed tries: {m['last_error']}"
               for m in result.get("deferred") or []])


def _delivery_text(delivery: dict | None) -> str:
    if not delivery or delivery["status"] == "ok":
        return ""
    when = f"next try {delivery['next_attempt']}" if delivery["next_attempt"] else "tried again next run"
    return f"\n    FAILING since {delivery['since']}, {delivery['attempts']} tries, {when}: {delivery['last_error']}"


def _subscriptions_text(result, params):
    return [f"{s['id']}  {s['scope']}{' ' + s['target'] if s['target'] else ''}  -> {s['channel']} {s['address']}  ({s['min_severity']} and above, "
            f"by {s['created_by']})" + _delivery_text(s.get("delivery")) for s in result] or ["No subscription."]


def _token_text(result, params):
    return [f"A token for {result['user']} ({result['id']}). It is shown this once; keep it secret:", "", f"  {result['token']}", "",
            "Use it as ODCL_TOKEN=... for the CLI and odcl mcp, or as Authorization: Bearer ... over HTTP."]


def _whoami_text(r, params) -> list[str]:
    if "user" in r:  # through a server: who the token signs in as
        return [_user(r["user"])] if r["user"] else ["Not signed in: set $ODCL_TOKEN to an API token to write, or to read from a server that asks for sign-in."]
    if r.get("direct"):
        return [f"{r['name']}: a direct database connection, without a token. Writes are recorded under this name."]
    return [_user(r)]


def _propose_manifest_text(result, params):
    out = [json.dumps(result["manifest"], indent=2), "", "Where each value came from:"] + [f"  {k}: {v}" for k, v in result["sources"].items()]
    out += ["", "Ready to import." if result["ready"] else "Review before importing:"] + [f"  - {r}" for r in result["review"]]
    out += [f"  missing: {', '.join(result['missing'])}"] if result["missing"] else []
    return out + ([f"\nWritten to {result['written_to']}: odcl import --vertex-manifest {result['written_to']}"] if result["written_to"] else [])


# ---- params several operations share ----------------------------------------------------------------------------
KEY_HELP = "A table or column, e.g. table:analytics.gold.accounts or column:analytics.gold.accounts.plan. A bare path works when only one entry has it."
KEY = Param("key", cli="positional", mcp="key", required=True, mcp_help=KEY_HELP)
EXCLUDE = Param("exclude", "tables the patterns match that are no tenant's copy, such as one pooled across tenants: 'features.bronze_pooled_*'",
                kind="list", nargs="+", metavar="PATTERN")
PRIVACY = (Param("pii", "whether it holds personal data", choices=("yes", "no", True, False)),
           Param("data_category", "e.g. contact, financial, health; a column without one takes its table's", metavar="CATEGORY"),
           Param("retention", "how long it is kept, e.g. 400d or 7 years; a column without one takes its table's", metavar="PERIOD"),
           Param("scrubbing", "how the personal data is scrubbed, e.g. hashed, truncated, removed", metavar="HOW"))
TENANT = Param("tenant", "read it for this tenant: what holds for every tenant and for this one", mcp="tenant",
               mcp_help="A tenant's key, e.g. acme. Reads a definition for that tenant: what holds for every tenant plus what holds for this one.")
ENTRY = (Param("description"), Param("owner"), Param("tags", kind="list", nargs="+", default=[]))
LINEAGE = (Param("derived_from", "what it is built from", kind="list", nargs="+", default=[], metavar="KEY"),)
ROLE_CHOICES = ("reader", "editor", "importer", "admin")


def _ops() -> list[Operation]:
    from . import users
    return [
        # what is there: the MCP tools come in this order
        Operation("find", "search tables, columns and projects; a definition stands for its copies",
                  lambda c, query="", kind=None, layer=None, limit=50, retired=False, tenant=None, copies=False, offset=0:
                  c.find(query, kind, layer, limit, retired=bool(retired), tenant=tenant, copies=bool(copies), offset=offset),
                  (Param("query", kind="words", cli="positional", nargs="*", metavar="WORDS", http="q", mcp="query", default="",
                         mcp_help="Words every result must contain. Empty lists everything."),
                   Param("kind", choices=("table", "column", "project", "document", "term", "domain"), mcp="kind"),
                   Param("offset", kind="int", default=0, mcp="offset", mcp_schema={"minimum": 0}),
                   Param("layer", mcp="layer", mcp_help="Only data of this layer, e.g. bronze, silver or gold."),
                   Param("limit", kind="int", default=50, mcp="limit", mcp_schema={"minimum": 1, "maximum": 200}),
                   Param("retired", "include tables and columns no longer at their source", kind="bool"),
                   Param("tenant", "also say what this tenant has of each definition, and give the traps for it", mcp="tenant",
                         mcp_help="A tenant's key, e.g. acme. Each definition then says what that tenant has of it (at_tenant), and its traps are the ones for that tenant."),
                   Param("copies", "list every registered copy of a definition as itself", kind="bool", mcp="copies",
                         mcp_help="List every registered copy as itself. Rarely needed: a definition stands for its copies.")),
                  cli="find", http="GET /v1/search", mcp="find_data", mcp_wrap="results", text=_find_text,
                  mcp_help="Search tables, columns and projects by the words in their name, description, definition, owner or tags. "
                           "Each result says its layer, its owner and how many projects use it. A result with known traps says them first, in "
                           "`traps`: ways it looks right and is not, such as a table that sounds like the one you want and holds something else. "
                           "Read them before choosing it. A table deployed once per tenant is returned once, as its definition, with how many "
                           "tenants have it (`tenants`); a copy is listed only when a project used it, and names its `definition` and `tenant`. "
                           "Use tenants_for or get_entry with `tenant` for one tenant. A word matches the start of a word or of its stem, "
                           "so `plans` finds `plan`. If no entry holds every word, a misspelt word is read as the nearest registered one "
                           "and each result says so in `corrected`; if still none holds every word, the results hold some of them and "
                           "say which in `matches_only`. A document result says where the words are in it in `match`: the section's "
                           "anchor and heading and an excerpt with the words in **bold**. Start here to find the right data."),
        Operation("show", "one entry in full", lambda c, key, tenant=None: c.get(key, tenant), (KEY, TENANT), cli="show", http="GET /v1/entries/{key}", mcp="get_entry",
                  mcp_help="One table, column or project in full: its description and definition, what it is built from, what is built from "
                           "it, which projects use it, the code that defines it, and its history. A table says what was last measured of it in "
                           "`measured`: its rows, bytes and when its data was last modified (null when nothing was measured). "
                           "For a table or column, `traps` comes first: "
                           "what documents say looks right about it and is not (a table's includes its columns'). `joins` are the joins "
                           "someone measured on it, those that do not work first. Read both before writing a query. A copy of a definition also "
                           "has what its definition says, marked `from_definition`. A definition has `tenants`: how many tenants have it, the facts "
                           "that differ by tenant rolled up (`rollups`), and where their columns differ (`schema`); pass `tenant` to read it for "
                           "one tenant, with that tenant's facts merged in and its table path in `at_tenant`."),
        Operation("lineage", "what a table or column is built from, and what is built from it", lambda c, key, direction="both": c.lineage(key, direction),
                  (KEY, Param("direction", choices=("up", "down", "both"), default="both", mcp="direction")),
                  cli="lineage", http="GET /v1/entries/{key}/lineage", mcp="trace_lineage", text=_lineage_text,
                  mcp_help="Upstream: what a table or column is built from, back to source data. Downstream: everything a change to it reaches."),
        Operation("documents", "the documents that describe a table, column or project", lambda c, key, tenant=None: c.documents(key, tenant), (KEY, TENANT),
                  cli="docs", http="GET /v1/entries/{key}/documents", mcp="documents_for", mcp_wrap="documents", text=_documents_text,
                  mcp_help="What documents (knowledge-base pages, findings, runbooks) say about a table, column or project, traps first: one "
                           "row per claim, with the page, its section, what it says, and the claim's kind in `claim` (trap: looks right and is "
                           "not; vocab: what a value or word means; stat: a measured number; coverage: how much of the data it holds; null: "
                           "untyped) and `severity`. A column also gets what pages say about its table, and a table the typed claims pages "
                           "make about its columns (the traps in get_entry's `traps` among them); `through` is the entry the page said "
                           "it of. Says when that entry was redefined after a page described it."),
        Operation("joins", "the joins someone measured on a table or through a column, those that do not work first",
                  lambda c, key, tenant=None: _module("joins").for_entry(c, key, tenant), (KEY, TENANT),
                  cli="joins list", http="GET /v1/entries/{key}/joins", mcp="joins_for", mcp_wrap="joins", text=_joins_text,
                  mcp_help="The joins someone measured between a table (or through a column) and other tables: the column pairs, whether the "
                           "join works, the share of the left side's rows that matched, the tenant and date it was measured in, and the query. "
                           "Joins known not to work come first, with why. Check this before joining tables; a foreign key (in get_entry) "
                           "is exact, these are evidence. A definition lists the joins measured for every tenant; pass `tenant` for one tenant's."),
        Operation("tenants", "a definition's tenants: coverage, what differs between them rolled up, schema differences, then a row per tenant",
                  lambda c, key, tenant=None, limit=100, offset=0: c.tenants(key, tenant, limit, offset),
                  (KEY, Param("tenant", "only this tenant's row", mcp="tenant", mcp_help="Only this tenant's row, e.g. acme."),
                   Param("offset", kind="int", default=0, mcp="offset", mcp_schema={"minimum": 0}),
                   Param("limit", "how many tenants to list", kind="int", default=100, mcp="limit", mcp_schema={"minimum": 1, "maximum": 5000})),
                  cli="tenants", http="GET /v1/entries/{key}/tenants", mcp="tenants_for", text=_tenants_text,
                  mcp_help="The tenants of a definition: a table deployed once per tenant. `tenants` is how many have it and `coverage` what their "
                           "data spans. `rollups` are the facts that differ by tenant, one row each: a measured number as its range and median, "
                           "the same trap once with the tenants it holds for, joins with the range of their match rate. `schema.differences` "
                           "says which tenants lack a column of the definition or have an extra one: check it before a query that spans "
                           "tenants. `rows` lists tenants, those with something to say first, each with its table `path`, row count, dates, and "
                           "the claims and joins that are of it. Pass `tenant` for one."),
        Operation("used_by", "which projects depend on a table or column", lambda c, key: c.used_by(key), (KEY,),
                  cli="used-by", http="GET /v1/entries/{key}/used-by", mcp="used_by", text=_used_by_text,
                  mcp_help="Which projects depend on a table or column: directly, through its table or columns, or through data built from it. "
                           "Use this before changing or dropping data."),
        Operation("diff", "what changed in a table (with its columns) or a column, each change labelled by how much it matters",
                  lambda c, key, since=None, until=None: c.diff(key, since, until),
                  (KEY, Param("since", "a revision (rev_...), a time, or a span back from now such as 7d (default: its previous revision)", mcp="since",
                              mcp_help="A revision (rev_…), a time (ISO 8601) or a span back from now such as 7d."),
                   Param("until", "as --since (default: now)", mcp="until", mcp_help="As since; default now.")),
                  cli="diff", http="GET /v1/entries/{key}/diff", mcp="what_changed", text=_diff_text,
                  mcp_help="What changed in a table or column between two points: each change (a type, a definition, a column added, removed "
                           "or retired, a description) labelled cosmetic, additive, semantic or breaking. With no points, its latest change. A "
                           "project's use pins a revision: pass it as `since` to see what changed after the project used it."),
        Operation("uses", "what a project used", lambda c, name, upstream=False, revision=None: c.uses(name, bool(upstream), revision),
                  (Param("name", cli="positional", metavar="PROJECT", required=True, mcp="project", mcp_help="A project name or key, e.g. project:churn"),
                   Param("upstream", "also everything that data is built from", kind="bool", mcp="upstream",
                         mcp_help="Also list everything that data is built from."),
                   Param("revision", "what this older revision of the project had pinned", metavar="REV")),
                  cli="uses", http="GET /v1/projects/{name}/uses", mcp="project_uses", text=_uses_text,
                  mcp_help="What data a project used, and whether any of it changed after the project used it."),
        Operation("graph", "lineage around a table or column as every node and edge", lambda c, key, direction="both", depth=None, projects=False, level="column":
                  c.graph(key, direction, depth, bool(projects), level),
                  (KEY, Param("direction", choices=("up", "down", "both"), default="both"), Param("depth", kind="int"),
                   Param("projects", "also the projects that use what is drawn", kind="bool"), Param("level", choices=("column", "table"), default="column")),
                  cli="graph", http="GET /v1/entries/{key}/graph"),
        Operation("quality", "the newest result of each data-quality test on a table (and its columns) or a column",
                  lambda c, key, at=None: _module("quality").for_entry(c, key, at),
                  (KEY, Param("at", "as of a time, or a span back from now such as 7d (default: now)")),
                  cli="quality", http="GET /v1/entries/{key}/quality", text=_quality_text),
        Operation("measurements", "what was measured of a table: its rows, size and when its data last changed, newest first",
                  lambda c, key, limit=30: _module("measurements").for_entry(c, key, limit), (KEY, Param("limit", "how many readings to list (default 30)", kind="int")),
                  cli="measurements", http="GET /v1/entries/{key}/measurements", text=_measurements_text),
        Operation("overview", "how much is registered, and what changed after a project used it", lambda c: c.overview(), cli="overview", http="GET /v1/overview"),
        Operation("impact", "what each project is exposed to through the data it uses: changed, gone or failing a test",
                  lambda c, project=None: _module("impact").impact(c, project), (Param("project", "only this project"),),
                  cli="impact", http="GET /v1/impact",
                  text=lambda r, p: [f"{short(i['project'])} uses {short(i['key'])}: {i['kind']}" + (f" ({i['severity']})" if i["severity"] and i["kind"] == "changed" else "")
                                     + "".join(f"\n    {short(c['key'])}: {c['change']} [{c['severity']}]" for c in i["changes"][:5])
                                     + "".join(f"\n    {short(t['entry'])}: {t['test']} {t['status']}" for t in i.get("failing", [])) for i in r]
                  or ["Every project uses data as it is defined now, still at its source and passing its tests."]),
        Operation("tables", "every table, with its columns and users counted; a definition stands for its copies",
                  lambda c, layer=None, system=None, retired=False, sort="key", copies=False, limit=None, offset=0:
                  c.tables(layer, system, retired=bool(retired), sort=sort, copies=bool(copies), limit=limit, offset=offset),
                  (Param("layer"), Param("system"), Param("retired", kind="bool"), Param("sort", choices=("key", "reads"), default="key"),
                   Param("limit", kind="int"), Param("offset", kind="int", default=0),
                   Param("copies", "list every registered copy of a definition as itself", kind="bool")),
                  cli="tables", http="GET /v1/tables",
                  text=lambda r, p: [f"{t['key']}" + (f"  [{t['layer']}]" if t.get("layer") else "") + f"  {_count(t['columns'], 'column')}"
                                     + (f", used by {t['used_by']}" if t.get("used_by") else "") + (f", {t['reads']} reads" if t.get("reads") else "") + _stands(t)
                                     + ("  (retired)" if t.get("retired") else "") for t in r] or ["No table is registered."]),
        Operation("table_page", "one page of the tables, with how many there are and the layers and systems to choose from",
                  lambda c, layer=None, system=None, retired=False, sort="key", copies=False, limit=100, offset=0:
                  c.table_page(layer, system, bool(retired), sort, bool(copies), limit, offset),
                  (Param("layer"), Param("system"), Param("retired", kind="bool"), Param("sort", choices=("key", "reads"), default="key"),
                   Param("copies", kind="bool"), Param("limit", kind="int", default=100), Param("offset", kind="int", default=0)),
                  http="GET /v1/tables/page"),
        Operation("projects", "every project, and what changed after it used it", lambda c: c.projects(), cli="projects", http="GET /v1/projects",
                  text=lambda r, p: [f"{x['key']}  uses {x['uses']}" + (f", {x['changed_since_used']} changed since" if x["changed_since_used"] else "")
                                     + (f", {_count(x['model_versions'], 'model version')} (latest {x['latest_version']})" if x["model_versions"] else "")
                                     for x in r] or ["No project is registered."]),
        Operation("models", "model versions", lambda c, project=None: c.models(project), (Param("project"),), cli="models", http="GET /v1/models",
                  text=lambda r, p: [f"{m['model']} {m['version']}  trained on {m['dataset_version']}  ({m['recorded_at']})" for m in r]
                  or ["No model version is recorded."]),
        Operation("runs", "recorded runs", lambda c, system=None, limit=100, offset=0: c.runs(system, limit, offset),
                  (Param("system"), Param("limit", kind="int", default=100), Param("offset", kind="int", default=0)),
                  cli="runs", http="GET /v1/runs"),
        Operation("history", "the query jobs that read or wrote a table", _history,
                  (Param("table", "a table key or its BigQuery path", cli="positional", metavar="KEY", required=True),
                   Param("since", "how far back to look, like 7d or 12h (default: 7d)", default="7d", metavar="SPAN"),
                   Param("patterns", "also group the jobs by query shape", kind="bool"), Param("limit", kind="int", default=100)),
                  cli="history table", http="GET /v1/query-history", text=_history_text),
        Operation("popular", "the tables most read by query jobs, from the synced job history", _popular,
                  (Param("since", "a span back from now (default: 30d)", default="30d"), Param("limit", kind="int", default=50)),
                  cli="popular", http="GET /v1/popular",
                  text=lambda r, p: [f"{t['table']}  {t['reads']} reads, {t['shapes']} query shapes, last {t['last_read']}" + ("" if t["key"] else "  (not registered)")
                                     for t in r["tables"]] or [f"No job read a table in the last {r['since']}. Run odcl sync bigquery-jobs first."]),
        Operation("glossary", "every glossary term, with its domain and how many tables and columns mean it", lambda c, domain=None: c.glossary(domain),
                  (Param("domain"),), cli="glossary", http="GET /v1/glossary",
                  text=lambda r, p: [f"{t['title']}" + (f"  [{short(t['domain'])}]" if t["domain"] else "") + f"  meant by {t['meant_by']}"
                                     + (f"  ({t['status']})" if t["status"] else "") + f"\n    {t['definition']}"
                                     + (f"\n    also: {', '.join(t['synonyms'])}" if t["synonyms"] else "") for t in r] or ["No glossary term yet."]),
        Operation("explain_dataset", "a dataset version: its build, job, definition and each field's inputs",
                  lambda c, reference: _module("builds").explain_dataset(c, reference),
                  (Param("reference", "project.dataset.snapshot, or project.dataset.snapshot@time", cli="positional", required=True),),
                  cli="explain dataset", http="GET /v1/datasets/{reference}/trace", text=_explain_dataset_text),
        Operation("explain_model", "a model version: its training task, artifact, data and each input's lineage", lambda c, name, version: c.explain_model(name, version),
                  (Param("name", cli="positional", required=True), Param("version", required=True)),
                  cli="explain model", http="GET /v1/models/{name}/versions/{version}/trace", text=_explain_model_text),
        Operation("privacy", "every column with its privacy fields, as CSV (or --json)", lambda c, pii_only=False, table=None: c.privacy(bool(pii_only), table),
                  (Param("pii_only", "only columns marked as personal data", kind="bool"), Param("table", "only this table's columns")),
                  cli="privacy export", http="GET /v1/privacy", text=_privacy_export_text),
        Operation("privacy_proposals", "columns that look like personal data, with a data category and why, for review; writes nothing", _proposals,
                  (Param("table", "only this table's columns"), Param("all", "also columns that already say whether they are personal data", kind="bool"),
                   Param("min_confidence", choices=("low", "medium", "high"), default="low"),
                   Param("write", "write the proposals as JSON Lines to review: set accept to true on the ones that are right", metavar="FILE", http=None)),
                  cli="privacy propose", http="GET /v1/privacy/proposals", text=_proposals_text),

        # annotations people make
        Operation("add_project", "register a project by hand", _put("project"),
                  (Param("name", cli="positional", required=True, mcp="name"), Param("description", required=True, mcp="description"),
                   Param("owner", mcp="owner"), Param("repository", mcp="repository"), Param("status", mcp="status"), ENTRY[2]),
                  role="editor", cli="add project", http="POST /v1/projects", mcp="register_project", text=_revision,
                  mcp_help="Register a project: anything that uses data, such as an analysis or a model."),
        Operation("use", "record that a project used tables or columns", lambda c, name, keys, purpose=None: c.use(name, keys, purpose),
                  (Param("name", cli="positional", metavar="PROJECT", required=True, mcp="project", mcp_help="A project name or key, e.g. project:churn"),
                   Param("keys", kind="list", cli="positional", nargs="+", metavar="KEY", required=True, mcp="keys",
                         mcp_help="Tables or columns the project used."),
                   Param("purpose", "what the project used them for", cli="--for", mcp="purpose", mcp_help="What the project used them for.")),
                  role="editor", cli="use", http="POST /v1/projects/{name}/uses", mcp="record_use", text=_revision,
                  mcp_help="Record that a project used these tables or columns, at their current revision."),
        Operation("add_table", "register a table by hand", _put("table"),
                  (Param("path", "database.schema.name", cli="positional", required=True), Param("system"), Param("layer"), Param("type"),
                   *ENTRY, *LINEAGE, *PRIVACY), role="editor", cli="add table", text=_revision),
        Operation("add_column", "register a column by hand", _put("column"),
                  (Param("table", cli="positional", required=True), Param("name", cli="positional", required=True), Param("dtype"),
                   Param("definition", "how it is computed"),
                   Param("references", "the column(s) its values are drawn from: a foreign key", kind="list", nargs="+", default=[], metavar="COLUMN"),
                   *ENTRY, *LINEAGE, *PRIVACY), role="editor", cli="add column", text=_revision),
        Operation("privacy_set", "say these for tables or columns, keeping what else they say",
                  lambda c, keys, pii=None, data_category=None, retention=None, scrubbing=None:
                  {"changed": c.set_privacy(keys, pii=pii, data_category=data_category, retention=retention, scrubbing=scrubbing)},
                  (Param("keys", kind="list", cli="positional", nargs="+", metavar="KEY", required=True), *PRIVACY),
                  role="editor", cli="privacy set", http="POST /v1/privacy",
                  text=lambda r, p: [f"{e['key']}  {e['change']}  ({e['revision']})" for e in r["changed"]]),
        Operation("privacy_apply", "record the accepted proposals in a reviewed file (all or none)", lambda c, file: _module("pii").apply_review(c, file),
                  (Param("file", cli="positional", required=True),), role="editor", cli="privacy apply",
                  text=lambda r, p: [f"{len(r['accepted'])} recorded, {r['skipped']} left as they were"] + [f"  {short(k)}" for k in r["accepted"]]),
        Operation("created_by", "say what created a table or file: a script, a notebook, a query run by hand", _created_by,
                  (Param("key", "the table, view or file entry", cli="positional", metavar="TABLE", required=True),
                   Param("what", "a local file (its repository, commit and link are read from git), a link, or a path in --repo-url",
                         cli="positional", nargs="?", http=None),
                   Param("kind", "default: from the file's extension", choices=("script", "notebook", "query", "job", "manual", "other"), http=None),
                   Param("command_line", "how it was run, e.g. python make_features.py --month 2026-10", cli="--command", metavar="CMD", http=None),
                   Param("note", "anything else worth knowing", http=None), Param("repo_url", "the repository, when the file is not in a local checkout", http=None),
                   Param("commit", "the commit, when git cannot say", http=None), Param("clear", "forget what created it", kind="bool", http=None),
                   Param("created_by", kind="any", cli=None)),
                  role="editor", cli="created-by", http="POST /v1/entries/{key}/created-by", remote=_created_by_remote,
                  text=lambda r, p: _revision(r) + [f"  created by {_created(r.get('created_by'))}" if r.get("created_by") else "  nothing recorded"]),
        Operation("references", "say which columns a column's values are drawn from: a foreign key", lambda c, key, columns=None: c.set_references(key, columns or []),
                  (Param("key", cli="positional", metavar="COLUMN", required=True),
                   Param("columns", "the referenced column(s); none clears them", kind="list", cli="positional", nargs="*", metavar="COLUMN")),
                  role="editor", cli="references", http="POST /v1/entries/{key}/references",
                  text=lambda r, p: _revision(r) + [f"  references {link['to']}" for link in r["links"] if link["relation"] == "references"]),
        Operation("join_record", "record a join someone measured, or one that does not work",
                  lambda c, on, fails=False, match_rate=None, tenant=None, query=None, measured=None, says=None:
                  _module("joins").record(c, on, works=not fails, match_rate=match_rate, tenant=tenant, query=query, measured=measured, says=says),
                  (Param("on", "the column pairs, each written left=right, e.g. sales.orders.customer_id=crm.customers.id", kind="list", cli="positional",
                         nargs="+", metavar="LEFT=RIGHT", required=True, mcp="on", mcp_help="Column pairs, each \"left = right\" with full column names."),
                   Param("fails", "the join does not work", kind="bool", mcp="fails", mcp_help="True for a join that does not work."),
                   Param("match_rate", "the share of the left side's rows that found a match: 0 to 1, or a percentage", cli="--rate", metavar="RATE", mcp="match_rate",
                         mcp_help="Share of the left side's rows that found a match, 0 to 1 as a string, or a percentage like 97%."),
                   Param("tenant", "where it was measured, when tables are kept per tenant", mcp="tenant", mcp_help="Where it was measured."),
                   Param("query", "the SQL that measured it", mcp="query", mcp_help="The SQL that measured it."),
                   Param("measured", "the date it was measured (default: today)", metavar="DATE", mcp="measured", mcp_help="ISO date; default today."),
                   Param("says", "one line: why it fails, or what to join on instead", mcp="says", mcp_help="One line: why it fails, or what to know.")),
                  role="editor", cli="joins record", http="POST /v1/joins", mcp="record_join", text=lambda r, p: [_join_line(r)],
                  mcp_help="Record a join you measured between two tables, or one you found does not work, so the next query does not repeat "
                           "the mistake: the column pairs, the match rate, where and when, and the query that measured it."),
        Operation("join_retract", "take back a join recorded by hand", lambda c, join: _module("joins").retract(c, join),
                  (Param("join", "its number, as `odcl joins list` shows it", kind="int", cli="positional", metavar="JOIN", required=True),),
                  role="editor", cli="joins retract", http="POST /v1/joins/{join}/retract", text=lambda r, p: [f"join {r['join']} retracted"]),
        Operation("instances", "say which tables are copies of a definition table, by patterns over their paths",
                  lambda c, key, patterns=None, exclude=None: c.set_instances(key, patterns or [], exclude),
                  (Param("key", "the definition table, e.g. core.sales.daily_totals", cli="positional", metavar="DEFINITION", required=True),
                   Param("patterns", "globs over table paths, e.g. 't-*.sales.daily_totals', or with the tenant's part named, 't-{tenant}.sales.daily_totals', "
                                     "so each copy knows its tenant; none clears them", kind="list", cli="positional", nargs="*", metavar="PATTERN"),
                   EXCLUDE),
                  role="editor", cli="instances", http="POST /v1/entries/{key}/instances",
                  text=lambda r, p: _revision(r) + ([f"  copy: {link['to']}" + (f"  (tenant {link['tenant']})" if link.get("tenant") else "")
                                                     for link in r["links"] if link["relation"] == "instance_of"] or ["  no table matches yet"])),
        Operation("define", "register a template definition: tables a pipeline builds once per tenant, with no table that is the definition",
                  lambda c, name, patterns=None, exclude=None: _module("templates").define(c, name, patterns, exclude),
                  (Param("name", "the definition's path, e.g. features.bronze_pay_lines; no table of this name needs to exist", cli="positional", metavar="DEFINITION",
                         required=True),
                   Param("patterns", "where its copies are, with the tenant's part named: 'features.bronze_{tenant}_pay_lines'; none keeps the template's "
                                     "patterns and reads its columns and lineage from its copies again", kind="list", cli="positional", nargs="*", metavar="PATTERN"),
                   EXCLUDE),
                  role="editor", cli="define", http="POST /v1/templates/{name}", text=_define_text),
        Operation("tenant_alias", "say a tenant's key, and the other names it goes by in table paths and pages",
                  lambda c, tenant, aliases=None: _module("tenants").alias(c, tenant, aliases or []),
                  (Param("tenant", "the tenant's key, e.g. acme", cli="positional", metavar="TENANT", required=True),
                   Param("aliases", "its other names, e.g. acme-prod-4821; none makes the key known", kind="list", cli="positional", nargs="*", metavar="NAME")),
                  role="editor", cli="tenants alias", http="POST /v1/tenants/{tenant}/aliases",
                  text=lambda r, p: [r["tenant"] + (f"  also {', '.join(r['aliases'])}" if r["aliases"] else "  (no other names)")]),
        Operation("tenant_unalias", "take back names of tenants; a tenant's key takes all its names with it",
                  lambda c, aliases: _module("tenants").unalias(c, aliases),
                  (Param("aliases", kind="list", cli="positional", nargs="+", metavar="NAME", required=True),),
                  role="editor", cli="tenants unalias", http="POST /v1/tenants/unalias", text=lambda r, p: [f"removed {', '.join(r['removed'])}"]),
        Operation("tenant_aliases", "the tenants known by key, their other names, and the names in table paths that are no known tenant",
                  lambda c: _module("tenants").listed(c), (), cli="tenants aliases", http="GET /v1/tenants", text=_aliases_text),
        Operation("record_tenant_aliases", "keep tenants' keys and other names from a listing (importer)",
                  lambda c, rows, replace=False: _module("tenants").record_aliases(c, rows, bool(replace)),
                  (Param("rows", kind="any", required=True), Param("replace", kind="bool")), role="importer", http="POST /v1/tenant-aliases"),
        Operation("rely", "record that a model version relied on documents, such as a finding, at the revision it was trained on",
                  lambda c, name, version, documents, why=None: c.rely(name, version, documents, why),
                  (Param("name", cli="positional", metavar="MODEL", required=True), Param("version", required=True),
                   Param("documents", kind="list", cli="positional", nargs="+", metavar="DOCUMENT", required=True), Param("why", "what the model took from them")),
                  role="editor", cli="rely", http="POST /v1/models/{name}/versions/{version}/relied-on",
                  text=lambda r, p: [f"{r['model']} {r['version']} relied on:"] + _relied(r["relied_on"])),
        Operation("add_term", "add or change a glossary term: a business word and what it means", _put("term", merge=True),
                  (Param("name", cli="positional", required=True), Param("description", cli="--definition", required=True),
                   Param("synonyms", "another word for it; repeat for more", kind="list", cli="--synonym", append=True),
                   Param("domain"), Param("owner"), Param("status", "draft, approved, or your own word")),
                  role="editor", cli="term add", http="POST /v1/terms", text=_revision),
        Operation("add_domain", "add or change a domain: a part of the business that owns data, projects and terms", _put("domain", merge=True),
                  (Param("name", cli="positional", required=True), Param("description", required=True), Param("owner")),
                  role="editor", cli="domain add", http="POST /v1/domains", text=_revision),
        Operation("means", "say which glossary terms a table or column means (no terms clears them)", lambda c, key, terms=None: c.set_terms(key, terms or []),
                  (Param("key", cli="positional", required=True), Param("terms", kind="list", cli="positional", nargs="*")),
                  role="editor", cli="means", http="POST /v1/entries/{key}/terms", text=_revision),
        Operation("in_domain", "put a table, project or term in a domain (no domain takes it out)", lambda c, key, domain=None: c.set_domain(key, domain),
                  (Param("key", cli="positional", required=True), Param("domain", cli="positional", nargs="?")),
                  role="editor", cli="in-domain", http="POST /v1/entries/{key}/domain", text=_revision),

        Operation("flag", "flag what you needed from the catalog and did not find, or found wrong, for a curator to answer",
                  lambda c, task, problem, detail, key=None, page=None, suggestion=None, evidence=None, agent=None:
                  _module("flags").flag(c, task, problem, detail, key=key, page=page, suggestion=suggestion, evidence=evidence, agent=agent),
                  (Param("task", "what you were trying to do", required=True, mcp="task", mcp_help="What you were trying to do."),
                   Param("problem", "what kind of gap", choices=("missing", "wrong"), required=True, mcp="problem",
                         mcp_help="missing: it was not there; wrong: what was there was wrong."),
                   Param("detail", "what was missing, or what was wrong and how it showed", required=True, mcp="detail",
                         mcp_help="What was missing, or what was wrong and how you could tell."),
                   Param("key", "the entry it was about, if you know one", mcp="key", mcp_help="The entry it was about, if you know one: a key or a path."),
                   Param("page", "a knowledge-base page it is in, by path or address, when the page has no key", mcp="page",
                         mcp_help="A knowledge-base page the gap is in, by path or address, when the page has no key."),
                   Param("suggestion", "what you think the fix is", cli="--suggest", mcp="suggestion", mcp_help="What you think the fix is."),
                   Param("evidence", "a query, a job, a link or a number that shows it; give it again for more, at most 10", kind="list", append=True,
                         mcp="evidence", mcp_help="Up to 10 short items that show it: a query, a job id, a link, a number you measured."),
                   Param("agent", "the agent or workflow flagging", mcp="agent", mcp_help="Your agent's or workflow's name.")),
                  role="editor", cli="flag", http="POST /v1/flags", mcp="flag_gap", text=_flag_text,
                  mcp_help="Flag what you needed and did not find in the catalog, or found wrong, so a curator can propose a page for a person "
                           "to approve. Do not work around a gap silently: flag it, then say in your answer that you did."),
        Operation("flags", "flags, newest first: all, or those of one status or about one entry",
                  lambda c, status=None, key=None, limit=100: _module("flags").flags(c, status, key, limit),
                  (Param("status", choices=("open", "proposed", "resolved", "rejected")), Param("key", "only those about this entry"),
                   Param("limit", kind="int", default=100)),
                  cli="flags", http="GET /v1/flags", text=_flags_text),
        Operation("flags_summary", "how the flags are doing: by status and week, the keys flagged most, repeats, pages approved",
                  lambda c: _module("flags").summary(c), cli="flags summary", http="GET /v1/flags/summary", text=_flags_summary_text),
        Operation("flag_reject", "say a flag is not a gap, and why", lambda c, flag, why: _module("flags").reject(c, flag, why),
                  (Param("flag", "its number, as `odcl flags` shows it", kind="int", cli="positional", metavar="FLAG", required=True),
                   Param("why", "why it is not a gap", required=True)),
                  role="editor", cli="flag reject", http="POST /v1/flags/{flag}/reject", text=lambda r, p: [_flag_line(r)]),
        Operation("flag_reopen", "open a flag again: its proposal was closed, or it was rejected by mistake",
                  lambda c, flag: _module("flags").reopen(c, flag),
                  (Param("flag", "its number", kind="int", cli="positional", metavar="FLAG", required=True),),
                  role="editor", cli="flag reopen", http="POST /v1/flags/{flag}/reopen", text=lambda r, p: [_flag_line(r)]),

        Operation("curate", "propose knowledge-base pages that answer open flags, on a new branch of the knowledge base, for a person to review",
                  lambda c, kb, folder="proposed", dry_run=False, since=None, limit=10, site_url=None:
                  _module("curate").curate(c, kb, folder=folder, dry_run=bool(dry_run), since=since, limit=limit, site_url=site_url),
                  (Param("kb", "the knowledge base's git checkout", required=True, metavar="PATH", http=None),
                   Param("folder", "the folder in it new pages go in", default="proposed", http=None),
                   Param("dry_run", "say what it would write, or the prompts it would send without $ODCL_CURATOR_COMMAND; write and record nothing",
                         kind="bool", http=None),
                   Param("since", "only flags raised within this span, like 7d", http=None),
                   Param("limit", "at most this many pages in one run", kind="int", default=10, http=None),
                   Param("site_url", "the knowledge base's published address, to find pages flags name by address", metavar="URL", http=None)),
                  role="editor", cli="curate", text=_curate_text),

        # alerts
        Operation("alerts_subscribe", "send alerts about a project, an owner's projects or every project (editor)", _subscribe,
                  (Param("project", group="scope!"), Param("owner", "every project whose owner is this", group="scope!"),
                   Param("all", "every project", kind="bool", group="scope!"),
                   Param("webhook", "POST each message as JSON to this https:// address", metavar="URL", group="to!", http=None),
                   Param("slack", "a Slack incoming webhook", metavar="URL", group="to!", http=None),
                   Param("email", "through the SMTP server in $ODCL_SMTP_HOST", metavar="ADDRESS", group="to!", http=None),
                   Param("channel", cli=None), Param("address", cli=None),
                   Param("min_severity", choices=("cosmetic", "additive", "semantic", "breaking"), default="semantic")),
                  role="editor", cli="alerts subscribe", http="POST /v1/alerts/subscriptions", remote=_subscribe_remote,
                  text=lambda r, p: [f"subscription {r['id']}: {r['scope']}{' ' + r['target'] if r['target'] else ''} -> {r['channel']} {r['address']}"]),
        Operation("alerts_list", "subscriptions: your own, or every one for an admin", lambda c: _module("alerts").subscriptions(c),
                  cli="alerts list", http="GET /v1/alerts/subscriptions", text=_subscriptions_text),
        Operation("alerts_remove", "remove a subscription (editor)", lambda c, id: _module("alerts").unsubscribe(c, id),  # noqa: A006
                  (Param("id", kind="int", cli="positional", required=True),), role="editor", cli="alerts remove",
                  http="POST /v1/alerts/subscriptions/{id}/remove", text=lambda r, p: [f"removed subscription {r['removed']['id']}"]),
        Operation("alerts_send", "send what is new since the last run; run it after imports (importer)",
                  lambda c, dry_run=False: _module("alerts").send(c, dry_run=bool(dry_run)), (Param("dry_run", "say what would be sent, and send nothing", kind="bool"),),
                  role="importer", cli="alerts send", http="POST /v1/alerts/send", text=_alerts_send_text),

        # users and tokens
        Operation("me", "the signed-in user, or null", lambda c: {"user": c.user}, role="anyone", http="GET /v1/me"),
        Operation("operations", "every operation the HTTP API offers, and what each takes", lambda c: describe(), http="GET /v1/operations"),
        Operation("whoami", "who this connection writes as", users.whoami, cli="users whoami", remote=lambda p: ("me", {}),
                  text=_whoami_text),
        Operation("users_list", "every user (admin)", users.listing, role="admin", cli="users list", http="GET /v1/users",
                  text=lambda r, p: [_user(u) for u in r] or ["No users yet. Make the first admin: odcl users add NAME --role admin"]),
        Operation("users_add", "make a user: a person, or a service user for importers (admin)", users.add,
                  (Param("name", cli="positional", required=True), Param("role", choices=ROLE_CHOICES, required=True), Param("display_name"),
                   Param("email", "a person who later signs in through single sign-on with this verified email becomes this user")),
                  role="admin", cli="users add", http="POST /v1/users", text=lambda r, p: [_user(r)]),
        Operation("users_set", "change a user's role, or disable or enable them (admin)", _set_user,
                  (Param("name", cli="positional", required=True), Param("role", choices=ROLE_CHOICES), Param("disabled", kind="bool", cli=None),
                   Param("disable", "their tokens and sessions stop working", kind="bool", group="on", http=None),
                   Param("enable", kind="bool", group="on", http=None)),
                  role="admin", cli="users set", http="POST /v1/users/{name}", text=lambda r, p: [_user(r)],
                  remote=lambda p: ("users_set", {"name": p["name"], "role": p.get("role"),
                                                  "disabled": True if p.get("disable") else False if p.get("enable") else None})),
        Operation("token", "make an API token, shown once: your own, or (admin) a user's", users.make_token,
                  (Param("name", cli="positional", nargs="?", http=None), Param("label", "what it is for, e.g. ci or laptop")),
                  cli="users token", http="POST /v1/me/tokens", text=_token_text,
                  remote=lambda p: ("token_for", p) if p.get("name") else ("token", p)),  # another user's token: an admin's route
        Operation("token_for", "make an API token for a user (admin)", users.make_token, (Param("name", cli=None), Param("label")),
                  role="admin", http="POST /v1/users/{name}/tokens", text=_token_text),
        Operation("tokens", "the current tokens of a user (yours, or admin: anyone's)", users.tokens, (Param("name", cli="positional", nargs="?", http=None),),
                  cli="users tokens", http="GET /v1/me/tokens",
                  text=lambda r, p: [f"{t['id']}  {t['label'] or ''}  made {t['created_at']}" + (f"  last used {t['last_used_at']}" if t["last_used_at"] else "") for t in r]),
        Operation("revoke", "stop a token working", lambda c, id: _module("users").revoke(c, id),  # noqa: A006
                  (Param("id", "its id, tok_...", cli="positional", required=True),),
                  cli="users revoke", http="POST /v1/me/tokens/{id}/revoke", text=lambda r, p: [f"{r['id']} ({r['user']}) no longer works."]),

        # reading from elsewhere: the command line only, as they call Google or read local files
        Operation("import", "read tables and columns from a dbt project, BigQuery, PostgreSQL, Dataform and more", _import,
                  (Param("dbt", "a dbt target folder or its manifest.json", metavar="PATH"),
                   Param("select", "with --dbt: only these models and what they are built from", kind="list", nargs="+", metavar="MODEL"),
                   Param("bigquery", "BigQuery tables to read, as project.dataset.table", kind="list", nargs="+", metavar="TABLE"),
                   Param("dataform", "a Dataform workflow invocation, as projects/P/locations/L/repositories/R/workflowInvocations/I", metavar="INVOCATION"),
                   Param("vertex_manifest", "a training manifest, as a local file or gs:// object, written by a Vertex AI training task", metavar="PATH"),
                   Param("docs", "Markdown pages, or folders of them, whose frontmatter has an odcl block", kind="list", nargs="+", metavar="PATH"),
                   Param("repo_url", "with --docs: the repository's web address, when git cannot say", metavar="URL"),
                   Param("commit", "with --docs: the commit the pages were read at, when git cannot say", metavar="SHA"),
                   Param("dry_run", "with --docs: say what an import would add, change and retire, and what would not resolve, and write nothing; "
                                    "fails when something does not resolve", kind="bool"),
                   Param("install_hook", "with --docs: write a git hook that imports the folders after each pull, instead of importing now", kind="bool"),
                   Param("branch", "with --install-hook: the branch the hook imports on (default: the repository's default branch)"),
                   Param("openlineage", "OpenLineage events: one JSON event, a JSON list of them, or JSON Lines", metavar="FILE"),
                   Param("postgres", "a PostgreSQL database to read tables, views, view lineage and foreign keys from, e.g. postgresql://reader@host/dbname "
                                     "(the URL is not kept)", metavar="URL"),
                   Param("schema", "with --postgres: only these schemas (default: all but the system's)", kind="list", nargs="+", metavar="SCHEMA"),
                   Param("database_name", "with --postgres: the name to key its tables by (default: the database's own)", metavar="NAME"),
                   Param("sql_definitions", "JSON Lines of tables and the SELECT that builds each: target, select, dependencies, description, columns, "
                                            "type, file (or declaration: true)", metavar="FILE"),
                   Param("system", "with --sql-definitions: the system the tables live in (default: the dialect)"),
                   Param("quality", "data-quality results as JSON Lines: entry, test, status, failures, observed_at, run, kind, message", metavar="FILE"),
                   Param("dbt_tests", "dbt test results: a target folder with run_results.json and manifest.json", metavar="PATH"),
                   Param("measurements", "readings of tables as JSON: table, rows, bytes, modified, partitions, expires, observed_at; or tables as "
                                         "`sounding export` prints them", metavar="FILE"),
                   Param("source", "with --quality or --measurements: where they come from, such as great_expectations or sounding "
                                   "(default: quality, measurements)"),
                   Param("coverage", "which tenants have a definition's table, as a JSON list or JSON Lines, one copy each: table, rows, first, last, "
                                     "columns (and tenant or definition, when the definition's pattern does not say)", metavar="FILE"),
                   Param("definition", "with --coverage: the definition table every row is a copy of", metavar="TABLE"),
                   Param("replace", "with --coverage: the listing is complete, so remove the tenants it leaves out of the definitions it names; "
                                    "with --tenant-aliases: remove the tenants and names it leaves out", kind="bool"),
                   Param("tenant_aliases", "tenants' keys and other names, as a JSON list or JSON Lines: tenant, aliases", metavar="FILE"),
                   Param("templates", "with --dbt or --dataform: register a template definition for tables built once per known tenant from one file or query",
                         kind="bool"),
                   Param("dialect", "with --sql-definitions: the SQL dialect, as sqlglot names it (default: bigquery)", default="bigquery"),
                   Param("project", "with --bigquery: the project the API calls are made from (default: your credentials' project)")),
                  role="importer", cli="import", text=_import_text, here=_import_here,
                  failed=lambda r, p: bool(p.get("dry_run") and r["unresolved"])),
        Operation("export_okf", "write the catalog as an Open Knowledge Format bundle: a folder of Markdown files that diffs in git",
                  lambda c, directory, copies=False: _module("okf").export(c, directory, bool(copies)),
                  (Param("directory", "the folder to write; files an earlier export wrote for entries now gone are removed", cli="positional", metavar="DIR",
                         required=True),
                   Param("copies", "also a file for every registered copy of a definition", kind="bool")),
                  cli="export okf", text=_export_text),
        Operation("record_measurements", "keep readings of tables: rows, bytes and when each was last modified (importer)",
                  lambda c, source, rows: _module("measurements").record(c, rows, source),
                  (Param("source", required=True), Param("rows", kind="any", required=True)), role="importer", http="POST /v1/measurements"),
        Operation("record_quality", "keep data-quality results (importer)", lambda c, source, results: _module("quality").record(c, results, source),
                  (Param("source", required=True), Param("results", kind="any", required=True)), role="importer", http="POST /v1/quality"),
        Operation("record_coverage", "keep which tenants have a definition's table, from a listing (importer)",
                  lambda c, rows, definition=None, replace=False: _module("tenants").record_coverage(c, rows, definition, bool(replace)),
                  (Param("rows", kind="any", required=True), Param("definition"), Param("replace", kind="bool")), role="importer", http="POST /v1/coverage"),
        Operation("sync", "the query jobs a BigQuery project ran since the last sync", _sync,
                  (Param("project", "the project the jobs ran in, which may differ from where the tables live", required=True),
                   Param("backfill", "how far back the first sync reads (default: 7d)", default="7d", metavar="SPAN"),
                   Param("since", "read exactly the jobs created from this time (ISO 8601, or a span back from now like 12h); the regular sync still "
                                  "starts where it last ended", metavar="TIME"),
                   Param("until", "read the jobs created up to this time (default: now)", metavar="TIME"),
                   Param("pipeline_run", "read the jobs created while this Vertex AI pipeline job ran", metavar="JOB"),
                   Param("task", "with --pipeline-run: only while this task of it ran"),
                   Param("sql", "templates keeps each query's shape without its literals; none does not read SQL at all", choices=("templates", "none"),
                         default="templates")),
                  role="importer", cli="sync bigquery-jobs", text=_sync_text),
        Operation("handoff", "record that a successful build handed on a snapshot of its output", _handoff,
                  (Param("invocation", "the Dataform workflow invocation that built the table", required=True),
                   Param("target", "the table the build wrote, as project.dataset.table", required=True),
                   Param("snapshot", "the table snapshot taken of it, as project.dataset.table", required=True),
                   Param("project", "the project BigQuery calls are made from (default: your credentials' project)")),
                  role="importer", cli="handoff", text=lambda r, p: [f"{r['reference']}  {r['change']}"]),
        Operation("record_files", "the Cloud Storage files a training run read, such as a data-loader task's Parquet output", _record_files,
                  (Param("pipeline_run", "the Vertex AI pipeline job whose task wrote the files", metavar="JOB"),
                   Param("task", "with --pipeline-run: the task that wrote them"),
                   Param("output", "with --pipeline-run: the task's output artifact, e.g. output_train_dataset", metavar="NAME"),
                   Param("uri", "instead: gs:// files or folders not written by a pipeline task", kind="list", nargs="+", metavar="GS_URI"),
                   Param("from_table", "the catalog table the files were exported from (table-level lineage only)", metavar="TABLE"),
                   Param("export_job", "the BigQuery EXPORT DATA job that wrote the files; each field is traced through its SELECT (repeat for several)",
                         kind="list", append=True, metavar="PROJECT:LOCATION.JOB_ID"),
                   Param("find_export_job", "with --pipeline-run: find the EXPORT DATA job among the jobs created while the task ran", kind="bool"),
                   Param("sql", "keep the export job's SQL as its shape (default), or not at all", choices=("templates", "none"), default="templates"),
                   Param("created_by", "what wrote the files, when no pipeline task did: a script or notebook (a local file, read from git) or a link",
                         metavar="SCRIPT"),
                   Param("created_by_note", "how it was run, or anything else worth knowing", metavar="TEXT")),
                  role="importer", cli="record dataset-files", text=_record_text),
        Operation("discover_vertex_runs", "the Vertex AI pipeline runs of a project, and which already have a model version recorded", _discover,
                  (Param("project", required=True), Param("location", default="us-central1"),
                   Param("since", "runs created since this time or span (default: 7d)", default="7d", metavar="TIME")),
                  cli="discover vertex-runs",
                  text=lambda r, p: [f"{x['created'] or '?'}  {x['state'] or '?':<26}  {x['pipeline_run']}" + (f"  {x['display_name']}" if x["display_name"] else "")
                                     + (f"\n    recorded: {', '.join(x['model_versions'])}" if x["model_versions"] else "") for x in r["runs"]]
                  or ["No pipeline run in that window."]),
        Operation("propose_vertex_manifest", "a training manifest for a pipeline run, from its trainer's metadata.json and its loader's output", _propose_manifest,
                  (Param("pipeline_run", required=True, metavar="JOB"),
                   Param("trainer", "the task that trained the model (default: the one with a Model output)", metavar="TASK"),
                   Param("loader", "the task that wrote the training data (default: the one with a Dataset output)", metavar="TASK"),
                   Param("loader_output", "the loader's output the model read (default: the one named for training)", metavar="NAME"),
                   Param("model", "the model's name, when metadata.json does not say it"),
                   Param("version", "the model version, when metadata.json does not say it (default: the pipeline job's id)"),
                   Param("out", "also write the draft manifest here, to review and then import with --vertex-manifest", metavar="FILE")),
                  cli="propose vertex-manifest", text=_propose_manifest_text),
    ]


OPERATIONS: list[Operation] = _ops()
BY_NAME = {op.name: op for op in OPERATIONS}
GROUPS = {  # the command line's groups of commands, and what each is for
    "add": "register a table, a column or a project by hand",
    "alerts": "tell people when data their projects use changes after they used it, or is gone",
    "discover": "find runs whose model versions the catalog has not recorded",
    "domain": "add or change a domain: a part of the business that owns data, projects and terms",
    "explain": "where something came from, as recorded",
    "export": "write the catalog out in a format other tools read",
    "history": "the query jobs that read or wrote something",
    "joins": "the joins someone measured between tables, and the ones that do not work",
    "privacy": "which tables and columns hold personal data, their data category and retention",
    "propose": "draft something for a person to review before it is imported",
    "record": "record a dataset version that is not a BigQuery snapshot",
    "sync": "read new activity from a source into the catalog",
    "term": "add or change a glossary term: a business word and what it means",
    "users": "who may read and write the catalog, and their API tokens",
}


def _check() -> None:
    """The table holds together: names, routes, tools and commands are each used once, and every {name} in a route
    is a param of its operation."""
    import re
    for attr in ("name", "cli", "http", "mcp"):
        seen = [getattr(op, attr) for op in OPERATIONS if getattr(op, attr)]
        assert len(seen) == len(set(seen)), f"two operations share a {attr}"
    for op in OPERATIONS:
        assert op.role in ROLES, op.name
        names = {p.name for p in op.params}
        for path_name in re.findall(r"\{(\w+)\}", op.http or ""):
            assert path_name in names, f"{op.name}: {path_name} in its route is not a param"


_check()


def describe() -> list[dict]:
    """The HTTP API as data: each route, the role it needs and the fields it takes, so a client can offer an
    operation it was not written for. The web page's command palette builds its commands and their forms from this."""
    import re
    out = []
    for op in OPERATIONS:
        if not op.http:
            continue
        method, path = op.http.split(" ", 1)
        in_path = set(re.findall(r"\{(\w+)\}", path))
        out.append({"name": op.name, "help": op.help, "method": method, "path": path, "role": op.role, "params": [
            {"name": p.name if p.name in in_path else p.field, "in": "path" if p.name in in_path else "query" if method == "GET" else "body",
             "kind": p.kind, "required": p.required or p.name in in_path, "help": p.help,
             "choices": list(p.choices) if p.choices else None, "default": p.default}
            for p in op.params if p.http is not None or p.name in in_path]})
    return out


def operation(name: str) -> Operation:
    found = BY_NAME.get(name)
    if found is None:
        raise CatalogError("operation", f"No operation {name}")
    return found
