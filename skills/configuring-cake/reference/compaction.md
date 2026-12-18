# Compaction Configuration Reference

Companion to the Compaction section of [`../SKILL.md`](../SKILL.md). It covers
Cake's native adaptive automatic compaction for installed users: settings,
threshold resolution, aliases and precedence, strategy selection, scheduling,
diagnostics, migration from `cake-compact`, and rollback.

All diagnostics here are read-only: they call no model, start no provider,
hook, gate, toolbox, or MCP server, and write nothing.

Adaptive compaction requires a Cake build that reports `strategy` and
`effective` under `cake debug config --json | jq '.data.settings.compaction'`.
The v0.2.0 release predates adaptive scheduling and `cake debug compaction`; a
build without those fields has only the legacy `[compaction]` keys. See
[Build fallbacks](#build-fallbacks-and-version-notes).

## Settings

`[compaction]` is low-authority configuration: it loads without a project trust
record, from `.cake/settings.toml` (project) or `<config>/cake/settings.toml`
(global), and a selected profile may define `[profiles.NAME.compaction]`. Every
key is optional and a section overrides only the keys it sets. There is no
`"unlimited"` sentinel: token values and timeouts are positive integers and
percentages are 1-99.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` (current builds; see [Current defaults vs planned behavior](#current-defaults-vs-planned-behavior)) | Create automatic checkpoints. Existing checkpoints still restore when `false`. Enabling requires a nonzero conversation-model `context_window`; otherwise the run fails before it starts. |
| `strategy` | `"auto"` | Summary strategy: `auto`, `continuation`, or `transcript`. |
| `soft_tokens` | unset | Absolute soft line: optional compaction after a successful task when projected input reaches it. |
| `soft_percent` | unset | Soft line as a percentage of `context_window`; ignored when `soft_tokens` is set for that line. |
| `mid_task_tokens` | unset | Absolute mid-task line: best-effort compaction before a request. |
| `mid_task_percent` | unset | Mid-task line as a percentage of `context_window`; ignored when `mid_task_tokens` is set for that line. |
| `keep_recent_tokens` | `20000` | Retained-tail target after a checkpoint; clamped to `floor(context_window / 4)`. Diagnostics report it as `retained_tokens`. |
| `summary_tokens` | `4096` | Hard target for estimated **visible** summary text, excluding reasoning; clamped to `floor(context_window / 16)`. |
| `summary_timeout_secs` | `180` | Full wall-clock budget for one summary operation including retries, continuation fallback, and corrective requests. Best-effort mid-task attempts get half. |
| `model` | unset | `[[models]]` entry name used for summary calls. |
| `profile` | unset | Profile whose effective `default_model` selects the summary model when `model` is absent. |
| `reasoning_effort` | unset | Override for the summary call's reasoning effort. |

## Thresholds, derived safety, and targets

Let `window` be the selected conversation model's `context_window`.

- **Soft default:** `min(floor(window * 25 / 100), 80000)`. Explicit
  `soft_tokens` wins over `soft_percent`.
- **Mid-task default** (when both mid-task keys are omitted):
  `min(floor(window * 80 / 100), safety - 1)`. If that value would not be
  strictly above a valid soft line, the omitted mid-task line resolves to
  `soft + 1` when room remains below safety. Explicit mid-task keys are never
  adjusted.
- **Safety** is derived and not configurable:
  `window - max(floor(window * 10 / 100), 1)`. A 1,000,000-token window has a
  900,000-token safety limit.
- **Ordering:** `soft < mid_task < safety`.
- **Preferred post-compaction target:** `floor(3 * soft / 4)`.
- **Recovery target:** `floor(3 * mid_task / 4)`, leaving a quarter of the
  mid-task line as headroom for mid-task, safety, and provider-pressure
  (`overflow`) recovery. Optional task-end and next-task retry attempts keep
  only the preferred target.
- **Minimum reduction:** every committed checkpoint must reduce estimated input
  by at least `ceil(before_tokens / 10)` (10% of the source projection);
  otherwise preparation reports `no_fit`. Complete exchanges and pinned content
  are never split or dropped.
- **Clamps:** retained tail to `floor(window / 4)`, summary budget to
  `floor(window / 16)`. A window that clamps an effective target to zero is
  rejected.

Validation runs even when `enabled = false`: thresholds must be positive,
percentages must be 1-99, a known window must leave a positive safety limit,
and an explicit soft or mid-task line at or above safety fails with the
offending value, the derived safety limit, and the window named.
`cake debug config --json` reports `validation_error` and null `effective`;
`cake debug compaction --json` reports a `compaction.policy_invalid` warning
with `policy_valid: false` and exits `0`. An invalid threshold does not become
valid because compaction is disabled.

A missing `context_window` leaves threshold lines unresolved; enabling
compaction then fails the run before it starts, and `cake debug compaction
--json` warns `compaction.window_unavailable`.

Example: legacy `threshold_percent = 80` alone on a 200,000-token window
resolves soft to 160,000 and safety to 180,000; the omitted mid-task line
resolves to 160,001 because the default 160,000 is not strictly above soft.

## Legacy aliases and precedence

Aliases are normalized within each source before source precedence:

| Legacy key | Canonical key |
| --- | --- |
| `trigger_tokens` | `soft_tokens` |
| `threshold_percent` | `soft_percent` |
| `hard_tokens` | `mid_task_tokens` |
| `hard_limit_tokens` | `mid_task_tokens` (below `hard_tokens`) |
| `hard_percent` | `mid_task_percent` |
| `hard_limit_percent` | `mid_task_percent` (below `hard_percent`) |

- `hard_*` keys formerly configured a pre-request hard stop. On adaptive builds
  they configure the best-effort mid-task line with changed semantics; only the
  derived safety limit is mandatory.
- Canonical keys win over their same-source aliases: for tokens,
  `mid_task_tokens` > `hard_tokens` > `hard_limit_tokens`; for percentages,
  `mid_task_percent` > `hard_percent` > `hard_limit_percent`. An absolute token
  key still wins over a percentage for the same line.
- Source precedence per key: project profile `[profiles.NAME.compaction]` >
  global profile > project `[compaction]` > global `[compaction]`. Each section
  overrides only the keys it sets; project `[compaction]` overrides global per
  key.
- Aliases merge into their canonical key across sources. An inherited absolute
  token still beats a higher-precedence percentage for that line: a project or
  profile `soft_percent` (or `threshold_percent`) does not override an inherited
  `soft_tokens` (or `trigger_tokens`), and a higher-precedence
  `mid_task_percent`, `hard_percent`, or `hard_limit_percent` does not override
  an inherited mid-task token. Set a token key at the higher precedence (or
  lower or remove the inherited token) to change that line.

Check a profile overlay with the global `--profile` option before the
subcommand:

```bash
cake --profile review debug config --json |
  jq '.data.settings.compaction'
```

## Strategy selection

`strategy` chooses how summary text is generated.

| Value | Behavior |
| --- | --- |
| `auto` (default) | Use same-session `continuation` when compatible; otherwise use `transcript`. |
| `continuation` | Build the summary request from the live session and request prefix. |
| `transcript` | Send bounded standalone transcript summary requests. |

**Same-session continuation.** Cake builds the request from live state at the
moment the summary starts: the active session UUID and provider session header,
the conversation provider, model, credentials, reasoning effort, and stream
setting, the leading System/Developer prompt, compatible tool definitions and
tool choice, the image-planned projected conversation (including any active
checkpoint and the newest tool exchanges), and any current output-schema
context. It appends one user summary instruction only to that summary request;
the instruction and internal summary output never enter conversation history.
Tools are preserved as definitions but never executed; hooks, recursive
compaction, and task schema constraints do not run. A returned tool call is
rejected before dispatch and gets one corrective retry. When the model supports
streaming, continuation follows the model's stream setting and consumes the
stream internally without emitting message deltas. The input, including the
appended instruction, output allowance, and a small margin, must fit the
context window.

**Transcript.** Transcript summaries are standalone bounded batches with no
tools, task hooks, or output schema, non-recursive, and non-streaming. They
work with a separate summarizer and when the full live prefix cannot fit.

**Separate summarizer.** By default the summary call reuses the conversation's
resolved model, provider, credentials, and reasoning effort.

- `model` names a `[[models]]` entry. It wins over `profile`.
- `profile` contributes only that profile's effective `default_model`; its
  skills, tools, sandbox, directories, and compaction budgets do not apply to
  summary calls.
- `reasoning_effort` overrides the selected model's declared effort, or the
  conversation effort when no model or profile is selected.
- Absent `model` and `profile` fall back to the conversation model. Unknown
  `model` or `profile` names fail settings load.
- Only `max_output_tokens` changes from the selected configuration. Creating a
  checkpoint requires the configured reasoning allowance to fit the summary
  generation cap; a larger `reasoning_max_tokens` fails before the run.
  Restoring an existing checkpoint still works without that check.

**Incompatibilities and fallback.**

- Any separate summarizer setting (`model`, `profile`, or `reasoning_effort`)
  selects `transcript` under `auto` and fails settings validation under
  explicit `continuation`.
- A native output-schema constraint (`--output-schema`) fails continuation;
  `auto` falls back to transcript.
- Forced tool choice (`--tool-choice required`) with tools fails continuation;
  `auto` falls back to transcript.
- Continuation requires a configured context window and a live request prefix
  that fits the summary allowance. Exceeding it fails with `limit_exceeded`;
  `auto` falls back to transcript, while explicit `continuation` fails.
- Runtime fallback to transcript happens only for `limit_exceeded`. Every other
  summary failure stays failed under both strategies.

## Scheduling, retention, visible budget, timeout

Scheduling points (also listed by `cake debug compaction --json |
jq '.data.scheduling.points'`):

| Cause | When | Line / condition |
| --- | --- | --- |
| `task_end` | After a successful persisted task's final answer and any permitted Stop follow-up, before `task_complete` | Projected input >= soft; skipped for ephemeral, read-only, interrupted, or failed tasks. |
| `pre_request_retry` | First provider request of the next task after a failed optional attempt | Projected input >= soft; the persisted latch is cleared when the attempt runs. |
| `mid_task` | Before any logical provider request below safety | Projected input >= mid-task. |
| `safety` | Before every logical provider request, including the first after resume | Projected input >= derived safety; mandatory. |
| `overflow` | After a provider context-pressure rejection or measured response above the window | At most one bounded overflow checkpoint and retry per invocation. |
| manual | `cake sessions checkpoint` append by an external caller | No model call or automatic budget; record validation requires `after_tokens < before_tokens`. |

- **Soft/task-end:** failure, no-fit, no-op, skip, or pre-commit cancellation
  preserves the answer and the successful task outcome. A failed optional
  attempt is retried before the next task's first request, including after
  resume; `no_op` and `no_fit` do not arm that retry. A session-writer failure
  stays fatal.
- **Mid-task:** best-effort. On timeout, over-budget output, provider failure,
  no-fit, no-op, validation failure, or other recoverable failure below safety,
  Cake keeps full active history and continues the same task and pending request
  automatically. Cancellation is not swallowed, and writer faults or corrupt
  state stay fatal.
- **Safety:** Cake must commit a checkpoint before sending. Failure, no-fit, or
  cancellation stops safely with no provider request, preserves raw history,
  and rechecks on resume. Committed checkpoints repeat until the projection is
  below the limit, bounded by `max_safety_rounds` (4).
- **Overflow:** a committed checkpoint retries the intended request once;
  repeated pressure or no fit stops with a context-pressure error and never
  resends unchanged input.
- **Suppression:** after a non-committed attempt on a line at `before_tokens`,
  that line is eligible again only at `before_tokens + max(line / 10, 1)`.
  Completing a task clears mid-task suppression; committing a checkpoint clears
  all suppression. Suppression and the pending next-task retry latch are
  restored from durable records on resume, so resume does not immediately
  repeat a long failed summary call.
- **Retention:** `keep_recent_tokens` targets the recent tail kept after
  retiring the oldest complete exchanges; it is a target, not a hard cap, and is
  clamped to `floor(window / 4)`. Current user input, pinned images, and
  incomplete exchanges are never dropped; when they prevent a valid boundary,
  preparation reports `no_fit`.
- **Visible summary budget:** `summary_tokens` is a hard target for estimated
  visible summary text, excluding reasoning, clamped to `floor(window / 16)`.
  Default summary instructions state a concise visible target with a 20%
  estimation margin and distinguish visible prose from reasoning; reasoning and
  visible text share the generation allowance bounded by `summary_tokens`, the
  model output limit, any configured reasoning allowance, and the reasoning
  effort. An over-budget summary is rejected by final validation and never
  truncated or committed; it gets at most one corrective request reporting the
  estimated visible size and target, sharing the remaining deadline and a
  bounded generation cap, then fails with the recoverable `over_budget` class.
- **Timeout:** `summary_timeout_secs` (default 180) is the full wall-clock
  budget for one mandatory safety-line or `overflow` operation and for optional
  task-end and next-task attempts. It covers transport retries inside one
  logical request, continuation fallback to transcript, and corrective
  requests. In a full-budget operation, each logical request may use at most
  half of the budget still remaining, so one stall leaves room for one retry; a
  second timeout fails with the deadline error. A best-effort mid-task attempt
  receives at most half of `summary_timeout_secs` (90s by default) as its total
  budget and does not immediately retry a timed-out request.
- **Operation allowance:** a full-budget operation allows up to 4 logical
  summary requests, 2 attempts per request, and 1 over-budget correction;
  best-effort allows 4 logical requests with 1 attempt per request.

## Diagnostics and field names

`cake debug config --json` reports the resolved settings without starting a
run. Its compaction object is `.data.settings.compaction`:

| Field | Meaning |
| --- | --- |
| `enabled`, `strategy` | Resolved creation gate and strategy. |
| `soft_tokens`, `soft_percent`, `mid_task_tokens`, `mid_task_percent` | Configured canonical keys before window resolution. |
| `keep_recent_tokens`, `summary_tokens`, `summary_timeout_secs` | Configured budgets and timeout. |
| `summarizer_model`, `summarizer_profile`, `summarizer_reasoning_effort` | Configured separate summarizer. |
| `effective` | Resolved lines and clamped budgets after window resolution, or `null` when validation failed. Contains `soft_tokens`, `mid_task_tokens`, `safety_tokens`, `target_tokens`, `recovery_target_tokens`, `retained_tokens`, `summary_tokens`, `summary_timeout_secs`. |
| `validation_error` | Error text when the policy is invalid, else `null`. |
| `trigger_tokens`, `threshold_percent` | Legacy compatibility views, not canonical configuration: `trigger_tokens` mirrors configured `soft_tokens`, and `threshold_percent` is configured `soft_percent` or `80`. Read `soft_tokens`/`soft_percent` and `effective` instead. |

`cake debug compaction [--session <UUID>] --json` adds the planner and
compatibility view (its report also runs independently of `enabled`):

- `.data.configuration.configured` uses `retained_tokens` (for
  `keep_recent_tokens`) plus `strategy`, thresholds, `summary_tokens`,
  `summary_timeout_secs`, and `summarizer_*`.
- `.data.configuration.effective` adds `context_window`,
  `preferred_target_tokens`, and `best_effort_timeout_secs` (90s by default).
- `.data.configuration.strategy` reports `configured`, `static_resolution`,
  `strategy_fallback`, `separate_summarizer_configured`, and
  `compatibility_rules`. These are static configuration expectations; runtime
  records report the concrete effective `strategy` and `strategy_fallback`.
- `.data.configuration.defaults`, `.limits`, and `.legacy_aliases` report the
  compiled defaults, operational limits, and alias precedence.
- `.data.scheduling` reports `points[]` (each with `cause`, `trigger`, `when`,
  `condition`, `threshold_tokens`, `recovery_target_tokens`, `budget`, `strategy`,
  `failure_decision`, `retry_suppression`, `client_continuation`, and
  `cancellation`), `recovery_headroom`, `retry_suppression`, `no_fit_and_no_op`,
  and `automatic_continuation_vs_safe_stop`.
- With `--session`, `.data.session` reads one stored session without locking,
  repairing, or mutating it, correlates compaction lifecycle records, and never
  includes prompt, summary, or payload text. Its fields are:
  - `hydration`: `{attempted, hydrated, error}` for payload blobs.
  - `operations[]`: one entry per `checkpoint_id`, with `task_id`, `trigger`,
    optional `cause`, effective `strategy`, `strategy_fallback`, synthesized
    `status` (`committed`, `failed`, `no_op`, `no_fit`, `checkpoint_only`,
    `checkpoint_without_end`, `started_without_end`), `recorded_status`,
    `incomplete`, `start_present`/`checkpoint_present`/`end_present`,
    timestamps, `estimated_before_tokens`, `estimated_after_tokens`,
    `estimated_reduction_tokens`, `basis`, `context_window`, `retired_count`,
    `retained_count`, `summary_target_tokens`, `estimated_summary_tokens`,
    `summary_instruction_version`, `elapsed_ms`, derived `wall_elapsed_ms`,
    `summary_time_ms`, `failure_class`, bounded `reason`, `summary_usage`, and
    `observed_compaction_usage_attempts`. `wall_elapsed_ms` comes from
    start/end timestamps; `estimated_reduction_tokens` may be derived when a
    record omits it. Estimates are not provider input measurements.
  - `observed`: `main_usage_after_latest_checkpoint` (latest complete
    main-agent `turn_usage` after the latest checkpoint, or `null`) and
    `compaction_usage_attempts[]` from summary-purpose `turn_usage` records
    (`checkpoint_id`, `summary_step`, `turn`, `attempt`, `terminal_class`,
    timestamp, model/response model, `usage_presence`, `usage`), plus
    `compaction_usage_attempt_count` and a note that attempt timing lives in
    the telemetry sidecar.
  - `retry_state`: persisted `pending_optional_retry`, last non-committed
    optional/mid-task `before` estimates, effective soft/mid-task lines,
    suppression thresholds, and rule text. Records without `cause` use the
    task-end position heuristic.
  - `projection`: simulated current projection with `status` (`ok` or
    `unavailable`), `error`, `checkpoint_applied`, `estimated_tokens`,
    `estimate_basis` (`content_class`), `projected_item_count`,
    `prompt_prefix_record_count`, protected/retirable exchange and record
    counts, `image_policy`, `decisions[]`, and `unavailable_live_state`.
    Decision entries carry `cause`, `trigger`, `threshold_tokens`, `recovery`,
    `applicable`/`applicability_note`, `trigger_reached`, `status` (`prepared`,
    `no_op`, `no_fit`, `error`), `reason`, before/after/reduction estimates,
    `basis`, retired/retained record counts, and `summary_target_tokens`.
    `applicable: false` commonly means no context window is configured. This
    is a planning estimate, not an observation: live prompt prefix,
    tool-schema tokens, cached tool-output projections, invocation-time pins,
    image state, and the pending request shape are unavailable from a stored
    session (listed in `unavailable_live_state`).
  - `unavailable_live_state`: repeats those live-state limits.

Diagnostics are independent of `enabled`, so a disabled policy is still
validated and explained. Policy, window, hydration, projection, and
incomplete-operation findings are warnings and exit `0`; invalid or missing
session identity exits `3`; corrupt or unreadable sessions exit `1`. Warning
check ids are `compaction.policy_invalid`, `compaction.window_unavailable`,
`compaction.session_hydration_failed`, `compaction.projection_unavailable`,
and `compaction.incomplete_operation`.

```bash
cake debug compaction --session 550e8400-e29b-41d4-a716-446655440000 --json |
jq '.data.session | {
  operations: [.operations[] | {
    checkpoint_id, task_id, trigger, cause, strategy, strategy_fallback,
    status, estimated_before_tokens, estimated_after_tokens,
    estimated_reduction_tokens, elapsed_ms, wall_elapsed_ms, summary_time_ms,
    failure_class
  }],
  retry_state,
  projection: (.projection | {
    status, estimate_basis,
    decisions: [.decisions[] | {cause, status, trigger_reached, applicable}],
    unavailable_live_state
  })
}'
```

### Lifecycle and telemetry metadata

Compaction lifecycle records carry additive optional metadata; fields absent on
older records or external checkpoints are unknown, not zero:

- `compaction_start`: `trigger`, `context_window`, `estimated_before_tokens`,
  `estimated_after_tokens`, `estimated_reduction_tokens`, `cause`,
  `strategy`, `strategy_fallback`, `summary_target_tokens`, and
  `summary_instruction_version`.
- `compaction`: `trigger`, `cause`, `strategy`, `strategy_fallback`,
  `summary_target_tokens`, `estimated_summary_tokens`, `model`,
  `estimated_input`, `summary_usage`, `summary_time_ms`, and
  `summary_instruction_version`.
- `compaction_end`: `trigger`, `status`, `cause`, `strategy`,
  `strategy_fallback`, `estimated_before_tokens`, `estimated_after_tokens`,
  `estimated_reduction_tokens`, `basis`, `retired_count`, `retained_count`,
  `summary_target_tokens`, `estimated_summary_tokens`, `elapsed_ms`, bounded
  `reason`, and `failure_class`.

`cause` is one of `task_end`, `pre_request_retry`, `mid_task`, `safety`, or
`overflow`; manual checkpoints written by `cake sessions checkpoint` have no
cause. `strategy` records the concrete effective path (`continuation` or
`transcript`), never `auto`. `strategy_fallback: true` records a fallback to
transcript; with a recorded strategy, absent/false means no fallback, while an
older record without `strategy` has unknown strategy and fallback.

Provider measurements live in summary-purpose `turn_usage` and `api_attempt`
records, which carry `purpose: "compaction"`, `compaction_id`, and
`summary_step`; join on `compaction_id` (one checkpoint can have several
attempts and corrective steps). `api_attempt` timings are `request_ms`
(start to response headers), `parse_ms` (headers to parsed response body; 0
when headers never arrived), `total_ms` (start to terminal attempt record),
and optional `first_token_ms` (start to first observed assistant text delta).
`first_token_ms` is absent for non-streaming requests and streams with no text
delta; absent means unobserved, not zero, while `0` is a valid sub-millisecond
observation. Remaining generation time is `total_ms - first_token_ms`.
Transcript summaries are non-streaming; continuation follows the model's
stream setting.

`SummaryUsage.cached_tokens_reported` and `reasoning_tokens_reported` are
optional booleans: `true` means at least one summary attempt reported the
detail, `false` means none did and the flat counter is a placeholder zero, and
`null`/absent means an older record or one supplied without markers (unknown).
Optional detail counters (`cached_tokens`, `cache_write_tokens`,
`reasoning_tokens`) on `turn_usage` and `api_attempt` are omitted when
unreported; on newer records a present `0` is a measured zero and empty detail
objects are omitted. Records written before that distinction may carry numeric
zero placeholders for omitted details, so a zero in an older aggregate is
unknown unless the original provider shape is known. Missing detail or markers
means unknown, never zero or a proven cache miss.

## Current defaults vs planned behavior

- **Current builds:** `enabled = false` by default. No automatic checkpoint is
  created unless you set `enabled = true` (including in a profile). Thresholds
  still resolve and validate, and existing checkpoints still restore and are
  used.
- **Planned shipping behavior:** adaptive creation is enabled by default for
  supported persisted sessions while honoring explicit `enabled = false`.
  Checkpoint restoration stays unchanged. The default change is coordinated
  with client releases and the retirement of the external wrapper.
- Do not assume either default: read `.data.settings.compaction.enabled` from
  `cake debug config --json`. An explicit `enabled = false` opts out on either
  build. Enabling requires the conversation model to declare a nonzero
  `context_window`; otherwise a run fails before it starts, while
  `cake debug compaction --json` warns `compaction.window_unavailable`.

## Checkpoint restoration when disabled

`enabled` controls **creation**, not restoration. An existing checkpoint is
still restored and used when `enabled = false`, including on a backend that
cannot create new checkpoints. Raw history before the checkpoint remains in the
session as an audit trail. Changing `enabled`, `strategy`, or the soft and
mid-task thresholds on a resumed session does not trip the session
context-identity check; compaction budgets, summary timeout, and summarizer
selection are request-shaping settings and keep their existing drift rules.

## Switching from cake-compact and rollback

`cake-compact` is the external between-turn wrapper: it summarizes between
invocations and appends a checkpoint through `cake sessions checkpoint`. Native
`[compaction]` runs automatically in persisted CLI and serve sessions,
including mid-task. The wrapper stays available until the planned retirement;
while it is available, it is the rollback path.

- **One compactor per session.** Never enable native compaction in a session
  that `cake-compact` also compacts. Running both can spend extra summary calls
  and append competing checkpoints.
- **Switch to native compaction.** Set `[compaction] enabled = true` with the
  thresholds and budgets you want (see the 80k/160k example in
  [`../SKILL.md`](../SKILL.md#compaction)), stop invoking `cake-compact run` for
  that workflow, and resume the session. Checkpoints created by the wrapper are
  normal active checkpoints and remain restored. Verify the effective policy
  with `cake debug config --json` and scheduler details with
  `cake debug compaction --json`.
- **Roll back to the wrapper.** Set `enabled = false` (or remove the key at the
  overriding source) and run `cake-compact` again. Disabling creates no new
  checkpoints and does not delete or bypass existing checkpoints; the session
  continues from the latest active checkpoint. Session IDs stay stable, so
  wrapper state files remain valid.
- **Inspect before and after.** `cake debug compaction --session <UUID> --json`
  reports stored compaction operations and projection decisions without calling
  a model or writing to the session.

## Build fallbacks and version notes

- Adaptive `[compaction]` scheduling (`strategy`, `soft_*`, `mid_task_*`,
  `hard_*` aliases, and `effective` lines) and `cake debug compaction` are
  absent from the `cake 0.2.0` release and older builds. A local build may
  report an older version string while containing newer commands or fields, so
  gate on command/field presence rather than version text alone. A build whose
  `data.settings.compaction` has no `strategy`/`effective` predates adaptive
  scheduling; inspect settings with `cake debug config --json` where present,
  `cake doctor`, or manual settings reads, and upgrade Cake for the behavior in
  this reference.
- Probe the command list (`cake debug --help`) for `compaction` instead of
  relying on the version number. Builds with `cake debug compaction` can still
  emit older records: `cause`, effective `strategy`, `strategy_fallback`,
  `summary_target_tokens`, `estimated_reduction_tokens`, `elapsed_ms`, and
  `first_token_ms` are additive metadata and are `null`/absent on records
  written before them. Treat absence as unknown; never infer a cause, effective
  strategy, cache miss, or zero timing from it. Raw metadata queries in
  `analyzing-cake-sessions`'s `reference/jq-recipes.md` and `debugging-cake`
  remain the fallback when `cake debug compaction` is unavailable or for audit
  history.
- Summary usage detail markers (`cached_tokens_reported`,
  `reasoning_tokens_reported`) and optional detail counters distinguish an
  unreported provider detail from a measured zero on newer records. On older
  records without those markers or fields, a stored zero may be a placeholder;
  do not compute a cache-hit rate as zero from it.
- Older builds accept the legacy keys `enabled`, `threshold_percent`,
  `trigger_tokens`, `keep_recent_tokens`, `summary_tokens`,
  `summary_timeout_secs`, `model`, `profile`, and `reasoning_effort`, and
  predate the three-line soft/mid-task/safety policy and strategy selection.
- For a failed run or context-pressure stop, follow `debugging-cake`; for
  session lifecycle, projection, or usage analysis, follow
  `analyzing-cake-sessions`.
- If a shipped build disagrees with a field or behavior here, report it at
  https://github.com/travisennis/cake/issues.
