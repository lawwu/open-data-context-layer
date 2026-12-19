import hashlib
import json
import re
from pathlib import Path

import pytest

from odcl import Catalog
from odcl.dbt import dbt_entries
from odcl.mcp import SKILLS, SKILLS_EXTENSION, TOOLS, Tools, _frontmatter, build, load_skills

pytest.importorskip("mcp")
import anyio
from mcp import Client
from mcp.shared.exceptions import MCPError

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


def test_an_assistant_finds_odcl_skills_over_mcp(database):
    """The skills extension: declared, listed, fetched by URI, and every file it lists readable with the digest and size it says."""
    async def raw(client, method, params):
        return await client.session._dispatcher.send_raw_request(method, {"_meta": {}, **params}, {})  # the SDK has no skills client yet

    async def session():
        with Catalog(database, actor="assistant") as catalog:
            async with Client(build(Tools(catalog))) as client:
                assert client.server_capabilities.extensions == {SKILLS_EXTENSION: {}}
                assert client.server_capabilities.resources is not None  # the extension needs resources
                listed = (await raw(client, "skills/list", {}))["skills"]
                assert [s["uri"] for s in listed] == ["skill://before-you-write-sql/SKILL.md"]
                skill = listed[0]
                assert skill["resources"][0]["uri"] == skill["uri"]  # SKILL.md first
                got = await raw(client, "skills/get", {"uri": skill["uri"]})
                assert got["skill"] == skill and got["cacheScope"] == "public"
                for resource in skill["resources"]:
                    content = (await client.read_resource(resource["uri"])).contents[0]
                    data = content.text.encode()
                    assert len(data) == resource["size"]
                    assert "sha256:" + hashlib.sha256(data).hexdigest() == resource["digest"]
                text = (await client.read_resource(skill["uri"])).contents[0].text
                assert _frontmatter(text) == skill["frontmatter"]
                assert "references/tenants.md" in text and all(f"`{t}`" in text for t in ("find_data", "get_entry", "joins_for"))
                with pytest.raises(MCPError) as missing:
                    await raw(client, "skills/get", {"uri": "skill://nothing/SKILL.md"})
                assert missing.value.code == -32602
    anyio.run(session)


def test_every_tool_a_skill_names_is_a_tool():
    names = {t["name"] for t in TOOLS}
    for skill in SKILLS.values():
        for uri, f in skill["files"].items():
            for word in re.findall(r"`([a-z]+_[a-z_]+)`", f["data"].decode()):
                if word.endswith(("_for", "_data", "_entry", "_lineage", "_by", "_changed", "_uses", "_project", "_use", "_join")):
                    assert word in names, f"{uri} names {word}, which odcl mcp does not serve"


def test_a_skill_is_named_for_its_folder(tmp_path):
    (tmp_path / "Bad_Name").mkdir()
    (tmp_path / "Bad_Name" / "SKILL.md").write_text("---\nname: Bad_Name\ndescription: x\n---\n")
    with pytest.raises(ValueError, match="lowercase words"):
        load_skills(tmp_path)
    (tmp_path / "Bad_Name" / "SKILL.md").unlink()
    (tmp_path / "good").mkdir()
    (tmp_path / "good" / "SKILL.md").write_text("---\nname: other\ndescription: x\n---\n")
    with pytest.raises(ValueError, match="folder's name"):
        load_skills(tmp_path)
