"""Offline coverage for post-chat learning, including storage and user confirmation boundaries."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import AsyncOpenAI

from app.api.routers import agent as router
from app.schema.agent import AgentRequest
from core.skills import Skill, extraction, proposals
from core.skills.manager import SkillManager
from core.skills.matcher import SkillMatcher
from utils.storage_backend.localfs import LocalFSBackend
from utils.usage import usage_scope
from utils.workspace import Workspace

pytestmark = pytest.mark.asyncio
RULE = "For quotes compute margin, flag values below 15% in red, then export a table."
CREATE = dict(
    action="create",
    name="quote-review",
    description="Review quotes",
    triggers=["review quotes"],
    instructions=RULE,
    evidence=RULE,
)
READ = {"action": "read", "name": CREATE["name"]}
FIX = "Set the margin threshold to 20% for future quotes."
PATCH = dict(action="patch", name=CREATE["name"], old_string="15%", new_string="20%", evidence=FIX)


@pytest.fixture
def manager(tmp_path):
    return SkillManager(Workspace("alice", LocalFSBackend(tmp_path)))


@pytest.fixture
def model(monkeypatch):
    requests = []
    replies = []

    def respond(request):
        requests.append((request.url.path, json.loads(request.content)))
        row = replies.pop(0)
        if isinstance(row, Exception):
            raise row
        if request.url.path == "/v1/decisions":
            if "probability" in row:
                row = {
                    "answers": [{"name": "reusable_method", **row}],
                    "usage": {"input_tokens": 42, "input_tokens_details": {"cached_tokens": 12}},
                }
            return httpx.Response(200, json=row)
        return httpx.Response(
            200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(row)}}]}
        )

    def client():
        return AsyncOpenAI(
            api_key="test",
            base_url="https://offline.test/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        )

    monkeypatch.setattr(extraction, "_create_async_client", client)
    monkeypatch.setattr(extraction.settings, "AUTO_SKILL_EXTRACTION", True)

    def script(*rows):
        replies[:] = rows
        return requests

    return script


async def test_learn_match_patch_and_undo(manager, model):
    call = model({"probability": 0.2}, CREATE)
    await extraction.extract(manager, "alice", "s1", RULE, [])
    assert [path for path, _ in call] == ["/v1/decisions", "/v1/chat/completions"]
    skills = manager.get_all_skills("alice")
    skill = skills["quote-review"]
    assert skill.source == "extracted" and skill.extracted_from == "s1" and skill.created_by == "alice"
    assert skill.required_tools == [] and not skill.requires_sub_agent
    match = await SkillMatcher(manager).match("Please review quotes", "alice", skills=skills)
    assert match.skill == skill
    model(TimeoutError(), READ, PATCH)
    await extraction.extract(manager, "alice", "s2", FIX, [])
    assert manager.get_all_skills("alice")["quote-review"].instructions == RULE.replace("15%", "20%")
    assert manager.undo_last_change("alice", "quote-review").instructions == RULE
    assert manager._workspace.history_load("s1") is None


async def test_gate_skip_and_explicit_request_bypass(manager, model):
    call = model({"probability": 0.19})
    with usage_scope() as usage:
        await extraction.extract(manager, "alice", "s1", RULE, [])
    assert len(call) == 1 and not manager.skill_exists("alice", "quote-review")
    path, predicate = call[0]
    assert path == "/v1/decisions"
    assert predicate["model"] == extraction.settings.SKILL_EXTRACT_GATE_MODEL
    assert json.loads(predicate["input"])["latest"] == RULE
    (question,) = predicate["questions"]
    assert question["type"] == "predicate" and question["name"] == "reusable_method"
    metrics = usage.snapshot()["usage_by_category"]["skill_gate"]
    assert metrics["total_tokens"] == 42 and metrics["cached_input_tokens"] == 12
    model(CREATE)
    await extraction.extract(manager, "alice", "s2", "Save this workflow: " + RULE, [])
    assert len(call) == 2 and call[-1][0] == "/v1/chat/completions"
    assert manager.skill_exists("alice", "quote-review")


@pytest.mark.parametrize(
    "answer",
    [
        {"answers": [{"name": "other", "probability": 0}]},
        {"probability": False},
        {"probability": -1},
        {"probability": "0.1"},
        httpx.ReadTimeout("offline"),
    ],
)
async def test_invalid_decision_falls_through_once(manager, model, answer):
    calls = model(answer, CREATE)
    await extraction.extract(manager, "alice", "s", RULE, [])
    assert [path for path, _ in calls] == ["/v1/decisions", "/v1/chat/completions"]
    assert manager.skill_exists("alice", "quote-review")


@pytest.mark.parametrize("source", ["builtin", "user_defined"])
async def test_read_only_catalog(manager, model, source):
    manager.save_user_skill(
        "alice", Skill(name="quote-review", description="quotes", instructions=RULE, source=source)
    )
    call = model({"probability": 1}, READ, PATCH)
    await extraction.extract(manager, "alice", "s2", FIX, [])
    assert [path for path, _ in call] == ["/v1/decisions", "/v1/chat/completions"]
    assert manager.get_all_skills("alice")["quote-review"].instructions == RULE


async def test_no_write_from_unverified_or_pending_changes(manager, model):
    for change in [
        CREATE | {"evidence": "not said"},
        PATCH,
        CREATE | {"required_tools": ["execute_code"]},
        CREATE | {"name": "../other"},
    ]:
        model({"probability": 1}, change)
        await extraction._run(manager, "alice", "s1", RULE, [])
        assert not manager.skill_exists("alice", "quote-review")
    proposal = proposals.stage(
        manager,
        "alice",
        "manual",
        operation="create",
        name="quote-review",
        fields={"description": "pending", "instructions": "manual"},
    )
    model({"probability": 1}, CREATE)
    await extraction.extract(manager, "alice", "s1", RULE, [])
    assert not manager.skill_exists("alice", "quote-review")
    assert proposals.list_pending(manager, "alice") == [proposal]


async def test_concurrent_manual_edit_wins_even_if_old_fragment_still_matches(manager, model):
    model({"probability": 1}, CREATE)
    await extraction.extract(manager, "alice", "s1", RULE, [])
    raw = manager._workspace.skill_get("quote-review")
    manager.update_user_skill("alice", "quote-review", {"instructions": RULE + "Manual edit"})
    with pytest.raises(ValueError, match="changed"):
        extraction._apply(manager, "alice", "s2", extraction._Change(**PATCH), raw)
    assert manager.get_all_skills("alice")["quote-review"].instructions.endswith("Manual edit")
    assert manager.undo_last_change("alice", "quote-review").instructions == RULE


@pytest.mark.parametrize(
    "text,code,saved,completed,enabled",
    [
        ("\u4e0d\u8981\u4fdd\u5b58\u8fd9\u4e2a\u6d41\u7a0b", 2, True, True, True),
        ("\u8c22\u8c22\uff01", 2, True, True, True),
        (RULE, 10, True, True, True),
        (RULE, 12, True, True, True),
        (RULE, 0, True, True, True),
        (RULE, 2, False, True, True),
        (RULE, 2, True, False, True),
        (RULE, 2, True, True, False),
        (RULE, 2, True, True, True),
    ],
)
async def test_chat_schedules_only_successful_fresh_turns(
    manager, monkeypatch, text, code, saved, completed, enabled
):
    ws = manager._workspace
    release = asyncio.Event()
    seen = []

    async def review(*args):
        seen.append(args)
        await release.wait()
        raise RuntimeError("offline")

    async def events(_):
        yield {"code": 3, "content": "stream_start"}
        yield {"code": code, "content": "result"}
        yield {"code": 3, "content": "stream_end"}

    history = [
        {"role": "user", "content": "earlier\n\n[User-uploaded files]\nprivate"},
        {"role": "tool", "content": "untrusted"},
        {"role": "assistant", "content": "prior method"},
        {"role": "user", "content": text},
        {"role": "assistant", "content": "current output"},
    ]
    monkeypatch.setattr(extraction.settings, "AUTO_SKILL_EXTRACTION", enabled)
    monkeypatch.setattr(extraction, "extract", review)
    monkeypatch.setattr(router, "_create_workspace", AsyncMock(return_value=ws))
    monkeypatch.setattr(
        router,
        "EvoAgent",
        lambda **kw: SimpleNamespace(
            workspace=ws,
            user_id="alice",
            session_id="s",
            history=history,
            skill_manager=manager,
            run_stream=events,
            turn_completed=completed,
            _skill_tools=SimpleNamespace(loaded={"workflow"}),
            _persistence=SimpleNamespace(saved=saved),
        ),
    )
    req = AgentRequest(userId="alice", sessionId="s", data={"input": text})
    response = await router.chat(req, None)
    async with asyncio.timeout(2):
        chunks = [chunk async for chunk in response.body_iterator]
    assert "stream_end" in chunks[-1]
    await asyncio.sleep(0)
    release.set()
    await extraction.shutdown()
    if text == RULE and code == 2 and saved and completed and enabled:
        assert seen == [
            (
                manager,
                "alice",
                "s",
                text,
                [{"role": "user", "text": "earlier"}, {"role": "assistant", "text": "prior method"}],
                ["workflow"],
            )
        ]
    else:
        assert not seen


async def test_real_chat_turn_saves_before_background_learning(manager, model, monkeypatch):
    from agents import RunConfig, Runner

    import core.agent as main
    from core.context_compaction import CompactingAgent
    from tests.unit.test_agent_coordination import ScriptedModel, final_message

    ws = manager._workspace
    monkeypatch.setattr(router, "_create_workspace", AsyncMock(return_value=ws))
    monkeypatch.setattr(main.EvoAgent, "_match_skill", AsyncMock())
    monkeypatch.setattr(
        main.EvoAgent,
        "_create_sdk_agent",
        AsyncMock(return_value=CompactingAgent(name="main", model="gpt-5.2")),
    )
    config = RunConfig(tracing_disabled=True, model=ScriptedModel(lambda *_: [final_message("Done")]))
    monkeypatch.setattr(
        main,
        "Runner",
        SimpleNamespace(run_streamed=lambda *a, **kw: Runner.run_streamed(*a, **kw, run_config=config)),
    )
    model({"probability": 1}, CREATE)
    req = AgentRequest(userId="alice", sessionId="s", plugins=[], data={"input": RULE})
    response = await router.chat(req, None)
    events = [json.loads(row[6:]) async for row in response.body_iterator]
    assert events[-1]["content"] == "stream_end"
    assert ws.history_load("s")["conversation"][-1]["content"] == "Done"
    await extraction.shutdown()
    assert manager.skill_exists("alice", "quote-review")


async def test_usage_racing_background_patch_preserves_both_changes(manager, model, monkeypatch):
    model({"probability": 1}, CREATE)
    await extraction.extract(manager, "alice", "s1", RULE, [])
    ws = manager._workspace
    original = ws.skill_get("quote-review")
    manager.increment_usage("alice", "quote-review")
    backend = ws._backend
    write = backend.write_text_sync

    def patch_before_counter_write(key, content, **kwargs):
        monkeypatch.setattr(backend, "write_text_sync", write)
        extraction._apply(manager, "alice", "s2", extraction._Change(**PATCH), original)
        return write(key, content, **kwargs)

    monkeypatch.setattr(backend, "write_text_sync", patch_before_counter_write)
    manager.increment_usage("alice", "quote-review")
    skill = manager.get_all_skills("alice")["quote-review"]
    assert skill.usage_count == 2
    assert skill.instructions == RULE.replace("15%", "20%")
