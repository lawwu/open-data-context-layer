"""Documents: Markdown pages that describe catalog entries, such as a team's knowledge-base pages.

A page says what it describes in its frontmatter, so its body stays as it is:

    ---
    title: "Order status codes"
    owner: Data Team
    odcl:
      kind: reference                 # reference | finding | runbook | glossary: free text, short
      describes:
        - key: column:warehouse.sales.orders.status_code
          section: status-codes       # optional: a heading anchor in this page
          says: "Closed = status_code IN ('C', 'X')"   # optional, one line
        - pattern: "column:*-prod.sales.orders.amount*"   # a glob over entry keys
        - key: table:warehouse.sales.orders_summary
          kind: trap                  # optional: trap | vocab | stat | coverage
          severity: high              # optional, with a kind: high | medium | low
          tenant: acme                # optional, with a kind: the tenant it holds for, when not every one
          says: "Looks like every order, but holds only the web channel"
      joins:
        - on: ["warehouse.sales.orders.status_code = warehouse.ref.status_lookup.code"]
          match_rate: 0.97            # the share of the left side's rows that found a match
          tenant: acme                # where it was measured
          measured: 2026-11-02
          query: "SELECT COUNTIF(l.code IS NOT NULL) / COUNT(*) FROM ..."
        - on: ["warehouse.sales.orders.customer_ref = warehouse.crm.customers.id"]
          works: false                # a join that does not work, so nobody writes it again
          says: "customer_ref is the billing account, not the customer"
    ---

A `kind` makes what the page says a typed claim. A trap is something that looks right and is not: it is shown first
wherever the entry is read, to a person or an agent, before they write a query. A page can make several claims about
one entry, each with its own kind, section and line. `joins` are joins someone measured (see `odcl.joins`).

A page whose frontmatter another tool owns, such as a linter that allows only its own keys, can put the odcl block
in an HTML comment instead, anywhere in the page. The comment holds what the `odcl:` key would:

    <!-- odcl
    kind: finding
    describes:
      - key: column:warehouse.sales.orders.status_code
    -->

A key names one entry. A pattern is resolved at every import to one link per entry it matches, and is kept on the
document, so a later import links entries added since. A key or pattern that matches nothing is not an error: it is
reported in the import result and on the document, as is a section the page has no heading for.

The document's commit and web address come from git when the page is in a checkout, else from --commit and
--repo-url. A page imported before and gone now (or that no longer has an odcl block) is retired: a new revision that
describes nothing, so its links stay as history but are no longer current. Every file of one import is written in
one transaction.

The catalog holds the pages as they were when someone last imported them. `dry_run` works the whole import out and
writes none of it, so a pull request to the pages can be checked for keys that match nothing. `install_hook` writes a
git hook that imports after every pull, on the default branch and only when the pages have no uncommitted changes:
a page read with changes not yet committed would be kept under the commit before them, and its link would show
other text. An import says which pages it read in that state (`uncommitted`).
"""
from __future__ import annotations

import hashlib
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata
from fnmatch import fnmatchcase
from pathlib import Path

import psycopg

from .dbt import code_ref, web_url
from .history import retired_sql
from .store import DESCRIBED, Catalog, CatalogError, require

FENCE = re.compile(r"^\s{0,3}(```|~~~)")
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
COMMENT = re.compile(r"^[ \t]*<!--[ \t]*odcl:?[ \t]*\r?\n(.*?)^[ \t]*-->[ \t]*(?:\r?\n|$)", re.S | re.M)


def _yaml(text: str, where: str):
    try:
        import yaml
    except ImportError as e:  # pragma: no cover - depends on the installation
        raise CatalogError("docs", "Importing documents needs PyYAML: install open-data-context-layer[docs]") from e
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise CatalogError("docs", f"The {where} cannot be read: {str(e).splitlines()[0]}") from None


def frontmatter(content: str) -> tuple[dict | None, str]:
    """The YAML frontmatter of a page, and the body after it. No frontmatter is (None, content)."""
    if not content.startswith("---"):
        return None, content
    end = re.search(r"^---\s*$", content[3:], re.M)
    if not end or content[3:4] not in ("\n", "\r"):
        return None, content
    meta = _yaml(content[3:3 + end.start()], "frontmatter")
    return (meta if isinstance(meta, dict) else None), content[3 + end.end():].lstrip("\r\n")


def odcl_block(meta: dict | None, body: str) -> tuple[dict | None, str]:
    """The page's odcl block, from its frontmatter or else from an `<!-- odcl ... -->` comment, and the body without
    that comment. A page with neither is (None, body)."""
    block = (meta or {}).get("odcl")
    if isinstance(block, dict):
        return block, body
    found = next((m for m in COMMENT.finditer(body) if not _fenced(body[:m.start()])), None)  # not an example in a code block
    if not found:
        return None, body
    block = _yaml(found.group(1), "odcl comment")
    return (block if isinstance(block, dict) else None), body[:found.start()] + body[found.end():]


def _fenced(before: str) -> bool:
    """Whether text that follows `before` is inside a fenced code block."""
    fenced = None
    for line in before.splitlines():
        fence = FENCE.match(line)
        if fence:
            fenced = None if fenced == fence.group(1) else (fenced or fence.group(1))
    return fenced is not None


def anchor(heading: str) -> str:
    """A heading's anchor as GitHub and most Markdown sites make it: lower-cased, punctuation dropped, spaces as -."""
    text = unicodedata.normalize("NFKC", heading).lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.strip().replace(" ", "-")


def headings(body: str) -> list[dict]:
    """Every ATX heading outside code blocks, with its anchor; a repeated anchor gets -1, -2, … as GitHub does."""
    out, seen, fenced = [], {}, None
    for line in body.splitlines():
        fence = FENCE.match(line)
        if fence:
            fenced = None if fenced == fence.group(1) else (fenced or fence.group(1))
            continue
        found = None if fenced else HEADING.match(line)
        if found:
            base = anchor(found.group(2))
            n = seen.get(base, 0)
            seen[base] = n + 1
            out.append({"text": found.group(2), "anchor": base if n == 0 else f"{base}-{n}", "level": len(found.group(1))})
    return out


def first_paragraph(body: str) -> str:
    for block in re.split(r"\n\s*\n", body):
        block = " ".join(line.strip() for line in block.strip().splitlines())
        if block and not block.startswith(("#", "|", "```", "~~~", "<", "-", "*", ">")):
            return block[:300]
    return ""


def _repository(url: str | None, fallback: str) -> str:
    """owner/repo from a repository's web address, else the folder's name."""
    found = re.match(r"https?://[^/]+/(.+?)/?$", url or "")
    return found.group(1).lower() if found else fallback.lower()


def _files(paths: list[str]) -> list[tuple[Path, Path]]:
    """(file, the folder or file it was named by) for every Markdown file under the paths."""
    out = []
    for given in paths:
        path = Path(given).expanduser()
        require(path.exists(), "docs", f"{given} does not exist")
        found = [path] if path.is_file() else sorted(p for p in path.rglob("*.md") if not any(part.startswith(".") for part in p.relative_to(path).parts))
        out += [(f, path) for f in found]
    return out


def read_page(catalog: Catalog, file: Path, named_by: Path, repo_url: str | None, commit: str | None) -> dict | None:
    """The document entry a page makes, or None when it has no odcl block."""
    content = file.read_text(encoding="utf-8")
    meta, body = frontmatter(content)
    block, body = odcl_block(meta, body)
    if block is None:
        return None
    ref = code_ref(file) or {}
    url_base = repo_url or ref.get("repository")
    commit = commit or ref.get("commit")
    base = named_by if named_by.is_dir() else named_by.parent
    relative = ref.get("path") or file.resolve().relative_to(base.resolve()).as_posix()
    root = file.resolve()
    for _ in (ref["path"].split("/") if ref else []):
        root = root.parent  # the checkout's root, whose name stands in for the repository when it has no web address
    repository = _repository(url_base, root.name if ref else base.resolve().name)
    status = block.get("status")
    require(status in (None, "proposed", "approved"), "docs", f"{file}: status is proposed (not yet reviewed) or approved")
    answers = _answers(block.get("answers"), file)
    marks = headings(body)
    anchors = {h["anchor"] for h in marks}
    keys = catalog.history.keys(DESCRIBED)
    known = set(keys)
    describes, patterns, unresolved = [], [], []
    for item in block.get("describes") or []:
        require(isinstance(item, dict) and bool(item.get("key")) != bool(item.get("pattern")), "docs",
                f"{file}: each describes item has a key or a pattern, not both")
        section, says = item.get("section"), item.get("says")
        if item.get("key"):
            key = str(item["key"]).strip().lower()
            targets = [key] if key in known else []
            if not targets:
                unresolved.append(key)
        else:
            pattern = str(item["pattern"]).strip().lower()
            patterns.append(pattern)
            targets = [k for k in keys if fnmatchcase(k, pattern)]
            if not targets:
                unresolved.append(pattern)
        if section and str(section) not in anchors and targets:
            unresolved.append(f"section {section} of {item.get('key') or item.get('pattern')}")
        describes += [{"key": t, "section": str(section) if section else None, "says": str(says).strip() if says else None,
                       "kind": item.get("kind"), "severity": item.get("severity"),
                       **{f: item[f] for f in ("tenant", "value", "measure") if item.get(f) is not None}} for t in targets]
    from .joins import pairs
    joins = []
    for item in block.get("joins") or []:
        require(isinstance(item, dict), "docs", f"{file}: each join is an object with the column pairs it is `on`")
        said = item.get("on", item.get(True))  # YAML 1.1 reads an unquoted `on` key as true
        on = [tuple(c.lower() if c.lower().startswith("column:") else f"column:{c.lower()}" for c in pair) for pair in pairs(said)]
        missing = sorted({c for pair in on for c in pair} - known)
        if missing:
            unresolved.append("join " + ", ".join(f"{left.removeprefix('column:')} = {right.removeprefix('column:')}" for left, right in on)
                              + f" (no {', '.join(missing)})")
            continue
        if item.get("section") and str(item["section"]) not in anchors:
            unresolved.append(f"section {item['section']} of join {on[0][0]}")
        joins.append({**{k: v for k, v in item.items() if k in ("works", "match_rate", "tenant", "query", "measured", "says")},
                      "on": [list(pair) for pair in on], "section": str(item["section"]) if item.get("section") else None})
    return {"repository": repository, "path": relative, "title": str((meta or {}).get("title") or (marks[0]["text"] if marks else file.stem)),
            "owner": str(meta["owner"]) if meta and meta.get("owner") else None, "doc_kind": str(block["kind"]) if block.get("kind") else None,
            "description": first_paragraph(body), "text": body, "headings": marks,
            "url": f"{url_base}/blob/{commit}/{relative}" if url_base and commit else url_base or None, "commit": commit,
            "digest": hashlib.sha256(content.encode()).hexdigest(), "describes": describes, "joins": joins, "patterns": patterns, "unresolved": unresolved,
            "status": status, "answers": answers}


def _answers(value, file: Path) -> list[int]:
    """The flags a page answers, by number: one, or a list of them."""
    if value in (None, []):
        return []
    items = value if isinstance(value, list) else [value]
    require(len(items) <= 100 and all(isinstance(i, int) and not isinstance(i, bool) and i > 0 for i in items), "docs",
            f"{file}: answers is a flag's number, or a list of at most 100 of them")
    return sorted(set(items))


def _git(where: Path, *argv: str, strip: bool = True) -> str | None:
    """What a git command answers in a folder, or None when it fails or the folder is not in a checkout."""
    try:
        done = subprocess.run(["git", "-C", str(where if where.is_dir() else where.parent), *argv], capture_output=True, text=True)
    except OSError:
        return None
    return (done.stdout.strip() if strip else done.stdout) if done.returncode == 0 else None


def uncommitted(paths: list[str]) -> list[str]:
    """The Markdown files under these paths that git says have changes not yet committed, or are not tracked."""
    found = set()
    for given in paths:
        path = Path(given).expanduser().resolve()
        root, status = _git(path, "rev-parse", "--show-toplevel"), _git(path, "status", "--porcelain", "-z", "--untracked-files=all", "--", str(path), strip=False)
        if not root:
            continue
        for entry in (status or "").split("\0"):
            if entry[3:].endswith(".md"):  # XY, a space, then the path from the checkout's root
                found.add((Path(root).resolve() / entry[3:]).as_posix())
    return sorted(found)


def import_docs(catalog: Catalog, paths: list[str], *, repo_url: str | None = None, commit: str | None = None, dry_run: bool = False) -> dict:
    """Import every Markdown page with an odcl block under `paths` (files or folders), and retire the pages of the
    same repository and folders that were imported before and are gone. All of it, or none.

    With `dry_run`, all of it is worked out and none of it is kept: the answer is what an import would do now."""
    require(paths, "docs", "Name at least one Markdown file or folder")
    repo_url = web_url(repo_url) or repo_url if repo_url else None
    from .flags import resolve
    counts, skipped, unresolved, seen, scopes = {"added": 0, "changed": 0, "unchanged": 0, "retired": 0}, 0, {}, set(), set()
    proposed: list[str] = []
    resolved: dict[str, list[int]] = {}
    pages: dict[str, list[str]] = {"added": [], "changed": [], "retired": []}
    dirty = set(uncommitted(paths))
    read_dirty = []
    with catalog.db.transaction():
        for file, named_by in _files(paths):
            page = read_page(catalog, file, named_by, repo_url, commit)
            if page is None:
                skipped += 1
                continue
            if named_by.is_dir():  # a folder imported: the pages under it that are gone are retired
                inside = file.resolve().relative_to(named_by.resolve()).as_posix()
                scopes.add((page["repository"], page["path"].removesuffix(inside)))
            status, answers = page.pop("status"), page.pop("answers")
            if status == "proposed":  # not reviewed yet: it reaches no agent until a person approves it
                proposed.append(f"document:{page['repository']}/{page['path']}".lower())
                continue
            written = catalog.put("document", page)
            counts[written["change"]] += 1
            seen.add(written["key"])
            if written["change"] != "unchanged":
                pages[written["change"]].append(written["key"])
            if file.resolve().as_posix() in dirty:
                read_dirty.append(written["key"])
            done, problems = resolve(catalog, answers, written["key"], written["revision"]) if answers else ([], [])
            if done:
                resolved[written["key"]] = done
            if page["unresolved"] or problems:
                unresolved[written["key"]] = page["unresolved"] + problems
        for repository, prefix in scopes:
            for r in catalog.db.execute(f"""SELECT r.body FROM entries e JOIN revisions r ON r.id = e.head_revision
                                           WHERE e.kind = 'document' AND r.body ->> 'repository' = %s AND (r.body ->> 'path') LIKE %s
                                             AND NOT {retired_sql()}""",
                                        (repository, prefix.replace("%", r"\%").replace("_", r"\_") + "%")).fetchall():
                body = r["body"]
                if body["key"] not in seen:
                    catalog.put("document", {**{k: body.get(k) for k in ("repository", "path", "title", "owner", "doc_kind", "description", "text",
                                                                           "headings", "url", "commit", "digest", "patterns", "unresolved")},
                                             "describes": [], "retired": True})
                    counts["retired"] += 1
                    pages["retired"].append(body["key"])
        if dry_run:
            raise psycopg.Rollback()  # leave the transaction without keeping any of it
    return {"documents": counts, "pages": pages, "skipped": skipped, "proposed": sorted(proposed), "flags_resolved": resolved,
            "unresolved": unresolved, "uncommitted": read_dirty, "dry_run": bool(dry_run)}


HOOK_MARK = "# odcl-docs-hook"


def install_hook(paths: list[str], *, branch: str | None = None, repo_url: str | None = None, command: list[str] | None = None) -> dict:
    """Write a git post-merge hook that imports these folders after every pull, in the background, with a log.

    The hook imports only on `branch` (default: the repository's default branch) and only when the folders have no
    uncommitted changes. It runs `command` (default: this odcl) with the database it finds in its environment
    (`$ODCL_DATABASE_URL`): nothing secret is written into the hook. The import itself is a script of ours beside the
    hook; a post-merge hook someone else wrote is left as it is, and the answer says the line to add to it.

    Both files go in the repository's own hooks folder, never in one git is configured to share between repositories
    (`core.hooksPath`). Where git runs hooks from such a folder, the answer names it (`shared_hooks`): the hook then
    runs only if that folder's post-merge runs each repository's own hooks, or has the line."""
    require(paths, "docs", "Name at least one Markdown file or folder")
    given = [Path(p).expanduser().resolve() for p in paths]
    for path, said in zip(given, paths, strict=True):
        require(path.exists(), "docs", f"{said} does not exist")
    roots = {_git(path, "rev-parse", "--show-toplevel") for path in given}
    require(None not in roots, "hook", "The pages are not in a git checkout, so there is nothing to hook")
    require(len(roots) == 1, "hook", "The pages are in more than one repository: install a hook in each")
    root = Path(roots.pop() or "").resolve()
    if not branch:
        head = _git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
        require(head, "branch", "git does not say which branch is the default one here: name it with --branch")
        branch = (head or "").split("/", 1)[-1]
    require(re.fullmatch(r"[\w./-]+", branch or ""), "branch", "A branch name is letters, digits, _ . / and -")
    inside = lambda *argv: (lambda said: said if said.is_absolute() else root / said)(Path(_git(root, "rev-parse", *argv) or ".git"))
    hooks = inside("--git-common-dir") / "hooks"
    run_from = inside("--git-path", "hooks")  # where git looks for hooks: the same folder, unless core.hooksPath says another
    shared = None if run_from.resolve() == hooks.resolve() else run_from
    relative = [path.relative_to(root).as_posix() or "." for path in given]
    if command is None:
        odcl = shutil.which(sys.argv[0]) or shutil.which("odcl")
        command = [str(Path(odcl).resolve())] if odcl and Path(odcl).name.startswith("odcl") else [sys.executable, "-m", "odcl.cli"]
    run = shlex.join([*command, "import", "--docs", *relative, *(["--repo-url", repo_url] if repo_url else [])])
    where = " ".join(shlex.quote(p) for p in relative)
    script, hook = hooks / "odcl-docs-import", hooks / "post-merge"
    hooks.mkdir(parents=True, exist_ok=True)
    script.write_text(f"""#!/bin/sh
{HOOK_MARK}: written by `odcl import --docs --install-hook`, which rewrites it. After a pull, import the pages under
# {where} into the catalog, in the background. Only on {branch}, and only when they have no uncommitted changes: a page
# with changes not yet committed would be kept under the commit before them.
root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
cd "$root" || exit 0
log=$(git rev-parse --git-path odcl-docs-import.log)
[ "$(git symbolic-ref --quiet --short HEAD)" = {shlex.quote(branch or "")} ] || exit 0
now() {{ date -u +%Y-%m-%dT%H:%M:%SZ; }}
if [ -n "$(git status --porcelain --untracked-files=all -- {where})" ]; then
  echo "$(now) skipped: uncommitted changes under {where}" >> "$log"
  exit 0
fi
(
  echo "$(now) importing at $(git rev-parse HEAD)"
  {run} && echo "$(now) done" || echo "$(now) failed"
) >> "$log" 2>&1 &
exit 0
""", encoding="utf-8")
    script.chmod(0o755)
    line = 'odcl_docs="$(git rev-parse --git-common-dir)/hooks/odcl-docs-import"; [ -x "$odcl_docs" ] && "$odcl_docs"'
    existing = hook.read_text(encoding="utf-8", errors="replace") if hook.exists() else None
    ours = existing is None or HOOK_MARK in existing
    if ours:
        hook.write_text(f"#!/bin/sh\n{HOOK_MARK}: written by `odcl import --docs --install-hook`\n{line}\n", encoding="utf-8")
        hook.chmod(0o755)
    calls = ours or "odcl-docs-import" in (existing or "")
    log = inside("--git-path", "odcl-docs-import.log")
    return {"hook": hook.as_posix(), "script": script.as_posix(), "installed": calls, "add": None if calls else line, "line": line,
            "shared_hooks": shared.as_posix() if shared else None, "branch": branch, "paths": relative,
            "runs": run, "log": log.as_posix()}
