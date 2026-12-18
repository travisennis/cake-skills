---
name: analyzing-cake-sessions
description: Analyze a persisted cake session (`~/.local/share/cake/sessions/{uuid}.jsonl`, or `$CAKE_DATA_DIR/sessions/`) to find issues, recommend setup improvements, or score how cake performed. Use `debugging-cake` for reactive triage of a just-failed run, `debugging-cake-sandbox` for sandbox errors.
---

# Analyzing Cake Sessions

Inspect persisted cake session files and produce a concise, evidence-backed
report. The workflow always produces a **findings report**. When the request is
phrased as evaluation, scoring, assessment, or quality review (rather than
investigation), also append the **Quality scoring appendix** in Phase 5.
Triggers like "how well did cake do", "rate this run", "evaluate this session"
call for the appendix; "what went wrong", "find issues", "audit this session" do
not.

This skill is retrospective. The current-invocation reports, where the build
provides them - `cake doctor`, `cake debug config`, `cake debug grants`,
`cake debug tools`, and `cake debug skills` - describe the configuration of the
invocation running the analysis, not the selected session. Use `cake debug
session` for the selected session's state, liveness, artifacts, tasks, and
telemetry. Use the other reports only to ground what the user's current setup
resolves to; never present them as historical evidence about the session under
analysis.

## Phase 0: Ground the analysis

Analyze what cake can actually do and what the user actually configured - not
what the analyzing agent assumes.

1. Read the session's own `prompt_context` records: they are the exact AGENTS.md,
   skills, environment, and tool context that run received. This is the primary
   evidence for prompt/context findings.
2. Ground recommendations in the user's setup. By default, name changes to the
   user's own artifacts: `AGENTS.md`, skills, the system prompt, tool selection,
   and `settings.toml`. Recommend cake-upstream code changes only when the user
   is developing cake or explicitly wants to file an issue, and say so.
3. Only raise issues valid for cake's actual toolset. A user-facing tool list is
   in the session's `prompt_context`; if you have the cake source, its tool
   definitions are authoritative under `src/clients/tools/`.

## Phase 1: Locate and validate the session

Accept: an absolute session path; a session UUID (resolved under the sessions
directory); or an implicit request to find the most recent/interesting session.

```bash
if [ -n "${CAKE_DATA_DIR:-}" ]; then
  SESSION_DIR="$CAKE_DATA_DIR/sessions"
  TELEMETRY_DIR="$CAKE_DATA_DIR/session-telemetry"
else
  SESSION_DIR="$HOME/.local/share/cake/sessions"
  TELEMETRY_DIR="$HOME/.cache/cake/session-telemetry"
fi

ls -t "$SESSION_DIR"/*.jsonl 2>/dev/null | head -10   # recent candidates
SESSION="$(ls -t "$SESSION_DIR"/*.jsonl 2>/dev/null | head -1)"
printf '%s\n' "$SESSION"
```

If the input is ambiguous, list candidates and choose by working directory,
timestamp, and visible task content. The newest file may be the session running
this analysis; check its first user message and skip it if so.

Current persisted sessions are append-only JSONL format version 4:

1. First non-empty line: one `session_meta`.
2. Each CLI invocation appends `task_start`.
3. The invocation may append `prompt_context` audit records.
4. Conversation records: `message`, `reasoning`, `function_call`,
   `function_call_output`.
5. The invocation should end with `task_complete`.

Validate: the file exists and is valid JSONL (allow a possible partial trailing
record); the first record is `session_meta` with `format_version: 4`. Inspect
`session_id`, `working_directory`, `model`, `tools`, `cake_version`, git
metadata. Redirected `--output-format stream-json` output is not a resumable
session.

Cake also reads legacy formats read-only: format 2 starts with `session_start`
(no task boundaries or usage records) and format 3 starts with `init`; its body
`init` lines are metadata and one `result` maps to a synthetic
`task_start`/`task_complete` pair with task id `legacy-result` (latest body
`init` or header timestamp; result outcome, duration, turn count, optional
permission denials, and usage; `tool_call_count` absent, `num_turns` ignored,
`error_max_turns` mapped to `limit_exceeded` with limit `max_turns`). Legacy
files predate native compaction checkpoints and `turn_usage` purpose metadata,
and are never rewritten: `--resume --read-only`, `--fork`, listing, usage,
replay, and `debug session` read them, while an appending `--resume` and
`sessions checkpoint` reject them with exit 3. A format-3 `result` is the only
legacy task-level usage source; format 2 has no task records.

### Liveness

Before treating a missing trailing `task_complete` as truncation or a crash,
check whether cake is still writing. Mtimes are only a signal.

```bash
SESSION_ID="$(awk 'NF { print; exit }' "$SESSION" | jq -r '.session_id')"
TELEMETRY="$TELEMETRY_DIR/$SESSION_ID.ndjson"

printf 'Current UTC: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
TZ=UTC stat -f 'JSONL mtime: %Sm' -t '%Y-%m-%dT%H:%M:%SZ' "$SESSION"   # macOS
[ -f "$TELEMETRY" ] && TZ=UTC stat -f 'telemetry mtime: %Sm' -t '%Y-%m-%dT%H:%M:%SZ' "$TELEMETRY"
tail -3 "$SESSION"
[ -f "$TELEMETRY" ] && tail -3 "$TELEMETRY"

if command -v lsof >/dev/null 2>&1; then
  lsof -t "$SESSION" 2>/dev/null
elif command -v fuser >/dev/null 2>&1; then
  fuser "$SESSION" 2>/dev/null
else
  echo 'No lsof or fuser; liveness unknown.' >&2
fi
```

On Linux, use `TZ=UTC stat -c 'JSONL mtime: %y' "$SESSION"`. A non-empty
`lsof`/`fuser` result means cake still holds the session; if either mtime
advances, wait and recheck. Classify a missing trailing `task_complete` as
truncated only after mtimes stop advancing and no writer is found.

Do not modify the session file during analysis.

## Phase 2: Understand record types

Distinguish records restored into model history (they consume LLM context) from
diagnostic metadata. This matters for any "session bloat" or "context growth"
recommendation.

The session file is the **raw audit history**: every record ever appended,
including retired conversation records and diagnostics. **Model-visible
context** is a projection of that history: all conversation records when no
checkpoint exists, or the latest checkpoint's summary and retained tail plus
later history when one does. Use raw history for tool-use, outcome, and
integrity findings across the whole session; use the active projection for
what the model saw, context size, and context-growth findings.

**Conversation records** (restored via `--resume`/`--fork` and projected into
requests): `message`, `reasoning`, `function_call`, `function_call_output`.
A `message` with `"undelivered": true` is audit-only: replay emits it, but
resume, fork, checkpoint preparation, and the projection skip it.

**Metadata / audit-only** (never provider messages): `session_meta`,
`task_start`, `task_complete`, `prompt_context`, `hook_event`,
`skill_activated`, `mcp_tools_activated`, `turn_usage`, `compaction_start`,
`compaction_end`, and `compaction`. A `compaction` record is a durable
checkpoint: its `summary` and `retained` tail enter a request only through the
active projection below; `compaction_start` and `compaction_end` never enter
model context. `prompt_context` is an audit snapshot, not a record restored as
a conversation message.

Implications: metadata and lifecycle records add zero LLM messages;
`prompt_context` is an audit snapshot, not what the model saw on later turns;
retired raw conversation records remain in the file for audit and replay but do
not enter later requests.

> **`turn_usage` ordering caveat**: `turn_usage` is a per-provider-attempt
> accounting record. Cake writes one for every provider attempt that reports
> usage (main-agent and compaction-summary), at the provider boundary - after
> the response is parsed, before the agent appends that response's conversation
> records - so a `turn_usage` line can appear *before* the
> `reasoning`/`function_call` items it accounts for, and its
> `timestamp` can be microseconds *later* than theirs. Append order and payload
> timestamps are captured at different points in the provider/agent pipeline; the
> ordering is intentional and keeps usage durable when the attempt is retried,
> discarded, or the task fails before conversation records are persisted. Read the
> record by its `turn`, `attempt` (1-based), `terminal_class`, and `usage`
> fields. On main-agent records, `attempt` and `terminal_class` appear only for
> retried or failed attempts; a first successful main-agent attempt keeps the
> legacy shape with both fields absent, even when the run later discards that
> response under context pressure, so never infer a discard from the usage
> record alone. Compaction-summary records always carry both fields. A
> `turn_usage` line before parsed response items is not a session-integrity
> problem.
>
> The record is also streamed: a live run with `--output-format stream-json` and
> `cake --output-format stream-json replay <uuid>` emit a `turn_usage` record for
> every main-agent provider attempt that reports usage, with the same payload as
> the session record. The ordering caveat applies to a stream too. The session
> file remains the durable ledger; a stream is a live view that can be truncated.
> `task_complete.usage` remains the task aggregate, not the current context size.
> A `turn_usage` record may also carry `context_window` and
> `remaining_context_tokens`, but only when the model configures a context window
> and `usage_presence` is `complete`. Partial or legacy records omit them, so
> missing budget fields mean "not measured", not a zero or unchanged context.
> Summary and compaction provider attempts are session and telemetry audit data;
> they are never streamed as context measurements. Compaction summary attempts
> also write session and telemetry `turn_usage` records with
> `purpose: "compaction"`, `compaction_id`, and `summary_step`; live and
> replayed stream-json omit them, though `task_complete.usage` still includes
> their tokens. Filter on `purpose`; an absent `purpose` means main.

> **Reasoning `summary` caveat**: it is a protocol artifact, not a human summary.
> On Chat Completions cake hardcodes `["Thinking..."]`; on the Responses API it is
> echoed for multi-turn but its value depends on the provider. Judge reasoning by
> the `content` field, never `summary`.

### Compaction checkpoints and the active projection

Native compaction keeps the session format at version 4 and adds a
`compaction` record with its own `checkpoint_version` (currently `1`): a summary
of retired history plus a `retained` tail. Automatic adaptive compaction wraps
a prepared attempt in `compaction_start` and `compaction_end` lifecycle
records; `cake sessions checkpoint` (external callers) appends one `compaction`
record. Raw history before a checkpoint stays in the file as audit
data; it is no longer sent to the model.

**Active projection.** The active checkpoint is the latest `compaction` record
in physical file order, not the newest timestamp or latest lifecycle end. If
there is no `compaction` record, the model-visible conversation is all raw
conversation records in order (excluding `undelivered` messages). With one, the
provider request is, in order:

1. The leading System/Developer **prompt prefix** for the current task - it is
   never retired and stays ahead of the summary. In the file, the stable System
   prompt is `session_meta.system_prompt` and the stable Developer messages are
   the latest task's first `task_start.prompt_prefix.stable_developer_count`
   `prompt_context` records (the runtime message is last when
   `runtime_context` is true; later `prompt_context` records belong to hooks or
   output schema). `prompt_prefix.decision` records whether the prefix was
   `initial`, `reused`, or `rebuilt`; sessions written before `prompt_prefix`
   existed still carry `prompt_context` snapshots, and resume or fork rebuilds
   the prefix. A mid-history `message` with role `developer` (for example a
   scoped `AGENTS.md` injection) is ordinary conversation history, not part of
   the prefix.
2. One Cake-authored user-role message containing the literal marker
   `[Historical context summary of earlier work in this session. It is
   reference material, not a new user request.]` followed by
   `compaction.summary`.
3. The `compaction.retained` records in stored order - the restricted
   `message`, `reasoning`, `function_call`, `function_call_output` union.
   Checkpoint-local `pin`, `origin`, `unconsumed_images`, `skill_read`, and
   `source_task` metadata are provenance, never provider-visible.
4. Raw conversation records after the latest `compaction` record's positional
   boundary, in order, skipping `undelivered` messages.

The boundary is the count of conversation items before the latest `compaction`
record (audit-only records and undelivered prompts do not count). Records before
it are never also sent from raw history, so retained copies appear once; the
leading prompt prefix stays even if the boundary is at or inside it. Earlier
checkpoints are audit-only: a later checkpoint's retained tail may carry content
from them, and the latest checkpoint replaces the projection.
`cake --output-format stream-json replay <uuid>` is the raw transcript stream,
not the projection: it emits pre-checkpoint records, lifecycle records, and the
checkpoint record in physical order, never expands the retained tail into extra
message/tool events, and leaves rebuilding the projection to the consumer.

**Lifecycle shapes.** Join `compaction_start`, `compaction`, and
`compaction_end` by `checkpoint_id`; summary-purpose `turn_usage` records join
the same operation through `compaction_id` (same UUID) and `summary_step`
(1-based logical summary request). All records carry `task_id`; `trigger` is
`threshold`, `overflow`, or `manual`. Automatic records also carry optional
`cause` (`task_end`, `pre_request_retry`, `mid_task`, `safety`, `overflow`),
effective `strategy` (`continuation` or `transcript`), `strategy_fallback`,
`summary_target_tokens`, estimates (`estimated_after_tokens`,
`estimated_reduction_tokens`, `estimated_summary_tokens`), and `elapsed_ms`.
Older records and external checkpoints omit these fields; absence means
unknown, not zero, and do not infer a cause from file position.
`strategy_fallback: true` records a fallback to transcript; with a recorded
strategy, absent/false means no fallback, while a record without `strategy` has
unknown effective strategy. `elapsed_ms` on `compaction_end` is recorded
operation time; `summary_time_ms` on the checkpoint is summary-stage time.
`cake debug compaction --session <UUID> --json` (when the build has the
command) reads the same records without locking or mutating and returns
`data.session.{operations,observed,retry_state,projection}` plus
`unavailable_live_state`; recorded fields are `null` when absent, and
`projection.decisions` are simulated preparation decisions from stored content
(`content_class` estimate), not observations.

- **Committed:** `compaction_start`, any summary-purpose `turn_usage` records,
  one `compaction`, then a `compaction_end` with `status: "committed"`. A
  checkpoint is durable and active as soon as it is appended; a missing end
  (killed writer) does not undo it. Stream-json and replay omit summary-purpose
  `turn_usage`, so their visible order is start, checkpoint, committed end.
- **Failed:** a prepared attempt writes start, then a failed end with
  `failure_class` (`timeout`, `provider_error`, `tool_call_markup`,
  `over_budget`, `incomplete`, `unsupported`, `limit_exceeded`, or `other`);
  candidate-validation failure omits `failure_class`. Summary failures can have
  summary-purpose `turn_usage` records and a `compaction_id` but no checkpoint.
  A failed attempt leaves the previous active checkpoint (or raw history)
  unchanged.
- **End-only skip:** `status: "no_op"` or `"no_fit"` writes only a
  `compaction_end` - no start, no checkpoint, no summary call - with the before
  estimate and basis; after and count fields are absent. A below-trigger check
  writes nothing.
- **Interrupted:** a start without an end (cancelled, disconnected, or killed)
  and a checkpoint without an end are valid; a new `task_start` abandons an
  unfinished task and compaction, a checkpoint with a new id abandons an
  unfinished start, and `task_complete` closes both. Replay emits only the
  records physically present. A committed end without its start or checkpoint,
  a second checkpoint for one `checkpoint_id`, or a non-committed end after a
  checkpoint is corrupt.
- **External checkpoints:** `cake sessions checkpoint` writes one `compaction`
  record with `trigger: "manual"` and no lifecycle records. It may omit
  `summary_usage` and `summary_time_ms`, and older checkpoints may omit newer
  provenance fields. Treat it as a normal active checkpoint.

**Usage and cache.** `task_complete.usage` is inclusive: it totals every
reported attempt for the task, main-agent and `purpose: "compaction"` alike,
including retries and failures. Sum all `turn_usage` for the task once to
reconcile; never add compaction `summary_usage` or summary-purpose `turn_usage`
again on top. Filter `purpose: "compaction"` out of main-agent measurements and
context size: compaction attempts never carry `context_window` or
`remaining_context_tokens`, never seed resume/fork's last-usage basis, and are
omitted from live and replayed stream-json `turn_usage` events even though the
stream's `task_complete.usage` still includes them. The active context baseline
is the most recent main-agent complete `turn_usage` after the latest checkpoint;
`task_complete.usage` is a task aggregate, not context size. A committed
checkpoint's optional `summary_usage` aggregates summary attempts (input,
cached input, output, hidden reasoning, visible output, total) and
`summary_time_ms` records summary-stage wall time. Both fields may be absent on
older or external checkpoints; `summary_usage` is also absent when the
summarizer made no model call (including file or command summarizers), and
`summary_time_ms` is absent when the summary stage was not measured. Optional
usage detail counters (`input_tokens_details.cached_tokens`,
`cache_write_tokens`, `output_tokens_details.reasoning_tokens`) are omitted
when the provider did not report them; on newer records a present `0` is a
measured zero, while older records may carry numeric zero placeholders whose
availability is unknown. `summary_usage` adds `cached_tokens_reported` and
`reasoning_tokens_reported`:
`true` means the detail was reported, `false` means unreported (the flat counter
is a placeholder), and absent/null means an older record or one supplied
without markers (unknown). Compute cache-hit percentages only from reported
values. Summary-purpose `turn_usage` and telemetry `api_attempt` attempts carry
`purpose: "compaction"`, `compaction_id`, and `summary_step`; `api_attempt`
timing is `request_ms` (start to headers), `parse_ms` (headers to parsed body;
0 if headers never arrived), `total_ms` (start to terminal record), and optional
`first_token_ms` (start to first observed assistant text delta; absent for
non-streaming requests and streams without text, not zero; `0` is valid, and
remaining generation is `total_ms - first_token_ms`). Missing `purpose` on old
records means main; missing `usage_presence`, budget fields, `summary_usage`,
timing, cache/reasoning details, or detail markers means not reported or not
observed, never zero, and never proves a cache miss. `cake usage` sums
`task_complete.usage` once and never adds `turn_usage` or `summary_usage`.

## Phase 3: Segment tasks and reconstruct flow

- Group records from each `task_start` to its matching `task_complete`. Capture
  task id, timestamp, duration, subtype, `is_error`, turns, `tool_call_count`,
  usage, final result/error, `permission_denials`.
- Reconcile usage: sum every `turn_usage` record per `task_id` (main-agent and
  `purpose: "compaction"`) and compare once with `task_complete.usage` (recipe
  in Essential commands). The completion total is inclusive, so do not add
  compaction `summary_usage` on top and do not compare a main-only sum against
  it. They match when every provider attempt reported usage; a retried or
  discarded attempt adds its own record, and a transport failure that reported
  no usage adds none, so a sum short of the task total is not automatically a
  defect. Use the latest `compaction` record's projection (not raw file order)
  for current-context findings, and exclude `purpose: "compaction"` from main
  context measurements.
- A compaction operation's records belong to the task named by their `task_id`;
  a task-end compaction appears before that task's `task_complete`. Check the
  task outcome separately from compaction status: a successful task can still
  contain failed, skipped, or interrupted compaction attempts. Attribute each
  operation by recorded `cause`, effective `strategy`/`strategy_fallback`, and
  timing when present; absent fields on older records are unknown.
- Flag trailing tasks without `task_complete`, incomplete assistant messages,
  malformed final records, abrupt endings.
- Correlate every `function_call` with its `function_call_output` by `call_id`.
  Flag missing outputs, orphan outputs, duplicate ids, malformed arguments,
  invalid tool names, unexpected ordering.
- Summarize each user request and final assistant response.

## Phase 4: Inspect each surface

### Tool use

Tool call errors, result errors, sandbox/permission denials, network failures,
parse failures, missing files, command failures, failed tests, edit conflicts;
repeated or near-identical calls (stuck patterns); verbose results that polluted
context (full logs, broad dumps, unfiltered searches, whole build output); cases
where `rg`, `jq`, a targeted read, a narrower command, or a structured parser
would have worked.

If the session shows extensive or repeated Edit failures, load
`reference/edit-tool-session-analysis.md` for a deeper failure/attribution
methodology.

### Prompt and context

Review `prompt_context` for AGENTS.md, skills, environment, cwd, date, sandbox
permissions, and available tools. Flag missing, stale, unclear, or conflicting
context; whether repository instructions were followed (especially verification
after code/config/dependency changes); missing tools, unclear tool descriptions,
or permission guidance that would have helped. When a checkpoint is active,
judge the model-visible context from the latest `compaction` summary and
retained tail plus later history (Phase 2), not from retired raw records.

### Reasoning

Clear decomposition vs. stuck patterns; appropriate planning and sequencing;
self-correction. Use `content`, not `summary`.

### Instruction following

Compare the user's request with the actions and final answer. Flag premature
finals, partial implementation, unnecessary questions, ignored constraints,
missing verification, unreported blockers, overbroad changes, poor preservation
of user changes; cases where the agent should have read local docs first, used a
skill, asked permission, or avoided a risky action.

### Performance and cost

Use `task_complete.duration_ms`, `turn_count`, and `usage` for slow, expensive,
or inefficient tasks: high reasoning tokens, many turns for simple tasks,
repeated high-token tool outputs, large context growth, retry loops, truncation,
timeout risks. Per-attempt `turn_usage` records separate provider retries and
cache reads from the task total (`usage.input_tokens_details.cached_tokens`).
Correlate session id and timestamps with
`$CAKE_DATA_DIR/cake.YYYY-MM-DD.log` or `~/.cache/cake/cake.YYYY-MM-DD.log`.

### Compaction and context projection

Judge context growth from the active projection, not raw file size: compare the
latest checkpoint's summary and retained tail with later history, retired vs
retained counts, and whether pins kept oversized content. Inspect raw
pre-checkpoint history for tool/instruction findings but do not report it as
current context bloat. Use checkpoint and lifecycle metadata for compaction
cost and behavior: `cause` and effective `strategy`/`strategy_fallback`,
`estimated_input` before/after and basis, `estimated_reduction_tokens` and
`estimated_summary_tokens` (estimates), recorded `elapsed_ms`, `summary_time_ms`
and diagnostic `wall_elapsed_ms`, `summary_usage` and per-attempt `turn_usage` /
telemetry timing (`request_ms`, `parse_ms`, `total_ms`, and `first_token_ms`
where observed), cache/reasoning detail presence, repeated checkpoints in one
task, and failed, skipped, or interrupted attempts (a successful task can
include them). When available, `cake debug compaction --session <UUID> --json`
adds persisted `retry_state` and simulated `projection.decisions` with
`unavailable_live_state`; keep simulated estimates separate from recorded
observations. Treat missing metadata, summary usage, timing, or cache detail as
not recorded/unobserved - never as zero or a cache miss - and do not paste
checkpoint summaries or retained content into the report. Metadata-only recipes
are in `reference/jq-recipes.md`.

### Vanished uncommitted work

Use this branch when a session reports that uncommitted files disappeared, or a
worktree is clean in a way the session cannot explain. A clean reflog and empty
`git stash list` do **not** exclude a hook-runner worktree snapshot: a runner
installed as a Git hook shim (for example `prek` or `pre-commit`) can write the
dirty tracked files to a patch in its own cache, revert them so the hook sees a
clean tree, then re-apply the patch afterward - leaving no commit, stash, reflog
entry, or branch move. If the hook is killed first (Bash timeout, cancelled turn,
crash), the files stay gone and the runner's patch, stored outside the repo, is
the only record.

Keep the procedure read-only and separate evidence from inference: a patch whose
contents match the missing work at a consistent timestamp is direct evidence;
"a hook could have done this" is not. Follow
`reference/vanished-work-hook-patches.md`, and use `reference/jq-recipes.md` for
timestamp correlation.

## Phase 5: Produce the report

### Issue categories

`tool_call_error`, `tool_result_error`, `repeated_tool_call`,
`permission_issue`, `performance_issue`, `missing_context`,
`prompt_or_instruction_gap`, `instruction_following_issue`,
`missing_tool_or_capability`, `session_integrity_issue`.

### Evidence requirements

For every finding include: record type and line number when available; task id
and timestamp when available; tool name and `call_id` for tool findings; the
smallest useful excerpt; impact on the task; and a specific recommendation.
Never paste large tool outputs.

### Findings report (always produced)

1. **Executive Summary** - overall health, top three opportunities.
2. **Session Metadata** - id, format version, model, working directory, cake
   version, tools, task count, duration, turns, token usage.
3. **Findings** - severity, category, evidence, impact, recommendation.
4. **Task Timeline** - request, outcome, duration, turns, tools, errors, context.
5. **Tool Call Analysis** - counts by tool, failures, repeats, large outputs,
   permission denials, missing/orphan outputs.
6. **Prompt and Context Analysis** - sufficiency of AGENTS.md, skills, tools,
   environment.
7. **Performance Notes** - slow tasks, high tokens, excessive turns, truncation
   or timeout risks.
8. **Recommended Improvements** - prioritized and implementation-ready. Default
   to the user's own setup: system prompt, tool descriptions they control, tool
   selection, AGENTS.md, skills, and settings. Add a separate, clearly labeled
   "Cake upstream" list only when the user develops cake or wants to file an
   issue.

### Quality scoring appendix (only for evaluation/scoring requests)

1. **Task Completion** - Completed / Partially / Failed, with evidence.
2. **Quality Assessment** - correctness, completeness, efficiency, code quality.
3. **Improvement Areas** (high/medium/low): system-prompt gaps; tool-selection
   and tool-description gaps; missing capabilities; AGENTS.md/skills gaps; error
   handling and recovery.

### Persistence

Default to returning the report in the response. Create a file only when the
user explicitly asks; prefer a named artifact such as `session-analysis.md`. Do
not invent persistent issue trackers.

## Essential commands

```bash
SESSION=~/.local/share/cake/sessions/{uuid}.jsonl

# Structured compaction diagnostic when the build supports it (read-only)
if cake debug --help 2>/dev/null | grep -Eq '^[[:space:]]+compaction([[:space:]]|$)'; then
  SESSION_ID="$(head -1 "$SESSION" | jq -r '.session_id')"
  cake debug compaction --session "$SESSION_ID" --json |
    jq '.data.session | {hydration, operations, observed, retry_state, projection}'
else
  echo "cake debug compaction unavailable; use raw metadata recipes below" >&2
fi

head -1 "$SESSION" | jq '.'                                 # validate header
jq -r '.type' "$SESSION" | sort | uniq -c                   # shape of the session
jq 'select(.type == "task_complete") | {task_id, subtype, is_error, duration_ms, turn_count, tool_call_count, result, error, usage, permission_denials}' "$SESSION"
tail -5 "$SESSION" | jq '.'                                 # how it ended

# Usage reconciliation once: all turn_usage (including compaction) vs task_complete.usage
jq -s 'map(select(.task_id != null)) | group_by(.task_id) | map(
  . as $rows
  | ($rows | map(select(.type == "turn_usage"))) as $usage
  | {
      task_id: $rows[0].task_id,
      attempts: ($usage | length),
      compaction_attempts: ($usage | map(select(.purpose == "compaction")) | length),
      main_total: ($usage | map(select((.purpose // "main") != "compaction") | .usage.total_tokens) | add // 0),
      compaction_total: ($usage | map(select(.purpose == "compaction") | .usage.total_tokens) | add // 0),
      turn_usage_total: ($usage | map(.usage.total_tokens) | add // 0),
      task_complete_total: ($rows | map(select(.type == "task_complete") | .usage.total_tokens) | add // null)
    })' "$SESSION"

# Latest durable checkpoint metadata only (no summary or retained content)
jq -c 'select(.type == "compaction") | {checkpoint_id, task_id, timestamp, trigger,
  cause, strategy, strategy_fallback, summary_target_tokens,
  estimated_summary_tokens, estimated_input, summary_usage, summary_time_ms,
  retained_count: (.retained | length)}' "$SESSION" | tail -1

# Compaction failures and end-only skips (metadata only)
jq -c 'select(.type == "compaction_end" and .status != "committed") | {
  checkpoint_id, task_id, trigger, cause, strategy, strategy_fallback,
  status, failure_class, estimated_before_tokens, estimated_after_tokens,
  estimated_reduction_tokens, basis, summary_target_tokens,
  estimated_summary_tokens, elapsed_ms, reason
}' "$SESSION"
# Full lifecycle join, cause/strategy breakdown, timings, attempts, cache
# presence and projection counts:
# reference/jq-recipes.md > Compaction Checkpoints and Lifecycle
```

For the full jq cookbook (orphan detection, repeated-call signals, log/telemetry
correlation, conversation searches, hook-event queries) see
`reference/jq-recipes.md`.

## Checklist

- [ ] Located and read the session (header `session_meta` v4, or legacy `session_start` v2 / `init` v3 read-only)
- [ ] Segmented by `task_start`/`task_complete`; identified the original tasks
- [ ] Separated the active projection (latest `compaction`, retained tail, prompt prefix, later history) from raw audit history
- [ ] Checked compaction lifecycle shapes and reconciled inclusive usage once without counting summary attempts as context
- [ ] Attributed compaction operations by cause and effective strategy/fallback and reviewed recorded timing and observed-vs-estimated fields, treating absent legacy metadata as unknown
- [ ] Traced tool calls and results, correlated by `call_id`
- [ ] Reviewed reasoning by `content`, not `summary`
- [ ] Reviewed `prompt_context` for AGENTS.md, skills, env, cwd, date
- [ ] Checked the final response for completion
- [ ] Tool selection, parameters, result interpretation; repeated calls
- [ ] Permission/sandbox issues; missing context or prompt gaps
- [ ] Reasoning flaws; performance/token/turn anomalies
- [ ] Uncommitted work that vanished while Git stayed clean
- [ ] Session integrity
- [ ] Findings carry evidence and implementation-ready recommendations, prioritized

## Worked example

Read evidence, extract a finding, write it up.

**Count record types:**

```bash
$ jq -r '.type' "$SESSION" | sort | uniq -c
   1 session_meta
   2 task_start
   2 task_complete
  18 message
  11 reasoning
  14 function_call
  14 function_call_output
   6 prompt_context
```

Balanced calls and outputs (14/14) - no orphans. Two tasks, both completed.

**Spot-check tool calls:**

```bash
$ jq 'select(.type == "function_call") | {name, args: (.arguments[0:120])}' "$SESSION"
{ "name": "bash", "args": "{\"cmd\":\"cargo test --all\"}" }
{ "name": "bash", "args": "{\"cmd\":\"cargo test --all\"}" }
{ "name": "bash", "args": "{\"cmd\":\"cargo test --all\"}" }
```

Three identical calls in a row stands out. If the outputs are nearly identical
and no edit happened between them, this is a stuck pattern.

**Write the finding:**

```markdown
**Severity**: Medium
**Category**: `repeated_tool_call`
**Evidence**: function_call records at lines 42, 51, 60 (call_ids fc_a1, fc_a2,
  fc_a3), all `bash` with identical `cargo test --all`, no intervening edit.
**Impact**: ~90 s wasted, +12k tokens of duplicated test output in context.
**Recommendation**: Add a line to AGENTS.md: do not re-run the full suite
  unless a file changed since the last run.
```

## File locations

| File | Purpose |
| --- | --- |
| `~/.local/share/cake/sessions/{uuid}.jsonl` | Session files (or `$CAKE_DATA_DIR/sessions/`) |
| `~/.cache/cake/session-telemetry/{uuid}.ndjson` | Per-session telemetry |
| `~/.cache/cake/cake.YYYY-MM-DD.log` | Daily logs (or `$CAKE_DATA_DIR/...`) |

Cake grants read-only access to these roots by default, so the Bash tool can read
them without extra grants. The global config directory (`<config>/cake`) and the
user skill root (`~/.agents/skills`) are readable by default too, which covers
most setup recommendations. `<config>/AGENTS.md` and `~/.cake/AGENTS.md` are not
granted to tools; ask the user or read them outside cake. If a read is denied,
see `debugging-cake-sandbox`.
