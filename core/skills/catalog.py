"""Bounded skill discovery and shared rendering for explicit and automatic loads."""

import re

from configs import settings
from utils.context_assets import skill_location_context
from utils.token_counter import count_tokens

_HINT = (
    "Load applicable guides with skill(action='get', name=...). Prefer personal methods for matching tasks. "
    "Use skill(action='list', query=...) to find omitted skills, or supply name to browse children."
)


def render_catalog(skills, query="", *, listing=False, offset=0):
    """Keep complete names and stable ordering. Listing searches across all skill sources."""
    terms = set(re.findall(r"\w+", query[:3000].casefold())) if query else set()
    rows = []
    for skill in skills:
        builtin = skill.source == "builtin"
        text = " ".join([skill.name, skill.description, *skill.triggers, *skill.tags]).casefold()
        score = sum(term in text for term in terms)
        if listing and terms and not score:
            continue
        detail = " ".join(skill.description.split())
        if skill.triggers:
            detail += " (" + ", ".join(skill.triggers) + ")"
        if len(detail) > 240:
            detail = detail[:237] + "..."
        rows.append((builtin, skill.name, detail, score))
    if not rows:
        return "No matching skills." if listing else ""
    # Browse pages in relevance order; reserve the stable built-in prefix in prompts.
    rows.sort(key=lambda r: (-r[3], r[1]) if listing else (not r[0], -r[3] if not r[0] else 0, r[1]))
    total = len(rows)
    rows = rows[offset:]
    if not rows:
        return "No more skills."

    def render(n):
        sections = []
        for builtin, title in ((True, "Built-in skills"), (False, "Personal skills")):
            lines = sorted(f"- **{name}**: {detail}" for own, name, detail, _ in rows[:n] if own == builtin)
            if lines:
                sections.append("## " + title + "\n" + "\n".join(lines))
        if listing:
            if offset + n < total:
                sections.append(f"Repeat list with the same filters and offset={offset + n}.")
        else:
            sections.append(f"Showing {n}/{total} skills. " + _HINT)
        return "\n\n" + "\n\n".join(sections)

    budget = settings.SKILL_CATALOG_TOKEN_BUDGET
    full = render(len(rows))
    if count_tokens(full) <= budget:
        return full
    low, high = 0, len(rows)
    while low < high:
        mid = (low + high + 1) // 2
        if count_tokens(render(mid)) <= budget:
            low = mid
        else:
            high = mid - 1
    if low == 0:
        # Even a short description can exceed a small token budget in some scripts.
        builtin, name, _, score = rows[0]
        rows[0] = builtin, name, "...", score
        minimal = render(1)
        if count_tokens(minimal) <= budget:
            return minimal
        if listing:
            return f"Entry exceeds the catalog budget. Continue with offset={offset + 1}."
    return render(low)


def render_guide(skill, filenames):
    content = f"Skill document `{skill.name}/SKILL.md`:\n\n```markdown\n{skill.instructions}\n```"
    content += f"\n\n{skill_location_context(skill.name)}"
    if filenames:
        content += f"\n\nAvailable references ({len(filenames)}):"
        for filename in filenames:
            content += (
                f"\n- `{filename}` -> skill(action='get_ref', name={skill.name!r}, ref_filename={filename!r})"
            )
    if skill.runtime_required_tools:
        content += f"\n\nRequired tools: {', '.join(skill.runtime_required_tools)}"
    return content
