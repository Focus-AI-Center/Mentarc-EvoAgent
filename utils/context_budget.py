"""Resolve main and summary budgets independently, including gateway aliases."""

import json
import re

from configs import settings
from utils.token_counter import count_tokens

# Published model context windows. Only a dated snapshot inherits its base model's window.
_WINDOWS = {
    "gpt-5.2": 400_000,
    "gpt-5.4-mini": 400_000,
    "gpt-5.4": 1_050_000,
    "gpt-4.1": 1_047_576,
    "gpt-4o": 128_000,
}
MODEL_OUTPUT_TOKENS = 16_000


class ContextBudgetError(ValueError):
    """The configured model window cannot accommodate a request."""


def model_window(model):
    if not isinstance(model, str):
        return None
    base = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model)
    overrides = settings.MODEL_CONTEXT_WINDOWS
    window = overrides.get(model, overrides.get(base, _WINDOWS.get(base)))
    if window is not None and (type(window) is not int or window <= 0):
        raise ContextBudgetError(f"Invalid context window for {model}")
    return window


def summary_input_limit(model, output_tokens):
    window = model_window(model)
    available = window - output_tokens - settings.CONTEXT_SAFETY_TOKENS if window else None
    limit = settings.COMPRESSION_MAX_INPUT_TOKENS
    if limit is None:
        return available if available is not None else 32_000
    return min(limit, available) if available is not None else limit


def request_overhead(instructions, tools):
    # The runtime passes the SDK's enabled schemas, including ToolSearch itself.
    schemas = []
    for tool in tools:
        params = getattr(tool, "param_anno", None)
        schema = params.model_json_schema() if params else getattr(tool, "params_json_schema", {})
        schemas.append(
            {
                "type": "function",
                "name": tool.name,
                "description": getattr(tool, "description", ""),
                "parameters": schema,
                "strict": getattr(tool, "strict_json_schema", False),
            }
        )
    return count_tokens(instructions or "") + count_tokens(
        json.dumps(schemas, ensure_ascii=False, default=str)
    )


def history_budget(model, instructions, tools, output_tokens=MODEL_OUTPUT_TOKENS):
    window = model_window(model) if settings.CONTEXT_WINDOW_MODE == "auto" else None
    if not window:
        return settings.MAX_HISTORY_TOKENS
    overhead = request_overhead(instructions, tools)
    available = window - overhead - output_tokens - settings.CONTEXT_SAFETY_TOKENS
    if available <= 0:
        raise ContextBudgetError("No room for history after reserving instructions, tools and output")
    return available
