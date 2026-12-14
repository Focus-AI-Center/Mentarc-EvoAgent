# Questions, delegation sources, tool outcomes and measured usage

## A question ends its own run

Main and directly connected child SDK agents share a tool-result callback for `ask_user_question`.
After a valid question result, the SDK finishes the current tool batch and returns
without another model request. Invalid arguments remain correctable by the model.
Already dispatched parallel tools retain their real results. Asking does not
undo their work or block another agent's independent tasks.

Each question result contains a `question_id`. A delegated question also travels
with its owner and task ID. The UI attaches this identity to an option selection
or free-text answer:

```json
{
  "userId": "alice",
  "sessionId": "research",
  "answerTo": {
    "question_id": "<question ID from the card>",
    "agent_type": "worker",
    "task_id": "report-a"
  },
  "data": {"input": "PDF"}
}
```

The server resolves the question against saved history. Submitted task/owner
values must agree with that record; they cannot select an arbitrary worker.
A pending child answer reuses its original task thread before skill matching
or a parent model call. A direct question continues the current agent. Answered,
unknown and mismatched identities produce a visible error without starting work.
Legacy text replies remain supported through ordinary model-directed handling.
The model and summary input retain the answered question's ID and text, while
the user's saved/displayed answer remains unchanged. An answer to a local
question continues that task without repeating trigger-based skill matching.

Answer metadata lives on the user history message. Compression carries pending
questions in deterministic metadata and its recovery index, so IDs do not depend
on an LLM reproducing them. Answered questions are not resurrected from an older
waiting receipt. New waiting or delivered receipts supersede older question
cards for that same worker/task. Question cards are separate; there is no merged
questionnaire or scheduler that parks a task awaiting an answer. Internal
[file-producing workers](workers.md) cannot ask the user directly.

Implementation: [questions](../core/runtime/questions.py), [question tool](../core/plugins/ask_user.py)
and [chat UI](../app/static/index.html).

## Delegation receives a source snapshot

The main agent captures these inputs before starting the turn's execution:

| Section | Meaning |
|---|---|
| `current_user_input` | This turn's original input, including inline file text when supplied |
| `current_attachments` | Copies of this turn's image and file metadata/content |
| `prior_assets` | Up to 100 typed resource references from earlier history |
| Parent model notes | The model-written `context`, kept separate from source material |

Both explicit delegation and skill handoff use this same snapshot. Source data
is added to the worker's user-role input, rather than promoted into system
instructions. The worker follows its assigned task and keeps current uploads
distinct from historical outputs. A prior generated file is not proof that the
current task has already been completed.

`parent_history` remains available for additional detail. The snapshot does not
copy the entire parent conversation or include business-specific data parsers.
It is separate from the durable memory system.

Implementation: [delegation context](../core/runtime/delegation_context.py).

## Tool results and delivery facts

The adapter preserves successful legacy text and serializes dictionary results
as JSON. Explicit `ToolResult.error` is retained, including when `output` is
empty. Built-in search, fetch and image failures return an explicit error
envelope. Runtime handling does not guess success from English error wording.

Before display truncation, a tool result is projected into:

- `status`: `success`, `partial`, `error` or `unknown`;
- `is_error` and an optional `error`;
- `artifacts`: typed output references with their original URL and field.

Unstructured legacy text has `status=unknown`. Structured failure fields establish
an error. Generated references come from explicit output fields (`image_path`,
`file_url`, `download_url`, and similar fields) or output lists. A link in prose,
a source URL or a tool input is not automatically a generated artifact.

Delegation receipts retain individual `tool_outcomes` and artifact provenance.
In main-agent delegation chains, child artifacts have `delivery_status=produced`
and child text is internal. The main agent reads and verifies stored result files
before delivery. Direct user sessions retain their response and preview events.
Tool-result cards alone do not establish delivery. Intermediate files are not
automatically delivered, and there is no separate `deliver_artifacts` tool.

`execution_status=completed` means a tool invocation returned; it is distinct
from business success. A receipt's `delivery_complete` describes visible delivery,
not proof that all calls succeeded. Individual failed attempts remain visible
even if a later call succeeds; same-name calls are not assumed to be retries.
Fatal runner errors still produce failed receipts.

Implementation: [tool results](../utils/tool_results.py), [SDK events](../core/runtime/events.py)
and [delegation receipts](../core/delegation.py).

## Measured usage

Every main or direct child turn starts an independent collector. Delegated
workers explicitly inherit their parent's collector. SDK responses are
deduplicated by run and response position, including after compaction.
Reused or absent provider response IDs do not collapse separate requests.
Provider model names are retained when available.

Metrics expose `usage`, `usage_by_model` and `usage_by_category`: request counts,
input/output/total tokens, cached input tokens and reasoning tokens when the
provider reports them. Main, child, compression, embedding and vision calls have
separate categories. Tool Search records Decisions calls under `tool_search_decisions`.
Standalone session reviews report their own usage. Background skill extraction
logs screening (`skill_gate`) and full extraction (`skill_extraction`) in a
separate scope, outside chat metrics.

`context_tokens` is the current history estimate; the old `tokens` field remains
as a compatibility estimate. Neither measures billed usage. Missing provider
usage is not synthesized, and fixed-price image/service costs are not estimated.
The former unused `needs_followup` completion-check model call has been removed.

Implementation: [usage data](../utils/usage.py), [SDK usage scope](../core/runtime/usage.py)
and [SDK run composition](../core/runtime/execution.py).

## SSE event protocol

HTTP chat streams encode each event as `data: <JSON>` followed by a blank line.
The outer object has `code` and `content`; chat routers also attach `requestId`.
Structured event content is itself JSON text and must be decoded separately.

| Code | Content and consumer behavior |
|---|---|
| 0 | Validation or answer-routing error text |
| 2 | Assistant response text; append in order |
| 3 | Stream markers such as `stream_start` and `stream_end` |
| 4 | Tool call JSON: `id`, `name`, `arguments` |
| 5 | Tool result JSON: `id`, `name`, `result`, typed outcome fields; progress may add `streaming` |
| 6 | Token, cost and execution metrics |
| 7 | Browser schedule create/delete records |
| 8 | HTML preview metadata for supported render tools |
| 9 | Todo task snapshots |
| 10 | Structured question with a saved question ID and options |
| 12 | Staged skill proposal containing every proposed file |

Internal child text is not forwarded as code 2. Its task activity uses code 5
with `name=worker_progress`; a stable per-attempt ID updates one card and
`streaming=false` marks its terminal frame. The main agent's response remains
code 2. Direct child sessions retain their own response, question and proposal
events. See [worker progress](workers.md#dispatch-and-collection).

Ordinary display results may be truncated independently of SDK input and saved
execution facts. Internal task receipts remain complete JSON so clients can
decode their files and status; proposal cards use their separate full code 12
payload. Display frames are not evidence that a business action succeeded or
that an artifact was delivered.

## Verification and boundaries

Offline tests run the installed SDK with scripted models and local workspaces:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p asyncio \
  tests/unit/test_runtime_contracts.py tests/unit/test_skill_evolution.py \
  tests/unit/test_usage.py -q
```

Tests exercise run boundaries, independent parent work, saved answer routing,
frontend answer identity, source snapshots, typed artifacts, explicit errors,
update confirmation and measured parent/child usage. Live model behavior and
cloud performance require separate evaluation. These components add no session
execution locks, distributed ownership or automatic tool retries.

## Delegation audience

`SubAgentTool` explicitly invokes ordinary profiles with `delegated=True`;
`WorkerTool` uses the same internal audience contract. Only the main agent
communicates with the user in those chains. Delegated children return full
response files and bounded receipts, while progress cards show execution only.
User questions and skill confirmation cards belong to the main agent.

Direct `/api/sub-agent/{type}/chat` sessions do not set this flag and retain
user-facing replies, questions and proposals. The profile's stored instructions
are not rewritten. See [invocation audience](agent-coordination.md#invocation-audience-and-internal-results).
