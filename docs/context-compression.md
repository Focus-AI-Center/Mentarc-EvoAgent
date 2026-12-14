# Context compression

For example, an agent reads a long document, compares several sources and then
loads another skill in the same user turn. The new tool results can exceed the
history watermark before the next user message arrives. Compression must retain
the user's constraints, known facts, completed actions and recoverable resources
so the agent can continue without repeating work.

## One path at turn and tool boundaries

Main and child agents use `HistoryCompressor.compress_history()` before execution
and through `CompactingAgent.get_all_tools()` before each SDK model request. The
SDK adapter waits for the previous parallel tool batch to complete, folds its
items into canonical history, and replaces the model input only after successful
compression. Completed SDK items represented in the new history are cleared
from the pending item list so they cannot be appended again.

This keeps one SDK run and its step budget. Already queued SSE events, raw model
responses and usage remain available. Tools are neither re-executed nor emitted
again. Persistence uses the compacted base plus subsequent SDK items; the main
and child entrypoints share the same adapter.

## Model and history budgets

The main agent and child agents use the selected request or profile model.
In automatic mode, `utils/context_budget.py` resolves its window from a local
table or a configured alias. Only recognized base names and dated snapshots
inherit published limits. Configure a smaller value if a gateway limits requests.

```text
available = model window - estimated instructions and schemas - 16000 output - safety margin
summary trigger = available * COMPRESSION_THRESHOLD
summary target = available * COMPRESSION_TARGET_RATIO
```

With a 400,000-token window and 16,000 estimated tokens of instructions and
tools, the default history budget is 360,000 tokens. Both turn start and tool
steps leave history untouched below 288,000 tokens. At the threshold the
compressor plans the replacement on a copy. If older messages need a summary,
the original guides remain in the fork input until the summary succeeds.
The 108,000 target budgets the retained messages, current guides and final
summary. Protected recovery records, the latest request, and framing can push
the result above this soft target. A successful replacement must shrink history.

At turn start both the main agent and child agents use the SDK's enabled
tool definitions and instructions. Deferred tools count only after activation.
The SDK refreshes this estimate before each inference. The tokenizer uses
Unicode text and excludes replay metadata. These are estimates and cannot
guarantee provider acceptance. Fixed mode and unknown models use
`MAX_HISTORY_TOKENS` as a history budget. For the previous 64,000 trigger, set
`CONTEXT_WINDOW_MODE=fixed`, `MAX_HISTORY_TOKENS=128000` and `COMPRESSION_THRESHOLD=0.5`.

## Oversized tool results

For SDK tools with `workspace_file` available, the runtime saves oversized UTF-8
text to `sessions/<session-id>/.tool-results/<id>.txt` on the user's configured
Workspace backend. Model input and saved history contain a bounded head/tail
preview, outcome, path and recovery hint. The event channel still uses the
original display preview and artifact information. The full text can be read
with `workspace_file(action="read", path=..., offset=0)`. Continue with
`next_offset` for subsequent pages. Listing the directory also supports paging.
Nested session IDs such as `team/thread` use the same path components for
history and result files. Snapshots include both. Deleting a session removes
only its own stored results.

On a failed write the receipt has `stored_complete=false` and no usable path.
A quarter of the inline byte limit is reserved for the preview before adding URLs.
Guides, workspace reads, tool discovery, HTML delivery, questions, tasks,
schedules and delegation protocols stay inline.
Storage is independent of the history compression level. Set
`TOOL_RESULT_STORAGE_ENABLED=false` to disable it.

## Summary fidelity and input budgets

By default, the agent calls its current model directly with the same instructions
and enabled tool definitions. It appends a summary request to the original SDK
input, including guide bodies. Within a run it uses live SDK items. At turn
start it reconstructs input from saved history. The prompt marks the recent
messages to be retained separately. Tool choice is disabled and no tool executor
runs. The extra instruction never enters the main conversation.

This allows prefix cache reuse when the provider has a matching entry. Changed
tools, instructions or reconstructed messages can reduce hits. A cache miss alone
does not trigger another request. Compression usage includes provider-reported
cached input tokens.

If the fork exceeds the input budget, fails or produces an invalid response,
the standalone path uses the remaining shared deadline.

The standalone model receives the chronological model-visible transcript,
including tool names, arguments and any stored-result receipts. Original
guides stay out of the summary prompt. Previous summaries are
marked as historical data, and their recovery index follows a separate
deterministic path instead of being recursively copied into prose.

If the transcript exceeds the summary input budget, it is split into contiguous
token-bounded fragments. Every character is assigned to a fragment. Message or
sentence boundaries are preferred; an exceptionally long span may continue in
the next fragment. Fragment instructions identify this possibility. Their
summaries are merged with the same fact-preservation rules, within a bounded
number of rounds. Prompts and framing count toward the input budget.

The output preserves intent and user corrections, object-specific facts and
values, evidence and uncertainty, decisions and failures, completed work,
remaining tasks and next actions. Reading, generating, validating and delivering
are distinct states. A structured summary still depends on the model's judgment;
complete input coverage does not guarantee perfect semantic retention.

Only a normally completed response containing one nonempty, closed
`<summary>...</summary>` block is accepted. Truncated, refused, empty or malformed
responses are rejected. Optional analysis blocks are removed and never saved;
reasoning-only output cannot substitute for a summary.

The standalone model has a separate window. Automatic sizing reserves the
completion budget and safety margin. For an unknown summary model the default
input limit is 32,000. An explicit input limit can further reduce a known window.

## Recent messages and tool pairs

When the newest user message falls outside the raw tail, code appends a
verification copy to the summary. Inputs above 4,000 characters retain the
first 3,000 and last 1,000. Repeated compression carries only the most recent
copy. The next summary request includes that excerpt once as historical user
data, so a short follow-up still has the earlier constraints available. Answer
excerpts include the saved question identity. Pasted XML alone does not mark
a user message as a runtime summary.

Moderate compression retains up to the configured recent-message target, within
a separate tail token budget. A parallel tool group can increase the message
count to keep its calls and results together. If that whole group is too large,
it moves into the summarized prefix instead of retaining an unbounded current
user turn or truncating individual tool results. Incomplete tool-call groups are
folded into the summarized prefix. Aggressive compression retains no raw tail.

Light compression skips the summary model. It unloads reloadable skill
documents and removes JSON formatting whitespace while preserving literal
numbers and string values. Large plain-text results remain intact. It can
therefore save less space than moderate or aggressive compression.

## Recovery references

A deterministic index preserves task identities, skill reload pointers and
typed resource references across compression:

- The index contains task identity, status, output directory, resume routing
  and outstanding questions. Error, next step and instruction fields each retain
  up to 192 characters so retry warnings survive compression. Full receipts,
  including worker call logs and file lists, stay in structured session data
  outside the index budget.
- Pending question identities and answer routes follow a deterministic path.
  Answered questions are removed, including when an old waiting receipt remains
  in a summary. Questions that cannot fit the recovery budget prevent compression.
- The latest `todo_manager` snapshot in the folded prefix is saved as structured
  metadata. Main and child agents prefer any newer snapshot in the raw tail,
  including an empty list. This metadata is excluded from the model input.
- Skill pointers contain the skill name and, when relevant, its reference path.
  They instruct the agent to reload originals and do not establish that a guide
  is currently loaded.
- Results come from explicit output fields such as `details_url`, `file_url`,
  `download_url`, `artifact_url`, `image_path`, `files`, `images` and
  `artifact_refs`. Arbitrary nested source links are not promoted to results.
- Uploads and source URLs remain distinct from output files. URL values are
  copied from the original records rather than reconstructed by the summary.

The index holds up to 100 complete references. Code protects the latest three
explicit results, latest upload group and latest stored tool path. Large tool
results reserve receipt space for the newest three complete output URLs first,
then add older links within the remaining allowance. The full output stays in
the workspace after a successful write. When required links exceed the index
budget, the model receives one recovery path per affected stored result.
Structured session data retains the complete URLs and their paths for later
folds. Links without a stored copy still require space in the index. Mentioning
or fetching an old URL leaves upload and result order unchanged. When
optional references fit the prompt budget, the final summary request asks for
a `<retained_refs>` array of candidate IDs. Code resolves IDs to exact original
values. Missing selection uses the deterministic ranking. An invalid selection
or insufficient space for a protected or selected reference cancels replacement.
Older optional records can be evicted. Metadata keeps chronological order.

## Skill lifecycle and failure handling

Moderate compression keeps the latest turn's original guide pairs within a
separate budget. Main documents have priority over references. Within each
group newer loads have priority. A current reference can retain its original
main guide from a prior turn. When a first `get_ref` returns both documents,
the compressor budgets them separately within the same call. If only the main
guide fits, the result retains that guide and a reference reload hint. A later
load of the same reference removes the obsolete hint. If all messages fit
in the recent tail after projecting out guide bodies, there is no older
history to summarize. The compressor applies the guide budget directly.
The mounter keeps tools required by surviving guides and releases the other
skill grants. Unloaded documents can be retrieved using their reload pointers.
Resident tools and independent search grants have separate lifecycles.

After compression, a newly reloaded guide can temporarily exceed the soft
watermark while remaining below the resolved history budget. If the new SDK calls only
reload guides, the next model request is allowed to use them. This prevents a
load/unload loop. Guides exceeding the full configured history budget still
require smaller main documents and on-demand references.

One timeout covers all fragment and merge requests. The time available is
also limited by the child timeout or, once a worker has been dispatched,
the main worker registry's reply deadline. A standalone main run has no worker deadline.
Below the minimum remaining time the summary is skipped. A real model attempt
emits one transient `context_compaction` SSE row (codes 4 and 5), excluded
from tool counts. Code 6 for main, child and automatic handoff turns includes
`context_tokens`, `history_budget_tokens`,
`compression_threshold_tokens`, `compression_target_tokens`, `compression_count`
and `compression_saved_tokens`. Request failure, invalid
output, timeout, an unfit recovery index, or a summary that is not smaller keeps
the original history and does not unload tools. Failed expensive compression
attempts are not retried on every tool step within the same compressor instance;
a new request can try again. User cancellation propagates rather than becoming
an accepted summary. Successful guide-only unloading can avoid a model call.

For a known model in automatic mode the compressor checks the complete candidate
against the available budget before changing history, counters or tool grants.
If the input still exceeds the budget, the SDK stops before inference and reports
the token counts. The stream adapter also observes failures of the SDK background
task during tool discovery, when the SDK can leave its event queue open.
The saved history remains available for a retry. Fixed mode and unknown models
use the configured fallback as a compression threshold basis only.

## Configuration

| Setting | Default | Purpose |
|---|---:|---|
| `CONTEXT_WINDOW_MODE` | auto | Model-based sizing or fixed history budget |
| `MODEL_CONTEXT_WINDOWS` | {} | JSON map from model IDs to window sizes |
| `MAX_HISTORY_TOKENS` | 128000 | Fallback or fixed history budget |
| `CONTEXT_SAFETY_TOKENS` | 8000 | Headroom for known model windows |
| `COMPRESSION_THRESHOLD` | 0.8 | Trigger as a fraction of available history |
| `COMPRESSION_TARGET_RATIO` | 0.3 | Soft target after a summary |
| `COMPRESSION_LEVEL` | moderate | none, light, moderate or aggressive |
| `COMPACTION_KEEP_SKILL_TOKENS` | 80000 | Maximum retained skill tokens, zero disables retention |
| `MAX_HOT_TAIL_MESSAGES` | 4 | Recent-message target, zero disables the tail |
| `HOT_TAIL_RATIO` | 0.1 | Fraction available for ordinary recent messages |
| `COMPRESSION_HOT_TAIL_TOKENS` | unset | Absolute override for the tail ratio |
| `COMPRESSION_MAX_INPUT_TOKENS` | unset | Optional cap on the complete summary request input |
| `COMPRESSION_OUTPUT_TOKENS` | 8000 | Per-summary completion budget |
| `COMPRESSION_TIMEOUT_SECONDS` | 120 | Shared compression deadline |
| `COMPRESSION_MIN_SECONDS` | 45 | Minimum remaining turn time to begin a summary |
| `COMPRESSION_ASSET_INDEX_CHARS` | 12000 | Recovery index character budget |
| `TOOL_RESULT_STORAGE_ENABLED` | true | Save oversized tool text to Workspace |
| `TOOL_RESULT_MAX_INLINE_BYTES` | 24000 | Inline text limit in UTF-8 bytes |

`MIN_MESSAGES_TO_KEEP` remains a legacy fallback when `MAX_HOT_TAIL_MESSAGES` is
unset. `COMPRESSION_MODEL` selects the fallback model. The optional input cap and
completion budget apply to both summary paths. Compression is separate from the durable
`MEMORY.md` index and its registered files.

## Offline verification

```bash
PYTHON_DOTENV_DISABLED=1 MINIO_ENDPOINT="" OPENAI_API_KEY=offline-test \
  OPENAI_AGENTS_DISABLE_TRACING=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p asyncio \
  tests/unit/test_history_compression.py tests/unit/test_sdk_compaction.py \
  tests/unit/test_skill_tool_lifecycle.py tests/unit/test_context_migration.py -q
```

The tests verify complete input coverage, Unicode/token handling, malformed and
truncated responses, deadlines and cancellation, nonshrinking summaries, tool
pair boundaries, exact resource recovery, repeated compression, fresh SDK tool
schemas, guide reloads, and persistence through the real main/child SDK loops.
They use scripted models and local storage without paid model calls. Summary
quality on real tasks requires separate model evaluation.
