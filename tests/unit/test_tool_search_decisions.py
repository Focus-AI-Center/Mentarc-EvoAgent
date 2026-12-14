"""Offline checks for choice requests, local shortcuts and deferred plugin construction."""

import json

import httpx
import pytest
from agents import Agent
from agents.run_context import RunContextWrapper
from openai import AsyncOpenAI
from pydantic import BaseModel

from configs import settings
from core import tool_search_decisions as decisions
from core.agent_compat import BaseTool, convert_tools
from core.plugins import PLUGIN_CLASSES, initialize_plugins
from core.runtime.tool_policy import WORKER_POLICY
from core.tool_search import configure_agent_tools
from tests.unit.test_tool_search import make_tool, search, visible
from tests.unit.test_tool_search_loading import invoke
from utils.usage import usage_scope

pytestmark = pytest.mark.asyncio


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setattr(settings, "TOOLSEARCH_ENABLED", True)
    monkeypatch.setattr(settings, "TOOL_SEARCH_RERANK", "decisions")
    monkeypatch.setattr(settings, "TOOL_SEARCH_DECISIONS_MAX_CANDIDATES", 80)
    calls = []
    answer = {"name": "tool", "type": "choice", "choice": "orders"}

    def respond(request):
        calls.append((request.url.path, json.loads(request.content)))
        if answer["choice"] == "timeout":
            raise httpx.ReadTimeout("offline")
        return httpx.Response(200, json={"answers": [answer], "usage": {"input_tokens": 125}})

    monkeypatch.setattr(
        decisions,
        "_create_async_client",
        lambda: AsyncOpenAI(
            api_key="offline",
            base_url="https://offline.test/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ),
    )
    return calls, answer


async def test_choice_recovers_zero_overlap_respects_policy_and_reports_usage(gateway):
    calls, answer = gateway
    answer["probabilities"] = [
        {"value": "invoices", "probability": 0.1},
        {"value": "tax", "probability": 0.09},
    ]

    async def private(ctx, agent):
        return False

    agent = Agent(
        name="worker",
        tools=[
            make_tool("orders", "List purchases"),
            make_tool("invoices"),
            make_tool("tax"),
            make_tool("ask_user_question"),
            make_tool("blocked", enabled=False),
            make_tool("private", enabled=private),
        ],
    )
    await configure_agent_tools(agent, policy=WORKER_POLICY)
    overview = agent.tools[0].description
    assert "orders: List purchases" in overview
    assert all(name not in overview for name in ("blocked", "private", "ask_user_question"))
    with usage_scope() as usage:
        result = await search(agent, "mes commandes")
    assert [t["name"] for t in result["tools"]] == ["orders", "invoices"]
    assert usage.snapshot()["usage_by_category"]["tool_search_decisions"]["input_tokens"] == 125
    ((path, body),) = calls
    assert path == "/v1/decisions" and body["model"] == settings.TOOL_SEARCH_DECISIONS_MODEL
    assert body["input"] == "mes commandes"
    (question,) = body["questions"]
    assert question["type"] == "choice" and question["name"] == "tool"
    assert {item["value"] for item in question["choices"]} == {"orders", "invoices", "tax", "__none__"}


@pytest.mark.parametrize(
    "choice,score,expected",
    [
        ("timeout", 0, ["orders"]),
        ("invalid", 0, ["orders"]),
        ("__none__", 0.249, []),
        ("__none__", 0.25, ["orders"]),
        ("__none__", -1, ["orders"]),
    ],
)
async def test_failure_falls_back_once_and_none_is_distinct(gateway, choice, score, expected):
    calls, answer = gateway
    answer.update(choice=choice, probabilities=[{"value": "orders", "probability": score}])
    agent = Agent(name="test", tools=[make_tool("orders", "Find purchase records")])
    await configure_agent_tools(agent)
    result = await search(agent, "purchase")
    assert len(calls) == 1
    assert [tool["name"] for tool in result["tools"]] == expected


async def test_large_catalog_limits_choices_to_best_local_matches(gateway, monkeypatch):
    calls, _ = gateway
    monkeypatch.setattr(settings, "TOOL_SEARCH_DECISIONS_MAX_CANDIDATES", 1)
    agent = Agent(name="test", tools=[make_tool("orders", "Postal search"), make_tool("unrelated")])
    await configure_agent_tools(agent)
    await search(agent, "postal")
    assert [c["value"] for c in calls[0][1]["questions"][0]["choices"]] == ["orders", "__none__"]
    assert not (await search(agent, "unmatched"))["tools"]
    assert len(calls) == 1


async def test_exact_queries_and_name_only_plugins_skip_reranking(gateway, monkeypatch):
    calls, _ = gateway

    class PrivatePlugin(BaseTool):
        name = "delivery"
        description = "Send purchase results"
        param_anno = Empty
        tool_search_name_only = True

    monkeypatch.setitem(PLUGIN_CLASSES, "delivery", PrivatePlugin)
    tools = convert_tools(initialize_plugins(["delivery"], defer=True))
    agent = Agent(name="test", tools=tools + [make_tool("orders", "delivery")])
    await configure_agent_tools(agent)
    assert [item["name"] for item in (await search(agent, "DELIVERY"))["tools"]] == ["delivery"]
    await invoke(agent, {"names": ["orders", "unknown"]})
    assert not calls
    await search(agent, "purchase")
    choices = calls[0][1]["questions"][0]["choices"]
    assert [row["value"] for row in choices] == ["orders", "__none__"]


class Empty(BaseModel):
    pass


async def test_initialization_occurs_after_budget_check_once_and_never_executes(gateway, monkeypatch):
    created, executed = [], []

    class Probe(BaseTool):
        name = "orders"
        description = "List orders"
        param_anno = Empty

        def __init__(self, **kwargs):
            created.append(kwargs["user_id"])
            if len(created) == 1:
                raise RuntimeError("temporarily unavailable")

        async def __call__(self, params):
            executed.append(True)
            return "ok"

    monkeypatch.setitem(PLUGIN_CLASSES, "orders", Probe)
    agent = Agent(
        name="test", tools=convert_tools(initialize_plugins(["orders"], defer=True, user_id="alice"))
    )
    catalog = await configure_agent_tools(agent)
    catalog.search_limit = 1
    assert (await search(agent, "orders"))["tools"][0]["reason"] == "schema_too_large"
    assert not created
    catalog.search_limit = 24000
    failed = await search(agent, "orders")
    assert failed["tools"][0]["reason"] == "initialization_failed"
    assert failed["schema_budget"]["active_used"] == 0
    assert "orders" not in await visible(agent)
    for _ in range(2):
        assert (await search(agent, "orders"))["tools"][0]["loaded"]
    assert created == ["alice", "alice"] and not executed
    tool = next(t for t in agent.tools if t.name == "orders")
    assert await tool.on_invoke_tool(RunContextWrapper(context=None), "{}") == "ok"
    assert len(created) == 2 and executed == [True]
