import json
from pathlib import Path

import pytest

from odcl import Catalog
from odcl.dbt import dbt_entries
from odcl.mcp import Tools, build

pytest.importorskip("mcp")
import anyio
from mcp import Client

DBT = Path(__file__).parent / "fixtures" / "dbt_medallion" / "target"


def result_text(result):
    part = result.content[0]
    assert part.type == "text"
    return part.text


def test_an_assistant_finds_data_and_records_use_over_mcp(database):
    async def session():
        with Catalog(database, actor="assistant") as catalog:
            catalog.apply(dbt_entries(DBT))
            async with Client(build(Tools(catalog))) as reader:
                names = [t.name for t in (await reader.list_tools()).tools]
                assert names == ["find_data", "get_entry", "trace_lineage", "documents_for", "joins_for", "tenants_for", "used_by", "what_changed",
                                 "project_uses"]  # no writes unless allowed
                found = json.loads(result_text(await reader.call_tool("find_data", {"query": "tenure"})))
                assert found["results"][0]["key"].endswith("tenure_months")
                refused = await reader.call_tool("record_use", {"project": "p", "keys": ["x"]})
                assert refused.is_error and "writes are off" in result_text(refused)
            async with Client(build(Tools(catalog, allow_writes=True))) as writer:
                await writer.call_tool("register_project", {"name": "churn-model", "description": "Predict churn"})
                key = found["results"][0]["key"]
                used = await writer.call_tool("record_use", {"project": "churn-model", "keys": [key], "purpose": "a feature"})
                assert not used.is_error
                by = json.loads(result_text(await writer.call_tool("used_by", {"key": key})))
                assert [p["project"] for p in by["projects"]] == ["project:churn-model"]
                wrong = await writer.call_tool("used_by", {"key": "nothing.here", "extra": 1})
                assert wrong.is_error and "takes no argument extra" in result_text(wrong)
    anyio.run(session)
