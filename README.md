# EvoAgent

[![arXiv](https://img.shields.io/badge/arXiv-2604.20133-b31b1b.svg)](https://arxiv.org/abs/2604.20133)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

Official implementation of **"EvoAgent: An Evolvable Agent Framework with Skill Learning and Multi-Agent Delegation"** ([arXiv:2604.20133](https://arxiv.org/abs/2604.20133)).

EvoAgent also provides a **Cloud Agent** architecture: the API process runs the
Agent, MinIO holds durable user workspaces, and a reusable session sandbox runs
code when needed. Skill and memory tools access storage directly; reading a
reference does not require an extra sandbox invocation. See
[Cloud Agent architecture and sandbox runtime](docs/cloud-agent.md).

[Reproducibility](REPRODUCIBILITY.md) · [Citation](#citation) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

> **📄 Paper.** The paper is on [arXiv:2604.20133](https://arxiv.org/abs/2604.20133). It is an engineering report: its experiments were run on an internal business version of EvoAgent with proprietary data, so the reported numbers are for reference only (see [REPRODUCIBILITY.md](REPRODUCIBILITY.md)).

> **📦 Scope of this release.** This repository is **not the complete production codebase** behind the paper. It has been scrubbed for open-sourcing: internal
> business logic, proprietary prompts, customer-specific skills, and integrations with closed-source internal services have been removed or replaced with
> generic reference implementations. The released code preserves the framework's architecture (orchestrator · skill router · sub-agent runner ·
> history compressor · 4-type memory · offline evolution loop) and is sufficient to reproduce the methodology; absolute numbers from the paper's foreign-trade
> deployment, however, require the internal corpus and skill library and cannot be reproduced from this repo alone.

> **🧨 Runtime safety notice.** The repo ships **two deployment modes**, picked
> at startup by whether `MINIO_ENDPOINT` is set:
>
> - **LOCAL mode** (default, no `MINIO_ENDPOINT`). Workspace data lives on the
>   server's local disk under `data/workspace/{user_id}/`. `execute_code`
>   runs as a plain `subprocess` scoped to the user's workspace directory
>   (see `core/plugins/sandbox/local.py`). **There is no kernel-level
>   isolation** — the dispatcher's regex blacklist, cwd confinement, and
>   timeout are the only barriers. Use this mode for single-machine research
>   / paper reproduction only.
>
> - **MINIO mode** (set `MINIO_ENDPOINT`). Workspace data lives in MinIO;
>   `execute_code` and stdio MCP share a Docker container per user/session,
>   optionally on a separate host through `DOCKER_HOST`. The user workspace is
>   mounted with s3fs at `/workspace`. Skill/reference operations use the server's
>   storage SDK directly. Containers, credentials and network policy still have
>   the deployment boundaries described in [SECURITY.md](SECURITY.md).
>
> Both modes still keep `execute_code` behind the same regex blacklist /
> timeout / output truncation; the difference is **where** the code runs
> and **what it can reach**. See [Deployment Modes](#deployment-modes) below
> for setup, and [SECURITY.md § 1](SECURITY.md) for the full caveat list.

---

## Overview

EvoAgent is an evolvable LLM-agent framework with a cloud workspace and an on-demand execution runtime, built around two coordinated loops:

- The **online execution loop** loads skills and tools on demand, runs tasks and compresses long histories within the model’s context budget.
- The **offline evolution loop** learns reusable skills from eligible HTTP chat turns. Users can also request a review to update their profile and memory and propose skill changes.

The framework materialises the design philosophy of **Harness Engineering**: the reliability of an agent system is determined not only by the backbone model but also by the constraints, workflows, and feedback mechanisms around it. Concretely, the agent is organised as a harness of four components (reasoning, context engineering, tools and state), and the offline loop writes only the user's persistent state: profile, memory and skills. In a real-world foreign-trade deployment, integrating GPT-5.2 with EvoAgent improves a five-dimension LLM-as-Judge evaluation by ~28% on average over the same backbone model invoked directly with only the final query (Section 4.1; one run on proprietary data, so the figure is for reference only, see Section 4.4).

### Core mechanisms

| Mechanism | Current behavior | Details |
|---|---|---|
| Online execution and skill routing | Load the current user/session state, try keyword triggers, then run the main model and tools through the SDK. Unmatched intent stays with the main model. | [Skill routing](docs/skill-routing.md) |
| Progressive skill loading | Search a budgeted catalog, load a guide and read individual references when needed. Extracted skills discover tools through `toolsearch`. | [Skill and tool lifecycle](docs/agent-coordination.md#skill-guides-and-tool-grants) |
| Profile and durable memory | Keep `USER.md`, the `MEMORY.md` index, four typed detail files and registered independent memory files separate; read detail content on demand. | [Memory](docs/memory.md) |
| Agent definitions and delegation | Resolve user Workspace `agents/` definitions before defaults. Direct sessions can address the user; delegated children receive internal-audience system instructions and return results to the main agent. Task IDs preserve separate child threads. | [Agent coordination](docs/agent-coordination.md) |
| Background workers | Run request-local parallel tasks with independent contexts and inherited configured capabilities. Workers write files; the main agent collects, reads and verifies them before delivery. Concurrency, deadlines and cancellation are bounded. | [Workers](docs/workers.md) |
| Tool Search and MCP | Load exact names locally or select capabilities through Decisions with BM25F fallback. Apply per-search/cumulative schema budgets and role policies to configured plugin and MCP tools. | [Tool Search](docs/tool-search.md), [MCP](docs/mcp.md) |
| Context compression and recovery | Size history by model, save large tool results to Workspace, and retain current guides and task references within budget. | [Context compression](docs/context-compression.md) |
| History and interruption handling | Save completed tool facts and partial responses when a stream closes or is cancelled, subject to storage success. Outstanding effects remain unconfirmed; history saving does not provide a durable job queue. | [Runtime components](docs/runtime-components.md#interruption-lifecycle) |
| Automatic skill extraction | After a successful HTTP chat save, a background reviewer can create a personal skill or patch an extracted one without confirmation. | [Automatic extraction](docs/skill-extraction.md#automatic-extraction) |
| On-demand review and skill changes | A requested session review can update profile/memory and prepare skill candidates. Agent-proposed create/update/patch changes require user confirmation, support reference files, and keep a previous version for undo when replacing existing content. | [Skill extraction](docs/skill-extraction.md) |
| Cloud Workspace and execution runtime | Store durable state in LocalFS or MinIO. Ordinary text tools use the storage SDK directly; computation uses host subprocesses in LOCAL mode or a reusable session Docker container in MINIO mode. | [Cloud Agent](docs/cloud-agent.md) |
| Streaming, questions and task progress | Deliver SSE responses, structured questions and per-task activity/file cards. A valid question ends the asking run after its current tool batch; delegated children report gaps to the main agent instead of asking users directly. | [Runtime contracts](docs/runtime-contracts.md) |
| Usage and cost accounting | Aggregate provider-reported token usage across main and child execution without double-counting completed SDK responses; calculate cost estimates from configured model prices. | [Usage contract](docs/runtime-contracts.md#measured-usage) |

The built-in UI also provides browser-local schedule triggers and heuristic skill
maturity labels. They are not a server scheduler or automatic quality evaluation.
See the [mechanism index](docs/README.md) for their behavior, logging defaults and
implementation entry points.

## Architecture

For the implementation guide and a map of every core mechanism to its source and documentation, start with [Core mechanisms and documentation](docs/README.md). Skill pre-matching and the actual fallback path are detailed in [Skill routing](docs/skill-routing.md).

Following Figure 1 of the paper, EvoAgent is organised as a harness of four components behind an API entry (`app/api/`):

| Component | Code entry point |
|---|---|
| Reasoning (backbone model and ReAct loop) | `core/agent.py::EvoAgent`; OpenAI Agents SDK (`Runner.run_streamed`) via `core/agent_compat.py`; `core/runtime/` for events, usage and interruption persistence |
| Context engineering | `core/skills/matcher.py` and `core/skills/catalog.py` (pre-matching and catalog selection); `utils/context_assets.py` and `utils/context_recovery.py` (what the context exposes and how it is recovered); `core/context_compaction.py` and `utils/history_compressor.py` (compression) |
| Tools | `core/plugins/`, `core/mcp/`, `core/tool_search.py`; delegation in `core/delegation.py` and `core/sub_agent.py` |
| State | Agent state (session history): `core/runtime/history.py`. User state (`USER.md`, `MEMORY.md`, skills): `utils/workspace.py`, `utils/memory_index.py`, `core/skills/manager.py`, `core/skills/proposals.py`, `core/skills/extraction.py`, stored through `utils/storage_backend/` |

The system runs two coordinated loops (Section 3 of the paper):

**Online execution loop** — For ordinary requests, the agent checks keyword triggers first. Embedding matching is optional (`SKILL_MATCH_EMBEDDING_ENABLED=false` by default). On a miss, the main model can search the catalog with `skill(action="list", query="invoice")` and load a guide with `skill(action="get", name="…")`. The catalog and each list page default to 7,000 tokens (`SKILL_CATALOG_TOKEN_BUDGET`). The SDK checks history before execution and between tool steps.

![Online Execution Loop](docs/figures/online-loop.svg)

**Offline evolution loop** — The diagram shows manual review. The Update memory button runs `SessionUpdater` directly. In chat, `session-reviewer` returns candidates to the main agent. Both routes can update profile and memory directly and present skill proposals for confirmation.

[Automatic extraction](docs/skill-extraction.md#automatic-extraction) runs separately after eligible HTTP chat turns. It only writes personal skills. A later turn can discover the change once the background write finishes.

![Offline Evolution Loop](docs/figures/offline-loop.svg)


### Task threads and live delegation

For internal parallel work, `worker` runs an independent skill-driven task and
returns files through the user workspace. The main agent can continue other work,
collect results with `worker_status`, and inspect them with `workspace_file` before
delivery. LocalFS and MinIO use the same protocol; text storage operations do not
require a sandbox. Named agent definitions are loaded from workspace `agents/`
with built-in defaults as fallbacks. See [workers and agent definitions](docs/workers.md).

Workers inherit the main agent's configured plugins and resolve the same enabled
MCP services, with separate tool instances and discovery state. Profile
`required_tools` adds baseline tools. The UI tracks each worker's task, tool
activity and downloadable files in one expandable card, including restored history.

Explicit delegation and skill-triggered handoff share task execution and delivery
receipts. Reuse `sub_agent(..., task_id="report-a")` for revisions; different task
IDs keep child histories separate. In a delegation chain, only the main agent
communicates with the user: child output is stored as files for the main agent to
read, verify and present. The chat UI shows execution progress and file links.
Direct `/api/sub-agent/{type}/chat` sessions retain user-facing replies,
questions and skill proposals; invocation context determines the audience.

Built-in and user-defined skills grant allowed `required_tools` when loaded.
Extracted skills use `toolsearch` even if their metadata lists tools. Context
compression keeps current guides within budget and releases the grants of
unloaded guides. The agent can reload their original instructions. See the
[agent coordination guide](docs/agent-coordination.md) for task identity,
automatic handoff, receipt fields, compression behavior and offline tests.

The [context compression guide](docs/context-compression.md) describes complete
summarization and recovery. Turn start and tool steps share the same 80% trigger
(`COMPRESSION_THRESHOLD=0.8`) and 30% target (`COMPRESSION_TARGET_RATIO=0.3`).
When a summary is needed, the agent appends a private summary request to the
original model input to enable prefix cache reuse. The fallback model
(`COMPRESSION_MODEL`) handles oversized inputs and failed summary attempts.

Main and child agents compose the same [runtime components](docs/runtime-components.md).
The [runtime contracts](docs/runtime-contracts.md) describe question/answer routing,
delegation source snapshots, typed tool outcomes and measured provider usage.
HTTP disconnection or cancellation closes the active stream and saves completed
tool facts, partial responses and unconfirmed calls through the existing
workspace. This requires no Redis and does not automatically retry remote work.

### Tool Search and schema budgets

Main agents and sub-agents use `toolsearch` to load enabled plugin and MCP tool
definitions on demand. Search prepares schemas for the next model step; it does
not execute the matched tools.

| Capability | Behavior |
|---|---|
| Exact-name loading | `names=[...]` loads only the requested enabled names. Missing names return suggestions without loading substitutes. |
| Capability search | Decisions selects from eligible tool summaries. Large catalogs use BM25F shortlisting. Set `TOOL_SEARCH_RERANK=off` for local-only ranking. |
| Schema budgets | New search grants are limited to 24,000 characters per search and 64,000 characters cumulatively per SDK run by default. Complete definitions are loaded or explicitly refused. |

```python
# Load known tool names exactly.
toolsearch(names=["fetch_url"])

# Search by capability when tool names are unknown.
toolsearch(query="retrieve web page content", limit=3)
```

Use either `names` or `query` in one call. Only results with `loaded=true` received
a search grant. Both modes respect existing tool permissions, and each agent
maintains independent loading state.

By default a capability query sends the query and candidate names and summaries to
the configured Decisions endpoint. This may incur model charges. Exact names
bypass the model. Deferred plugins are instantiated on a successful grant.

Search settings include the following environment variables.

```dotenv
TOOL_SEARCH_RERANK=decisions
TOOL_SEARCH_DECISIONS_MODEL=gpt-6-luna
TOOLSEARCH_SEARCH_SCHEMA_CHARS=24000
TOOLSEARCH_ACTIVE_SCHEMA_CHARS=64000
```

These are character budgets for newly search-granted schemas, rather than a
token or total-context limit. Resident tools and direct Skill grants retain
their own loading rules. MCP catalogs are normally discovered on the first
search, or earlier for required/resident MCP tools. See [Tool Search](docs/tool-search.md)
for parameters, refusal reasons and lifecycle, and [MCP setup](docs/mcp.md) for
service configuration.

### Cloud workspace and direct reference access

The workspace is durable Agent state, accessible independently of a running
sandbox. In MINIO mode, `skill` and `memory` call `Workspace` and
`MinIOSDKBackend` inside the API process. `execute_code` is the separate path
for computation: Docker exec runs code against the s3fs-mounted workspace.

```python
# Read stored reference text directly; no shell or Docker exec is needed.
skill(action="get_ref", name="buyer-lead-screening", ref_filename="rules.md")

# Use the execution runtime when the task actually needs a script.
execute_code(language="bash", code="python scripts/run.py",
             cwd="skills/buyer-lead-screening")
```

A bash read would add container lookup or startup, Docker exec, a shell and the
s3fs filesystem path to a simple storage operation. Direct MinIO reads and writes
avoid those execution costs, so `get`, `get_ref` and the confirmation of a proposed change are the
intended fast path for skill documents. Warm sessions reuse their container, but an
extra exec is still unnecessary for ordinary reference access. This is an
architectural latency benefit, not a published benchmark.

Read the [Cloud Agent guide](docs/cloud-agent.md) for object-key/path mapping,
container lifecycle, shared stdio MCP processes, configuration and API-worker
ownership. See [skill extraction](docs/skill-extraction.md) for reference bundles.
The same `skill` tool supports [exact patches](docs/skill-extraction.md#exact-patches)
to instructions or individual text references, with conditional writes that reject
concurrent changes.

### Memory index and skill directories

See [Memory storage and lifecycle](docs/memory.md) for the complete storage formats, read/write
flows, context limits, review triggers, backup behavior, and current limitations.

Long-term memory is scoped to a user workspace and shared across that user's
sessions. Files under `prompts/` have the following roles:

| File | Contents |
|---|---|
| `USER.md` | Structured user profile, loaded into context each turn. |
| `MEMORY.md` | Index: one line per memory, with type, title, date, and summary. |
| `MEMORY_user.md` | All user-background memories in one file. |
| `MEMORY_feedback.md` | All collaboration preferences and corrections in one file. |
| `MEMORY_project.md` | All project decisions, deadlines, and other project context in one file. |
| `MEMORY_reference.md` | All pointers to external information in one file. |

The four `MEMORY_{type}.md` files are the compatible grouped storage format.
You can also create independent UTF-8 memory files through `execute_code`, then
register each file in the index with the **`memory`** tool:

```python
execute_code(
    language="python",
    code='from pathlib import Path; Path("memory").mkdir(exist_ok=True); '
         'Path("memory/customer_acme.md").write_text("ACME purchasing preferences...", encoding="utf-8")',
)
memory(action="append", type="project", title="ACME customer background",
       file_path="memory/customer_acme.md", summary="Purchasing preferences and relationship context")
memory(action="get", title="ACME customer background")
```

The tool checks that the file exists and is nonempty, then adds only one index
line; it does not change the file. `file_path` and index links are relative to
the **user workspace root**, including when the index is under `prompts/`:

```markdown
- [project] [ACME customer background](memory/customer_acme.md) (2026-10-30) — Purchasing preferences
```

The `get` action resolves this link and reads the current file contents. Editing
the file through code does not require registering it again. Duplicate paths or
titles within the same type are not added again; missing files produce an error
without changing the index. The four types remain metadata and do not limit the
number of independent files. Workspace snapshots include registered memory files.

Omitting `file_path` and passing `content` to `append` retains the grouped format:
each detail file contains multiple entries separated by `## Title (YYYY-MM-DD)`
headings. The main agent and sub-agents automatically load only the first
**200 lines or 25KB (25,600 UTF-8 bytes)** of the index, whichever limit is reached
first. These fixed limits are defined in `utils/context_assets.py`; they are
independent of conversation-history compression settings.

Loading never deletes persisted entries. At 90% of either limit, agents receive
a maintenance reminder; above either limit, they are told that the remaining
index content is not automatically loaded. Memory reads and writes also report
index pressure. Use `memory(action="read")` to inspect the full index,
`get` with a title to retrieve one detail entry (up to 8,000 characters), and
`rewrite` with a type to merge or remove entries in that type's detail file.
Rewriting rebuilds grouped entries from all four detail files while preserving
registered file links; `rebuild_index` does the same and does not discover
unregistered files. Keep grouped entry titles and first body lines concise
because they become index titles and summaries. Update independent file bodies
through `execute_code`.

Longer memory bodies include the workspace-relative source path and a sandbox
bash read example. Use `execute_code` with `cat` or `sed` for additional content;
the memory tool does not expose pagination parameters. Code execution output
has its own size limit, so use `sed` to select the relevant lines when needed.

The skill management tool is named **`skill`**. Skill loading includes the skill's
workspace-relative directory, such as
`skills/your-skill/`, alongside its instructions. This applies to automatic
loading in the main agent and sub-agents, and to `skill(action="get")`.
Paths such as `scripts/` and `references/` in a skill are relative to that skill
directory. To run an existing script, use:

```python
execute_code(code="python scripts/run.py", cwd="skills/your-skill")
```

The relative `cwd` works in both execution modes. The directory resolves to
`{WORKSPACE_ROOT}/{user_id}/skills/your-skill/` locally and
`/workspace/skills/your-skill/` in the Docker sandbox. Loading instructions does
not execute a script; `execute_code` must be enabled to run one.

## Quick Start

HTTP chat enables **automatic skill extraction** by default. The reviewer can
write personal skills without confirmation and incur extra model costs. Set
`AUTO_SKILL_EXTRACTION=false` in `.env` before starting the server to disable
this route. CLI sessions do not schedule it.

The reviewer normally screens turns via `POST /decisions`
(`SKILL_EXTRACT_GATE_MODEL=gpt-6-luna`). If screening fails or the user explicitly
asks to save a method, extraction proceeds with `MODEL`. Tool Search has a
separate switch. Set `TOOL_SEARCH_RERANK=off` to keep capability search local.

Manual skill review supports a concise `SKILL.md` plus reference files for long
rules, templates, and examples. Users can inspect every file in the proposal
card and confirm the bundle once. See [Skill extraction and reference files](docs/skill-extraction.md).

Tool discovery is enabled by default. Resident internal tools, including
`worker`, `worker_status` and `workspace_file`, are immediately available.
See [Tool Search and schema budgets](#tool-search-and-schema-budgets) for exact
loading, Decisions selection, BM25F fallback and schema limits.

The default worker profile declares `execute_code` even when the main agent's
`DEFAULT_PLUGINS` is web-only. Set `WORKER_ENABLED=false` to remove worker dispatch
and collection tools when internal execution is unwanted.

```bash
git clone https://github.com/Focus-AI-Center/Mentarc-EvoAgent
cd Mentarc-EvoAgent

conda create -n evoagent python=3.11 -y
conda activate evoagent
pip install -r requirements.txt

cp .env.example .env                 # fill in OPENAI_API_KEY, MODEL, etc.
python -m app.api.server             # launches FastAPI server on :8194
# or
python cli.py --user demo            # interactive CLI
```

The default `.env.example` leaves `MINIO_ENDPOINT` unset, which gives you the
**LOCAL** mode (workspaces in `data/workspace/`, `execute_code` via plain
subprocess). For multi-user / persistent / hardened deployments, switch to
**MINIO** mode — see the next section.

## Deployment Modes

| | **LOCAL** (default) | **MINIO** (Cloud Agent workspace) |
|---|---|---|
| Trigger | `MINIO_ENDPOINT` empty | `MINIO_ENDPOINT` set |
| Storage backend | `LocalFSBackend` (`data/workspace/{user_id}/`) | `MinIOSDKBackend` (S3 keys `{user_id}/...`) |
| Sandbox backend | `LocalSubprocessBackend` (plain subprocess) | `SessionDockerBackend` (reused container per user/session) |
| Workspace ↔ sandbox | direct file access on the same host | s3fs mount of the MinIO bucket inside the container |
| Durable state | Local disk; retain the workspace directory across restarts | MinIO objects, independent of API and execution containers |
| Live runtime ownership | Local subprocesses | API-process-owned container/MCP registries; coordinate workers before scaling |
| Cross-mode configs | rejected at startup (`make_sandbox_backend` / `get_backend`) | |

The current factory selects session Docker execution. The legacy one-shot
`RemoteDockerBackend` remains in the source but is not the default. See the
[cloud runtime guide](docs/cloud-agent.md#session-sandbox-lifecycle) for lifecycle
and [worker ownership](docs/cloud-agent.md#persistence-and-api-process-ownership)
before adding API replicas.

### Deploy MinIO

We do not bundle a MinIO deployment manifest. Provide a reachable MinIO service
and a bucket. The storage backend uses conditional PUT for concurrent memory
updates, so the deployed service must support `If-Match` / `If-None-Match`.
See the [cloud runtime guide](docs/cloud-agent.md) for the storage contract.

Once it's up, create a bucket (default name in `.env.example`:
`evoagent-workspaces`) and copy its endpoint URL + access/secret keys.
The server will create the per-user prefixes (`{user_id}/prompts/...`,
`/skills/`, `/sessions/`, `/images/`, `/previews/`) on first interaction.

### Deploy the remote sandbox host (MINIO mode only)

Any Linux box with Docker, `/dev/fuse`, and network access to the MinIO
endpoint. We've tested on Alibaba Cloud Linux 3 / kernel 5.10; any
distribution with kernel ≥ 4.18 and Docker ≥ 20.10 should work.

```bash
# 1. On the sandbox host: install Docker if needed
curl -fsSL https://get.docker.com | sh
docker --version                 # >= 20.10
ls -la /dev/fuse                 # must exist; needed for s3fs in container

# 2. Build the sandbox image (run from the repo root, on the sandbox host or
#    against the remote daemon via DOCKER_HOST)
cd deploy/sandbox-image
docker build -t evoagent-sandbox:python3.11 .

# 3. (Optional) verify the image can mount your bucket
docker run --rm --cap-add SYS_ADMIN --device /dev/fuse:/dev/fuse:rwm \
  --security-opt apparmor=unconfined --network host \
  -e MINIO_ENDPOINT=<minio-url> \
  -e MINIO_ACCESS_KEY=<key> -e MINIO_SECRET_KEY=<secret> \
  -e MINIO_BUCKET=<bucket> -e USER_ID=_smoke \
  -e LANGUAGE=bash -e TIMEOUT_S=10 \
  -e CODE='ls -la; echo from-sandbox > probe.txt && cat probe.txt' \
  evoagent-sandbox:python3.11
```

The build pre-installs the whitelisted scientific stack (`numpy`,
`pandas`, `requests`, `httpx`) plus s3fs-fuse. Final image is ~300 MB and
takes ~1 min cold (apt cached) on a clean daemon. From a region without
PyPI reachability, the bundled `Dockerfile` already routes pip through
the Aliyun mirror; swap to your own mirror by editing
[`deploy/sandbox-image/Dockerfile`](deploy/sandbox-image/Dockerfile).

### Wire the server to the sandbox host

The Python `docker` SDK reads `DOCKER_HOST` from the environment. Three
transports, in order of preference:

| `DOCKER_HOST` | When to use |
|---|---|
| *(empty)* | Server runs on the same box as the docker daemon (e.g. server + sandbox host co-located). Uses `/var/run/docker.sock`. |
| `ssh://user@host` | Server is separate from the sandbox host. **Requires SSH public-key auth** (the SDK does not accept passwords). Set up via `ssh-copy-id` + ensure the host is in the server's `~/.ssh/known_hosts`. |
| `tcp://host:2375` | Daemon is exposed over TCP. Insecure unless behind a VPN or fronted by TLS (`tcp://host:2376` + `DOCKER_TLS_VERIFY=1`). |

Concrete example for `ssh://`:

```bash
# On the server box (one-time):
ssh-keygen -t rsa                                       # if ~/.ssh/id_rsa missing
ssh-copy-id root@<sandbox-host>                         # push pubkey
ssh-keyscan -H <sandbox-host> >> ~/.ssh/known_hosts     # accept fingerprint
ssh -o BatchMode=yes root@<sandbox-host> 'docker version'  # must succeed without prompting

# In .env on the server:
MINIO_ENDPOINT=http://<minio-host>:9000
MINIO_ACCESS_KEY=...
MINIO_SECRET_KEY=...
MINIO_BUCKET=evoagent-workspaces
SANDBOX_BACKEND=docker
SANDBOX_IMAGE=evoagent-sandbox:python3.11
SANDBOX_NETWORK=host
DOCKER_HOST=ssh://root@<sandbox-host>
```

On startup the server runs a fail-fast configuration check
([`app/api/server.py`](app/api/server.py)): it instantiates both backends,
logs `Runtime mode: MINIO  storage=MinIOSDKBackend  sandbox=RemoteDockerBackend`,
and refuses to start on inconsistent combinations (e.g. `SANDBOX_BACKEND=docker`
but no `MINIO_ENDPOINT`).

### Verify end-to-end

```bash
# Set the single public application origin first.
: "${SERVER_BASE_URL:?Set the public application URL}"
# 1. /health
curl -s "${SERVER_BASE_URL%/}/health"
# {"status":"ok"}

# 2. Trigger an execute_code call and confirm the sandbox label is the docker one
curl -N -H 'Content-Type: application/json' "${SERVER_BASE_URL%/}/api/agent/chat" \
  -d '{"userId":"smoke","sessionId":"s1","plugins":["execute_code"],
       "data":{"input":"Run print(2+3) with execute_code"}}' \
  | grep -o '"sandbox": "[^"]*"' | head -1
# "sandbox": "docker(evoagent-sandbox:python3.11,net=host)"
```

A failure with `Cannot reach Docker daemon (...): Server '<host>' not found
in known_hosts` means `DOCKER_HOST=ssh://...` is set but key auth isn't
ready — re-run the `ssh-copy-id` / `ssh-keyscan` steps above.

## Repository Layout

```
Mentarc-EvoAgent/
├── app/                    # API entry layer (FastAPI + SSE)
├── core/
│   ├── agent.py            # EvoAgent orchestrator (Section 3.3)
│   ├── agent_compat.py     # BaseTool -> OpenAI SDK FunctionTool adapter
│   ├── agent_registry.py   # Workspace-first agent profile catalog
│   ├── sub_agent.py        # Shared interactive child and worker executor
│   ├── tool_search.py      # Exact loading, Decisions selection and BM25F fallback
│   ├── runtime/            # SDK execution, worker lifecycle and tool policies
│   ├── plugins/
│   │   ├── execute_code.py # Backend dispatcher (validation + sandbox.run)
│   │   ├── workers.py      # Worker dispatch and result collection tools
│   │   ├── workspace_files.py # Direct workspace text artifact access
│   │   └── sandbox/        # Pluggable sandbox backends
│   │       ├── local.py    # LocalSubprocessBackend (LOCAL mode)
│   │       ├── session_docker.py # SessionDockerBackend (MINIO mode)
│   │       └── remote_docker.py  # Legacy one-shot backend
│   └── skills/             # Catalog, matching, loading, proposals and extraction
├── configs/
│   ├── prompts/            # SOUL.md / USER.md / MEMORY.md templates
│   ├── skills/skill-creator# Built-in meta-skill for authoring new skills
│   └── agents/             # Default session-reviewer and worker profiles
├── utils/
│   ├── workspace.py        # Per-user persistence (routes to backend below)
│   ├── context_assets.py   # Memory index limits and skill directory guidance
│   ├── storage_backend/    # Pluggable storage backends
│   │   ├── localfs.py      # LocalFSBackend (LOCAL mode)
│   │   └── minio_sdk.py    # MinIOSDKBackend (MINIO mode)
│   ├── history_compressor.py  # Structured history compaction
│   ├── embedding.py
│   └── token_counter.py
├── deploy/
│   └── sandbox-image/      # Dockerfile + entrypoint for evoagent-sandbox
├── evaluation/             # response generation + LLM-judge scripts
├── REPRODUCIBILITY.md
├── CITATION.cff
├── SECURITY.md
├── CONTRIBUTING.md
└── README.md
```

## Running the Evaluation Scripts

The paper's experiments ran on an internal business version with proprietary data and cannot be reproduced from this repository ([REPRODUCIBILITY.md](REPRODUCIBILITY.md)). The two scripts under `evaluation/` run the same kind of comparison on your own data:

```bash
# Compare a bare model with the full agent on your own test cases (5-dimension LLM judge)
python evaluation/rq1_capability/run_eval.py --test-set DATA --mode baseline_context --output ... --yes
python evaluation/rq1_capability/run_eval.py --test-set DATA --mode evoagent         --output ... --yes
python evaluation/rq1_capability/judge.py    --test-set DATA --baseline ... --treatment ... --judge-model ... --output ... --yes
```

Compare backbone models by repeating the run with another `--model` and the same `--judge-model`.

## Test Dataset

The 172-sample foreign-trade corpus behind the paper (distilled from 664 multi-turn production dialogues) contains proprietary business data and cannot be released, so the results in the paper are for reference only. The scripts in `evaluation/` run on any test set that follows the schema in `evaluation/README.md`.

## FAQ

**Do I need every API key listed in `.env.example`?**
No. Only `OPENAI_API_KEY` is required. The others (Doubao, Tavily) only activate the matching plugin — leave them empty to disable that plugin. If `DEFAULT_PLUGINS=all`, unconfigured plugins will load but return a clear "API key not configured" error when the agent tries to call them.

**The agent says "Model not found" / 404 from my OpenAI endpoint.**
`MODEL`, `MODEL_VISION` and `COMPRESSION_MODEL` default to names from the paper's experimental setup. If your endpoint doesn't expose those names, override via env vars: `MODEL=gpt-4o`, `COMPRESSION_MODEL=gpt-4o-mini`, `MODEL_VISION=gpt-4o` are reasonable defaults on the public OpenAI API.

**What happens to my data?**
In LOCAL mode, every interaction is written to `data/workspace/{user_id}/` on the server process's local disk. In MINIO mode, the same per-user tree lives as keys under `{user_id}/...` in your MinIO bucket. Nothing is sent to third parties except the LLM calls you have configured. `.gitignore` excludes `data/` and `logs/` — don't commit them.

**Is `execute_code` safe?**
LOCAL execution is a subprocess under the server's user account, without
kernel isolation. MINIO execution uses a reusable Docker session container and
an s3fs workspace, optionally on a separate host. Containers share the configured
network mode and MinIO credential scope; the current backend does not implement
per-user STS credentials or per-call network isolation. Review
[SECURITY.md](SECURITY.md) and the [runtime details](docs/cloud-agent.md) for the
current boundaries. Exclude `execute_code` from `DEFAULT_PLUGINS` if it is not
needed.

**Can I deploy this behind a public URL?**
Not as-is. At minimum: put it behind an authenticating reverse proxy, disable `execute_code`, add rate limiting, and review [SECURITY.md](SECURITY.md) in full. This is a research codebase.

**How do I add my own plugin / skill / sub-agent?**
See [CONTRIBUTING.md](CONTRIBUTING.md) — short sections on each.

**The agent keeps saying "Hi, I'm EvoAgent" — can I change that?**
Edit `configs/prompts/SOUL.md`. On first interaction it is copied into the user's workspace at `data/workspace/{user_id}/prompts/SOUL.md` and refreshed when the platform template sync version changes (so source template edits propagate while user memory remains intact).

**Why does `ruff check .` pass but my IDE shows warnings?**
The ruleset in `pyproject.toml` is deliberately loose (E, F, I, UP, B only — no line-length enforcement, no Pylint-style nitpicks). Tighten locally if you like, but CI only enforces the shipped config.

## Citation

If you use EvoAgent in your research, please cite:

```bibtex
@misc{zhang2026evoagent,
  title         = {EvoAgent: An Evolvable Agent Framework with Skill Learning and Multi-Agent Delegation},
  author        = {Aimin Zhang and Jiajing Guo and Fuwei Jia and Chen Lv and Boyu Wang and Fangzheng Li},
  year          = {2026},
  eprint        = {2604.20133},
  archivePrefix = {arXiv},
  primaryClass  = {cs.CL},
  url           = {https://arxiv.org/abs/2604.20133},
  note          = {Aimin Zhang is the corresponding author.}
}
```

See [CITATION.cff](CITATION.cff) for the machine-readable citation record.

## License

Apache License 2.0. See [LICENSE](LICENSE).

## Public distribution

This release retains formal author names, copyright notices and official
repository links. Corporate author email addresses and deployment-specific
service details are omitted. This is an attributed release, not an anonymous one.

Configure one public application origin through `SERVER_BASE_URL`; serve the UI
and its `/api` routes from that same origin. The frontend uses same-origin URLs.
Set `ALLOWED_ORIGINS` for that origin when deploying. Local listener addresses
are development settings, not advertised service entrances.

Provider URLs are separate outbound configuration: `OPENAI_API_BASE`,
`OPENAI_API_BASE_SECONDARY`, `OPENAI_API_BASE_VISION`, `EMBEDDING_API_BASE`,
`DOUBAO_API_BASE` and `APIFY_API_BASE` include their API base paths.
`DOUBAO_GENERATIONS_URL` and `DOUBAO_EDITS_URL` accept complete gateway routes.
Set storage endpoints and scraper actor IDs through the environment.
Do not add deployment hostnames or credentials to the example file.

Before sharing source, run `python3 scripts/release_check.py --history --output /tmp/evoagent-source.tar.gz`.
It checks all reachable Git history, current tracked source and non-ignored new files, then packages only
that checked snapshot, excluding Git history and local state. Upload this archive,
not the working directory. The check detects known disclosure patterns and common
credential formats; review additional deployment-specific secrets before upload.
