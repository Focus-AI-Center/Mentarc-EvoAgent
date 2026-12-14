"""Identify successfully loaded skill documents without trusting prose summaries."""

import json

from utils.context_assets import skill_location_context
from utils.skill_references import normalize_reference_path


def skill_request(args):
    """Use the same reference identity for the tool result and its reload hint."""
    if not isinstance(args, dict) or not isinstance(args.get("name"), str) or not args["name"]:
        return None
    request = {"action": args.get("action"), "name": args["name"]}
    if request["action"] == "get":
        return request
    if request["action"] == "get_ref" and isinstance(args.get("ref_filename"), str):
        try:
            request["ref_filename"] = normalize_reference_path(args["ref_filename"])
        except ValueError:
            return None
        return request
    return None


def has_main_guide(message, name):
    return str(message.get("content", "")).startswith(f"Skill document `{name}/SKILL.md`")


def skill_loads(history):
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
            if request := skill_request(args):
                calls[call.get("id")] = request
        if message.get("role") != "tool" or message.get("skill_unloaded"):
            continue
        args = calls.pop(message.get("tool_call_id"), None)
        if args is None:
            continue
        body = str(message.get("content", ""))
        name = args["name"]
        if has_main_guide(message, name) or (
            args["action"] == "get_ref" and body.startswith(f"`skills/{name}/references/")
        ):
            yield message, args


def loaded_skill_names(history):
    return list(
        dict.fromkeys(
            args["name"] for message, args in skill_loads(history) if has_main_guide(message, args["name"])
        )
    )


def unload_skill_documents(history, *, keep=None):
    """Project guide replacements without mutating the original history."""
    keep = keep or {}
    loads = {id(message): args for message, args in skill_loads(history)}
    result = []
    for message in history:
        if id(message) in keep:
            message = keep[id(message)]
        elif id(message) in loads:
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
    main = has_main_guide(message, args["name"])
    return args["name"], None if main else args.get("ref_filename")


def _reference_hint(name, filename):
    return f"[Reference unloaded. Reload with skill(action='get_ref', name={name!r}, ref_filename={filename!r}).]"


def _main_without_reference(message, args):
    """Project a first get_ref onto its original guide without inventing a second call."""
    if args["action"] != "get_ref" or message.get("skill_reference_unloaded"):
        return message
    name, filename = args["name"], args["ref_filename"]
    body = message["content"]
    # Ignore examples in the guide. Legacy results without the generated
    # location block are safe to split only when the delimiter is unique.
    marker = f"\n\n`skills/{name}/references/{filename}`:"
    start = body.find(skill_location_context(name) + "\n\nAvailable references (")
    if start < 0 and body.count(marker) != 1:
        return message
    boundary = body.find(marker, max(0, start))
    if boundary < 0:
        return message
    hint = _reference_hint(name, filename)
    return dict(message, content=body[:boundary] + "\n\n" + hint, skill_reference_unloaded=True)


def _turn_start(history, user_index):
    # Main and child agents insert auto-loaded guides just before the user.
    while user_index >= 2 and str(history[user_index - 1].get("tool_call_id", "")).startswith(
        "skill_autoload_"
    ):
        user_index -= 2
    return user_index


def retain_current_guides(history, cut, budget, count):
    """Keep whole guide pairs, preferring main documents and newer loads.

    The agent injects auto-loaded pairs immediately before the current user.
    Calls in a mixed parallel batch are extracted individually from the folded prefix.
    """
    if budget <= 0:
        return [], {}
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
            call = {"role": "assistant", "content": "", "tool_calls": [calls[msg["tool_call_id"]]]}
            pair = [call, msg]
            if key[1] is None:
                guide = _main_without_reference(msg, loads[id(msg)])
                if guide is not msg:
                    if index >= start:
                        candidates[key[0], loads[id(msg)]["ref_filename"]] = index, pair
                    pair = [call, guide]
            candidates[key] = index, pair
    chosen, keep, main = {}, {}, set()
    for (name, ref), (index, pair) in sorted(
        candidates.items(), key=lambda item: (item[0][1] is not None, -item[1][0])
    ):
        if ref is not None and name not in main:
            continue
        identity = id(history[index])
        # A later get_ref owns the reference and its reload state. Never restore
        # an older embedded copy just because it costs less than the hint.
        filename = loads[identity].get("ref_filename")
        newer = candidates.get((name, filename)) if ref is None and filename else None
        superseded = newer and newer[0] > index
        if superseded and pair[1].get("skill_reference_unloaded"):
            body = pair[1]["content"].removesuffix("\n\n" + _reference_hint(name, filename))
            pair = [pair[0], dict(pair[1], content=body)]
        size = count(pair)
        if size > budget and ref is None and pair[1] is not history[index] and not superseded:
            # A very short reference can cost less than the reload hint.
            pair = [pair[0], history[index]]
            size = count(pair)
        if identity in keep:
            # The combined result replaces the guide-only version in the same
            # transaction. Charge only the additional reference tokens.
            size -= count([pair[0], keep[identity]])
        if size > budget:
            continue
        budget -= size
        if ref is None:
            main.add(name)
        keep[identity] = pair[1]
        if index < cut:
            chosen[index] = pair
    return [m for index in sorted(chosen) for m in chosen[index]], keep
