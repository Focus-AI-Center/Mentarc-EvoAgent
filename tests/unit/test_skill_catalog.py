"""Runtime catalog budgets and reference I/O on the real local backend."""

import re
from unittest.mock import Mock

import pytest

from configs import settings
from core.agent import EvoAgent
from core.plugins.internal import SkillParams, SkillTool
from core.skills import Skill
from core.skills.catalog import render_catalog
from core.skills.manager import SkillManager
from core.skills.tool_mounting import SkillToolMounter
from utils.storage_backend.localfs import LocalFSBackend
from utils.token_counter import count_tokens
from utils.workspace import Workspace


def test_catalog_keeps_complete_entries_and_orders_relevant_personal_skills(monkeypatch):
    monkeypatch.setattr(settings, "SKILL_CATALOG_TOKEN_BUDGET", 512)
    skills = [Skill(name="builtin", description="Built-in guide")]
    skills += [
        Skill(name=f"personal-{i}", source="user_defined", description="Example guide " * 80)
        for i in range(40)
    ]
    skills.append(Skill(name="zebra", description="Check invoices", source="extracted"))
    text = render_catalog(skills, "invoices")
    assert count_tokens(text) <= 512
    assert text == render_catalog(reversed(skills), "invoices")
    assert "Built-in skills" in text and "Personal skills" in text
    assert "**builtin**" in text and "**zebra**" in text
    assert "skill(action='list'" in text and "**personal-9**" not in text
    assert render_catalog(skills, "unrelated", listing=True) == "No matching skills."


@pytest.fixture
def workspace(tmp_path):
    return Workspace("alice", LocalFSBackend(tmp_path))


@pytest.mark.asyncio
async def test_list_pages_and_search_reach_hidden_and_nested_skills(workspace, monkeypatch):
    monkeypatch.setattr(settings, "SKILL_CATALOG_TOKEN_BUDGET", 512)
    manager = SkillManager(workspace)
    tool = SkillTool("alice", manager, workspace=workspace)
    names = [f"example-{i}" for i in range(20)]
    for name in names + ["example-0/child"]:
        manager.save_user_skill("alice", Skill(name=name, description="quote " * 80, source="user_defined"))
    # Nested template frontmatter can contain only the short name.
    workspace.skill_set("example-0/child", "---\nname: child\ndescription: child\n---\nSteps")
    offset, found = 0, []
    while True:
        result = await tool(SkillParams(action="list", offset=offset))
        assert count_tokens(result) <= 512
        found.extend(re.findall(r"\*\*(example-\d+)\*\*", result))
        cursor = re.search(r"offset=(\d+)", result)
        if not cursor:
            break
        assert int(cursor[1]) > offset
        offset = int(cursor[1])
    assert sorted(found) == sorted(names) and offset > 0
    assert "**example-0/child**" in await tool(SkillParams(action="list", query="child"))
    assert "**example-0/child**" in await tool(SkillParams(action="list", name="example-0"))
    assert not tool._got_skills
    child = await tool(SkillParams(action="get", name="example-0/child"))
    assert child.startswith("Skill document `example-0/child/SKILL.md`")


@pytest.mark.asyncio
async def test_discovery_autoload_and_get_do_not_read_reference_bodies(workspace, monkeypatch):
    manager = SkillManager(workspace)
    manager.save_user_skill(
        "alice",
        Skill(
            name="demo",
            description="Quote workflow",
            triggers=["make quote"],
            instructions="GUIDE_BODY",
            source="extracted",
            required_tools=["legacy_tool"],
            references={"nested/rules.md": "ONLY_THIS", "other.md": "NEVER_READ"},
        ),
    )
    backend = workspace._backend
    read = Mock(wraps=backend.read_text_sync)
    monkeypatch.setattr(backend, "read_text_sync", read)
    agent = EvoAgent("alice", "thread", workspace=workspace, plugins=[])
    await agent.load_session()
    assert "demo" in agent.system_prompt and "GUIDE_BODY" not in agent.system_prompt
    await agent._match_skill("make quote")
    assert "GUIDE_BODY" in agent.history[-1]["content"]
    assert "nested/rules.md" in agent.history[-1]["content"]
    assert "legacy_tool" not in agent.history[-1]["content"] and not agent._skill_tools.required
    tool = SkillTool("alice", manager, workspace=workspace)
    mounter = SkillToolMounter([tool], user_id="alice", session_id="s", workspace=workspace)
    assert "demo" in await tool(SkillParams(action="list"))
    guide = await tool(SkillParams(action="get", name="demo"))
    assert "nested/rules.md" in guide and "legacy_tool" not in guide
    assert not mounter.required
    await mounter.restore(agent.history)
    assert not mounter.required
    assert not [c for c in read.call_args_list if "/references/" in c.args[0]]
    result = await tool(SkillParams(action="get_ref", name="demo", ref_filename="references/nested/rules.md"))
    assert "ONLY_THIS" in result
    assert [c.args[0] for c in read.call_args_list if "/references/" in c.args[0]] == [
        "alice/skills/demo/references/nested/rules.md"
    ]
    assert manager.get_all_skills("alice")["demo"].required_tools == ["legacy_tool"]


@pytest.mark.asyncio
async def test_patched_extracted_guide_can_reload_in_same_session(workspace):
    manager = SkillManager(workspace)
    manager.save_user_skill(
        "alice",
        Skill(
            name="demo", description="Quote", source="extracted", instructions="Use 15%", triggers=["quote"]
        ),
    )
    agent = EvoAgent("alice", "thread", workspace=workspace, plugins=[])
    await agent.load_session()
    await agent._match_skill("quote")
    tool = SkillTool("alice", manager, workspace=workspace)
    mounter = SkillToolMounter([tool], user_id="alice", session_id="thread", workspace=workspace)
    await mounter.restore(agent.history)
    assert agent._skill_in_history("demo")
    manager.patch_user_skill("alice", "demo", "15%", "20%")
    await mounter.restore(agent.history)
    assert not agent._skill_in_history("demo")
    assert "15%" not in agent.history[-1]["content"]
    assert "Use 20%" in await tool(SkillParams(action="get", name="demo"))
