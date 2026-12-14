"""Publish one transient progress row per actual summary across all fragments."""

import asyncio
import json

PROGRESS_NAME = "context_compaction"


def progress_event(row_id, committed):
    row = {"name": PROGRESS_NAME, "id": row_id}
    if committed is None:
        row["arguments"] = "{}"
        code = 4
    else:
        row["result"] = "Context compacted" if committed else "Original history retained"
        code = 5
    return {"code": code, "content": json.dumps(row)}


async def compact_at_turn_start(compressor, history, fork=None):
    """Stream progress while the SDK event channel is not yet running."""
    used = compressor.compression_size(history)
    if not used:
        yield history
        return
    queue = asyncio.Queue()
    compressor.event_sink = lambda key, result: queue.put_nowait(progress_event(key, result))
    task = asyncio.create_task(compressor.compress_history(history, fork=fork, used=used))
    task.add_done_callback(lambda _: queue.put_nowait(None))
    try:
        while (event := await queue.get()) is not None:
            yield event
        yield await task
    finally:
        compressor.event_sink = None
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
