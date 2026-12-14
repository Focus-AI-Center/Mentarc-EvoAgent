"""Keep original skill guides and their dynamically granted tools together."""

from core.agent_compat import convert_tools
from core.plugins import _normalize_plugin_name, initialize_plugins
from core.skills import skill_from_md
from core.skills.catalog import render_guide
from utils.skill_history import has_main_guide, loaded_skill_names, skill_loads
from utils.tool_names import canonical_tool_name
from utils.ws_call import ws_call


class SkillToolMounter:
    def __init__(self, tools, *, user_id, session_id, workspace, policy=None, plugin_kwargs=None):
        self.tools = tools
        self.kwargs = dict(user_id=user_id, session_id=session_id, workspace=workspace)
        self.kwargs.update(plugin_kwargs or {})
        self.policy = policy
        self.workspace = workspace
        self.loaded = set()
        self.required = set()
        self.by_skill = {}
        self.owned = []
        self.agent = None
        self.catalog = None
        for tool in tools:
            if tool.name == "skill":
                tool._on_loaded = self.on_loaded

    async def on_loaded(self, name, raw=None):
        if raw is None:
            raw = await ws_call(self.workspace, "skill_get", name)
        if not raw:
            return
        skill = skill_from_md(raw, fallback_name=name)
        names = {canonical_tool_name(tool) for tool in skill.runtime_required_tools}
        if self.policy:
            names = {name for name in names if self.policy.allows(name)}
        existing = {_normalize_plugin_name(tool.name) for tool in self.tools}
        missing = [
            name
            for name in names
            if not name.startswith("mcp__") and _normalize_plugin_name(name) not in existing
        ]
        new = initialize_plugins(sorted(missing), **self.kwargs)
        self.tools.extend(new)
        self.owned.extend(new)
        self.by_skill[name] = names
        self.required.update(names)
        self.loaded.add(name)
        if self.agent:
            if self.catalog:
                await self.catalog.mount_skill_tools(names, convert_tools(new, policy=self.policy))
            else:
                self.agent.tools.extend(convert_tools(new, policy=self.policy))
        return skill

    async def restore(self, history):
        restored = {}
        for message, args in skill_loads(history):
            name = args["name"]
            if not has_main_guide(message, name):
                continue
            if name not in restored:
                restored[name] = await self.on_loaded(name)
            skill = restored[name]
            if (
                skill
                and skill.source == "extracted"
                and not message["content"].startswith(render_guide(skill, []))
            ):
                # A background patch can change the guide between turns.
                message["skill_unloaded"] = True
                message["content"] = (
                    f"Skill '{name}' changed. Reload it with skill(action='get', name={name!r})."
                )
        self.loaded.intersection_update(loaded_skill_names(history))
        for tool in self.tools:
            if tool.name == "skill":
                tool._got_skills.difference_update(restored)
                tool._got_skills.update(self.loaded)

    async def bind(self, agent, catalog):
        self.agent, self.catalog = agent, catalog
        if catalog:
            await catalog.mount_skill_tools(self.required)

    def on_context_compacted(self, history=()):
        live = set(loaded_skill_names(history))
        self.by_skill = {k: v for k, v in self.by_skill.items() if k in live}
        self.required = set().union(*self.by_skill.values())
        required = {_normalize_plugin_name(name) for name in self.required}
        removed = [t for t in self.owned if _normalize_plugin_name(t.name) not in required]
        owned_ids = {id(tool) for tool in removed}
        owned_names = {tool.name for tool in removed}
        self.tools[:] = [tool for tool in self.tools if id(tool) not in owned_ids]
        if self.catalog:
            self.catalog.unmount_skill_tools(owned_names, self.required)
        elif self.agent:
            self.agent.tools[:] = [tool for tool in self.agent.tools if tool.name not in owned_names]
        self.owned[:] = [tool for tool in self.owned if id(tool) not in owned_ids]
        self.loaded.intersection_update(live)
        for tool in self.tools:
            if tool.name == "skill":
                tool.on_context_compacted()
                tool._got_skills.update(self.loaded)
