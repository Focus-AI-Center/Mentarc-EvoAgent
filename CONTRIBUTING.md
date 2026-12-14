# Contributing to EvoAgent

Keep repository-owned comments, prompts, interface messages, examples,
documentation and resource filenames in English. User-provided Unicode data
remains supported. The unit suite checks repository content and the English
profile format.

Thanks for your interest. EvoAgent is a research artifact released alongside the paper — it is not a production-ready library — but patches, bug reports, and extensions are welcome.

## Before you file an issue

- Check [SECURITY.md](SECURITY.md) for known-unsafe components (`execute_code`, demo auth) before reporting "this is exposed to X" — some of those are intentional and documented.
- Skim open issues first.

## Dev setup

```bash
git clone https://github.com/Focus-AI-Center/Mentarc-EvoAgent
cd Mentarc-EvoAgent

python -m venv .venv
source .venv/bin/activate          # or ".venv\Scripts\activate" on Windows

pip install -e '.[dev]'
cp .env.example .env               # fill in at least OPENAI_API_KEY
```

Run the server:

```bash
python -m app.api.server           # or: evoagent-server
```

Run the CLI:

```bash
python cli.py --user demo          # or: evoagent-cli --user demo
```

## Project layout (the quick version)

| Where | What |
|---|---|
| `core/agent.py` | Main orchestrator (`EvoAgent`). ReAct loop, skill matching, Phase 2.5 trigger-based handoff. |
| `core/sub_agent.py` | `SubAgentRunner` — loads `configs/agents/*.md` into SDK `Agent`. |
| `core/runtime/` | Shared SDK execution, history conversion, event streams and session persistence. |
| `core/tool_search.py` | Exact-name loading, BM25F capability search and schema budgets for main agents and sub-agents. |
| `core/skills/` | Keyword matching, optional embeddings, on-demand loading, manual proposals and automatic extraction. |
| `core/plugins/` | External tools (web_search, fetch_url, execute_code, ...) + internal tools (update_user_profile, memory, skill, sub_agent, parent_history). |
| `configs/prompts/` | Prompt templates including SKILL_EXTRACT.md for manual review and AUTO_SKILL_EXTRACT.md for background extraction. |
| `configs/skills/` | Built-in skills, each in `{name}/SKILL.md` + optional `references/`. |
| `configs/agents/` | Sub-agent configs, each a single `.md` with YAML frontmatter. |
| `utils/workspace.py` | Per-user Workspace shared by LocalFS and MinIO storage. |
| `utils/history_compressor.py` | Budgeted context compaction with validated summaries and recovery references. |
| `utils/context_assets.py` | Shared memory-index loading limits and skill directory guidance for main agents, sub-agents, and internal tools. |

## Runtime component boundaries

Keep task routing and configuration in the main and child orchestrators. Put
shared execution, persistence or lifecycle behavior in components with explicit
inputs and independently testable outcomes. Existing components for delegation,
context compression and skill tool mounting can be composed directly.

Create an abstraction when it clarifies ownership, serves multiple callers or
allows a meaningful behavior to be tested in isolation. A one-off flow can stay
local when splitting it would only add indirection. Add general registries or
lifecycle frameworks only when concrete consumers require them. Shared runtime
modules should not import `core.agent` or `core.sub_agent` to obtain helpers.

See [runtime components](docs/runtime-components.md) for the current composition
and interruption-save contract.

## Adding a new external plugin

1. Create `core/plugins/your_tool.py` following the shape of e.g. `core/plugins/web_search.py`:
   ```python
   class YourToolParams(BaseModel):
       query: str = Field(description="...")

   @register_plugin(PluginMeta(name="your_tool", category="...", ...))
   class YourTool(BaseTool):
       name: str = "your_tool"              # snake_case, must equal PluginMeta.name
       description: str = "..."             # shown to the LLM
       param_anno = YourToolParams

       async def __call__(self, params: YourToolParams) -> str:
           ...
   ```
2. Import and register in `core/plugins/__init__.py`:
   - Add to the top-level `from core.plugins.your_tool import ...` block
   - Add `"your_tool": YourTool` to `PLUGIN_CLASSES`
3. If the tool needs to be visible to the main agent by default, add a row to `configs/prompts/SOUL.md`'s tool table.

Naming rule (enforced everywhere): `PluginMeta.name == Tool.name == PLUGIN_CLASSES key == snake_case`.

## Adding a sub-agent

Drop a new file under `configs/agents/`, e.g. `configs/agents/report-writer.md`:

```markdown
---
name: report-writer           # kebab-case, matches filename
description: ...              # shown to the main agent via SubAgentTool
triggers:
  - write report
  - draft report
required_tools: []
skills: []
model: ""                     # "" = inherit global MODEL
max_steps: 12
timeout: 180
---

You are the report writer ...
```

Every sub-agent automatically gets the default tool set (see `DEFAULT_SUB_AGENT_TOOLS` + internal tools in `core/sub_agent.py::SubAgentRunner._build_tools`). If spawned from a parent agent, the `parent_history` tool is also available for on-demand context retrieval.

## Adding a skill

Create `configs/skills/your-skill/SKILL.md`:

```markdown
---
name: your-skill
description: ...
triggers: [...]
required_tools: [web_search]
---

1. Step one
2. Step two
```

Put supporting material in `configs/skills/your-skill/references/*.md`. The agent will load references on demand via `skill(action="get_ref", ...)`.

Extracted multi-file skills are proposed with `skill(action="propose")` and a `references`
mapping from paths relative to `references/` to full file contents. Keep the main
instructions concise and describe when each reference should be read. The UI
previews all files before one confirmation saves the bundle.
[Automatic extraction](docs/skill-extraction.md#automatic-extraction) can create
a skill or patch an extracted skill without confirmation. It cannot write references.

Write script and asset paths relative to the skill directory. For example,
`scripts/run.py` belongs under `configs/skills/your-skill/scripts/`; after workspace
sync it is available at `skills/your-skill/scripts/run.py` relative to the user's
workspace. Skill loading tells the agent to use `execute_code` with
`cwd="skills/your-skill"`, so examples in the skill can use
`python scripts/run.py`. Avoid host-specific absolute paths; the same relative
directory works locally and in Docker, including nested skills such as
`skills/parent/child/`.

When changing memory or skill context, keep the shared helpers in
`utils/context_assets.py` wired into the main agent, sub-agent, and internal-tool
loading paths. Memory-index limits apply to automatic context loading, not
storage: preserve the complete index, registered workspace files, and all four
typed detail files. Each typed file holds multiple entries under
`## Title (YYYY-MM-DD)` headings. Independent files are created with code and
registered using `memory(action="append", type=..., title=..., file_path=..., summary=...)`;
their paths are relative to the user workspace root. Rebuilding the index must
retain registered file links. Explicit
`memory(action="read")` returns the full index for maintenance.

See [Memory storage and lifecycle](docs/memory.md) for the full storage and lifecycle description,
including independent-file registration, grouped entries, and history replay limits.

Cloud workspace tools should use `Workspace` storage operations for ordinary
text reads and writes. Loading a skill reference does not require bash or a
sandbox allocation. Use the execution runtime for actual scripts and file
processing. See [Cloud Agent architecture](docs/cloud-agent.md) for direct
MinIO access, mounted paths and session-sandbox ownership.

Run the context-boundary and skill-path tests without external services:

```bash
python3 -m unittest tests.unit.test_context_assets -v
```

## Code style

- Python ≥ 3.11.
- `ruff check .` and `ruff format --check .` must pass (run locally or watch CI).
- Ruff is fixed at `0.11.13` in the dev dependencies, CI and pre-commit hook.
  Upgrade all three together and review formatting changes deliberately; floating
  formatter versions can add checks for Markdown code blocks and prompt examples.
- Keep tool names `snake_case`, agent / skill names `kebab-case`.
- Don't add unused imports; ruff will fail the build if you do.
- Docstrings only when the *why* is non-obvious — don't paraphrase the code.

## Continuous integration

The [workflow](.github/workflows/ci.yml) runs the public-source/history check,
Python lint and formatting on Python 3.11/3.12, and an import smoke plus offline
unit tests on Python 3.11. The import/test job follows successful lint. A skipped
downstream job does not imply that compilation or imports failed.

Reproduce the runtime checks with the declared dependencies and isolated test
configuration, without copying production credentials into the test run:

```bash
pip install -e '.[dev]'
ruff check .
ruff format --check .
python -m compileall -q app core configs utils
PYTHON_DOTENV_DISABLED=1 OPENAI_API_KEY=offline-test OPENAI_AGENTS_DISABLE_TRACING=1 \
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 MINIO_ENDPOINT= \
  python -m pytest -p asyncio tests/unit/ -q --disable-warnings --tb=short
```

`PYTHON_DOTENV_DISABLED=1` keeps a developer's `.env` out of this test run.
Live MinIO tests skip without an endpoint; real model and Docker/MCP transport
validation remain separate integration checks. The standalone session updater
and background worker tests use scripted models and mocked storage transports.

## PR expectations

- One feature per PR. Keep diffs small and focused.
- Update `README.md` / `SOUL.md` / relevant `.md` if you change user-visible behaviour or tool naming.
- If you touch `execute_code` / auth / CORS / rate-limiting, update [SECURITY.md](SECURITY.md) accordingly.
- Add meaningful regression tests for runtime changes and describe validation in the PR.

## Licence

By submitting a patch you agree that your contribution is released under the repository's [Apache-2.0 licence](LICENSE).
