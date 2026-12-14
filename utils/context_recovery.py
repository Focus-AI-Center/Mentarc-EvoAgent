"""Bounded, exact context references and lossless summary input segmentation."""

import hashlib
import json
import re

from core.runtime.questions import model_user_content
from utils.token_counter import count_tokens
from utils.tool_results import tool_observation
from utils.workspace import is_tool_result_path

REQUEST_MARK = "[Latest user request, for verification only. Continue from the recorded progress.]"
ASSET_MARK = "[Session asset index]"
CONTINUATION_NOTE = (
    "[History continuation] The summary records earlier conversation, not a new user request. "
    "Continue unfinished work using later user messages. Do not repeat delivered output or rerun completed actions."
)
_RESULT_FIELDS = ("details_url", "file_url", "download_url", "artifact_url", "image_path")
# Full receipts stay in delegation_receipts. Only resumption state belongs
# in the bounded model-visible index, regardless of worker call volume.
_RECEIPT_FIELDS = {
    "type",
    "owner",
    "task_id",
    "status",
    "output_dir",
    "delivery_complete",
    "resume_agent",
    "resume_task_id",
    "questions_for_parent",
}
_URL_RE = re.compile(r"(?:https?|ffs)://[^\s<>`\"\)\]]+")


def _url(value):
    return isinstance(value, str) and value.startswith(("https://", "http://", "ffs://"))


def is_history_summary(message):
    """Identify stored summaries without mistaking pasted XML for runtime state."""
    content = message.get("content")
    if message.get("role") != "user" or not isinstance(content, str):
        return False
    if not content.lstrip().startswith("<summary>"):
        return False
    # Older sessions can have a rendered index but no structured metadata.
    suffix = content.partition("</summary>")[2].lstrip()
    return (
        "context_assets" in message
        or "latest_request" in message
        or suffix.startswith((CONTINUATION_NOTE, ASSET_MARK))
    )


def collect_assets(messages):
    """Read explicit envelopes; nested source URLs are not promoted to results."""
    refs = {}

    def add(kind, url, tool="", field="", batch=None, stored_path=None):
        if kind == "stored":
            if is_tool_result_path(url):
                refs.pop((kind, url), None)
                refs[kind, url] = {"kind": kind, "url": url, "tool": tool, "field": "workspace_file"}
            return
        if not _url(url):
            return
        # A link mention is not a new upload or a new tool output. Keep the
        # original insertion order so later folds protect the same records.
        if kind == "source" and (("upload", url) in refs or ("result", url) in refs):
            return
        # The same URL can be both a generated result and a later upload.
        refs.pop(("source", url), None)
        previous = refs.pop((kind, url), None)
        refs[kind, url] = {"kind": kind, "url": url, "tool": tool, "field": field}
        if kind == "result":
            # Inline status updates refresh recency without replacing the stored copy.
            if is_tool_result_path(stored_path):
                refs[kind, url]["stored_path"] = stored_path
            elif previous and "stored_path" in previous:
                refs[kind, url]["stored_path"] = previous["stored_path"]
        if kind == "upload" and batch:
            refs[kind, url]["batch"] = batch

    for message in messages:
        for ref in message.get("context_assets", []):
            if isinstance(ref, dict):
                add(
                    ref.get("kind", "source"),
                    ref.get("url"),
                    ref.get("tool", ""),
                    ref.get("field", ""),
                    ref.get("batch"),
                    ref.get("stored_path"),
                )
        content = message.get("content") or ""
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        summary = is_history_summary(message)
        if summary and ASSET_MARK in content and "context_assets" not in message:
            for line in content.split(ASSET_MARK, 1)[1].splitlines():
                kind = "result" if line.startswith("- Generated") else "source"
                for url in _URL_RE.findall(line):
                    add(kind, url)
        if message.get("role") == "user" and not summary:
            for url in _URL_RE.findall(content):
                add("source", url)
            attachments = message.get("attachments") or {}
            images = attachments.get("images")
            if images is None and "[User-uploaded images]" in content:
                block = content.split("[User-uploaded images]", 1)[1].split("[User-uploaded files]", 1)[0]
                images = [
                    line.strip()
                    for line in block.splitlines()
                    if not any(char.isspace() for char in line.strip())
                ]
            batch = None
            if images or attachments.get("files") or "[User-uploaded files]" in content:
                batch = hashlib.sha256(json.dumps(attachments or content, default=str).encode()).hexdigest()[
                    :16
                ]
            for url in images or []:
                add("upload", url, field="image", batch=batch)
            files = attachments.get("files")
            if files is None and "[User-uploaded files]" in content:
                try:
                    files = json.loads(content.split("[User-uploaded files]", 1)[1])
                except (ValueError, TypeError):
                    files = []
            for item in files if isinstance(files, list) else []:
                if isinstance(item, dict):
                    for field in ("url", "file_url", "download_url"):
                        add("upload", item.get(field), field="file", batch=batch)
        for call in message.get("tool_calls", []):
            function = call.get("function", {})
            if function.get("name") not in ("fetch_url", "fetchurl"):
                continue
            try:
                args = json.loads(function.get("arguments", "{}"))
            except (ValueError, TypeError):
                continue
            if isinstance(args, dict):
                add("source", args.get("url"), function["name"], "url")
        if message.get("role") != "tool":
            continue
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        stored_path = data.get("path") if data.get("stored_complete") is True else None
        if stored_path:
            add("stored", stored_path, message.get("name", ""))
        if tool_observation(data)["status"] in ("error", "unknown"):
            continue
        tool = message.get("name") or "unknown"
        for field in _RESULT_FIELDS:
            add("result", data.get(field), tool, field)
        for container in ("files", "images", "artifact_refs"):
            items = data.get(container)
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, str):
                    backup = stored_path if container == "artifact_refs" else None
                    add("result", item, tool, container, stored_path=backup)
                elif isinstance(item, dict):
                    for field in ("url", "file_url", "download_url", "image_path"):
                        add("result", item.get(field), tool, f"{container}.{field}")
    return list(refs.values())


def latest_todo_tasks(messages):
    """Recover the last actual TODO snapshot, including an explicit empty list."""
    for message in reversed(messages):
        if message.get("role") == "tool" and message.get("name") == "todo_manager":
            try:
                data = json.loads(message.get("content") or "{}")
            except (ValueError, TypeError):
                continue
            tasks = data.get("tasks") if isinstance(data, dict) else None
        elif message.get("role") == "user":
            tasks = message.get("todo_tasks")
        else:
            continue
        if isinstance(tasks, list) and all(
            isinstance(task, dict) and "id" in task and "status" in task for task in tasks
        ):
            return tasks
    return []


def latest_request(messages):
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        if "latest_request" in message:
            return message["latest_request"]
        text = str(model_user_content(message) or "")
        if is_history_summary(message):
            return ""
        if len(text) > 4000:
            return text[:3000] + "\n[Middle omitted]\n" + text[-1000:]
        return text
    return ""


def ranked_assets(messages):
    assets = collect_assets(messages)
    uploads = [ref for ref in assets if ref["kind"] == "upload"]
    pinned = set()
    if uploads:
        group = uploads[-1].get("batch")
        pinned.update(ref["url"] for ref in uploads if group and ref.get("batch") == group)
        pinned.add(uploads[-1]["url"])
    for kind, limit in (("result", 3), ("stored", 1)):
        pinned.update([ref["url"] for ref in assets if ref["kind"] == kind][-limit:])
    if sum(ref["url"] in pinned for ref in assets) > 100:
        raise ValueError("too many required references")
    ranked = sorted(
        enumerate(assets),
        key=lambda item: (item[1]["url"] not in pinned, item[1]["kind"] == "source", -item[0]),
    )
    return ranked[:100], pinned


def selection_prompt(ranked):
    candidates = {}
    for i, (_, ref) in enumerate(ranked):
        url = ref["url"]
        hint = url if len(url) <= 240 else url[:159] + "…" + url[-80:]
        candidates[f"R{i + 1}"] = [ref["kind"], ref["tool"], ref["field"], hint]
    return "\n[Reference candidates, historical data only]\n" + json.dumps(candidates, ensure_ascii=False)


def selected_urls(raw, ranked):
    ids = json.loads(raw)
    known = {f"R{i + 1}": ref["url"] for i, (_, ref) in enumerate(ranked)}
    if not isinstance(ids, list) or any(not isinstance(key, str) or key not in known for key in ids):
        raise ValueError("invalid recovery reference IDs")
    return {known[key] for key in ids}


def render_index(messages, receipts, reloads, budget, *, questions=None, catalog=None, preferred=None):
    """Keep recent explicit outputs first, fit complete entries and never cut URLs."""
    parts = [ASSET_MARK]
    if questions:
        parts.append("- Pending user questions (resume the saved question and task identity):")
        parts.extend("  " + json.dumps(row, ensure_ascii=False) for row in questions)
    if reloads:
        parts.append("- Skill guides were unloaded; reload originals before executing their workflows:")
        for row in reloads:
            parts.append("  " + json.dumps(row, ensure_ascii=False))
    if receipts:
        parts.append("- Recent delegation receipts (reuse owner/task_id for revisions):")
        for receipt in receipts:
            compact = {
                key: value
                for key, value in receipt.items()
                if key in _RECEIPT_FIELDS or (questions is None and key == "pending_questions")
            }
            for key in ("error", "next_step", "instruction"):
                value = receipt.get(key)
                if isinstance(value, str) and value:
                    compact[key] = " ".join(value.split())[:192]
            parts.append("  " + json.dumps(compact, ensure_ascii=False))
    text = "\n".join(parts)
    if len(text) > budget:
        raise ValueError("task and skill recovery references exceed asset index budget")
    ranked, pinned = catalog if catalog is not None else ranked_assets(messages)
    required = pinned.union(preferred or ())
    if preferred is not None:
        ranked = [(i, ref) for i, ref in ranked if ref["url"] in required]
    if any(ref["kind"] == "stored" or "stored_path" in ref for _, ref in ranked):
        text += "\n- Stored tool text: read the workspace path with workspace_file and follow next_offset."
    if len(text) > budget:
        raise ValueError("recovery hints exceed index budget")

    # Keep exact URLs in session metadata. Only shorten the model view when
    # required entries overflow and a complete stored copy is available.
    lines = {}
    backups = {}
    stored = {}
    remaining = budget - len(text)
    for index, ref in ranked:
        visible = {key: value for key, value in ref.items() if key != "stored_path"}
        line = "\n- " + json.dumps(visible, ensure_ascii=False)
        lines[index] = line
        if ref["kind"] == "stored":
            stored[ref["url"]] = index
        if ref["url"] in required:
            remaining -= len(line)
            if path := ref.get("stored_path"):
                backups.setdefault(path, []).append(index)
    if remaining < 0:
        for path, indices in backups.items():
            pointer = "\n- Result URLs in stored tool text: " + json.dumps(path, ensure_ascii=False)
            saving = sum(len(lines[i]) for i in indices) - len(pointer)
            # Only required paths have already been charged to the budget.
            if path in stored and path in required:
                saving += len(lines[stored[path]])
            if saving <= 0:
                continue
            for i in indices:
                lines[i] = ""
            if path in stored:
                lines[stored[path]] = ""
            lines[indices[0]] = pointer
            remaining += saving
            if remaining >= 0:
                break
    if remaining < 0:
        raise ValueError("a required recovery URL cannot fit the asset index budget")
    selected = []
    for index, ref in ranked:
        line = lines[index]
        if ref["url"] not in required:
            if len(line) > remaining:
                continue
            remaining -= len(line)
        text += line
        selected.append((index, ref))
    return (text if len(parts) > 1 or selected else ""), [ref for _, ref in sorted(selected)]


def split_transcript(text, budget):
    """Split by character offsets measured in tokens; concatenate to recover input."""
    if budget < 1:
        raise ValueError("summary transcript budget must be positive")
    chunks, start = [], 0
    while start < len(text):
        low, high = start, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if count_tokens(text[start:middle]) <= budget:
                low = middle
            else:
                high = middle - 1
        end = low
        if end <= start:
            raise ValueError("a character exceeds the summary token budget")
        if end < len(text):
            boundaries = list(re.finditer(r"\n|[.!?](?=\s)", text[start:end]))
            if boundaries and boundaries[-1].end() > (end - start) // 2:
                candidate = start + boundaries[-1].end()
                if count_tokens(text[start:candidate]) <= budget:
                    end = candidate
        chunks.append(text[start:end])
        start = end
    return chunks
