"""Project large text results to a workspace receipt before SDK history is built."""

import json
from dataclasses import replace
from uuid import uuid4

from agents import FunctionTool

from configs import settings
from utils.logger import logger
from utils.tool_results import tool_observation
from utils.ws_call import ws_call

# These outputs are instructions, pagination, or protocols parsed by the runtime.
_INLINE = {
    "skill",
    "skill_manager",
    "workspace_file",
    "toolsearch",
    "ask_user_question",
    "todo_manager",
    "schedule_manager",
    "sub_agent",
    "worker",
    "worker_status",
    "html_render",
}


class ProjectedResult(str):
    """Keep the normal event preview separate from the model-visible string."""


def _receipt(text, path, limit):
    observation = tool_observation(text)
    data = {
        "status": observation["status"],
        "is_error": observation["is_error"],
        "stored_complete": path is not None,
        "path": path,
        "bytes": len(text.encode()),
        "retrieval_hint": (
            "Preview only. Use workspace_file(action='read', path=path, offset=0) and follow next_offset."
            if path
            else "Storage failed. Only this preview is available. Request smaller pages if possible."
        ),
    }
    if observation["is_error"]:
        data["error"] = observation["error"][:120]
    # Reserve space for the newest three complete URLs before filling the
    # optional reference allowance. Recovery expects chronological order.
    artifacts = []
    available = limit - len(json.dumps(dict(data, artifact_refs=[], preview=""), ensure_ascii=False).encode())
    if path is None:
        # Without a stored copy the preview is the only recoverable text.
        available -= limit // 4
    used = 0
    for index, item in enumerate(reversed(observation["artifacts"])):
        if len(artifacts) >= 100:
            break
        allowance = available if index < 3 else min(available, limit // 3 - 2)
        size = len(json.dumps(item["url"], ensure_ascii=False).encode()) + (2 if artifacts else 0)
        if used + size <= allowance:
            artifacts.append(item["url"])
            used += size
    if artifacts:
        data["artifact_refs"] = artifacts[::-1]
    size = limit // 16
    while True:
        data["preview"] = text[:size] + "\n...\n" + text[-size:] if size else ""
        encoded = json.dumps(data, ensure_ascii=False)
        if len(encoded.encode()) <= limit or not size:
            break
        size //= 2
    result = ProjectedResult(encoded)
    result.display = text[:1000]
    result.observation = observation
    return result


async def project_result(workspace, session_id, text):
    limit = settings.TOOL_RESULT_MAX_INLINE_BYTES
    if not isinstance(text, str) or len(text.encode()) <= limit:
        return text
    try:
        path = workspace.tool_result_path(session_id, uuid4().hex)
        await ws_call(workspace, "file_write", path, text)
    except Exception as exc:
        logger.warning("Tool result not stored ({})", type(exc).__name__)
        path = None
    return _receipt(text, path, limit)


def storage_tools(tools, workspace, session_id):
    """Wrap only the current request's enabled tools, including newly granted tools."""
    if (
        not settings.TOOL_RESULT_STORAGE_ENABLED
        or workspace is None
        or not any(tool.name == "workspace_file" for tool in tools)
    ):
        return tools

    def wrap(tool):
        if not isinstance(tool, FunctionTool) or tool.name in _INLINE:
            return tool

        async def invoke(ctx, args):
            text = await tool.on_invoke_tool(ctx, args)
            return await project_result(workspace, session_id, text)

        return replace(tool, on_invoke_tool=invoke)

    return [wrap(tool) for tool in tools]
