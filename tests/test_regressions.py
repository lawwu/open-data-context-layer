"""Cross-feature regressions for imports, project history, search and concurrent alerts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from odcl import Catalog, CatalogError, alerts, builds, dataform, measurements, operations, quality, sqldefs, tenants, vertex
from odcl.impact import impact
from test_dataform import INVOCATION, SNAPSHOT, TARGET, FakeDataform, load, snapshot_facts, sync_history
from test_exports import EXPORT_SQL, FILE_SET, REF, SOURCE, client, export_job, record
from test_vertex import FEATURE, RAW_MINUTES, FakeVertex, build, redefine_and_rebuild, train_v18

MODEL = "staffing-forecast"
TABLE = "review.sales.metrics"


@pytest.fixture
def catalog(database):
    with Catalog(database, actor="review") as c:
        yield c


def import_v17(c):
    return vertex.import_build(c, load("training_manifest.json"), client=FakeVertex())


def competing_write(start_ms):
    job = load("bigquery_jobs.json")[0]
    job["jobReference"]["jobId"] = "other-writer"
    job["statistics"].update(creationTime=start_ms, startTime=start_ms, endTime="1788314399000")
    return job


def test_overlapping_writer_invalidates_handoff(catalog):
    dataform.import_invocation(catalog, INVOCATION, client=FakeDataform())
    # Starts at 01:58:20, before Dataform. Finishes at 01:59:59, after Dataform but before the snapshot.
    sync_history(catalog, extra=[competing_write("1788314300000")])
    with pytest.raises(CatalogError, match="other-writer"):
        builds.record_handoff(catalog, INVOCATION, TARGET, snapshot_facts())


def test_late_conflicting_write_reaches_model(catalog):
    build(catalog)
    import_v17(catalog)
    sync_history(catalog, extra=[competing_write("1788314398000")])
    dataset = builds.explain_dataset(catalog, SNAPSHOT)
    assert dataset["checks"]["written_again_before_snapshot"] is True
    trace = catalog.explain_model(MODEL, "v17")
    assert "other-writer" in str(trace), "No conflict visible in the model trace"


def test_history_coverage_has_a_start(catalog):
    pytest.importorskip('sounding')
    from odcl import bigquery
    build(catalog)
    empty = Mock(list_jobs=Mock(side_effect=lambda **k: SimpleNamespace(pages=iter([]))))
    bigquery.sync_jobs(catalog, "workforce-demo", client=empty, until=datetime(2026, 10, 20, tzinfo=timezone.utc))
    assert builds.explain_dataset(catalog, SNAPSHOT)["checks"]["written_again_before_snapshot"] is None


@pytest.mark.parametrize("mode", ["none", "templates"])
def test_export_policy_includes_field_expressions(catalog, mode):
    catalog.put("table", {"path": SOURCE, "system": "bigquery"})
    for name in ("employee_id", "worked_hours", "tenure_days", "time_split", "valid_for_training"):
        catalog.put("column", {"table": SOURCE, "name": name})
    sql = EXPORT_SQL.replace("worked_hours AS", "IF(employee_id = 'SAMPLE_LITERAL', 5, worked_hours) AS")
    record(catalog, client(export_job(sql=sql)), export_jobs=[REF], sql=mode)
    fields = builds.explain_dataset(catalog, FILE_SET)["columns"]
    assert "SAMPLE_LITERAL" not in str(fields)
    if mode == "none":
        assert not any(f.get("expression") for f in fields)


def test_large_artifact_requires_evidence(catalog):
    class LargeArtifact(FakeVertex):
        def object(self, uri, missing_ok=False):
            return {"generation": "999", "size": vertex.MAX_HASHED + 1}

        def read(self, uri, generation):
            raise AssertionError("Above the hash limit")

    build(catalog)
    manifest = load("training_manifest.json")
    manifest["artifact"].pop("generation")
    with pytest.raises(CatalogError):
        vertex.import_build(catalog, manifest, client=LargeArtifact())


def test_model_reaches_raw_input_through_staging(catalog):
    compilation = load("dataform_compilation_result.json")
    actions = compilation["compilationResultActions"]
    raw = actions[0]["target"]
    stage = {**raw, "schema": "staging"}
    relation = actions[1]["relation"]
    relation["dependencyTargets"] = [stage]
    relation["selectQuery"] = relation["selectQuery"].replace(".raw.", ".staging.")
    actions.append({"target": stage, "canonicalTarget": stage, "filePath": "stage.sqlx", "relation": {
        "relationType": "TABLE", "dependencyTargets": [raw],
        "selectQuery": "SELECT employee_id, pay_period_start, worked_minutes_asof FROM `workforce-demo.raw.shift_totals`",
    }})
    sync_history(catalog)
    dataform.import_invocation(catalog, INVOCATION, client=FakeDataform(compilation=compilation))
    builds.record_handoff(catalog, INVOCATION, TARGET, snapshot_facts())
    import_v17(catalog)
    assert "column:" + RAW_MINUTES in {r["key"] for r in catalog.lineage(FEATURE)["upstream"]}
    assert RAW_MINUTES in str(catalog.explain_model(MODEL, "v17")["inputs"])


def test_delayed_manifest_gets_semantic_alert(catalog):
    build(catalog)
    redefine_and_rebuild(catalog)
    import_v17(catalog)
    pin = catalog.uses(MODEL)["uses"][0]["linked_revision"]
    assert catalog.diff(FEATURE, since=pin)["severity"] == "semantic"
    assert any(i["key"] == FEATURE and i["severity"] == "semantic" for i in alerts.findings(catalog))


def test_latest_model_agrees_with_project_uses(catalog):
    build(catalog)
    redefine_and_rebuild(catalog)
    train_v18(catalog)
    import_v17(catalog)
    assert catalog.uses(MODEL)["uses"][0]["purpose"] == "feature in v18"
    assert catalog.projects()[0]["latest_version"] == "v18"


def test_manual_use_survives_when_the_model_no_longer_uses_that_key(catalog):
    build(catalog)
    catalog.put("project", {"name": MODEL, "description": "Forecast"})
    catalog.use(MODEL, [FEATURE], "Manual EDA")
    import_v17(catalog)
    # Exercise the same replacement operation as the next training import, with no overlapping feature.
    catalog._use_from_model("project:" + MODEL, [])
    assert any(u["key"] == FEATURE and u["purpose"] == "Manual EDA" for u in catalog.uses(MODEL)["uses"])


def change_one_column(c):
    c.put("table", {"path": TABLE})
    c.put("column", {"table": TABLE, "name": "amount", "dtype": "INT"})
    c.put("project", {"name": "weekly", "description": "Weekly totals"})
    c.use("weekly", [TABLE])
    c.put("column", {"table": TABLE, "name": "amount", "dtype": "STRING"})
    assert impact(c)[0]["severity"] == "breaking"


def test_reacknowledge_a_column_only_change(catalog):
    change_one_column(catalog)
    catalog.use("weekly", [TABLE])
    assert impact(catalog) == []


def test_reverse_use_agrees_with_forward_use(catalog):
    change_one_column(catalog)
    assert catalog.uses("weekly")["uses"][0]["changed_since"]
    assert catalog.used_by(TABLE)["projects"][0]["changed_since"]


def test_historical_upstream_follows_the_pin(catalog):
    a, b = "review.raw.a", "review.raw.b"
    for path in (a, b):
        catalog.put("table", {"path": path})
    catalog.put("table", {"path": TABLE, "derived_from": [a]})
    catalog.put("project", {"name": "weekly", "description": "Weekly totals"})
    rev = catalog.use("weekly", [TABLE])["revision"]
    catalog.put("table", {"path": TABLE, "derived_from": [b]})
    past = catalog.uses("weekly", upstream=True, revision=rev)
    assert [r["key"] for r in past["built_from"]] == ["table:" + a]


def test_inherited_failure_reaches_impact(catalog):
    copy = "t-acme.sales.metrics"
    for path in (TABLE, copy):
        catalog.put("table", {"path": path})
        catalog.put("column", {"table": path, "name": "amount"})
    catalog.set_instances(TABLE, ["t-{tenant}.sales.metrics"])
    catalog.put("project", {"name": "weekly", "description": "Weekly totals"})
    catalog.use("weekly", [copy])
    quality.record(catalog, [{"entry": TABLE + ".amount", "test": "positive", "status": "fail", "observed_at": "2026-12-10T10:00:00Z"}], "sample")
    assert catalog.get(copy)["quality"]["status"] == "fail"
    assert any(i["kind"] == "failing" for i in impact(catalog))


def test_quality_predating_registration_is_not_verified_current(catalog):
    catalog.put("table", {"path": TABLE})
    quality.record(catalog, [{"entry": TABLE, "test": "positive", "status": "pass", "observed_at": "2020-01-01T00:00:00Z"}], "sample")
    assert catalog.get(TABLE)["quality"]["results"][0].get("current") is not True


def test_out_of_order_measurements_use_last_confirmation(catalog):
    catalog.put("table", {"path": TABLE})
    for day, rows in [(1, 100), (3, 100), (2, 80)]:
        measurements.record(catalog, [{"table": TABLE, "rows": rows, "observed_at": f"2026-12-0{day}T06:00:00Z"}], "sample")
    assert catalog.get(TABLE)["measured"]["rows"] == 100


def test_late_coverage_does_not_replace_a_newer_observation(catalog):
    catalog.put("table", {"path": TABLE})
    for day, rows in [(3, 100), (2, 80)]:
        tenants.record_coverage(catalog, [{"definition": TABLE, "tenant": "acme", "rows": rows, "observed_at": f"2026-12-0{day}T06:00:00Z"}])
    assert catalog.tenants(TABLE)["rows"][0]["rows"] == 100


def test_sql_import_does_not_need_a_second_pass(catalog, tmp_path):
    path = tmp_path / "review.jsonl"
    path.write_text('{"target":"my.test.a","select":"SELECT * FROM my.test.z"}\n{"target":"my.test.z","select":"SELECT 1 AS x"}\n')
    sqldefs.import_definitions(catalog, str(path))
    again = sqldefs.import_definitions(catalog, str(path))
    assert again["added"] == 0


@pytest.mark.parametrize("width", [399, 400])
def test_limit_applies_to_visible_nodes(catalog, width):
    catalog.put("table", {"path": "review.raw.orders"})
    catalog.put("table", {"path": TABLE, "derived_from": ["review.raw.orders"]})
    for n in range(width):
        catalog.put("column", {"table": TABLE, "name": f"col{n}"})
    graph = catalog.graph(TABLE, level="table", depth=1, direction="up")
    assert {node["key"] for node in graph["nodes"]} == {"table:" + TABLE, "table:review.raw.orders"}
    assert not graph["truncated"]


def test_filters_apply_before_search_cutoff(catalog):
    for n in range(2001):
        catalog.put("table", {"path": f"review.data.sample{n:04d}", "layer": "gold" if n == 2000 else "raw"})
    assert len(catalog.tables(layer="gold")) == 1
    assert len(catalog.find("sample", kind="table", layer="gold")) == 1


def test_ambiguous_dry_run_never_becomes_live():
    try:
        parsed = operations.prepare(operations.operation("alerts_send"), {"dry_run": "true "})
    except CatalogError:
        return  # Explicit rejection is a safe alternative to trimming whitespace.
    assert parsed["dry_run"] is True


def test_concurrent_senders_do_not_both_deliver(catalog, database, monkeypatch):
    change_one_column(catalog)
    alerts.subscribe(catalog, project="weekly", channel="webhook", address="https://hooks.example.com/review")
    calls = []
    started, release = Event(), Event()

    def fake_delivery(subscription, findings):
        calls.append(subscription["id"])
        started.set()
        release.wait(timeout=3)

    monkeypatch.setattr(alerts, "deliver", fake_delivery)
    with Catalog(database, actor="second") as other, ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(alerts.send, catalog)
        assert started.wait(timeout=3)
        second = pool.submit(alerts.send, other)
        try:
            second.result(timeout=1)
        except TimeoutError:
            pass  # A serialized second sender can wait until the first one finishes.
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert len(calls) == 1


def test_use_pins_are_independent_and_idempotent(catalog):
    change_one_column(catalog)
    current = catalog.history.head("table:" + TABLE)
    old = catalog.uses("weekly")["revision"]
    catalog.put("project", {"name": "another", "description": "Unrelated project"})
    with pytest.raises(CatalogError, match="no revision"):
        impact(catalog, "another", revision=old)
    catalog.use("another", [TABLE])
    assert [r["project"] for r in impact(catalog)] == ["project:weekly"]
    assert alerts.findings(catalog)[0]["changes"][0]["before"] == "INT"
    edges = {e["to"]: e["changed_since"] for e in catalog.graph(TABLE, projects=True)["edges"]}
    assert edges == {"project:another": False, "project:weekly": True}
    catalog.use("weekly", [TABLE], "Monthly report")
    assert not alerts.findings(catalog) and not catalog.used_by(TABLE)["projects"][0]["changed_since"]
    assert catalog.use("weekly", [TABLE])["change"] == "unchanged"
    assert catalog.history.head("table:" + TABLE) == current
    assert impact(catalog, "weekly", old)[0]["changes"][0]["after"] == "STRING"


def test_manual_uses_do_not_acknowledge_a_trained_models_change(catalog):
    build(catalog)
    import_v17(catalog)
    redefine_and_rebuild(catalog)
    catalog.use(MODEL, [FEATURE], "Extra analysis")
    use = catalog.uses(MODEL)["uses"][0]
    assert use["severity"] == "semantic" and len(use["pins"]) == 2
    assert "Extra analysis" in use["purpose"] and "v17" in use["purpose"]
    assert catalog.use(MODEL, [FEATURE])["change"] == "unchanged"
    import_v17(catalog)
    assert catalog.uses(MODEL)["uses"][0] == use
    catalog._use_from_model("project:" + MODEL, [])
    assert not impact(catalog) and catalog.uses(MODEL)["uses"][0]["purpose"] == "Extra analysis"


def test_reads_are_batched(catalog, monkeypatch):
    import psycopg

    catalog.put("table", {"path": TABLE})
    for n in range(25):
        catalog.put("column", {"table": TABLE, "name": f"col{n}"})
    execute = psycopg.Connection.execute
    calls = []

    def counted(connection, query, *args, **kwargs):
        calls.append(query)
        return execute(connection, query, *args, **kwargs)

    def count(read):
        calls.clear()
        with monkeypatch.context() as patch:
            patch.setattr(psycopg.Connection, "execute", counted)
            read()
        return len(calls)

    for n in range(100):
        name = f"consumer{n}"
        catalog.put("project", {"name": name, "description": "Aggregated report"})
        catalog.use(name, [TABLE])
        if n in (0, 9, 99):
            counts = (count(catalog.overview), count(catalog.projects), count(lambda: catalog.graph(TABLE, level="table", depth=1)))
            assert counts[0] <= 20 and counts[1] <= 10 and counts[2] <= 10
    catalog.put("column", {"table": TABLE, "name": "col0", "dtype": "INT"})
    assert count(catalog.overview) <= 30  # the same diff once, even with 100 consumers


def test_measurement_backfills_split_confirmations_in_any_order(catalog):
    from itertools import permutations

    for n, order in enumerate(permutations((1, 2, 3))):
        table = f"review.sales.table{n}"
        catalog.put("table", {"path": table})
        rows = [{"table": table, "rows": 80 if day == 2 else 100, "observed_at": f"2026-12-0{day}T06:00:00Z"} for day in order]
        for row in rows:
            measurements.record(catalog, [row], "sample")
        assert measurements.record(catalog, rows, "sample")["added"] == 0
        history = measurements.for_entry(catalog, table)
        assert [r["rows"] for r in history["history"]] == [100, 80, 100]
        assert history["measured"] == catalog.get(table)["measured"]


def test_paging_has_stable_order_and_no_overlap(catalog):
    for n in range(6):
        catalog.put("table", {"path": f"demo.raw.orders{n}", "layer": "archive" if n < 2 else "raw", "system": "postgres"})
    page = catalog.table_page(limit=2)
    assert page["layers"] == ["archive", "raw"] and page["systems"] == ["postgres"]
    for read in (catalog.tables, catalog.find):
        all_rows = read(layer="raw")
        assert len(all_rows) == 4
        assert read(layer="raw", limit=2) + read(layer="raw", offset=2, limit=2) == all_rows
    t = "demo.raw.orders0"
    tenants.record_coverage(catalog, [{"tenant": f"account{n}", "definition": t} for n in range(5)])
    assert catalog.tenants(t, limit=4)["more"]
    assert catalog.tenants(t, offset=4)["rows"] == catalog.tenants(t)["rows"][4:]
    build(catalog)
    import_v17(catalog)
    assert catalog.runs(limit=2) + catalog.runs(offset=2) == catalog.runs()


def test_graph_budget_includes_projects(catalog, monkeypatch):
    from odcl import graph
    monkeypatch.setattr(graph, "LIMIT", 2)
    catalog.put("table", {"path": TABLE})
    for name in ["one", "two", "three"]:
        catalog.put("project", {"name": name, "description": "Consumer"})
        catalog.use(name, [TABLE])
    result = catalog.graph(TABLE, level="table", projects=True)
    assert result["truncated"] and len(result["nodes"]) == 2
    assert any(n["key"] == result["focus"] for n in result["nodes"])
    assert len(result["edges"]) == 1


def test_partial_windows_cannot_bridge_a_gap(catalog):
    from datetime import timedelta
    pytest.importorskip("sounding")
    from odcl import bigquery
    at = datetime(2026, 9, 1, tzinfo=timezone.utc)
    empty = Mock(list_jobs=Mock(side_effect=lambda **k: SimpleNamespace(pages=iter([]))))

    def sync(a, b):
        bigquery.sync_jobs(catalog, "demo", client=empty, since=at + timedelta(hours=a), until=at + timedelta(hours=b))

    sync(-6, 1)
    sync(2, 3)
    assert builds.later_writes(catalog, TABLE, at, at + timedelta(hours=3), "demo", None) is None
    sync(1, 2)
    assert builds.later_writes(catalog, TABLE, at, at + timedelta(hours=3), "demo", None) == []


def test_upgrade_preserves_old_project_evidence_and_removes_raw_expressions(empty_database, monkeypatch):
    from odcl import store

    previous = [m for m in store.migrations() if m[0] < 21]
    with monkeypatch.context() as patch:
        patch.setattr(store, "migrations", lambda: previous)
        store.migrate(empty_database)
        with Catalog(empty_database) as c:
            c.put("table", {"path": SOURCE, "system": "bigquery"})
            for name in ("employee_id", "worked_hours", "tenure_days", "time_split", "valid_for_training"):
                c.put("column", {"table": SOURCE, "name": name, "dtype": "INT"})
            record(c, client(), export_jobs=[REF], sql="none")
            c.db.execute("UPDATE version_columns SET expression = 'old raw text'")
            c.db.execute("""INSERT INTO quality_results (entry_key, entry_revision, source, run, test, status, observed_at, recorded_by)
                            SELECT key, head_revision, 'dbt', '1', 'example', 'pass', '2000-01-01', 'sample' FROM entries WHERE kind = 'table'""")
            project = c.put("project", {"name": "legacy", "description": "Legacy use"})
            old = c.history.entry(project["key"])["body"]
            old["links"] = [{"relation": "uses", "to": "table:" + SOURCE, "revision": c.history.head("table:" + SOURCE), "note": "review"}]
            rev = c._write(old)["revision"]
    assert store.migrate(empty_database)[0] == "0021_evidence"
    assert store.migrate(empty_database) == []
    with Catalog(empty_database) as c:
        assert c.history.revision(rev)["body"] == old
        assert c.db.execute("SELECT count(*) AS n FROM version_columns WHERE expression IS NOT NULL").fetchone()["n"] == 0
        assert c.db.execute("SELECT count(*) AS n FROM version_column_sources").fetchone()["n"] > 0
        assert quality.for_entry(c, SOURCE)["results"][0]["current"] is None
        assert impact(c) == []
        c.put("column", {"table": SOURCE, "name": "worked_hours", "dtype": "STRING"})
        assert impact(c)[0]["severity"] == "breaking"
        c.use("legacy", [SOURCE])
        assert not impact(c)


def test_large_generation_check_is_retained_in_the_trace(catalog):
    class LargeArtifact(FakeVertex):
        def object(self, uri, missing_ok=False):
            return {"generation": "999", "size": vertex.MAX_HASHED + 1}

        def read(self, uri, generation):
            raise AssertionError("Above the hash limit")

    build(catalog)
    manifest = load("training_manifest.json")
    with pytest.raises(CatalogError, match="replaced"):
        vertex.import_build(catalog, manifest, client=LargeArtifact())
    manifest["artifact"]["generation"] = "999"
    vertex.import_build(catalog, manifest, client=LargeArtifact())
    assert catalog.explain_model(MODEL, "v17")["artifact"]["verified_by"] == "generation"


def test_cycle_is_reported_as_partial(catalog, tmp_path):
    path = tmp_path / "cyclic.jsonl"
    path.write_text('{"target":"my.test.a","select":"SELECT x FROM my.test.z"}\n{"target":"my.test.z","select":"SELECT x FROM my.test.a"}\n')
    result = sqldefs.import_definitions(catalog, str(path))
    assert sorted(result["untraced"]) == ["my.test.a", "my.test.z"]
    assert result["columns_partial"] == 2
