# jq Recipes for Cake Session Files

Reference cookbook for ad-hoc queries against persisted cake session files (`{uuid}.jsonl`, format version 4; legacy format 2/3 files are read-only, predate native checkpoints, and have no `turn_usage` records). Load this only when running queries beyond the essentials already in the [Analyzing Cake Sessions runbook](../SKILL.md). The `select(.type == ...)` predicates also work on `--output-format stream-json` lines; [Usage and Attempts](#usage-and-attempts) and [Compaction Checkpoints and Lifecycle](#compaction-checkpoints-and-lifecycle) cover where stream and replay consumption differs from session-file analysis.

All examples assume:

```bash
SESSION=~/.local/share/cake/sessions/{uuid}.jsonl
```

## Validation and Overview

```bash
# Pretty-print the session_meta header
head -1 "$SESSION" | jq '.'

# Validate the file is parseable JSONL
jq -c '.' "$SESSION" >/dev/null

# Count records by type
jq -r '.type' "$SESSION" | sort | uniq -c

# First and last record types (was the session cleanly closed?)
head -1 "$SESSION" | jq -r '.type'
tail -1 "$SESSION" | jq -r '.type'

# Header summary: session_meta (v4), session_start (v2), or init (v3)
head -1 "$SESSION" | jq -c '{type, format_version, session_id, timestamp, working_directory, model}'
```

## Task Boundaries and Outcomes

```bash
# All task_complete records with key fields
jq 'select(.type == "task_complete") | {
  task_id, subtype, is_error, duration_ms, turn_count, tool_call_count,
  result, error, usage, permission_denials
}' "$SESSION"

# Tasks that errored
jq 'select(.type == "task_complete" and .is_error == true)' "$SESSION"

# Task durations sorted
jq -c 'select(.type == "task_complete") | {task_id, duration_ms}' "$SESSION" \
  | jq -s 'sort_by(.duration_ms) | reverse'

# Total tokens across all tasks
jq 'select(.type == "task_complete") | .usage.total_tokens' "$SESSION" \
  | awk '{s+=$1} END {print s}'

# Legacy format-3 result (raw shape; Cake maps it to task id legacy-result)
jq -c 'select(.type == "result") | {
  subtype, is_error, duration_ms, turn_count, num_turns,
  permission_denials, usage
}' "$SESSION"
```

Legacy format-3 sessions have no `task_start`/`task_complete`: the single
`result` supplies the task outcome, duration, turn count, optional permission
denials, and usage. Cake's reader maps it to a synthetic `task_start` and
`task_complete` pair with task id `legacy-result` (latest body `init` or header
timestamp, ignores `num_turns`, omits `tool_call_count`, and maps
`error_max_turns` to `limit_exceeded`); a format-2 session has no task records
or usage at all.

## Usage and Attempts

`turn_usage` records are per-provider-attempt accounting records written at the
provider boundary: one per main-agent attempt that reported usage, plus
compaction-summary attempts carrying `purpose: "compaction"`, `compaction_id`,
and `summary_step` (see [Compaction Checkpoints and Lifecycle](#compaction-checkpoints-and-lifecycle)).
They are audit-only (never provider messages), and a record can appear before
the `reasoning`/`function_call` records of the response it accounts for, with a
`timestamp` slightly later than theirs - compare payload fields, not file
position. `attempt` is 1-based and, like `terminal_class`, appears on retried or
failed main-agent attempts and on compaction-summary attempts even for a first
success. A first successful main-agent attempt keeps the legacy shape with both
fields absent, even when the run later discards that response as context
pressure, so a discard cannot be inferred from the record alone. An absent
`purpose` means main (historical records predate the field).

The recipes below read a session file, where every task's records are present and
`task_id` groups them for reconciliation. A live `--output-format stream-json`
run and `cake --output-format stream-json replay <uuid>` emit only main-agent
`turn_usage` records: compaction-purpose records are omitted from both streams,
and replay never expands a checkpoint's retained tail into conversation events.
The stream's `task_complete.usage` is still the inclusive task aggregate, so when
a compaction summary ran, streamed `turn_usage` can sum short of it by the
summary attempts; the session file is the full durable ledger.

```bash
# Main-agent provider attempts only: turn, attempt, terminal class, tokens
jq -r 'select(.type == "turn_usage" and (.purpose // "main") != "compaction")
  | [.turn, (.attempt // 1), (.terminal_class // "completed"),
     .usage.input_tokens, .usage.output_tokens, .usage.total_tokens]
  | @tsv' "$SESSION"

# Retried or failed main-agent attempts only
jq 'select(.type == "turn_usage"
            and (.purpose // "main") != "compaction"
            and .attempt != null)' "$SESSION"

# Main-agent context measurements, where reported:
# turn, configured window, remaining tokens
jq -r 'select(.type == "turn_usage"
               and (.purpose // "main") != "compaction"
               and .context_window != null)
  | [.turn, .context_window, .remaining_context_tokens] | @tsv' "$SESSION"

# Current context baseline: latest main-agent complete record after the latest checkpoint
jq -s '
  (to_entries | map(select(.value.type == "compaction")) | last) as $cp
  | (if $cp == null then . else .[$cp.key + 1:] end)
  | map(select(.type == "turn_usage"
               and (.purpose // "main") != "compaction"
               and (["partial", "unreported"] | index(.usage_presence // "complete")) == null))
  | last
  | if . == null then null else
      {task_id, turn, timestamp, usage_presence, context_window,
       remaining_context_tokens, input_tokens: .usage.input_tokens} end
' "$SESSION"

# Reconcile inclusive task usage once: all turn_usage vs task_complete.usage
jq -s '
  map(select(.task_id != null)) | group_by(.task_id) | map(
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
      })
' "$SESSION"
```

`turn_usage_total` includes main-agent and compaction-purpose attempts and should
equal `task_complete_total` when every attempt reported usage:
`task_complete.usage` totals all reported attempts, including failed, retried,
and compaction-summary attempts. Never add `compaction_total` or a checkpoint's
`summary_usage` on top of `task_complete_total`, and never compare a main-only
sum against it. A sum short of the total means some attempt reported no usage
(for example a transport failure) - not automatically a defect.

Filter `purpose: "compaction"` out of main context measurements and context
size. Compaction attempts never carry `context_window` or
`remaining_context_tokens`, never seed resume/fork's last-usage basis, and are
omitted from live and replayed stream-json. `context_window` and
`remaining_context_tokens` appear on a main-agent record only when the model
configures a context window and `usage_presence` is `complete`; partial or
legacy records omit them, and a missing field means "not measured", not zero.
Newer records also carry `usage_presence` (`complete` or `partial`) and provider
identity (`model`, `response_model`, `provider_request_id`); tolerate their
absence. Optional usage detail counters (`input_tokens_details.cached_tokens`,
`cache_write_tokens`, `output_tokens_details.reasoning_tokens`) are omitted
when the provider did not report them; on newer records a present `0` is a
measured zero. Older records may store numeric zero placeholders for omitted
details, so a zero in an older aggregate is unknown unless the original
provider shape is known. Never default an absent detail to zero, compute a
cache-hit rate from it, or infer a cache miss from missing usage. `cake usage`
sums `task_complete.usage` once and never adds `turn_usage` or `summary_usage`.

## Compaction Checkpoints and Lifecycle

All recipes below are metadata-only: they project named fields and never print a
checkpoint's `summary` text or `retained` payload (only `.retained | length`).
Lifecycle records join by `checkpoint_id`; summary-purpose `turn_usage` and
telemetry `api_attempt` join by `compaction_id` (same UUID) with
`purpose: "compaction"` and `summary_step`. External checkpoints written by
`cake sessions checkpoint` have `trigger: "manual"` and no lifecycle records;
they may omit `summary_usage` and `summary_time_ms`. Older records may omit
newer fields: `cause`, effective `strategy`, `strategy_fallback`,
`summary_target_tokens`, `estimated_after_tokens`, `estimated_reduction_tokens`,
`estimated_summary_tokens`, `elapsed_ms`, `first_token_ms`, and usage detail
counters/markers. Absence means not recorded or not observed, not zero, and
never a cache miss; do not infer `cause` or `strategy` when absent. Raw records
omit `strategy_fallback` when false, so absent/false means no fallback only
when `strategy` is recorded; with no strategy it is unknown.
Only the latest `compaction` record in physical file order is the active
projection; every earlier checkpoint remains in raw history and in the
operation table below. A session with no checkpoint - including every legacy
format 2/3 session - yields empty checkpoint metadata and counts rather than
an error.

```bash
# Structured diagnostic when the build supports it (read-only, metadata only;
# operations include cause/strategy/timing, observed attempts, retry_state,
# and simulated projection decisions with unavailable_live_state)
if cake debug --help 2>/dev/null | grep -Eq '^[[:space:]]+compaction([[:space:]]|$)'; then
  SESSION_ID="$(head -1 "$SESSION" | jq -r '.session_id')"
  cake debug compaction --session "$SESSION_ID" --json |
    jq '.data.session | {hydration, operations, observed, retry_state, projection}'
else
  echo "cake debug compaction unavailable; use raw metadata recipes below" >&2
fi

# Latest durable checkpoint metadata only (physical order; no summary/retained)
jq -c 'select(.type == "compaction") | {
  checkpoint_version, checkpoint_id, task_id, timestamp, trigger,
  cause, strategy, strategy_fallback, model, summary_instruction_version,
  summary_target_tokens, estimated_summary_tokens,
  estimated_input, summary_usage, summary_time_ms,
  retained_count: (.retained | length)
}' "$SESSION" | tail -1

# Active projection counts without content: retired raw conversation items,
# retained tail, later history, and body items including the synthetic summary
# message (the leading prompt prefix is stored separately in session_meta and
# prompt_context and is not retired)
jq -s -c '
  (to_entries | map(select(.value.type == "compaction")) | last) as $cp
  | if $cp == null then
      {
        checkpoint_id: null,
        raw_conversation_items: (
          [.[] | select(.type == "message" or .type == "reasoning"
                        or .type == "function_call" or .type == "function_call_output")
               | select(.undelivered != true)] | length
        )
      }
    else
      ($cp.key) as $index
      | ($cp.value) as $c
      | ([.[:$index][] | select(.type == "message" or .type == "reasoning"
                                or .type == "function_call" or .type == "function_call_output")
                      | select(.undelivered != true)] | length) as $boundary
      | ([.[$index+1:][] | select(.type == "message" or .type == "reasoning"
                                  or .type == "function_call" or .type == "function_call_output")
                        | select(.undelivered != true)] | length) as $later
      | {
          checkpoint_id: $c.checkpoint_id,
          task_id: $c.task_id,
          timestamp: $c.timestamp,
          trigger: $c.trigger,
          retired_raw_conversation_items: $boundary,
          retained_tail_items: ($c.retained | length),
          later_conversation_items: $later,
          projected_body_items: (1 + ($c.retained | length) + $later)
        }
    end
' "$SESSION"

# Latest task prompt-prefix metadata (no prompt text)
jq -s -c '
  (map(select(.type == "session_meta")) | first) as $meta
  | (map(select(.type == "task_start")) | last) as $task
  | if $task == null then null else
      ($task.prompt_prefix // {}) as $prefix
      | {
          task_id: $task.task_id,
          has_system_prompt: (($meta.system_prompt // "") != ""),
          stable_developer_count: ($prefix.stable_developer_count // null),
          runtime_context: ($prefix.runtime_context // null),
          decision: ($prefix.decision // null),
          prompt_context_records_for_task: (
            [.[] | select(.type == "prompt_context" and .task_id == $task.task_id)] | length
          ),
          stable_prompt_context_present: (
            if ($prefix.stable_developer_count // 0) > 0 then
              (([.[] | select(.type == "prompt_context" and .task_id == $task.task_id)] | length)
               >= $prefix.stable_developer_count)
            else null end
          )
        }
    end
' "$SESSION"

# One metadata row per compaction operation: shape, cause/effective strategy
# and fallback, status/failure class, recorded elapsed and derived wall time,
# before/after estimates, attempts, cache presence and summary stage time
# (no summary/retained content)
jq -s -c '
  def epoch_ms:
    capture("^(?<base>[^.]+)(?:\\.(?<frac>[0-9]+))?Z$") as $m
    | (($m.base + "Z") | fromdateiso8601) * 1000
      + (if $m.frac then (($m.frac + "000")[0:3] | tonumber) else 0 end);
  map(
    if .type == "compaction_start" then
      {id: .checkpoint_id, kind: "start", task_id, timestamp, trigger,
       cause, strategy, strategy_fallback,
       before_tokens: .estimated_before_tokens,
       after_tokens: .estimated_after_tokens,
       reduction_tokens: .estimated_reduction_tokens,
       context_window, summary_target_tokens,
       summary_instruction_version}
    elif .type == "compaction" then
      {id: .checkpoint_id, kind: "checkpoint", task_id, timestamp, trigger,
       cause, strategy, strategy_fallback,
       estimated_input, summary_target_tokens, estimated_summary_tokens,
       summary_usage, summary_time_ms,
       model, summary_instruction_version,
       retained_count: (.retained | length)}
    elif .type == "compaction_end" then
      {id: .checkpoint_id, kind: "end", task_id, timestamp, trigger,
       cause, strategy, strategy_fallback,
       status, estimated_before_tokens, estimated_after_tokens,
       estimated_reduction_tokens, basis, retired_count, retained_count,
       summary_target_tokens, estimated_summary_tokens, elapsed_ms,
       failure_class, reason}
    elif .type == "turn_usage" and .purpose == "compaction" then
      {id: .compaction_id, kind: "attempt", task_id, timestamp,
       summary_step, turn, attempt, terminal_class, usage_presence,
       input_tokens: .usage.input_tokens,
       cached_tokens: .usage.input_tokens_details.cached_tokens,
       cache_write_tokens: .usage.input_tokens_details.cache_write_tokens,
       output_tokens: .usage.output_tokens,
       reasoning_tokens: .usage.output_tokens_details.reasoning_tokens,
       total_tokens: .usage.total_tokens}
    else empty end
  )
  | group_by(.id)
  | map(
      . as $events
      | ($events | map(select(.kind == "start")) | last) as $start
      | ($events | map(select(.kind == "checkpoint")) | last) as $checkpoint
      | ($events | map(select(.kind == "end")) | last) as $end
      | ($events | map(select(.kind == "attempt"))) as $attempts
      | {
          checkpoint_id: $events[0].id,
          task_id: ($checkpoint.task_id // $end.task_id // $start.task_id // $events[0].task_id),
          shape: (
            if $checkpoint != null and $end != null and $end.status == "committed"
               and $start != null then "committed"
            elif $end != null and $end.status == "committed" then "committed_end_without_start"
            elif $checkpoint != null and $end != null then "checkpoint_with_noncommitted_end"
            elif $checkpoint != null then "checkpoint_without_end"
            elif $end != null and $start == null
                 and ($end.status == "no_op" or $end.status == "no_fit") then "end_only_skip"
            elif $end != null and $start == null then "end_only_other"
            elif $end != null then "failed"
            elif $start != null then "interrupted_start"
            else "attempt_only" end
          ),
          trigger: ($checkpoint.trigger // $end.trigger // $start.trigger),
          cause: ($end.cause // $checkpoint.cause // $start.cause),
          strategy: ($end.strategy // $checkpoint.strategy // $start.strategy),
          strategy_fallback: (
            if ([$end, $checkpoint, $start] | any(. != null and .strategy_fallback == true)) then true
            elif (($end.strategy // $checkpoint.strategy // $start.strategy) != null) then false
            else null end
          ),
          status: $end.status,
          failure_class: $end.failure_class,
          before_tokens: ($checkpoint.estimated_input.before_tokens // $end.estimated_before_tokens // $start.before_tokens),
          after_tokens: ($checkpoint.estimated_input.after_tokens // $end.estimated_after_tokens // $start.after_tokens),
          reduction_tokens: (
            $end.estimated_reduction_tokens // $start.reduction_tokens
            // (if $checkpoint != null then
                  ($checkpoint.estimated_input.before_tokens - $checkpoint.estimated_input.after_tokens)
                else null end)
          ),
          basis: ($checkpoint.estimated_input.basis // $end.basis),
          retired_count: $end.retired_count,
          retained_count: ($checkpoint.retained_count // $end.retained_count),
          context_window: $start.context_window,
          summary_target_tokens: ($end.summary_target_tokens // $checkpoint.summary_target_tokens // $start.summary_target_tokens),
          estimated_summary_tokens: ($end.estimated_summary_tokens // $checkpoint.estimated_summary_tokens),
          summary_attempts: ($attempts | length),
          summary_steps: ($attempts | map(.summary_step) | unique),
          recorded_elapsed_ms: $end.elapsed_ms,
          wall_elapsed_ms: (
            if $start != null and $end != null then
              (($end.timestamp | epoch_ms) - ($start.timestamp | epoch_ms))
            else null end
          ),
          summary_time_ms: $checkpoint.summary_time_ms,
          summary_usage: $checkpoint.summary_usage,
          attempt_cached_tokens: (
            if ($attempts | length) == 0 then null
            elif ($attempts | all(.cached_tokens != null)) then
              ($attempts | map(.cached_tokens) | add)
            else null end
          ),
          attempts_missing_cache_detail: (
            $attempts | map(select(.cached_tokens == null)) | length
          ),
          reason: $end.reason
        }
  )
' "$SESSION"

# Committed checkpoint before/after estimates and reduction (estimates only)
jq -c 'select(.type == "compaction") | {
  checkpoint_id, task_id, timestamp, trigger, cause, strategy,
  strategy_fallback, summary_target_tokens, estimated_summary_tokens,
  before_tokens: .estimated_input.before_tokens,
  after_tokens: .estimated_input.after_tokens,
  basis: .estimated_input.basis,
  saved_tokens: (.estimated_input.before_tokens - .estimated_input.after_tokens),
  saved_percent: (
    if .estimated_input.before_tokens > 0 then
      ((((.estimated_input.before_tokens - .estimated_input.after_tokens) * 1000
         / .estimated_input.before_tokens) | floor) / 10)
    else null end
  ),
  retained_count: (.retained | length)
}' "$SESSION"

# Summary-purpose provider attempts: compaction_id, task, step, attempt, class,
# presence, input, cached input (or unknown), cache-write (or unknown),
# cache-hit % (only when reported), output, reasoning (or unknown), total
# (metadata only)
jq -r 'select(.type == "turn_usage" and .purpose == "compaction")
  | (.usage.input_tokens_details.cached_tokens) as $cached
  | (.usage.output_tokens_details.reasoning_tokens) as $reasoning
  | [.compaction_id, .task_id, (.summary_step // 0), (.attempt // 1),
     (.terminal_class // "completed"), (.usage_presence // "unknown"),
     .usage.input_tokens, ($cached // "unknown"),
     (.usage.input_tokens_details.cache_write_tokens // "unknown"),
     (if $cached == null then "unknown"
      elif .usage.input_tokens > 0 then
        (((($cached * 1000 / .usage.input_tokens) | floor) / 10) | tostring)
      else "n/a" end),
     .usage.output_tokens, ($reasoning // "unknown"),
     .usage.total_tokens] | @tsv' "$SESSION"

# Committed checkpoint summary cache reuse and stage time (metadata only).
# cached_tokens_reported/reasoning_tokens_reported: true=reported,
# false=unreported (flat counter is a placeholder), absent=unknown legacy.
jq -r 'select(.type == "compaction" and .summary_usage != null)
  | .summary_usage as $u
  | [.checkpoint_id, .task_id, (.summary_time_ms // "-"),
     $u.input_tokens, $u.cached_tokens,
     (if $u.cached_tokens_reported == true then
        (if $u.input_tokens > 0 then
           (((($u.cached_tokens * 1000 / $u.input_tokens) | floor) / 10) | tostring)
         else "n/a" end)
      elif $u.cached_tokens_reported == false then "unreported"
      else "unknown" end),
     $u.output_tokens, $u.reasoning_tokens,
     (if $u.reasoning_tokens_reported == true then "reported"
      elif $u.reasoning_tokens_reported == false then "unreported"
      else "unknown" end),
     $u.summary_visible_tokens, $u.total_tokens] | @tsv' "$SESSION"

# Compaction attempts grouped by cause, effective strategy/fallback, status and
# failure class (unknown labels preserve records that predate the fields)
jq -s -r '
  map(select(.type == "compaction_end"))
  | group_by([
      (.cause // "unknown"),
      (.strategy // "unknown"),
      (if .strategy == null then null else (.strategy_fallback // false) end),
      .status,
      (.failure_class // "-")
    ])
  | map({
      cause: (.[0].cause // "unknown"),
      strategy: (.[0].strategy // "unknown"),
      strategy_fallback: (
        if .[0].strategy == null then null else (.[0].strategy_fallback // false) end
      ),
      status: .[0].status,
      failure_class: .[0].failure_class,
      count: length
    })
  | .[] | [.cause, .strategy, (.strategy_fallback|tostring), .status,
           (.failure_class // "-"), (.count|tostring)] | @tsv
' "$SESSION"

# Summary attempt timing from the telemetry sidecar. first_token_ms is optional:
# "unobserved" for non-streaming requests (including transcript summaries) and
# streams without text deltas; 0 is a valid sub-millisecond observation.
SESSION_ID="$(head -1 "$SESSION" | jq -r '.session_id')"
TELEMETRY="${TELEMETRY:-${CAKE_DATA_DIR:-$HOME/.cache/cake}/session-telemetry/$SESSION_ID.ndjson}"
if [ -f "$TELEMETRY" ]; then
  jq -r 'select(.type == "api_attempt" and .purpose == "compaction")
    | [.compaction_id, (.summary_step // "-"), (.turn_index|tostring),
       (.attempt|tostring), (.terminal_class // "completed"),
       (.request_ms|tostring), (.parse_ms|tostring), (.total_ms|tostring),
       (if .first_token_ms == null then "unobserved" else (.first_token_ms|tostring) end),
       (if .first_token_ms == null then "-" else ((.total_ms - .first_token_ms)|tostring) end),
       (.status_code // "-"), (.usage_presence // "unknown")] | @tsv' "$TELEMETRY"
else
  echo "Telemetry sidecar not found: $TELEMETRY" >&2
fi

# Failed and skipped end records (reason is bounded audit metadata)
jq -c 'select(.type == "compaction_end" and .status != "committed") | {
  checkpoint_id, task_id, trigger, cause, strategy, strategy_fallback,
  status, failure_class, estimated_before_tokens, estimated_after_tokens,
  estimated_reduction_tokens, basis, retired_count, retained_count,
  summary_target_tokens, estimated_summary_tokens, elapsed_ms, reason, timestamp
}' "$SESSION"

# End status and failure-class counts
jq -r 'select(.type == "compaction_end")
  | [.status, (.failure_class // "-")] | @tsv' "$SESSION" | sort | uniq -c

# Incomplete lifecycle pairs (metadata only)
jq -s -c '
  (map(select(.type == "compaction_start") | .checkpoint_id)) as $starts
  | (map(select(.type == "compaction") | {key: .checkpoint_id, value: .trigger}) | from_entries) as $checkpoints
  | (map(select(.type == "compaction_end") | {key: .checkpoint_id, value: .status}) | from_entries) as $ends
  | {
      started_without_end: ($starts | map(select($ends[.] == null))),
      committed_without_checkpoint: (
        $ends | to_entries
        | map(select(.value == "committed" and (.key as $k | $checkpoints[$k] == null)) | .key)
      ),
      committed_without_start: (
        $ends | to_entries
        | map(select(.value == "committed" and (.key as $k | ($starts | index($k)) == null)) | .key)
      ),
      checkpoints_without_committed_end: (
        $checkpoints | to_entries
        | map(select(.key as $k | $ends[$k] != "committed")
              | {checkpoint_id: .key, trigger: .value, end_status: $ends[.key]})
      ),
      end_only_records: (
        $ends | to_entries
        | map(select(.value != "committed" and (.key as $k | ($starts | index($k)) == null))
              | {checkpoint_id: .key, status: .value})
      )
    }
' "$SESSION"
```

The operation table's `shape` is `committed` (start, checkpoint, committed end),
`failed` (start and failed end, no checkpoint), `end_only_skip` (`no_op`/`no_fit`
end alone), `interrupted_start` (start with no end or checkpoint), or
`checkpoint_without_end` (durable checkpoint whose end was never written; valid
for an external manual checkpoint or a killed writer - the checkpoint is still
active). `committed_end_without_start`, `checkpoint_with_noncommitted_end`,
`end_only_other` (an end without start whose status is not a skip),
duplicate checkpoints, and duplicate starts are sequence corruption.
`started_without_end` lists interrupted starts;
`checkpoints_without_committed_end` includes external manual checkpoints and
killed writers, so do not read it as failure alone. End-only skips can be healthy
threshold decisions; check `status`, `reason`, and task outcome separately. A
successful task can contain failed or skipped attempts. Multiple `turn_usage`
attempts can share one `compaction_id` (retries and corrective summary steps);
failed operations can have summary attempts with a `compaction_id` and no
checkpoint. `summary_usage` on a committed checkpoint aggregates its summary
attempts; `summary_time_ms` is the summary-stage wall time and may exist with
file or command summarizers that have no `summary_usage`. Both may be absent on
older or external checkpoints. `recorded_elapsed_ms` is `compaction_end.elapsed_ms`
(operation time); `wall_elapsed_ms` is derived from start/end timestamps when
both exist; `summary_time_ms` is summary-stage time. `cause` and effective
`strategy` are null on records that predate the fields (or for end-only skips
with no summary call); `strategy_fallback` is null when no strategy was
recorded, false when a strategy recorded no fallback, and true when fallback
occurred. `reduction_tokens` uses the recorded estimate when present and
otherwise derives it from checkpoint estimates; it is an estimate, not observed
provider input. `attempt_cached_tokens` is null unless every attempt reported
cache detail, and `attempts_missing_cache_detail` counts absent details.

`summary_usage.cached_tokens_reported` and `reasoning_tokens_reported` separate
a reported zero (`true`) from an unreported detail (`false`, with a placeholder
flat counter) and an older/supplied record without markers (`null`) - cache-hit
percentages are computed only when reported. Per-attempt `turn_usage` and
`api_attempt` detail counters are omitted when unreported; on newer records a
present `0` is measured zero, while older records may carry numeric zero
placeholders whose availability is unknown. In
telemetry, `first_token_ms` is absent when unobserved (non-streaming request or
stream without text delta) and can be `0` for a sub-millisecond observation;
remaining generation is `total_ms - first_token_ms`. An absent `summary_usage`,
`summary_time_ms`, `elapsed_ms`, `first_token_ms`, cache/reasoning detail, or
marker means not recorded or not observed, never zero or a proven cache miss.

The structured `cake debug compaction --session <UUID> --json` report merges
these records without locking or mutating the session and never includes
prompt, summary, payload, or credential text. Its `operations[].status` is
synthesized (`committed`, `failed`, `no_op`, `no_fit`, `checkpoint_only`,
`checkpoint_without_end`, `started_without_end`) alongside `recorded_status`
and `incomplete`; `observed` carries `main_usage_after_latest_checkpoint` and
summary `turn_usage` attempts; `retry_state` carries persisted retry evidence
(legacy records without `cause` use the task-end position heuristic). Its
`projection` is a simulated current planning view (`estimate_basis:
"content_class"`) whose `decisions[].status` is `prepared`, `no_op`, `no_fit`,
or `error`; live prompt prefix, tool-schema tokens, cached tool-output
projections, invocation-time pins, image consumption, and pending request shape
are unavailable and listed in `unavailable_live_state`. Keep those simulated
decisions separate from recorded operation metadata and provider usage.

## Conversation

```bash
# All user messages with timestamps
jq 'select(.type == "message" and .role == "user") | {timestamp, content}' "$SESSION"

# Assistant messages (truncated for readability)
jq 'select(.type == "message" and .role == "assistant") | {
  status, content: (.content[0:500])
}' "$SESSION"

# Developer/system messages
jq 'select(.type == "message" and (.role == "developer" or .role == "system"))' "$SESSION"

# All reasoning (use .content, NOT .summary — see the runbook's reasoning caveat)
jq 'select(.type == "reasoning") | {timestamp, content: (.content[0:1000])}' "$SESSION"

# Search user prompts for a keyword
jq 'select(.type == "message" and .role == "user")
    | select(.content | test("refactor"; "i"))' "$SESSION"
```

## Tools

```bash
# Tool calls with arguments
jq 'select(.type == "function_call") | {call_id, name, arguments}' "$SESSION"

# Tool outputs (truncated)
jq 'select(.type == "function_call_output") | {call_id, output: (.output[0:1000])}' "$SESSION"

# Calls and outputs interleaved
jq 'select(.type == "function_call" or .type == "function_call_output")' "$SESSION"

# Count tool calls by name
jq -r 'select(.type == "function_call") | .name' "$SESSION" | sort | uniq -c

# Find tool calls without a matching output (orphans)
jq -s '
  (map(select(.type == "function_call") | .call_id) | unique) as $calls
  | (map(select(.type == "function_call_output") | .call_id) | unique) as $outputs
  | { orphan_calls: ($calls - $outputs), orphan_outputs: ($outputs - $calls) }
' "$SESSION"

# Detect repeated identical bash commands (stuck-loop signal)
jq -r 'select(.type == "function_call" and .name == "bash") | .arguments' "$SESSION" \
  | sort | uniq -c | sort -rn | head -10

# Largest tool outputs (bytes)
jq -r 'select(.type == "function_call_output") | "\(.output | length)\t\(.call_id)"' "$SESSION" \
  | sort -rn | head -10
```

## Audit / Metadata Records

```bash
# prompt_context audit records (truncated)
jq 'select(.type == "prompt_context") | {
  task_id, role, timestamp, content: (.content[0:500])
}' "$SESSION"

# Hook events (timing, decision, output)
jq 'select(.type == "hook_event") | {
  hook, decision, duration_ms, exit_code, stdout: (.stdout // "" | .[0:200])
}' "$SESSION"

# Skill activations
jq 'select(.type == "skill_activated") | {name, task_id, timestamp}' "$SESSION"
```

## Tails and Truncation Checks

```bash
# Last 5 records (quick "how did it end" check)
tail -5 "$SESSION" | jq '.'

# Last record type (should usually be task_complete)
tail -1 "$SESSION" | jq '{type, is_error, subtype, error}'

# Find the last task_start that has no matching task_complete (interrupted task)
jq -s '
  reduce .[] as $r ({open: null};
    if $r.type == "task_start" then .open = $r.task_id
    elif $r.type == "task_complete" then .open = null
    else . end)
' "$SESSION"
```

## Vanished Work: Correlating a Patch Timestamp

Use these when uncommitted files disappeared while `HEAD`, the reflog, and the stash list stayed quiet. The runner-side procedure is in the [Vanished Work: Hook-Runner Worktree Patches reference](vanished-work-hook-patches.md); these are the session-side queries.

```bash
# Bash tool errors that report a timeout, with the call's timestamp and command
jq -s -r '
  (map(select(.type == "function_call" and (.name | ascii_downcase) == "bash")) | INDEX(.call_id)) as $calls
  | .[]
  | select(.type == "function_call_output")
  | select(.output | test("Error: Command timed out after [0-9]+ seconds(\\s|$)"; "i"))
  | select($calls[.call_id])
  | [$calls[.call_id].timestamp, .call_id,
     ($calls[.call_id].arguments | fromjson | .command)] | @tsv
' "$SESSION"

# Every record in a UTC window, to bracket a known moment
jq -r --arg from "2026-08-10T03:29:00Z" --arg to "2026-08-10T03:31:00Z" '
  select(.timestamp != null)
  | (.timestamp | sub("\\.[0-9]+Z$"; "Z")) as $ts
  | select($ts >= $from and $ts <= $to)
  | [$ts, .type, (.name // .call_id // "")] | @tsv
' "$SESSION"
```

Cake serializes Bash failures as `Error: Command timed out after N seconds`; matching that tool-error prefix avoids treating ordinary command output that merely mentions the phrase as a timeout, while the loose suffix tolerates a hook notice prepended or hook context appended around it. Session timestamps are RFC3339 UTC with optional sub-second precision, so the window recipe trims the fraction before comparing; convert a runner's patch timestamp to the same form first. `function_call` and `function_call_output` both carry `timestamp`, so a patch can be lined up against the command that triggered the runner.

`hook_event` records describe Cake's own hook protocol. A runner that Git invoked, such as `prek` or `pre-commit`, produces no `hook_event` record, so an empty result from the hook-event query above does not rule out a hook-runner worktree snapshot.

## Correlate with Logs and Telemetry

```bash
# Find all log lines for this session
SESSION_ID="$(head -1 "$SESSION" | jq -r '.session_id')"
grep "$SESSION_ID" ~/.cache/cake/cake.*.log

# Telemetry sidecar location
TELEMETRY="$HOME/.cache/cake/session-telemetry/$SESSION_ID.ndjson"
[ -f "$TELEMETRY" ] && echo "telemetry: $TELEMETRY"

# Retry decisions from telemetry
jq 'select(.type == "retry_scheduled") | {attempt, reason, delay_ms, detail}' "$TELEMETRY"

# Per-tool durations from telemetry
jq 'select(.type == "tool_call") | {turn_index, name, duration_ms, output_bytes, was_error}' "$TELEMETRY"

# Final session summary (if present)
jq 'select(.type == "session_summary")' "$TELEMETRY"
```

## Safety

Do not modify the session file during analysis. All queries above are read-only; do not pipe results back into the file with `>` or `>>`.
