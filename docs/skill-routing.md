# Skill routing and loading

Skills supply reusable methods; agent profiles define roles and execution
settings. Loading a skill does not inherently create another agent or container.

## Pre-matching and main-model fallback

At turn start, [EvoAgent](../core/agent.py) loads the top-level skill catalog and
passes it to [SkillMatcher](../core/skills/matcher.py):

1. Keyword matching selects the first skill with a trigger occurring in the
   request, ignoring case. Triggers are substring checks, not weighted rankings.
2. Only with `SKILL_MATCH_EMBEDDING_ENABLED=true`, a keyword miss compares the input with each
   skill's name, description and triggers. It selects the best score at or above
   `SKILL_MATCH_EMBEDDING_THRESHOLD`. Description embeddings are cached by skill
   name for the matcher instance; `invalidate_cache` can clear them.
3. Without a pre-match, the main agent proceeds with the skill catalog in its
   system instructions. It can choose and load a skill through `skill(get)`.

By default a keyword miss sends no embedding request and no separate matching-model request.
Embedding failures leave the main model able to continue with the catalog.
Requests recognized by `_is_skill_meta_request` bypass automatic matching.
Synchronous embedding-client calls run in worker threads so their network wait
does not block other agent turns or background workers on the event loop.
Cancelling that wait does not guarantee that an already issued provider request
has stopped.

## Catalog and storage budget

The main agent and internal workers use the same [catalog renderer](../core/skills/catalog.py).
`SKILL_CATALOG_TOKEN_BUDGET` defaults to 7,000 tokens, with a minimum of 512.
Built-in entries come first. Remaining space favors personal skills matching
request words in names, descriptions, triggers or tags. Selected groups are
displayed in stable name order. The budget applies to the catalog and each
list page. Loaded guides use the existing history and compaction budgets.

- `skill(action="list")` lists top-level entries. Supply `name` to browse children.
- `skill(action="list", query="invoice")` searches all levels. Repeat the same
  filters with the returned `offset` to read subsequent pages.
- Discovery still reads the main Markdown files to parse their metadata.
  Loading a guide lists reference filenames. Only `get_ref` reads the selected
  file body. Management, backups and edits can still read full reference sets.

## Executing a match

An ordinary match injects the original guide into history as a paired synthetic
`skill(get)` call and result. The [tool mounter](../core/skills/tool_mounting.py)
grants declared dependencies for built-in and user-defined skills. Extracted
guides use `toolsearch` to discover enabled tools. Their stored `required_tools`
remain intact but do not grant tools on activation or history restoration. A history check avoids repeatedly injecting an
intact, successfully loaded guide. The main matching path increments
`usage_count` on this injection, not on every tool invocation or business result.

A skill with `requires_sub_agent` creates a child using `sub_agent_name`,
`sub_agent_instructions` and `sub_agent_tools`. It uses the same internal audience
contract as explicit main-agent delegation: the child returns files and a
receipt, then the main SDK loop resumes to read, verify and present the result.
`taskId` selects the automatic-handoff thread; ordinary tool calls use their own
`task_id`. See [agent coordination](agent-coordination.md).

## Manual and child loading

`skill(list)` discovers metadata; `skill(get)` loads the original guide;
`skill(get_ref)` reads a reference through the Workspace SDK. A reference-first
read also loads the main guide. Tool dependencies are granted when their guide
is loaded, subject to the current agent's policy and configured MCP services.
Loading definitions does not execute tools or install packages.

The runtime includes the skill's logical path and execution directory. In
LocalFS, helper scripts use the local user workspace. In MinIO mode, ordinary
reference reads use the storage SDK while helpers run in the mounted session
workspace through code execution. See [cloud execution](cloud-agent.md).

An internal worker sees the available top-level catalog and can preload skills
specified by its profile or dispatch call. It loads other skills itself. The
parent's loaded guide bodies and mutable Tool Search grants are not copied into
the child. See [workers](workers.md).

## Compaction and persistence

Original skill documents and their dynamic tool grants share one lifecycle.
Moderate compression keeps current guides within budget. Discarded guides
receive reload pointers and release their associated grants. Loading the guide again restores them. Resident tools and
independent searches retain their own grants. A prose summary alone does not
establish that a guide is loaded.

Workspace skill definitions persist independently of the conversation and its
compressed form. Manual proposals require confirmation. Background extraction
can patch an extracted guide between turns. When restoring history, the agent
marks stale copies as unloaded so matching or `skill(get)` can load the current
instructions in the same session. See
[context compression](context-compression.md) and [skill extraction](skill-extraction.md).

## Verification

`tests/unit/test_skill_matching.py` checks keyword bypass, unmatched fallback,
event-loop responsiveness and usage-context propagation during embedding waits.
Offline coverage for loading, dependency visibility, exact reloads, child roles
and automatic handoff lives in `tests/unit/test_skill_tool_lifecycle.py`,
`tests/unit/test_tool_search.py`, `tests/unit/test_delegation_audience.py` and
`tests/unit/test_agent_coordination.py`. Keyword/embedding model latency and
semantic match quality require separate evaluation with the configured provider.
