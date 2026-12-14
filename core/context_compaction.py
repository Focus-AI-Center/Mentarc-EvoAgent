"""Step-boundary SDK compaction without restarting runs or replaying tools."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace

from agents import Agent, ModelTracing, RunConfig
from agents.run_context import RunContextWrapper

from configs import settings
from core.runtime.events import _attach_delivery_events
from core.runtime.history import _history_to_sdk_input, _sdk_result_to_history
from core.runtime.tool_output import storage_tools
from utils.context_budget import request_overhead
from utils.token_counter import count_tokens
from utils.usage import record_provider_usage


def _summary_fork(agent, compressor, instructions, tools):
    """Use this step's SDK settings without starting another tool execution loop."""

    async def summarize(history, prompt, limit):
        controller = agent.context_compaction
        result = controller.result if controller else None
        # Live SDK items preserve the exact tool calls and reasoning items of this run.
        items = result.to_input_list() if result is not None else _history_to_sdk_input(history)
        items = [*items, {"role": "user", "content": prompt}]
        required = count_tokens(json.dumps(items, ensure_ascii=False, default=str))
        cap = settings.COMPRESSION_MAX_INPUT_TOKENS
        if required > compressor.max_history_tokens or (
            cap is not None and required + request_overhead(instructions, tools) > cap
        ):
            return None
        model = agent.model
        if isinstance(model, str) or model is None:
            model = RunConfig().model_provider.get_model(model)
        compressor.start_progress()
        response = await model.get_response(
            system_instructions=instructions,
            input=items,
            model_settings=replace(agent.model_settings, max_tokens=limit, tool_choice="none"),
            tools=tools,
            output_schema=None,
            handoffs=[],
            tracing=ModelTracing.DISABLED,
            previous_response_id=None,
            conversation_id=None,
            prompt=None,
        )
        record_provider_usage(
            response,
            category="compression",
            model=agent.model if isinstance(agent.model, str) else agent.name,
        )
        return _summary_text(response)

    return summarize


def _summary_text(response):
    messages = [item for item in response.output if item.type != "reasoning"]
    if len(messages) != 1 or messages[0].type != "message" or messages[0].status != "completed":
        raise ValueError("Expected one completed summary message")
    if any(part.type != "output_text" for part in messages[0].content):
        raise ValueError("Expected text summary")
    return "".join(part.text for part in messages[0].content)


async def configure_initial_budget(agent, compressor):
    """Use the same ToolSearch gates, policy and instructions as the first SDK request."""
    context = RunContextWrapper(context=None)
    tools = await agent.get_all_tools(context)
    instructions = await agent.get_system_prompt(context)
    compressor.configure_budget(agent.model, instructions, tools)
    return _summary_fork(agent, compressor, instructions, tools)


@dataclass
class CompactingAgent(Agent):
    context_compaction: SDKContextCompaction | None = field(default=None, repr=False, compare=False)

    async def get_all_tools(self, run_context):
        # The SDK calls this after the preceding parallel tool batch completes and
        # before taking a fresh snapshot of schemas for the next model request.
        tools = await super().get_all_tools(run_context)
        if self.context_compaction:
            compressor = self.context_compaction.compressor
            instructions = await self.get_system_prompt(run_context)
            if hasattr(compressor, "configure_budget"):
                compressor.configure_budget(self.model, instructions, tools)
            fork = _summary_fork(self, compressor, instructions, tools)
            if await self.context_compaction.before_model(fork):
                tools = await super().get_all_tools(run_context)
                compressor.configure_budget(self.model, instructions, tools)
                compressor.check_history_limit(self.context_compaction.history)
            return storage_tools(tools, self.context_compaction.workspace, self.context_compaction.session_id)
        return tools


class SDKContextCompaction:
    def __init__(
        self,
        agent,
        compressor,
        history,
        tools,
        on_history=None,
        on_compacted=None,
        *,
        workspace=None,
        session_id=None,
    ):
        self.workspace, self.session_id = workspace, session_id
        self.compressor = compressor
        self.history = list(history)
        self.tools = tools
        self.result = None
        self.on_history = on_history
        self.on_compacted = on_compacted
        agent.context_compaction = self

    def bind(self, result):
        """Bind synchronously before the SDK's background task can run."""
        self.result = result

    def snapshot(self):
        history = _sdk_result_to_history(self.history, self.result) if self.result else list(self.history)
        _attach_delivery_events(history, self.tools)
        return history

    async def before_model(self, fork):
        if self.result is None:
            return
        current = self.snapshot()
        if not getattr(self.compressor, "compression_enabled", True):
            self.compressor.check_history_limit(current)
            return
        used = self.compressor.compression_size(current)
        if not used:
            return
        if self.compressor.compression_count and used < self.compressor.max_history_tokens:
            # A reloaded guide may cross the soft watermark. Give the next model
            # request a chance to use it while still below the full history budget.
            # Otherwise a large guide can be loaded and immediately removed forever.
            calls = [
                call
                for message in _sdk_result_to_history([], self.result)
                for call in message.get("tool_calls", [])
            ]
            if calls and all(self._is_guide_load(call) for call in calls):
                return
        compressed = await self.compressor.compress_history(current, fork=fork, used=used)
        if compressed is current:
            self.compressor.check_history_limit(current, used=used)
            return
        if self.on_compacted:
            self.on_compacted(current)
        self.history = compressed
        self.result.input = _history_to_sdk_input(compressed)
        # These completed items are now represented in history. Their queued SSE
        # events and raw responses remain intact, but must not be appended twice.
        self.result.new_items = []
        if self.on_history:
            self.on_history(compressed)
        return True

    @staticmethod
    def _is_guide_load(call):
        function = call.get("function", {})
        if function.get("name") not in ("skill", "skill_manager"):
            return False
        try:
            args = json.loads(function.get("arguments", "{}"))
        except (ValueError, TypeError):
            return False
        return isinstance(args, dict) and args.get("action") in ("get", "get_ref")
