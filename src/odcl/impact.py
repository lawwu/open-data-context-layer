"""What each project is exposed to through the data it uses: the one read behind the overview, a project's page
and alerts.

`impact(catalog)` answers one item per project, used entry and kind of exposure:

- `changed`: the entry, or for a table one of its columns, changed after the project used it. `severity` is the
  worst change and `changes` lists them, as `odcl diff` gives them, from when the use was recorded.
- `retired`: the entry is gone from its source. Its severity is breaking.
- `failing`: the newest result of a data-quality test on the entry, or on a column of a used table, is a failure.
  `failing` lists the tests; its severity is breaking.

Each item also has the project's `owner` and a `state`: a mark that moves when the exposure does (the entry's newest
revision, or the newest failing result), so something sent once about a state is not sent again.
"""
from __future__ import annotations

from . import quality
from .changes import diff, worst
from .store import Catalog

KINDS = ("changed", "retired", "failing")


def impact(catalog: Catalog, project: str | None = None, revision: str | None = None, kinds=KINDS, *, uses=None) -> list[dict]:
    """Compare the recorded pins with current evidence. Reverse reads can pass a subset of History.uses()."""
    history = catalog.history
    if uses is None:
        project = catalog.resolve(project, ("project",)) if project else None
        uses = history.uses(project, revision)
    if not uses:
        return []
    keys = {u["key"] for u in uses}
    heads = history.entries(keys)
    states = history.states(keys)
    tests = quality.by_entry(catalog, keys) if "failing" in kinds else {}
    legacy = history.legacy_states(uses) if "changed" in kinds else {}
    comparisons: dict[tuple[str, str], dict] = {}
    out = []
    for u in uses:
        key = u["key"]
        base = {k: u[k] for k in ("project", "owner", "key", "purpose")}
        head, state = heads[key], states[key]
        if head["body"].get("retired"):
            if "retired" in kinds:
                out.append({**base, "kind": "retired", "severity": "breaking", "changes": [], "state": state})
        elif "changed" in kinds:
            changes = []
            for pin in u["pins"]:
                since = pin.get("state") or legacy.get((u["project"], key, pin["revision"]), pin["revision"])
                if since == state:
                    continue
                if (key, since) not in comparisons:
                    comparisons[key, since] = diff(catalog, key, since=since)
                for change in comparisons[key, since]["changes"]:
                    if change not in changes:
                        changes.append(change)
            if changes or any(pin["revision"] != head["id"] for pin in u["pins"]):
                out.append({**base, "kind": "changed", "severity": worst(c["severity"] for c in changes), "changes": changes, "state": state})
        failed = [r for r in tests.get(key, []) if r["status"] in quality.BAD]
        if failed:
            out.append({**base, "kind": "failing", "severity": "breaking", "changes": [],
                        "failing": [{k: r[k] for k in ("entry", "test", "status", "failures", "source")} for r in failed],
                        "state": f"quality:{max(r['id'] for r in failed)}"})
    return sorted(out, key=lambda i: (i["project"], i["key"], KINDS.index(i["kind"])))
