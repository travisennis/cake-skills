# jq Recipes for Cake Session Files

Reference cookbook for ad-hoc queries against persisted cake session files (`{uuid}.jsonl`, format version 4; legacy format 2/3 files are read-only, predate native checkpoints, and have no `turn_usage` records). Load this only when running queries beyond the essentials already in the [Analyzing Cake Sessions runbook](../SKILL.md). The `select(.type == ...)` predicates also work on `--output-format stream-json` lines; [Usage and Attempts](#usage-and-attempts) and [Compaction Checkpoints and Lifecycle](#compaction-checkpoints-and-lifecycle) cover where stream and replay consumption differs from session-file analysis. Raw session records may reference externalized images and tool-output text by `content_id`; `cake --output-format stream-json replay <uuid>` hydrates those references to inline pre-blob fields and omits `content_id`, so use replay when inspecting payload content.

All examples assume the data root defaults to `~/.local/share/cake` for sessions and `~/.cache/cake` for telemetry and logs; setting `CAKE_DATA_DIR` moves those artifacts under that directory:

```bash
if [ -n "${CAKE_DATA_DIR:-}" ]; then
  SESSION_DIR="$CAKE_DATA_DIR/sessions"
else
  SESSION_DIR="$HOME/.local/share/cake/sessions"
fi
SESSION="$SESSION_DIR/{uuid}.jsonl"
```

## Validation and Overview

```bash
# Pretty-print the first non-empty record (session_meta in format 4)
awk 'NF { print; exit }' "$SESSION" | jq '.'

# Validate complete JSONL records. Cake's loader, replay, usage, and listing
# ignore an unterminated final fragment, even one cut inside a multibyte UTF-8
# character; jq reports that fragment as a parse error. A malformed line that
# ends with a newline is a real load error, not a partial tail.
jq -c '.' "$SESSION" >/dev/null

# Count records by type (drop any known unterminated partial tail first)
jq -r '.type' "$SESSION" | sort | uniq -c

# First non-empty and last record types (was the session cleanly closed?)
awk 'NF { print; exit }' "$SESSION" | jq -r '.type'
tail -1 "$SESSION" | jq -r '.type'   # ensure the final line is complete

# Header summary: session_meta (v4), session_start (v2), or init (v3)
awk 'NF { print; exit }' "$SESSION" | jq -c '{type, format_version, session_id, timestamp, working_directory, model}'
```

Partial-tail caution: a final segment without a newline can be either a
complete JSON record (retained, though diagnosis is incomplete) or an
unterminated fragment (ignored, even when cut inside a multibyte UTF-8
character). A newline-terminated malformed line, including invalid UTF-8, is
corrupt and is not ignored. `cake debug session` reports `partial_tail` and
`ignored_partial_tail`; `cake usage` reports `session.partial_tail`. The same
rule applies to telemetry `.ndjson` sidecars. `tail -1`/`tail -5` show raw
trailing lines, so if jq fails only on the unterminated final line, drop that
fragment (for example with `sed '$d' "$SESSION"`) before further jq queries.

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

# Current context baseline: latest main-agent complete record after the latest
# compaction checkpoint, or anywhere in the file when no checkpoint exists. null
# when no complete main-agent record follows the latest checkpoint.
jq -s '
  (to_entries | map(select(.value.type == "compaction")) | last) as $cp
  | (if $cp == null then . else .[$cp.key + 1:] end)
  | map(select(
      .type == "turn_usage"
      and (.purpose // "main") != "compaction"
      and .usage_presence == "complete"
    ))
  | last
  | if . == null then null else
      {task_id, turn, timestamp, usage_presence, context_window,
       remaining_context_tokens, input_tokens: .usage.input_tokens} end
' "$SESSION"

# Reconcile inclusive task usage once: contributing turn_usage vs
# task_complete.usage. An unreported record contributes neither tokens nor count.
jq -s '
  def contributes:
    (.usage_presence // "complete") != "unreported"
    and .usage != null
    and .usage.total_tokens != null;
  map(select(.task_id != null)) | group_by(.task_id) | map(
    . as $rows
    | ($rows | map(select(.type == "turn_usage" and contributes))) as $usage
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

`turn_usage_total` includes main-agent and compaction-purpose reported attempts
and should equal `task_complete_total` for a complete task ledger:
`task_complete.usage` totals every reported attempt, including failed, retried,
and compaction-summary attempts. Never add `compaction_total` or a checkpoint's
`summary_usage` on top of `task_complete_total`, and never compare a main-only
sum against it. An attempt that reported no usage writes no `turn_usage`
record and contributes neither tokens nor an attempt count to the task totals;
never infer a zero for it. A mismatch therefore points to missing or duplicate
records, or a session written before per-attempt `turn_usage`, not to an
unreported attempt.

Filter `purpose: "compaction"` out of main context measurements and context
size. Compaction attempts never carry `context_window` or
`remaining_context_tokens`, never seed resume/fork's last-usage basis, and are
omitted from live and replayed stream-json. The active context baseline is the
most recent main-agent record with `usage_presence: "complete"` after the
latest `compaction` record; with no checkpoint, the whole file is in scope.
`context_window` and `remaining_context_tokens` appear on a main-agent record
only when the model configures a context window and `usage_presence` is
`complete`; partial or legacy records omit them, and a missing field means
"not measured", not zero.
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
`estimated_summary_tokens`, `elapsed_ms`, `first_token_ms`,
`summary_instruction_provenance`, and usage detail counters/markers. Absence
means not recorded or not observed, not zero, and never a cache miss; do not
infer `cause`, `strategy`, or provenance when absent. Raw records omit
`strategy_fallback` when false, so absent/false means no fallback only when
`strategy` is recorded; with no strategy it is unknown.
`summary_instruction_provenance` is `{source: "builtin"}` for Cake's built-in
base instructions or `{source: "custom", sha256: "..."}` for a configured
`summary_instructions_file` (the digest of the trimmed effective base bytes);
prompt text and file paths are never stored in it, and absence is unknown, not
builtin.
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
  SESSION_ID="$(awk 'NF { print; exit }' "$SESSION" | jq -r '.session_id')"
  cake debug compaction --session "$SESSION_ID" --json |
    jq '.data.session | {hydration, operations, observed, retry_state, projection}'
else
  echo "cake debug compaction unavailable; use raw metadata recipes below" >&2
fi

# Active checkpoint id in physical order; "none" when the session has no checkpoint
jq -s -r '(map(select(.type == "compaction")) | last | .checkpoint_id) // "none"' "$SESSION"

# Latest durable checkpoint metadata only (physical order; no summary/retained)
jq -c 'select(.type == "compaction") | {
  checkpoint_version, checkpoint_id, task_id, timestamp, trigger,
  cause, strategy, strategy_fallback, model, summary_instruction_version,
  summary_instruction_provenance,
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
      ([.[] | select(.type == "message" or .type == "reasoning"
                     or .type == "function_call" or .type == "function_call_output")
            | select(.undelivered != true)] | length) as $raw
      | {
          checkpoint_id: null,
          task_id: null,
          timestamp: null,
          trigger: null,
          raw_conversation_items: $raw,
          retired_raw_conversation_items: 0,
          retained_tail_items: 0,
          later_conversation_items: $raw,
          projected_body_items: $raw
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

# Latest task prompt-prefix metadata (no prompt text). The stable
# prompt_context records belong to the prefix owner: an initial/rebuilt task
# whose stable prompt hash (and count/runtime presence, when present) matches
# the latest task's prefix. A reused task or a later task in a serve owner does
# not rewrite them; the newest incompatible owner does not hide an older reusable one.
jq -s -c '
  (map(select(.type == "session_meta")) | first) as $meta
  | (map(select(.type == "task_start")) | last) as $task
  | if $task == null then null else
      ($task.prompt_prefix // {}) as $prefix
      | ([.[] | select(
             .type == "task_start"
             and .prompt_prefix != null
             and (.prompt_prefix.decision == "initial"
                  or .prompt_prefix.decision == "rebuilt")
             and ($prefix.stable_prompt_hash == null
                  or .prompt_prefix.stable_prompt_hash == $prefix.stable_prompt_hash)
             and ($prefix.stable_developer_count == null
                  or .prompt_prefix.stable_developer_count == $prefix.stable_developer_count)
             and ($prefix.runtime_context == null
                  or .prompt_prefix.runtime_context == $prefix.runtime_context)
           )] | last) as $matched_owner
      | ([.[] | select(
             .type == "task_start"
             and .prompt_prefix != null
             and (.prompt_prefix.decision == "initial"
                  or .prompt_prefix.decision == "rebuilt")
           )] | last) as $fallback_owner
      | (if $task.prompt_prefix == null then $task
         else (($matched_owner // $fallback_owner) // $task) end) as $owner
      | ($owner.task_id // $task.task_id) as $owner_task_id
      | ([.[] | select(.type == "prompt_context"
                       and .task_id == $owner_task_id
                       and .role == "developer")] | length) as $context_count
      | {
          task_id: $task.task_id,
          prefix_owner_task_id: $owner_task_id,
          has_system_prompt: (($meta.system_prompt // "") != ""),
          stable_developer_count: $prefix.stable_developer_count,
          runtime_context: $prefix.runtime_context,
          decision: $prefix.decision,
          stable_prompt_hash: $prefix.stable_prompt_hash,
          context_fingerprint: $prefix.context_fingerprint,
          prompt_context_records_for_owner: $context_count,
          stable_prompt_context_present: (
            if ($prefix.stable_developer_count // 0) > 0 then
              ($context_count >= $prefix.stable_developer_count)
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
       summary_instruction_version, summary_instruction_provenance}
    elif .type == "compaction" then
      {id: .checkpoint_id, kind: "checkpoint", task_id, timestamp, trigger,
       cause, strategy, strategy_fallback,
       estimated_input, summary_target_tokens, estimated_summary_tokens,
       summary_usage, summary_time_ms,
       model, summary_instruction_version, summary_instruction_provenance,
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
      | ($events | map(select(.kind == "start"))) as $starts
      | ($events | map(select(.kind == "checkpoint"))) as $checkpoints
      | ($events | map(select(.kind == "end"))) as $ends
      | ($events | map(select(.kind == "attempt"
                              and (.usage_presence // "complete") != "unreported"))) as $attempts
      | ($starts | length) as $start_count
      | ($checkpoints | length) as $checkpoint_count
      | ($ends | length) as $end_count
      | ($starts | last) as $start
      | ($checkpoints | last) as $checkpoint
      | ($ends | last) as $end
      | {
          checkpoint_id: $events[0].id,
          task_id: ($checkpoint.task_id // $end.task_id // $start.task_id // $events[0].task_id),
          shape: (
            if $start_count > 1 then "duplicate_start"
            elif $checkpoint_count > 1 then "duplicate_checkpoint"
            elif $end_count > 1 then "duplicate_end"
            elif $end != null and $end.status == "committed"
                 and $checkpoint == null then "committed_without_checkpoint"
            elif $end != null and $end.status == "committed" and $start == null then "committed_end_without_start"
            elif $end != null and $end.status == "committed" and $start != null then "committed"
            elif $checkpoint != null and $end != null then "checkpoint_with_noncommitted_end"
            elif $checkpoint != null then "checkpoint_without_end"
            elif $end != null and $start == null
                 and ($end.status == "no_op" or $end.status == "no_fit") then "end_only_skip"
            elif $end != null and $start == null then "end_only_other"
            elif $end != null then "failed"
            elif $start != null then "interrupted_start"
            else "attempt_only" end
          ),
          start_count: $start_count,
          checkpoint_count: $checkpoint_count,
          end_count: $end_count,
          trigger: ($checkpoint.trigger // $end.trigger // $start.trigger),
          cause: ($end.cause // $checkpoint.cause // $start.cause),
          strategy: ($end.strategy // $checkpoint.strategy // $start.strategy),
          strategy_fallback: (
            if ([$end, $checkpoint, $start]
                | map(. != null and .strategy_fallback == true) | any) then true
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
          summary_instruction_provenance: (
            $checkpoint.summary_instruction_provenance // $start.summary_instruction_provenance
          ),
          summary_attempts: ($attempts | length),
          summary_attempts_by_step: (
            $attempts | map(select(.summary_step != null))
            | group_by(.summary_step)
            | map({summary_step: .[0].summary_step, attempts: length})
          ),
          summary_steps: ($attempts | map(.summary_step) | map(select(. != null)) | unique),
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
            elif ($attempts | map(.cached_tokens != null) | all) then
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
  strategy_fallback, summary_instruction_provenance,
  summary_target_tokens, estimated_summary_tokens,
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
  | [.compaction_id, .task_id, (.summary_step // "unknown"), (.attempt // "unknown"),
     (.terminal_class // "unknown"), (.usage_presence // "unknown"),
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
SESSION_ID="$(awk 'NF { print; exit }' "$SESSION" | jq -r '.session_id')"
TELEMETRY="${TELEMETRY:-${CAKE_DATA_DIR:-$HOME/.cache/cake}/session-telemetry/$SESSION_ID.ndjson}"
if [ -f "$TELEMETRY" ]; then
  jq -r 'select(.type == "api_attempt" and .purpose == "compaction")
    | [.compaction_id, (.summary_step // "unknown"),
       (if .turn_index == null then "unknown" else (.turn_index|tostring) end),
       (if .attempt == null then "unknown" else (.attempt|tostring) end),
       (.terminal_class // "unknown"),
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

# Incomplete lifecycle pairs and duplicate lifecycle records (metadata only)
jq -s -c '
  . as $rows
  | ($rows | map(select(.type == "compaction_start"))
      | group_by(.checkpoint_id)
      | map({checkpoint_id: .[0].checkpoint_id, count: length})) as $starts
  | ($rows | map(select(.type == "compaction"))
      | group_by(.checkpoint_id)
      | map({checkpoint_id: .[0].checkpoint_id, count: length})) as $checkpoints
  | ($rows | map(select(.type == "compaction_end"))
      | group_by(.checkpoint_id)
      | map({checkpoint_id: .[0].checkpoint_id, count: length})) as $ends
  | ($starts | map(.checkpoint_id)) as $start_ids
  | ($checkpoints | map(.checkpoint_id)) as $checkpoint_ids
  | ($ends | map(.checkpoint_id)) as $end_ids
  | {
      duplicate_starts: ($starts | map(select(.count > 1))),
      duplicate_checkpoints: ($checkpoints | map(select(.count > 1))),
      duplicate_ends: ($ends | map(select(.count > 1))),
      started_without_end: (
        $starts | map(select(.checkpoint_id as $id | ($end_ids | index($id)) == null)
                       | {checkpoint_id, count})
      ),
      committed_without_checkpoint: (
        $rows
        | map(select(.type == "compaction_end" and .status == "committed")
              | .checkpoint_id as $id
              | select(($checkpoint_ids | index($id)) == null)
              | $id)
        | unique
      ),
      committed_without_start: (
        $rows
        | map(select(.type == "compaction_end" and .status == "committed")
              | .checkpoint_id as $id
              | select(($start_ids | index($id)) == null)
              | $id)
        | unique
      ),
      checkpoints_without_committed_end: (
        $checkpoints
        | map(.checkpoint_id as $id
              | {
                  checkpoint_id: $id,
                  trigger: ([$rows[] | select(.type == "compaction" and .checkpoint_id == $id) | .trigger] | last),
                  end_statuses: ([$rows[] | select(.type == "compaction_end" and .checkpoint_id == $id) | .status] | unique)
                }
              | select((.end_statuses | index("committed")) == null))
      ),
      end_only_records: (
        $rows
        | map(select(.type == "compaction_end" and .status != "committed")
              | .checkpoint_id as $id
              | select(($start_ids | index($id)) == null)
              | {checkpoint_id: .checkpoint_id, status: .status})
        | unique
      )
    }
' "$SESSION"
```

The operation table's `shape` is `committed` (start, checkpoint, committed end),
`failed` (start and failed end, no checkpoint), `end_only_skip` (`no_op`/`no_fit`
end alone), `interrupted_start` (start with no end or checkpoint),
`checkpoint_without_end` (durable checkpoint whose end was never written; valid
for an external manual checkpoint or a killed writer - the checkpoint is still
active), or `attempt_only` (summary `turn_usage` records without lifecycle
records). `duplicate_start`, `duplicate_checkpoint`, and `duplicate_end` call
out more than one lifecycle record for one `checkpoint_id`; `start_count`,
`checkpoint_count`, and `end_count` preserve the raw counts. Duplicate starts
and duplicate checkpoints for one open operation are sequence corruption, as
are `committed_end_without_start`, `committed_without_checkpoint` (a committed
end without its checkpoint), `checkpoint_with_noncommitted_end`, and
`end_only_other` (an end without start whose status is not a skip); a duplicate
committed end is also corrupt. A duplicate non-committed end still deserves
inspection even if the sequence validator accepts an end-only skip.
`started_without_end` lists starts with no end (interrupted, or a durable
checkpoint left by a killed writer); `checkpoints_without_committed_end`
includes external manual checkpoints and killed writers, so do not read it as
failure alone. End-only skips can be healthy threshold decisions; check
`status`, `reason`, and task outcome separately. A successful task can contain
failed or skipped attempts. Multiple `turn_usage` attempts can share one
`compaction_id` (retries and corrective summary steps); failed operations can
have summary attempts with a `compaction_id` and no checkpoint.
`summary_attempts` counts reported summary `turn_usage` records (a summary
attempt that reported no usage writes no record and contributes neither a count
nor tokens); `summary_attempts_by_step` counts attempts per 1-based
`summary_step`, and `summary_steps` lists the steps seen. `summary_usage` on a
committed checkpoint aggregates its summary attempts; `summary_time_ms` is the
summary-stage wall time and may exist with file or command summarizers that have
no `summary_usage`. Both may be absent on older or external checkpoints.
`summary_instruction_provenance` is merged from the checkpoint or prepared
start (`{source: "builtin"}` or `{source: "custom", sha256}`); absence means
unknown, not builtin, and neither prompt text nor a file path is stored there.
`recorded_elapsed_ms` is `compaction_end.elapsed_ms`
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

# All reasoning content (typed items; use .content, NOT .summary — see caveat)
jq 'select(.type == "reasoning") | {
  timestamp,
  content: [.content[]? | {type, text: ((.text // "")[0:1000])}]
}' "$SESSION"

# Search user prompts for a keyword
jq 'select(.type == "message" and .role == "user")
    | select(.content | test("refactor"; "i"))' "$SESSION"
```

## Tools

```bash
# Tool calls with arguments
jq 'select(.type == "function_call") | {call_id, name, arguments}' "$SESSION"

# Raw tool outputs (metadata; externalized text is "" with content_id)
jq 'select(.type == "function_call_output") | {
  call_id, content_id, output: (.output[0:1000])
}' "$SESSION"

# Calls and outputs interleaved
jq 'select(.type == "function_call" or .type == "function_call_output")' "$SESSION"

# Count tool calls by name
jq -r 'select(.type == "function_call") | .name' "$SESSION" | sort | uniq -c

# Pair calls and outputs in physical order within each task, preserving
# duplicate call_id multiplicity. A repeated call_id is ambiguous only when a
# second call with the same id opens before the prior one closes.
jq -s '
  reduce to_entries[] as $e (
    {
      task: null, open: [], matched_pairs: 0,
      unmatched_calls: [], unmatched_outputs: [],
      unmatched_tasks: [], unmatched_completions: []
    };
    $e.value as $r
    | if $r.type == "task_start" then
        (if .task != null then
           .unmatched_tasks += [{
             task_id: .task,
             reason: (if .task == $r.task_id then "duplicate_task_start"
                      else "superseded_by_task_start" end)
           }]
           | .unmatched_calls += (.open | map(. + {reason: "task_superseded"}))
           | .open = []
         else . end)
        | .task = $r.task_id
      elif $r.type == "task_complete" then
        if .task != null and .task == $r.task_id then
          .unmatched_calls += (.open | map(. + {reason: "missing_output_at_task_complete"}))
          | .open = []
          | .task = null
        else
          .unmatched_completions += [{
            task_id: ($r.task_id // null),
            open_task_id: .task
          }]
        end
      elif $r.type == "function_call" then
        if .task == null then
          .unmatched_calls += [{
            line: ($e.key + 1), task_id: null,
            call_id: ($r.call_id // null), name: ($r.name // null),
            reason: "call_outside_task"
          }]
        else
          ([.open[].call_id] | index($r.call_id)) as $i
          | if $i != null then
              .unmatched_calls += [{
                line: ($e.key + 1), task_id: .task,
                call_id: $r.call_id, name: $r.name,
                reason: "duplicate_open_call_id"
              }]
            else
              .open += [{
                line: ($e.key + 1), task_id: .task,
                call_id: $r.call_id, name: $r.name,
                timestamp: ($r.timestamp // null)
              }]
            end
        end
      elif $r.type == "function_call_output" then
        ([.open[].call_id] | index($r.call_id)) as $i
        | if .task != null and $i != null then
            .matched_pairs += 1
            | .open = (.open[0:$i] + .open[$i+1:])
          else
            .unmatched_outputs += [{
              line: ($e.key + 1), task_id: .task,
              call_id: ($r.call_id // null),
              reason: (if .task == null then "output_outside_task"
                       else "output_without_open_call" end)
            }]
          end
      else . end
  )
  | .unmatched_tasks += (
      if .task != null then [{task_id: .task, reason: "task_open_at_eof"}]
      else [] end
    )
  | .unmatched_calls += (.open | map(. + {reason: "missing_output_at_eof"}))
  | {
      matched_pairs,
      unmatched_calls,
      unmatched_outputs,
      unmatched_tasks,
      unmatched_completions
    }
' "$SESSION"

# Detect repeated identical Bash commands (stuck-loop signal). Current
# transcripts use Bash; historical ones may use bash, so normalize case.
jq -r 'select(.type == "function_call" and ((.name | ascii_downcase) == "bash"))
  | .arguments as $raw
  | ((try ($raw | fromjson | .command) catch null) // $raw)' "$SESSION" \
  | sort | uniq -c | sort -rn | head -10

# Externalized tool outputs: hydrate before inspecting text or byte size.
# Read-only replay hydrates content_id payloads to inline output (and image
# data_base64), omits content_id, and reports missing/corrupt blobs as replay_error.
SESSION_ID="$(awk 'NF { print; exit }' "$SESSION" | jq -r '.session_id')"
cake --output-format stream-json replay "$SESSION_ID" |
  jq 'select(.type == "function_call_output") | {
    call_id, output: (.output[0:1000])
  }'

# Largest tool outputs in UTF-8 bytes (hydrated so content_id payloads count)
cake --output-format stream-json replay "$SESSION_ID" |
  jq -r 'select(.type == "function_call_output")
    | [(.output | utf8bytelength), (.call_id // "-")] | @tsv' |
  sort -rn | head -10
```

Raw `function_call_output` keeps `output` required: externalized UTF-8 text is
stored as `"output": ""` plus a lowercase SHA-256 `content_id`, while a truly
empty result has empty output and no `content_id`. Raw image parts may carry
`content_id` with empty `data_base64`. `cake --output-format stream-json replay
<uuid>` hydrates those references to inline `output`/`data_base64`, omits
`content_id`, and fails with `replay_error` for a missing, corrupt, or
non-UTF-8 output blob. Alternatively read `<session_id>.blobs/<content_id>` as
UTF-8 text for output or raw bytes for an image. jq string `length` counts
Unicode code points, not UTF-8 bytes: use `utf8bytelength` for byte sizes;
`[0:1000]` is a character preview, not a byte cap.

## Audit / Metadata Records

```bash
# prompt_context audit records (truncated)
jq 'select(.type == "prompt_context") | {
  task_id, role, timestamp, content: (.content[0:500])
}' "$SESSION"

# Hook events (event name, timing, decision, bounded output)
jq 'select(.type == "hook_event") | {
  event, source, call_id, tool_name, decision, resolved_decision,
  fail_closed, duration_ms, exit_code, stdout: ((.stdout // "")[0:200])
}' "$SESSION"

# Skill activations
jq 'select(.type == "skill_activated") | {name, task_id, timestamp}' "$SESSION"
```

## Tails and Truncation Checks

```bash
# Last 5 raw lines (may include an unterminated partial tail that Cake ignores)
tail -5 "$SESSION"

# Last record type (if the final line is complete; a partial tail fails jq)
tail -1 "$SESSION" | jq '{type, is_error, subtype, error}'

# Unmatched task boundaries: a task_complete must name the open task id, and a
# new task_start abandons an unfinished task. An open task at EOF can be live or
# interrupted, so check liveness before calling it truncation.
jq -s '
  reduce .[] as $r (
    {open: null, unmatched_starts: [], unmatched_completions: []};
    if $r.type == "task_start" then
      (if .open != null then
         .unmatched_starts += [{
           task_id: .open.task_id,
           reason: (if .open.task_id == $r.task_id then "duplicate_start"
                    else "superseded_by_task_start" end)
         }]
       else . end)
      | .open = {task_id: $r.task_id, timestamp: ($r.timestamp // null)}
    elif $r.type == "task_complete" then
      if .open != null and .open.task_id == $r.task_id then
        .open = null
      else
        .unmatched_completions += [{
          task_id: ($r.task_id // null),
          open_task_id: (.open.task_id // null)
        }]
      end
    else . end
  )
  | .unmatched_starts += (
      if .open != null then [.open + {reason: "open_at_eof"}]
      else [] end
    )
  | {unmatched_starts, unmatched_completions, open_at_eof: .open}
' "$SESSION"
```

Partial-tail caution applies here too: `tail` shows raw bytes; Cake's loader,
replay, usage, listing, and debug session tolerate an unterminated final
fragment (even one cut inside a multibyte UTF-8 character), but jq does not. A
newline-terminated malformed line is corrupt. To run jq on a truncated tail,
drop only the known unterminated final fragment first (`sed '$d' "$SESSION"`).

## Vanished Work: Correlating a Patch Timestamp

Use these when uncommitted files disappeared while `HEAD`, the reflog, and the stash list stayed quiet. The runner-side procedure is in the [Vanished Work: Hook-Runner Worktree Patches reference](vanished-work-hook-patches.md); these are the session-side queries.

```bash
# Bash calls that yielded a session or reported the legacy timeout diagnostic,
# with call's task, timestamp, kind, session id and command. Run through
# hydrated replay so a >16 KiB externalized output still has its footer.
SESSION_ID="$(awk 'NF { print; exit }' "$SESSION" | jq -r '.session_id')"
cake --output-format stream-json replay "$SESSION_ID" |
  jq -s -r '
    reduce to_entries[] as $e (
      {task: null, open: [], rows: []};
      $e.value as $r
      | if $r.type == "task_start" then
          .open = []
          | .task = $r.task_id
        elif $r.type == "task_complete" and .task != null and .task == $r.task_id then
          .open = []
          | .task = null
        elif $r.type == "function_call" then
          .open += [{
            call_id: $r.call_id,
            name: $r.name,
            arguments: $r.arguments,
            timestamp: ($r.timestamp // null),
            task_id: .task
          }]
        elif $r.type == "function_call_output" then
          ([.open[].call_id] | index($r.call_id)) as $i
          | if $i != null then
              .open[$i] as $call
              | (try ($call.arguments | fromjson) catch {}) as $args
              | (if ($args | type) == "object" then ($args.command // null)
                 else null end) as $command
              | (if ($r.output | test("\\[(?:(?:still running) \\| )?session: bash_[^ |]+ \\|")) then
                   ($r.output | capture("\\[(?:(?<state>still running) \\| )?session: (?<session>bash_[^ |]+) \\|"))
                 else {} end) as $m
              | if (($call.name | ascii_downcase) == "bash")
                   and (
                     ($r.output | test("Error: Command timed out after [0-9]+ seconds"; "i"))
                     or ($m.session != null)
                   ) then
                  .rows += [{
                    task_id: $call.task_id,
                    timestamp: $call.timestamp,
                    call_id: $r.call_id,
                    command: ($command // $call.arguments),
                    kind: (if $m.session != null then
                             (if $m.state != null then "yielded" else "background_session" end)
                           else "legacy_timeout" end),
                    session: ($m.session // "-")
                  }]
                else . end
              | .open = (.open[0:$i] + .open[$i+1:])
            else . end
        else . end
    )
    | .rows[]
    | [.task_id, .timestamp, .kind, .session, .call_id, .command] | @tsv
  '

# BashSession calls: join session to the yielded session id above to see the
# read or kill actions taken for it (record order preserved)
cake --output-format stream-json replay "$SESSION_ID" |
  jq -s -r '
    reduce .[] as $r (
      {task: null, rows: []};
      if $r.type == "task_start" then
        .task = $r.task_id
      elif $r.type == "task_complete" and .task != null and .task == $r.task_id then
        .task = null
      elif $r.type == "function_call"
           and (($r.name | ascii_downcase) == "bashsession") then
        (try ($r.arguments | fromjson) catch {}) as $a
        | if ($a | type) == "object" then
            if ($a.session // null) != null then
              .rows += [{
                task_id: .task,
                timestamp: ($r.timestamp // null),
                session: $a.session,
                action: ($a.action // null),
                wait: ($a.wait // null),
                call_id: $r.call_id
              }]
            else . end
          else . end
      else . end
    )
    | .rows[]
    | [.task_id, .timestamp, .session, .action, .wait, .call_id] | @tsv
  '

# Every record in a UTC window, to bracket a known moment
jq -r --arg from "2026-08-10T03:29:00Z" --arg to "2026-08-10T03:31:00Z" '
  select(.timestamp != null)
  | (.timestamp | sub("\\.[0-9]+Z$"; "Z")) as $ts
  | select($ts >= $from and $ts <= $to)
  | [$ts, .type, (.name // .call_id // "")] | @tsv
' "$SESSION"
```

Current Cake treats Bash `timeout` as a foreground yield window, not a timeout
failure: a command still running when the window ends returns output so far and
`[still running | session: bash_... | ...]`, and keeps running. A
`background: true` call returns a `bash_...` session id too; if it already
exited, its footer is `[session: bash_... | exit:N | ...]`. It is not killed by
the yield; track the id through later `BashSession` `read`/`kill` calls (whose
arguments carry `action` and `session`), or note that the run stops remaining
children when the shell exits. Historical records may contain
`Error: Command timed out after N seconds`; the query matches that legacy
diagnostic as well. Retained outputs of at least 16 KiB are externalized
under a `content_id` (an output above the retention ceiling or session budget
is stored only as a not-retained preview), so matching a footer on an
externalized result requires hydrated replay rather than raw `output`. Session timestamps are RFC3339 UTC with optional sub-second precision,
so the window recipe trims the fraction before comparing; convert a runner's
patch timestamp to the same form first. `function_call` and
`function_call_output` both carry `timestamp`, so a patch can be lined up
against the command that triggered the runner.

`hook_event` records describe Cake's own hook protocol. A runner that Git invoked, such as `prek` or `pre-commit`, produces no `hook_event` record, so an empty result from the hook-event query above does not rule out a hook-runner worktree snapshot.

## Correlate with Logs and Telemetry

```bash
# Resolve logs and telemetry under CAKE_DATA_DIR when set
if [ -n "${CAKE_DATA_DIR:-}" ]; then
  LOG_DIR="$CAKE_DATA_DIR"
  TELEMETRY_DIR="$CAKE_DATA_DIR/session-telemetry"
else
  LOG_DIR="$HOME/.cache/cake"
  TELEMETRY_DIR="$HOME/.cache/cake/session-telemetry"
fi
SESSION_ID="$(awk 'NF { print; exit }' "$SESSION" | jq -r '.session_id')"

# Find all log lines for this session
grep "$SESSION_ID" "$LOG_DIR"/cake.*.log

# Telemetry sidecar location
TELEMETRY="${TELEMETRY:-$TELEMETRY_DIR/$SESSION_ID.ndjson}"
[ -f "$TELEMETRY" ] && echo "telemetry: $TELEMETRY"

# Retry decisions from telemetry
jq 'select(.type == "retry_scheduled") | {attempt, reason, delay_ms, detail}' "$TELEMETRY"

# Per-tool durations from telemetry (call_id, when present, is a SHA-256 digest)
jq 'select(.type == "tool_call") | {turn_index, name, call_id, duration_ms, output_bytes, was_error}' "$TELEMETRY"

# Final session summary (if present)
jq 'select(.type == "session_summary")' "$TELEMETRY"
```

Provider-assigned identifiers in telemetry (`tool_call.call_id`,
`gate_decision.call_id`, `gate_evidence.call_id`, compensation `call_id`, and
`api_attempt.provider_request_id`) are persisted only as lowercase hex SHA-256
digests, not raw IDs. An absent or empty identifier is null or omitted, never
the digest of an empty string. Correlate by hashing the raw identifier from the
session record:

```bash
RAW_CALL_ID="$(jq -r 'select(.type == "function_call") | .call_id' "$SESSION" | head -1)"
[ -n "$RAW_CALL_ID" ] && \
  printf '%s' "$RAW_CALL_ID" | shasum -a 256 | awk '{print $1}'  # Linux: sha256sum
```

Older sidecars may retain raw identifiers. Telemetry sidecars use the same
partial-tail tolerance as session transcripts, and jq reports an unterminated
trailing fragment as a parse error.

## Safety

Do not modify the session file during analysis. All queries above are read-only; do not pipe results back into the file with `>` or `>>`.
