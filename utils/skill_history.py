"""Identify successfully loaded skill documents without trusting prose summaries."""

import json


def skill_loads(history, *, include_unloaded=False):
    """Yield (result message, arguments) for intact skill get/get_ref pairs."""
    calls = {}
    for message in history:
        for call in message.get("tool_calls", []):
            function = call.get("function", {})
            if function.get("name") not in ("skill", "skill_manager"):
                continue
            try:
                args = json.loads(function.get("arguments", "{}"))
            except (ValueError, TypeError):
                continue
            if isinstance(args, dict) and args.get("action") in ("get", "get_ref") and args.get("name"):
                calls[call.get("id")] = args
        if message.get("role") != "tool" or (message.get("skill_unloaded") and not include_unloaded):
            continue
        args = calls.pop(message.get("tool_call_id"), None)
        if args is None:
            continue
        body = str(message.get("content", ""))
        name = args["name"]
        if (
            (include_unloaded and message.get("skill_unloaded"))
            or f"Skill document `{name}/SKILL.md`" in body
            or (args["action"] == "get_ref" and f"`skills/{name}/references/" in body)
        ):
            yield message, args


def loaded_skill_names(history):
    return list(
        dict.fromkeys(
            args["name"]
            for message, args in skill_loads(history)
            if f"Skill document `{args['name']}/SKILL.md`" in str(message.get("content", ""))
        )
    )


def unload_skill_documents(history, *, keep=()):
    """Replace original guides before any truncation or LLM summarization."""
    loads = {id(message): args for message, args in skill_loads(history)}
    result = []
    for message in history:
        if id(message) in loads and id(message) not in keep:
            args = loads[id(message)]
            message = dict(
                message,
                skill_unloaded=True,
                content=(
                    "[Skill instructions unloaded by context compression. "
                    f"Reload the original guide with skill(action='get', name={args['name']!r})"
                    + (
                        f", then skill(action='get_ref', name={args['name']!r}, "
                        f"ref_filename={args.get('ref_filename', '')!r})"
                        if args["action"] == "get_ref"
                        else ""
                    )
                    + ". Do not execute this workflow from a summary.]"
                ),
            )
        result.append(message)
    return result


def _guide_key(message, args):
    main = f"Skill document `{args['name']}/SKILL.md`" in str(message.get("content", ""))
    return args["name"], None if main else args.get("ref_filename")


def _turn_start(history, user_index):
    # Main and child agents insert auto-loaded guides just before the user.
    while user_index >= 2 and str(history[user_index - 1].get("tool_call_id", "")).startswith(
        "skill_autoload_"
    ):
        user_index -= 2
    return user_index


def clear_old_guides(history):
    """Replace old/duplicate guides without splitting any tool transaction."""
    users = [i for i, msg in enumerate(history) if msg.get("role") == "user"]
    start = _turn_start(history, users[-2]) if len(users) >= 2 else 0
    latest = {_guide_key(m, a): id(m) for m, a in skill_loads(history)}
    keep = {id(m) for m in history[start:]} & set(latest.values())
    for (name, ref), identity in latest.items():
        if ref and identity in keep:
            main = latest.get((name, None))
            if main is None:
                keep.discard(identity)
            else:
                keep.add(main)
    return unload_skill_documents(history, keep=keep)


def retain_current_guides(history, cut, budget, count):
    """Keep whole guide pairs, preferring main documents and newer loads.

    The agent injects auto-loaded pairs immediately before the current user.
    Calls in a mixed parallel batch are extracted individually from the folded prefix.
    """
    if budget <= 0:
        return [], set()
    start = next((i for i in reversed(range(len(history))) if history[i].get("role") == "user"), 0)
    start = _turn_start(history, start)
    calls = {}
    loads = {id(m): args for m, args in skill_loads(history)}
    active = {loads[id(m)]["name"] for m in history[start:] if id(m) in loads}
    candidates = {}
    for index, msg in enumerate(history):
        for call in msg.get("tool_calls", []):
            calls[call.get("id")] = call
        if id(msg) in loads:
            key = _guide_key(msg, loads[id(msg)])
            # A get_ref on a restored skill returns only the reference. Its
            # main document may have been loaded several turns earlier.
            if index < start and (key[0] not in active or key[1] is not None):
                continue
            pair = [{"role": "assistant", "content": "", "tool_calls": [calls[msg["tool_call_id"]]]}, msg]
            candidates[key] = index, pair
    chosen, keep, main = [], set(), set()
    for (name, ref), (index, pair) in sorted(
        candidates.items(), key=lambda item: (item[0][1] is not None, -item[1][0])
    ):
        if ref is not None and name not in main:
            continue
        size = count(pair)
        if size > budget:
            continue
        budget -= size
        if ref is None:
            main.add(name)
        keep.add(id(pair[1]))
        if index < cut:
            chosen.append((index, pair))
    return [m for _, pair in sorted(chosen) for m in pair], keep
