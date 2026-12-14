"""Offline tests of model budgets, projected tool results and continuation state."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from agents import RunConfig, Runner
from agents.run_context import RunContextWrapper

from configs import settings
from core.agent import EvoAgent
from core.agent_compat import convert_tools
from core.context_compaction import CompactingAgent, SDKContextCompaction, configure_initial_budget
from core.plugins.todo_manager import TodoManagerParams, TodoManagerTool, restore_todos
from core.plugins.workspace_files import WorkspaceFileTool, WorkspaceReadParams
from core.runtime.compaction_progress import compact_at_turn_start
from core.runtime.execution import SDKRunSession
from core.runtime.history import _history_to_sdk_input
from core.runtime.tool_output import project_result, storage_tools
from core.runtime.workers import WorkerJob, WorkerRegistry
from core.skills import Skill
from tests.unit.test_agent_coordination import ScriptedModel, final_message
from tests.unit.test_history_compression import compressor, large_history, response
from tests.unit.test_sdk_compaction import HugeTool, call
from tests.unit.test_skill_tool_lifecycle import pair
from utils.context_budget import history_budget, model_window, summary_input_limit
from utils.context_recovery import REQUEST_MARK, collect_assets
from utils.history_compressor import CompressionUnavailable, HistoryCompressor
from utils.skill_history import loaded_skill_names
from utils.storage_backend.localfs import LocalFSBackend
from utils.workspace import Workspace


def test_auto_budget_tracks_enabled_schemas_overrides_and_separate_summary_model(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_CONTEXT_WINDOWS", {"custom": 200000})
    comp = HistoryCompressor(async_client=SimpleNamespace())
    comp.configure_budget("custom", "short", [])
    before = comp.max_history_tokens
    assert 175900 < before < 176000
    comp.configure_budget("custom", "long " * 100, convert_tools([HugeTool()]))
    assert comp.max_history_tokens < before - 100
    assert comp.threshold_tokens == comp.max_history_tokens * 0.8
    assert comp.target_tokens == int(comp.max_history_tokens * 0.3)
    assert comp.max_tail_tokens == int(comp.max_history_tokens * 0.1)
    assert model_window("gpt-5.2-2025-12-11") == 400000
    assert model_window("gpt-5.2-unregistered") is None
    assert history_budget("unknown", "", []) == settings.MAX_HISTORY_TOKENS
    assert summary_input_limit("gpt-5.4-mini", 8000) == 384000
    assert summary_input_limit("unknown", 8000) == 32000
    monkeypatch.setattr(settings, "COMPRESSION_MAX_INPUT_TOKENS", 44000)
    assert summary_input_limit("custom", 8000) == 44000
    monkeypatch.setattr(settings, "CONTEXT_WINDOW_MODE", "fixed")
    assert history_budget("custom", "", []) == settings.MAX_HISTORY_TOKENS


def user(text):
    return {"role": "user", "content": text}


def guide():
    return "Skill document `workflow/SKILL.md`:\n" + "EXACT_GUIDE " * 350


async def test_initial_budget_uses_visible_tools_and_deadline_starts_on_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MODEL_CONTEXT_WINDOWS", {"small": 32768})
    monkeypatch.setattr(settings, "TOOLSEARCH_ENABLED", True)
    monkeypatch.setattr(settings, "TOOLSEARCH_ALWAYS_LOADED", ())
    monkeypatch.setattr(settings, "WORKER_TURN_TIMEOUT_SECONDS", 20)
    monkeypatch.setattr(settings, "WORKER_REPLY_RESERVE_SECONDS", 10)
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    ws.history_save("thread", {"conversation": [user("old"), {"role": "assistant", "content": "x " * 12000}]})
    agent = EvoAgent("alice", "thread", plugins=[], model="small", system_prompt="Test", workspace=ws)
    hidden = HugeTool()
    hidden.description = "unused " * 12000
    agent.tools.append(hidden)
    agent.skill_matcher.match = AsyncMock(return_value=SimpleNamespace(skill=None))
    comp = agent._compressor
    comp.summarize_conversation_segment = AsyncMock(return_value="Previous work completed.")
    stream = agent.run_stream("continue")
    try:
        assert (await anext(stream))["content"] == "stream_start"
        sdk = agent._turn_agent
        visible = await sdk.get_all_tools(RunContextWrapper(context=None))
        assert {tool.name for tool in visible} == {"toolsearch"}
        assert comp.max_history_tokens == history_budget("small", sdk.instructions, visible)
        comp.summarize_conversation_segment.assert_awaited_once()
        assert not agent._workers.jobs and comp.remaining_seconds() == float("inf")
        agent._workers.jobs["test"] = object()
        assert comp.remaining_seconds() <= 10
        agent._workers.jobs.clear()
    finally:
        await stream.aclose()


@pytest.mark.parametrize("mode", ["expired", "failed", "disabled"])
async def test_known_window_stops_oversized_inference_without_losing_history(monkeypatch, mode):
    monkeypatch.setattr(settings, "MODEL_CONTEXT_WINDOWS", {"tiny": 26000})
    comp = HistoryCompressor(async_client=SimpleNamespace(), min_messages_to_keep=0)
    comp.summarize_conversation_segment = AsyncMock(side_effect=CompressionUnavailable("offline"))
    if mode == "expired":
        comp.deadline = time.monotonic() - 1
    elif mode == "disabled":
        comp._disabled_for_run = True
    history = large_history()
    agent = CompactingAgent(name="test", model="tiny")
    controller = SDKContextCompaction(agent, comp, history, [])
    controller.bind(SimpleNamespace(input=_history_to_sdk_input(history), new_items=[]))
    with pytest.raises(CompressionUnavailable, match="exceeds the available model budget"):
        await agent.get_all_tools(RunContextWrapper(context=None))
    assert controller.snapshot() == history
    assert comp.summarize_conversation_segment.await_count == (mode == "failed")


@pytest.mark.parametrize("kind", ["main", "child"])
async def test_invalid_initial_window_ends_stream_and_preserves_session(tmp_path, monkeypatch, kind):
    import core.sub_agent as sub

    monkeypatch.setattr(settings, "MODEL_CONTEXT_WINDOWS", {"tiny": 16000})
    monkeypatch.setattr(sub.MCPToolManager, "create_tools", AsyncMock(return_value=[]))
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    if kind == "main":
        agent = EvoAgent("alice", "thread", plugins=[], model="tiny", workspace=ws)
    else:
        agent = sub.SubAgentRunner(
            sub.AgentTypeConfig(name="worker", model="tiny"),
            user_id="alice",
            session_id="thread",
            workspace=ws,
        )
    before = {"conversation": [user("keep this")]}
    ws.history_save(agent.session_id, before)
    events = [event async for event in agent.run_stream("continue")]
    assert events[0]["code"] == 0 and "No room for history" in events[0]["content"]
    assert events[-1] == {"code": 3, "content": "stream_end"}
    assert ws.history_load(agent.session_id) == before


@pytest.mark.parametrize("mode", ["oversized", "failed", "turn_start", "handoff"])
async def test_overflow_ends_real_sdk_stream_and_saves_original_turn(tmp_path, monkeypatch, mode):
    import core.agent as main

    monkeypatch.setattr(settings, "MODEL_CONTEXT_WINDOWS", {"tiny": 26000})
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    padding = "\u8bc1\u636e" * 1600
    question = padding + "IMPORTANT_CONSTRAINT" + padding
    if mode == "turn_start":
        ws.history_save("thread", {"conversation": [user(question)]})
    parent = EvoAgent("alice", "thread", plugins=[], model="tiny", workspace=ws)
    sdk = CompactingAgent(name="test", model="tiny", tools=convert_tools([HugeTool()]))
    parent._create_sdk_agent = AsyncMock(return_value=sdk)
    skill = None
    if mode == "handoff":
        skill = Skill(name="report", description="Report", requires_sub_agent=True, sub_agent_name="worker")
        child = next(tool for tool in parent.tools if tool.name == "sub_agent")
        child.delegate = AsyncMock(
            return_value={
                "type": "sub_agent_receipt",
                "owner": "worker",
                "task_id": "report",
                "status": "delivered",
            }
        )
    parent.skill_matcher.match = AsyncMock(
        return_value=SimpleNamespace(skill=skill, match_type="test", confidence=1)
    )
    inference = Mock(return_value=[final_message("unexpected")])
    config = RunConfig(tracing_disabled=True, model=ScriptedModel(inference))
    monkeypatch.setattr(
        main,
        "Runner",
        SimpleNamespace(run_streamed=lambda *a, **kw: Runner.run_streamed(*a, **kw, run_config=config)),
    )

    async def summarize(*args):
        # The event consumer must already be waiting when get_all_tools fails.
        await asyncio.sleep(0.01)
        if mode == "failed":
            raise CompressionUnavailable("offline")
        return "Progress"

    comp = parent._compressor
    comp.summarize_conversation_segment = AsyncMock(side_effect=summarize)
    on_commit = Mock()
    comp.compaction_callbacks.append(on_commit)
    async with asyncio.timeout(3):
        events = [e async for e in parent.run_stream("continue" if mode == "turn_start" else question)]
    assert any(e["code"] == 2 and "exceeds the available model budget" in e["content"] for e in events)
    assert events[-1] == {"code": 3, "content": "stream_end"}
    saved = ws.history_load("thread")["conversation"]
    assert saved[0] == user(question)
    metrics = json.loads(next(e["content"] for e in events if e["code"] == 6))
    assert metrics["context_tokens"] == comp.calculate_history_tokens(saved)
    assert metrics["compression_count"] == 0
    if mode == "handoff":
        child.delegate.assert_awaited_once()
        assert json.loads(saved[-1]["content"])["task_id"] == "report"
    assert not comp.compression_count and not comp.tokens_saved
    comp.summarize_conversation_segment.assert_awaited_once()
    on_commit.assert_not_called()
    inference.assert_not_called()


async def test_repeated_fold_resubmits_user_constraint_without_recursive_index():
    create = AsyncMock(
        side_effect=[
            response("<summary>Work started.</summary>"),
            response("<summary>Do not send.</summary>"),
        ]
    )
    comp = compressor(create)
    facts = {"role": "assistant", "content": "facts " * 5000}
    initial = dict(user("Make a list. Do not send."), attachments={"images": ["https://x/pic"]})
    first = await comp.compress_history([initial, facts])
    second = await comp.compress_history(first + [user("Continue"), facts])
    transcript = create.await_args.kwargs["messages"][1]["content"]
    assert transcript.count("Make a list. Do not send.") == 1
    assert REQUEST_MARK not in transcript and "[Session asset index]" not in transcript
    assert "Do not send." in second[0]["content"] and second[0]["latest_request"] == "Continue"
    assert second[0]["content"].count(REQUEST_MARK) == 1


async def test_latest_answer_keeps_question_identity():
    comp = compressor()
    answer = dict(user("yes"), answer_to={"question_id": "q1", "question": "Prepare the draft?"})
    result = await comp.compress_history([answer, {"role": "assistant", "content": "facts " * 5000}])
    excerpt = result[0]["latest_request"]
    assert "q1" in excerpt and "Prepare the draft?" in excerpt and excerpt.endswith("yes")


async def test_todo_snapshot_survives_repeated_folds_and_is_superseded_by_tail(tmp_path):
    comp = compressor()
    facts = {"role": "assistant", "content": "facts " * 5000}
    todo = TodoManagerTool()
    tasks = [{"id": "a", "content": "Check the file", "status": "pending"}]
    payload = await todo(TodoManagerParams(action="add", tasks=tasks))
    result = {"role": "tool", "name": "todo_manager", "content": payload}
    first = await comp.compress_history([user("plan"), result, facts])
    second = await comp.compress_history(first + [user("continue"), facts])
    assert second[0]["todo_tasks"] == tasks
    assert comp.calculate_history_tokens(second) == comp.calculate_history_tokens(
        [dict(second[0], todo_tasks=[])]
    )
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    ws.history_save("todo", {"conversation": second})
    parent = EvoAgent("alice", "todo", plugins=[], workspace=ws)
    await parent.load_session()
    parent._inject_history_todos()
    restored = next(tool for tool in parent.tools if tool.name == "todo_manager")
    update = await restored(TodoManagerParams(action="update", id="a", status="completed"))
    assert json.loads(update)["tasks"] == [dict(tasks[0], status="completed")]
    comp.min_messages_to_keep = 1
    final = await comp.compress_history(second + [facts, dict(result, content=update)])
    restore_todos([todo], final)
    assert todo._history_tasks == json.loads(update)["tasks"]
    restore_todos([todo], final + [dict(result, content='{"tasks":[]}')])
    assert todo._history_tasks == []


async def test_worker_call_logs_do_not_block_compaction_or_disappear_from_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MODEL_CONTEXT_WINDOWS", {"probe": 64000})
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    registry = WorkerRegistry(ws, "main")
    for i in range(6):
        job = WorkerJob(
            f"task-{i}", "review", f"workers/t/{i}", state="completed", text=["result"], finished=True
        )
        job.tool_calls = [
            {"tool": "fetch_url", "call_id": f"call_{i:02d}{j:022d}", "status": "completed"}
            for j in range(24)
        ]
        await job.persist(ws)
        registry.jobs[job.task_id] = job
    payload = await registry.collect()
    evidence = {"role": "assistant", "content": "fact " * 40000}
    history = [user("collect"), evidence, *registry.reentry_messages(payload)]
    comp = HistoryCompressor(async_client=SimpleNamespace(), min_messages_to_keep=0)
    comp.configure_budget("probe", "", [])
    comp.summarize_conversation_segment = AsyncMock(return_value="Verify the worker files.")
    for _ in range(2):
        assert comp.calculate_history_tokens(history) > comp.hard_limit_tokens
        folded = await comp.compress_history(history)
        comp.check_history_limit(folded)
        assert "call_00" not in folded[0]["content"]
        for receipt in payload["finished"]:
            assert receipt["output_dir"] in folded[0]["content"]
            assert receipt["task_id"] in folded[0]["content"]
        ws.history_save("main", {"conversation": folded})
        history = ws.history_load("main")["conversation"]
        assert comp.delegation_receipts(history) == payload["finished"]
        history.append(evidence)
    assert comp.summarize_conversation_segment.await_count == 2


@pytest.mark.parametrize("count,width,limit", [(110, 0, 24000), (12, 300, 2048), (15, 40, 2048)])
async def test_spilled_artifact_refs_keep_newest_three_through_summary(
    tmp_path, monkeypatch, count, width, limit
):
    monkeypatch.setattr(settings, "TOOL_RESULT_MAX_INLINE_BYTES", limit)
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    urls = [f"https://example.test/{i}?sig=" + "x" * width for i in range(count)]
    output = json.dumps({"files": urls, "evidence": "word " * 6000})
    projected = await project_result(ws, "thread", output)
    receipt = json.loads(projected)
    assert len(projected.encode()) <= limit
    assert receipt["artifact_refs"][-3:] == urls[-3:]
    assert receipt["artifact_refs"] == urls[-len(receipt["artifact_refs"]) :]
    assert len(receipt["artifact_refs"]) <= 100
    assert ws.file_read(receipt["path"]) == output
    selection = "<retained_refs>[]</retained_refs>" if len(receipt["artifact_refs"]) > 3 else ""
    comp = compressor(AsyncMock(return_value=response("<summary>Done</summary>" + selection)))
    history = [user("render"), {"role": "tool", "name": "render", "content": projected}]
    final = await comp.compress_history(history + [{"role": "assistant", "content": "facts " * 5000}])
    assets = final[0]["context_assets"]
    assert [ref["url"] for ref in assets if ref["kind"] == "result"] == urls[-3:]
    assert any(ref["url"] == receipt["path"] for ref in assets)


@pytest.mark.parametrize("repeat_inline", [False, True])
async def test_oversized_signed_urls_recover_from_stored_text_across_folds(tmp_path, repeat_inline):
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    urls = [f"https://example.test/{i}?sig=" + "x" * 4050 for i in range(3)]
    output = json.dumps({"files": urls, "body": "evidence " * 4000})
    projected = await project_result(ws, "thread", output)
    path = json.loads(projected)["path"]
    history = [user("render"), {"role": "tool", "name": "render", "content": projected}]
    comp = compressor()
    for turn in range(2):
        if turn:
            # A newer stored result makes the first path optional in the index.
            newer = await project_result(ws, "thread", "other " * 6000)
            history.append({"role": "tool", "name": "query", "content": newer})
        if turn and repeat_inline:
            status = await project_result(ws, "thread", json.dumps({"files": urls}))
            history.extend([user("check status"), {"role": "tool", "name": "status", "content": status}])
        history = await comp.compress_history(history + [{"role": "assistant", "content": "facts " * 5000}])
        assert not comp._disabled_for_run
        summary = history[0]
        index = summary["content"].split("[Session asset index]")[1]
        assert len(index) <= comp.asset_index_chars
        assert "Result URLs in stored tool text" in index and index.count(path) == 1
        results = [ref for ref in summary["context_assets"] if ref["kind"] == "result"]
        assert [ref["url"] for ref in results] == urls
        assert all(ref["stored_path"] == path for ref in results)
        if turn and repeat_inline:
            assert all(ref["tool"] == "status" for ref in results)
        assert json.loads(ws.file_read(path))["files"] == urls


async def test_cancelled_worker_retry_warning_survives_without_summary_help():
    receipt = {
        "type": "worker_receipt",
        "owner": "worker",
        "task_id": "task-a",
        "status": "cancelled",
        "error": "Execution or cleanup outcome is unconfirmed; verify before retrying.",
        "next_step": "Verify partial results.",
        "instruction": "Check first. " + "details " * 5000,
    }
    history = [user("run"), {"role": "tool", "name": "worker", "content": json.dumps(receipt)}]
    folded = await compressor().compress_history(
        history + [{"role": "assistant", "content": "facts " * 5000}]
    )
    visible = _history_to_sdk_input(folded)[0]["content"]
    assert receipt["error"] in visible and receipt["next_step"] in visible
    assert "Check first." in visible and len(visible) < 1200
    assert folded[0]["delegation_receipts"] == [receipt]


async def test_guide_only_fold_preserves_main_when_reference_is_too_large(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_CONTEXT_WINDOWS", {"probe": 64000})
    comp = HistoryCompressor(async_client=SimpleNamespace(), min_messages_to_keep=10)
    comp.configure_budget("probe", "", [])
    comp.summarize_conversation_segment = AsyncMock()
    history = [
        user("continue"),
        *pair(guide()),
        *pair("`skills/workflow/references/rules.md`: " + "example " * 35000, action="get_ref", call_id="r"),
    ]
    final = await comp.compress_history(history)
    assert loaded_skill_names(final) == ["workflow"]
    assert final[2] == history[2] and final[4]["skill_unloaded"]
    assert comp.calculate_history_tokens(final) < comp.target_tokens
    comp.summarize_conversation_segment.assert_not_awaited()


@pytest.mark.parametrize("tail", [0, 2])
async def test_current_reference_keeps_earlier_turn_main_across_cleanup_and_fold(tail):
    comp = compressor(keep_skill_tokens=5000)
    comp.min_messages_to_keep = tail
    history = [
        user("load"),
        *pair(guide()),
        user("other work"),
        {"role": "assistant", "content": "evidence " * 5000},
        user("continue"),
        *pair("`skills/workflow/references/rules.md`: EXACT_RULE", action="get_ref", call_id="ref"),
    ]
    final = await comp.compress_history(history)
    assert loaded_skill_names(final) == ["workflow"]
    assert final[2] == history[2] and final[-1] == history[-1]
    assert "EXACT_RULE" not in final[0]["content"]
    assert not final[0]["skill_reloads"]


async def test_source_mentions_do_not_reorder_uploads_or_generated_results():
    create = AsyncMock(return_value=response("<summary>Done</summary><retained_refs>[]</retained_refs>"))
    comp = compressor(create)
    history = [
        dict(user("first"), attachments={"images": ["https://x/old"]}),
        dict(user("second"), attachments={"images": ["https://x/a", "https://x/b"]}),
        *[{"role": "tool", "content": json.dumps({"file_url": f"https://x/{i}"})} for i in range(4)],
        user("Compare with https://x/old and https://x/0"),
        {"role": "assistant", "content": "evidence " * 5000},
    ]
    final = await comp.compress_history(history)
    assert {ref["url"] for ref in final[0]["context_assets"]} == {
        "https://x/a",
        "https://x/b",
        "https://x/1",
        "https://x/2",
        "https://x/3",
    }


async def test_turn_start_preserves_cached_history_below_summary_threshold():
    comp = compressor()
    history = [user("old"), *pair(guide()), user("last"), user("now")]
    comp.max_history_tokens = comp.calculate_history_tokens(history) * 2
    assert not comp.compression_size(history)
    rows = [item async for item in compact_at_turn_start(comp, history)]
    assert len(rows) == 1 and rows[0] is history
    assert "EXACT_GUIDE" in history[2]["content"]
    comp._llm_client.chat.completions.create.assert_not_awaited()


async def test_threshold_summary_sees_auto_loaded_guide_before_replacement():
    comp = compressor()
    history = [*pair(guide(), call_id="skill_autoload_1"), user("first"), user("second")]
    comp.max_history_tokens = comp.calculate_history_tokens(history) * 2
    assert await comp.compress_history(history) is history
    comp.max_history_tokens = comp.calculate_history_tokens(history)
    fork = AsyncMock(return_value="<summary>Finished the workflow.</summary>")
    original = history + [user("third")]
    third = await comp.compress_history(original, fork=fork)
    assert fork.await_args.args[0] is original
    assert "EXACT_GUIDE" in original[1]["content"] and "EXACT_GUIDE" not in str(third)
    assert "Finished the workflow." in third[0]["content"]
    comp._llm_client.chat.completions.create.assert_not_awaited()


async def test_user_xml_does_not_hide_instructions_or_uploads():
    comp = compressor()
    text = "<summary>my notes</summary>\nKeep this private."
    msg = dict(user(text), attachments={"images": ["https://x/input"]})
    result = await comp.compress_history([msg, {"role": "assistant", "content": "facts " * 5000}])
    assert result[0]["latest_request"] == text
    assert result[0]["context_assets"][0]["kind"] == "upload"
    assert comp._render_message_for_summary(msg) == "user: " + text


async def test_failed_summary_preserves_even_removable_old_guides():
    comp = compressor(AsyncMock(return_value=response("invalid")))
    comp.max_history_tokens = 900
    history = [user("old"), *pair(guide()), user("last"), user("now")]
    fork = AsyncMock(return_value="invalid")
    callback = Mock()
    comp.compaction_callbacks.append(callback)
    result = await comp.compress_history(history, fork=fork)
    assert result is history and "EXACT_GUIDE" in history[2]["content"]
    fork.assert_awaited_once()
    comp._llm_client.chat.completions.create.assert_awaited_once()
    callback.assert_not_called()


@pytest.mark.parametrize("tail", [0, 2])
async def test_retain_auto_loaded_guide_and_paired_references_across_split(tail):
    comp = compressor(keep_skill_tokens=5000)
    comp.min_messages_to_keep = tail
    history = [
        *pair(guide(), call_id="skill_autoload_1"),
        user("Do not send mail"),
        {"role": "assistant", "content": "old evidence " * 5000},
        *pair("`skills/workflow/references/rules.md`: EXACT_RULE", action="get_ref", call_id="ref"),
    ]
    final = await comp.compress_history(history)
    assert loaded_skill_names(final) == ["workflow"]
    assert final[0]["skill_reloads"] == []
    sdk = _history_to_sdk_input(final)
    assert [m["call_id"] for m in sdk if m.get("type") == "function_call"] == ["skill_autoload_1", "ref"]
    assert [m["call_id"] for m in sdk if m.get("type") == "function_call_output"] == [
        "skill_autoload_1",
        "ref",
    ]
    assert json.dumps(sdk).count("EXACT_RULE") == 1
    transcript = str(comp._llm_client.chat.completions.create.await_args)
    assert "EXACT_GUIDE" not in transcript and "EXACT_RULE" not in transcript


async def test_tiny_guide_budget_drops_dependent_reference():
    comp = compressor(keep_skill_tokens=200)
    history = [
        user("task"),
        *pair(guide()),
        *pair("`skills/workflow/references/rules.md`: EXACT_RULE", action="get_ref", call_id="ref"),
    ]
    final = await comp.compress_history(history)
    assert "EXACT_RULE" not in json.dumps(final)
    assert not loaded_skill_names(final)
    assert len(final[0]["skill_reloads"]) == 2


async def test_latest_request_bound_and_repeated_compaction():
    comp = compressor()
    first = await comp.compress_history(large_history())
    assert first[0]["latest_request"].startswith("User requirements:")
    assert first[0]["latest_request"].endswith("NEVER DELETE THE FILE.")
    assert len(first[0]["latest_request"]) < 4050
    second = await comp.compress_history(first + [{"role": "assistant", "content": "new facts " * 3000}])
    assert second[0]["content"].count(REQUEST_MARK) == 1
    assert second[0]["latest_request"] == first[0]["latest_request"]
    assert REQUEST_MARK not in comp._render_message_for_summary(second[0])


@pytest.mark.parametrize("selection", ['["R7"]', "[]", '["R999"]'])
async def test_exact_resource_selection_with_latest_three_and_upload_batch(selection):
    client = AsyncMock(
        return_value=response(f"<summary>Done</summary><retained_refs>{selection}</retained_refs>")
    )
    comp = compressor(client)
    history = [dict(large_history()[0], attachments={"images": ["https://x/a", "https://x/b"]})]
    history.extend(
        {"role": "tool", "content": json.dumps({"file_url": f"https://x/out{i}?a=b"})} for i in range(5)
    )
    final = await comp.compress_history(history)
    client.assert_awaited_once()
    if "999" in selection:
        assert final is history
        return
    urls = {ref["url"] for ref in collect_assets(final)}
    expected = {"https://x/a", "https://x/b", *(f"https://x/out{i}?a=b" for i in (2, 3, 4))}
    if "R7" in selection:
        expected.add("https://x/out0?a=b")
    assert urls == expected
    assert "<retained_refs>" not in final[0]["content"]


async def test_reply_deadline_and_progress_one_row_per_attempt():
    comp = compressor(max_input_tokens=1550)
    comp.deadline = time.monotonic() + 10
    history = large_history()
    assert [row async for row in compact_at_turn_start(comp, history)] == [history]
    comp._llm_client.chat.completions.create.assert_not_awaited()
    comp.deadline = time.monotonic() + 90
    start, end, final = [row async for row in compact_at_turn_start(comp, history)]
    assert comp._llm_client.chat.completions.create.await_count > 1
    assert (start["code"], end["code"]) == (4, 5)
    assert json.loads(start["content"])["id"] == json.loads(end["content"])["id"]
    assert final is not history and "context_compaction" not in json.dumps(final)


async def test_closing_turn_progress_cancels_pending_summary():
    cancelled = asyncio.Event()

    async def slow(**kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    comp = compressor(slow)
    stream = compact_at_turn_start(comp, large_history())
    assert (await anext(stream))["code"] == 4
    await stream.aclose()
    assert cancelled.is_set() and comp.event_sink is None and not comp.compression_count


@pytest.mark.parametrize("session_id", ["thread", "team/thread"])
async def test_full_sdk_spill_recovery_progress_and_no_tool_replay(tmp_path, session_id):
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    huge = HugeTool()
    tools = [huge, WorkspaceFileTool(ws)]
    comp = compressor()
    comp.max_history_tokens = 300

    def script(turn, visible, inputs):
        if turn == 1:
            return [call("huge", "produce")]
        assert "LATE_EVIDENCE" not in json.dumps(inputs)
        assert f"sessions/{session_id}/.tool-results/" in json.dumps(inputs)
        assert "https://example.com/result-1.json" in json.dumps(inputs)
        return [final_message("ready")]

    agent = CompactingAgent(name="storage", model=ScriptedModel(script), tools=convert_tools(tools))
    session = SDKRunSession(agent, comp, [user("retrieve data")], tools, workspace=ws, session_id=session_id)
    session.start(
        lambda *a, **k: Runner.run_streamed(*a, **k, run_config=RunConfig(tracing_disabled=True)),
        agent,
        input="retrieve data",
        max_turns=3,
    )
    events = [e async for e in session.stream()]
    assert huge.calls == 1
    rows = [json.loads(e["content"]) for e in events if e["code"] in (4, 5)]
    assert sum(row["name"] == "context_compaction" for row in rows) == 2
    assert any(r["name"] == "huge" and r.get("artifacts") for r in rows)
    history = session.snapshot()
    assert "context_compaction" not in json.dumps(history)
    path = next(ref["url"] for ref in collect_assets(history) if ref["kind"] == "stored")
    pages, offset = [], 0
    while True:
        page = json.loads(await tools[1](WorkspaceReadParams(action="read", path=path, offset=offset)))
        pages.append(page["content"])
        if not page["truncated"]:
            break
        offset = page["next_offset"]
    assert len(pages) > 1 and json.loads("".join(pages))["evidence"].endswith("LATE_EVIDENCE")
    ws.history_save(session_id, {"conversation": history})
    restored = Workspace("restored", LocalFSBackend(tmp_path))
    restored.import_snapshot(ws.export_snapshot())
    assert restored.file_read(path) == "".join(pages)
    assert restored.history_load(session_id) == ws.history_load(session_id)
    assert restored.clear_sessions() == 1 and restored.file_read(path) is None
    nested = f"{session_id}/.tool-results/other"
    ws.history_save(nested, {"conversation": []})
    ws.history_del(session_id)
    assert ws.file_read(path) is None
    assert ws.history_load(nested) == {"conversation": []}


def test_nested_result_snapshot_rejects_traversal(tmp_path):
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    path = "sessions/team/../../elsewhere/.tool-results/" + "a" * 32 + ".txt"
    with pytest.raises(ValueError):
        ws.tool_result_path("team/../elsewhere", "a" * 32)
    with pytest.raises(ValueError, match="Invalid stored tool result path"):
        ws.import_snapshot({"tool_result_files": {path: "bad"}})
    assert not collect_assets(
        [{"role": "tool", "content": json.dumps({"stored_complete": True, "path": path})}]
    )


async def test_storage_failure_preview_is_explicit_and_never_claims_a_path(tmp_path, monkeypatch):
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    monkeypatch.setattr(ws, "file_write", lambda *args: (_ for _ in ()).throw(OSError("storage offline")))
    text = "start " + "\u4e2d" * 10000 + " finish"
    result = await project_result(ws, "one", text)
    assert len(result.encode()) <= settings.TOOL_RESULT_MAX_INLINE_BYTES
    receipt = json.loads(result)
    assert receipt["path"] is None and not receipt["stored_complete"]
    assert receipt["preview"].startswith("start") and receipt["preview"].endswith("finish")
    tools = convert_tools([HugeTool()])
    assert storage_tools(tools, ws, "one") is tools


async def test_failed_storage_reserves_preview_before_long_url(tmp_path, monkeypatch):
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    monkeypatch.setattr(settings, "TOOL_RESULT_MAX_INLINE_BYTES", 2048)
    monkeypatch.setattr(ws, "file_write", Mock(side_effect=OSError("offline")))
    body = json.dumps({"note": "IMPORTANT_RESULT", "file_url": "https://x/" + "x" * 1793, "data": "a" * 4000})
    result = await project_result(ws, "thread", body)
    assert len(result.encode()) <= 2048
    receipt = json.loads(result)
    assert not receipt["stored_complete"] and receipt["path"] is None
    assert "IMPORTANT_RESULT" in receipt["preview"] and receipt["preview"].endswith(body[-20:])


async def test_small_custom_window_bounds_summary_and_preserves_user_constraint(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_CONTEXT_WINDOWS", {"tiny": 34000})
    create = AsyncMock(return_value=response())
    comp = HistoryCompressor(
        async_client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    )
    comp.configure_budget("tiny", "system", [])
    history = [user("No external delivery"), {"role": "assistant", "content": "data " * 9000}]
    final = await comp.compress_history(history)
    assert final is not history and "No external delivery" in final[0]["content"]
    assert 0 < create.await_args.kwargs["max_completion_tokens"] <= comp.target_tokens
    assert comp.calculate_history_tokens(final) < comp.target_tokens


async def test_timeout_respects_reply_deadline_without_dropping_guides(monkeypatch):
    monkeypatch.setattr(settings, "COMPRESSION_MIN_SECONDS", 0)
    started = asyncio.Event()

    async def wait(**kwargs):
        started.set()
        await asyncio.Event().wait()

    comp = compressor(wait, timeout_seconds=20)
    history = [user("first"), *pair(guide()), user("second"), *large_history()]
    comp.deadline = time.monotonic() + 0.25
    result = await asyncio.wait_for(comp.compress_history(history), timeout=2)
    assert result is history and started.is_set()
    assert loaded_skill_names(result) == ["workflow"]
    assert not comp.compression_size(history)


async def test_storage_can_be_disabled_or_excluded_by_protocol(tmp_path, monkeypatch):
    ws = Workspace("alice", LocalFSBackend(tmp_path))
    tools = convert_tools([HugeTool(), WorkspaceFileTool(ws)])
    monkeypatch.setattr(settings, "TOOL_RESULT_STORAGE_ENABLED", False)
    assert storage_tools(tools, ws, "thread") is tools
    monkeypatch.setattr(settings, "TOOL_RESULT_STORAGE_ENABLED", True)
    wrapped = storage_tools(tools, ws, "thread")
    assert wrapped[0] is not tools[0] and wrapped[1] is tools[1]
    assert await project_result(ws, "thread", "small") == "small"
    assert not ws.file_list("sessions")


async def test_invalid_summary_does_not_replace_history_and_closes_progress():
    comp = compressor(AsyncMock(return_value=response("<summary>invalid")))
    history = large_history()
    start, end, original = [row async for row in compact_at_turn_start(comp, history)]
    assert original is history and start["code"] == 4 and end["code"] == 5
    assert "retained" in json.loads(end["content"])["result"]
    assert not comp.compression_count


@pytest.mark.parametrize("mode", ["fork", "tool_call", "invalid", "too_large"])
async def test_turn_start_fork_preserves_original_guides_and_falls_back_once(mode):
    history = [user("old"), *pair(guide()), user("last"), *large_history(), *large_history(), user("now")]
    original = json.dumps(history)
    comp = compressor(compression_threshold=0.5)
    comp.max_history_tokens = comp.calculate_history_tokens(history) + (0 if mode == "too_large" else 1500)
    comp.min_messages_to_keep = 1
    huge = HugeTool()

    def script(turn, tools, input):
        if mode == "tool_call":
            return [call("huge", "never-execute")]
        return [final_message("invalid" if mode == "invalid" else "<summary>Fork succeeded.</summary>")]

    model = ScriptedModel(script)
    model.get_response = AsyncMock(wraps=model.get_response)
    agent = CompactingAgent(name="worker", instructions="stable", model=model, tools=convert_tools([huge]))
    fork = await configure_initial_budget(agent, comp)
    start, end, final = [row async for row in compact_at_turn_start(comp, history, fork)]
    assert (start["code"], end["code"]) == (4, 5)
    assert json.dumps(history) == original and huge.calls == 0
    assert final[-1] == user("now") and "EXACT_GUIDE" not in str(final)
    assert model.turn == int(mode != "too_large")
    if model.turn:
        items = model.get_response.await_args.kwargs["input"]
        assert items[:-1] == _history_to_sdk_input(history)
        assert "last 1 messages" in items[-1]["content"]
    assert comp._llm_client.chat.completions.create.await_count == int(mode != "fork")
    assert ("Fork succeeded" in str(final)) == (mode == "fork")
