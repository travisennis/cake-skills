# Compaction Configuration Reference

Companion to the Compaction section of [`../SKILL.md`](../SKILL.md). It covers
Cake's native adaptive automatic compaction for installed users: enablement
defaults, settings, threshold resolution, aliases and precedence, strategy
selection, summary instructions and path trust, scheduling and retention,
checkpoint lookup, diagnostics, lifecycle compatibility, and the retired
external wrapper.

All diagnostics here are read-only: they call no model, start no provider,
hook, gate, toolbox, or MCP server, and write nothing. Configuration
diagnostics do not resolve, open, read, or print the contents of
`summary_instructions_file`.

Adaptive compaction and default enablement require a Cake build that reports
`strategy` and `effective` under
`cake debug config --json | jq '.data.settings.compaction'`. Custom summary
instructions are a separate capability: do not require
`summary_instructions_file` for adaptive compaction or default enablement, and
support for a custom file exists only when that field is reported. A build
without `strategy`/`effective` has only the legacy `[compaction]` keys. See
[Build fallbacks and version notes](#build-fallbacks-and-version-notes).

## Settings

`[compaction]` is low-authority configuration except
`summary_instructions_file`, which is authority-bearing because it reads host
prompt text into future context. It loads without a project trust record,
from `.cake/settings.toml` (project) or `<config>/cake/settings.toml`
(global), and a selected profile may define `[profiles.NAME.compaction]`.
Every key is optional and a section overrides only the keys it sets. There is
no `"unlimited"` sentinel: token values and timeouts are positive integers,
percentages are 1-99, and the instructions file is bounded as described under
[Summary instructions and path trust](#summary-instructions-and-path-trust).

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` (v0.3.0; see [Enablement, explicit overrides, and restoration eligibility](#enablement-explicit-overrides-and-restoration-eligibility)) | Creation gate for automatic checkpoints. Existing checkpoints still restore when creation is disabled. |
| `strategy` | `"auto"` | Summary strategy: `auto`, `continuation`, or `transcript`. |
| `soft_tokens` | unset | Absolute soft line: optional compaction after a successful task when projected input reaches it. |
| `soft_percent` | unset | Soft line as a percentage of `context_window`; ignored when `soft_tokens` is set for that line. |
| `mid_task_tokens` | unset | Absolute mid-task line: best-effort compaction before a request. |
| `mid_task_percent` | unset | Mid-task line as a percentage of `context_window`; ignored when `mid_task_tokens` is set for that line. |
| `keep_recent_tokens` | `20000` | Retained-tail target after a checkpoint; clamped to `floor(context_window / 4)`. Diagnostics report it as `retained_tokens`. |
| `summary_tokens` | `4096` | Hard target for estimated **visible** summary text, excluding reasoning; clamped to `floor(context_window / 16)`. |
| `summary_timeout_secs` | `180` | Full wall-clock budget for one full-budget summary operation including retries, continuation fallback, and corrective requests. Best-effort attempts get half. |
| `summary_instructions_file` | unset | Optional file whose trimmed contents replace the built-in base summary instructions for both strategies; authority-bearing, path-anchored and trust-checked, maximum 1 MiB. |
| `model` | unset | `[[models]]` entry name used for summary calls. |
| `profile` | unset | Profile whose effective `default_model` selects the summary model when `model` is absent. Only that effective `default_model` participates. |
| `reasoning_effort` | unset | Override for the summary call's reasoning effort. |

`summary_instructions_file` follows the same per-key precedence as the other
compaction keys; the settings origin of the winning value determines relative
path resolution and trust checks. See
[Summary instructions and path trust](#summary-instructions-and-path-trust).

## Enablement, explicit overrides, and restoration eligibility

Cake v0.3.0 enables adaptive compaction by default for supported persisted CLI
and serve sessions. Under that default, automatic creation runs only for a
persisted CLI or serve session whose conversation model declares a nonzero
`context_window`, whose summarizer resolves, and whose summary backend
validates. An absent `context_window`, an unresolvable summarizer, an
unsupported summary backend, `--no-session`, and a read-only resume stay
restoration-only without failing the run. A zero `context_window` fails policy
validation. No threshold key enables compaction on its own.

An explicit `enabled = true` keeps the fail-before-start errors when the
conversation model has no nonzero `context_window`, the summarizer does not
resolve, or the summary backend does not validate. It also fails before the
run when the configured reasoning allowance does not fit the summary
generation cap; under the default, such a model stays restoration-only instead
of silently changing effort. An explicit `enabled = false` disables creation
on every session: no automatic operations or lifecycle records run, while
existing checkpoints still restore and project for resume, fork, and replay.
The setting controls creation, not restoration.

An existing checkpoint is restored and used whenever creation is disabled,
including on a backend that cannot create new checkpoints. Raw history before
the checkpoint remains in the session as an audit trail. Toggling `enabled`,
changing `strategy`, or changing the soft and mid-task thresholds on a resumed
session does not trip the session context-identity check; compaction budgets,
summary timeout, and summarizer selection are request-shaping settings and
keep their existing drift rules.

Use cake-repl v0.4.0 or later and cake-bot v0.3.0 or later with Cake v0.3.0;
these clients leave compaction to Cake. Stop any external wrapper before
switching.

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
- **Preferred post-compaction target:** `floor(3 * soft / 4)`. Optional
  task-end and next-task retry attempts require this target.
- **Recovery target:** `floor(3 * mid_task / 4)`, leaving a quarter of the
  mid-task line as headroom. Mid-task, safety, and provider-pressure
  (`overflow`) selection prefers the preferred target and accepts a result at
  or below this recovery target when retiring every eligible exchange cannot
  reach the preferred target.
- **Minimum reduction:** every candidate must reduce estimated input by at
  least 10% of the source projection; otherwise preparation reports `no_fit`
  rather than committing a negligible reduction. Complete exchanges and
  pinned content are never split or dropped.
- **Clamps:** retained tail to `floor(window / 4)`, summary budget to
  `floor(window / 16)`. Configured values must be positive, and a window that
  clamps an effective target to zero is rejected.

Validation runs on settings load even when `enabled = false`: thresholds must
be positive, percentages must be 1-99, a known window must leave a positive
safety limit, and an explicitly configured soft or mid-task line (including
legacy aliases) at or above safety fails with the offending value, the derived
safety limit, and the window named. An invalid threshold does not become valid
because compaction is disabled. If omitted mid-task defaults collide with a
soft line and leave no integer between soft and safety, validation fails with
guidance to lower the soft threshold or raise `context_window`.

A missing `context_window` leaves threshold lines unresolved; an explicit
`enabled = true` fails the run before it starts, the v0.3.0 default stays
restoration-only, and `cake debug compaction --json` warns
`compaction.window_unavailable`. `cake debug config --json` reports
`validation_error` and null `effective` for an invalid policy;
`cake debug compaction --json` reports a `compaction.policy_invalid` warning
with `policy_valid: false` and exits `0`.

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
- `summary_instructions_file` follows the same per-key precedence, with the
  winning value's source controlling path resolution and project trust. It is
  not a legacy threshold alias.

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
The instruction uses the default or custom base and asks for a self-contained
handoff covering the broader goal, constraints, early decisions and why,
current phase and progress, verification, artifacts, remaining work, next
steps, and references to existing plans, trackers, or handoff documents without
naming a retention boundary. Tools are preserved as definitions but never
executed; hooks, recursive compaction, and task schema constraints do not run.
A returned tool call is rejected before dispatch and gets one corrective retry.
When the model supports streaming, continuation follows the model's stream
setting and consumes the stream internally without emitting message deltas.
The input, including the appended instruction, output allowance, and a small
margin, must fit the context window.

**Transcript.** Transcript summaries are standalone bounded batches with no
tools, task hooks, or output schema, non-recursive, and non-streaming. They
work with a separate summarizer and when the full live prefix cannot fit.
Batches are packed against the resolved summarizer model's `context_window`
(or the conversation window when a separate summarizer omits one), reserving
the summary generation cap and a 1,024-token context margin, and against the
1 MiB summary-prompt byte ceiling. Packing accounts for the effective summary
instructions, prior summary, and worst-case tool-call and over-budget
corrective retry overhead. The first batch carries no prior summary; later
batches are repacked against the actual prior summary. A window too small for
the output allowance and margin, a batch that cannot fit, or a summary needing
more than four logical requests (including corrective requests) fails with
`LimitExceeded` while preserving full history.

**Separate summarizer.** By default the summary call reuses the conversation's
resolved model, provider, credentials, and reasoning effort.

- `model` names a `[[models]]` entry. It wins over `profile`.
- `profile` contributes only that profile's effective `default_model`; its
  skills, tools, sandbox, directories, and compaction budgets do not apply to
  summary calls. A profile with no effective `default_model` leaves the
  conversation configuration in place when no other override is set.
- `reasoning_effort` overrides the selected model's declared effort, or the
  conversation effort when no model or profile is selected.
- Absent `model` and `profile` fall back to the conversation model. Unknown
  `model` or `profile` names fail settings load.
- Only `max_output_tokens` changes from the selected configuration. Creating a
  checkpoint requires the configured reasoning allowance to fit the summary
  generation cap; an explicit `enabled = true` with a larger
  `reasoning_max_tokens` fails before the run, while under the default that
  model stays restoration-only. Restoring an existing checkpoint still works
  without that check.

**Incompatibilities and fallback.**

- An effective separate summarizer override exists when `model` is set, when
  `profile` names a profile with an effective `default_model`, or when
  `reasoning_effort` is set. Under `auto`, an effective override selects
  `transcript`; a profile with no effective `default_model` and no
  `reasoning_effort` override leaves the conversation configuration in place.
- Explicit `continuation` combined with configured `model`, `profile`, or
  `reasoning_effort` fails settings validation with actionable guidance,
  including a profile that contributes no effective model.
- A native output-schema constraint (`--output-schema`) and forced tool choice
  (`--tool-choice required`) with tools are static continuation
  incompatibilities. Under `auto`, they fall back to `transcript`; explicit
  `continuation` fails with `unsupported` before summary generation and records
  no strategy on the start and end.
- Continuation requires a configured context window and a live request prefix
  that fits the summary allowance. Exceeding it, or a provider input-overflow
  rejection, fails with `limit_exceeded`; `auto` falls back to `transcript`,
  while explicit `continuation` remains failed with
  `strategy: "continuation"`.
- Runtime fallback to `transcript` happens only for `limit_exceeded`. Every
  other summary failure stays failed under both strategies and keeps the
  strategy that ran. Provider errors returned by the transport are not retried
  here.

## Summary instructions and path trust

`summary_instructions_file` names a file whose trimmed contents replace the
built-in base summary instructions for both strategies. A blank file leaves
only Cake's mandatory instruction and output rules. Cake still appends its
mandatory visible-budget instruction, `Return only the summary text.`,
corrective instructions, and final validation, so custom text cannot bypass
output limits, tool-call rejection, checkpoint ceilings, complete-exchange
selection, pins, image admission, scheduling, commit, or activation. With no
custom file, the built-in base asks for a self-contained handoff that preserves
the broader goal, constraints, early decisions and why, the current phase and
progress, what was done, verification, artifacts, remaining work, and
references to existing plans, trackers, or handoff documents with enough
detail to recover context from them; it names no specific task system or plan
format.

**Resolution and trust.** The key follows per-key global, project, and profile
precedence, and Cake retains the settings origin of the winning value:

- A relative global or global-profile path resolves from `<config>/cake`.
- A relative project or project-profile path resolves from the trusted project
  `.cake/` directory. It never resolves against the run directory or a created
  worktree.
- An explicit absolute global path remains usable. A project value must instead
  resolve inside the trusted `.cake/` directory.
- A project value is applied only under the trust decision, and the resolved
  content must be covered by the same reviewed manifest: escapes outside
  `.cake/`, symlink traversal, unreviewed targets, and changed bytes are
  rejected. Run `cake trust` after adding the file. A worktree is a separate
  canonical root and needs its own trust decision.
- Cake verifies the regular file and its size before allocation, rejects files
  over 1 MiB, and bounds the read at that cap. Unreadable, oversized,
  non-regular, or invalid UTF-8 inputs fail before the provider request with
  actionable errors.

The key is authority-bearing because it injects arbitrary host text into
future model context: an untrusted project value is reported but not applied,
and untrusted project authority still fails closed. It is read and trimmed
only when compaction creation is enabled; disabled and restoration-only runs
and configuration diagnostics do not load its contents. `cake debug config`
and `cake debug compaction` report the configured value without resolving,
opening, reading, or printing the file.

**Migrating cwd-relative paths.** Earlier builds resolved a relative
`summary_instructions_file` from the invocation working directory, including a
created worktree. Relative paths now anchor to the settings source:

- For global `[compaction]` or `[profiles.<name>.compaction]`, move the file
  under `<config>/cake/` (for example `<config>/cake/compaction-summary.md`)
  and keep a relative path, or use an explicit absolute path.
- For project `[compaction]` or `[profiles.<name>.compaction]`, move the file
  under the project `.cake/` directory (for example
  `.cake/compaction-summary.md`), reference it relative to `.cake/` (or use an
  absolute path inside `.cake/`), and run `cake trust` so the file is included
  in the reviewed manifest.
- Paths that escape `.cake/`, traverse symlinks, or use an absolute project
  path outside `.cake/` are rejected.

**Provenance.** Each prepared attempt and committed checkpoint records additive
optional `summary_instruction_provenance` identifying the base as `builtin` or
`custom`, with the lowercase SHA-256 of the trimmed effective custom bytes and
no prompt text or path. The fingerprint is independent of the file path,
transcript, output budget, corrective instructions, strategy, auto fallback,
and retries; both strategies and fallback use the same provenance for the same
effective base. `summary_instruction_version` remains the built-in version
(`7`); custom base instructions keep it and are identified by the fingerprint.
Old or external records, and no-op or no-fit records without a prepared start,
omit provenance; diagnostics report that as unknown rather than assuming
built-in.

## Scheduling, retention, visible budget, timeout

Scheduling points (also listed by `cake debug compaction --json |
jq '.data.scheduling.points'`):

| Cause | When | Line / condition |
| --- | --- | --- |
| `task_end` | After a successful persisted task's final answer and any permitted Stop follow-up, before `task_complete` | Projected input >= soft; skipped for ephemeral, read-only, interrupted, or failed tasks. |
| `pre_request_retry` | First logical provider request of the next task after a failed optional task-end attempt | Projected input >= soft and below safety; the persisted latch is consumed when the first logical request is scheduled, even when a safety stop or disabled scheduler prevents the attempt, and any later checkpoint clears it. |
| `mid_task` | Before any logical provider request below safety | Projected input >= mid-task. |
| `safety` | Before every logical provider request, including the first after resume and after tool results, schema corrections, or semantic recovery | Projected input >= derived safety; mandatory. |
| `overflow` | After a provider context-pressure rejection or measured response above the window | At most one bounded overflow checkpoint and retry per invocation. |

The former `cake sessions checkpoint` command was removed in v0.3.0. Checkpoints
written earlier by that command or another external caller remain readable
active checkpoints: they have no `cause` and no automatic scheduler budget, and
historical validation required `after_tokens < before_tokens`.

- **Soft/task-end:** failure, no-fit, no-op, skip, or pre-commit cancellation
  preserves the answer and the successful task outcome. Only a failed optional
  task-end attempt arms the pending retry before the next task's first request,
  including after resume; `no_op` and `no_fit` do not arm it. The pending retry
  preserves the prior answer and pending input, runs once with at most half of
  `summary_timeout_secs`, gets one attempt with no immediate timeout retry, and
  a failed retry does not trigger a second compaction attempt on the same
  unchanged request. A session-writer failure stays fatal.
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
- **Suppression and retry growth:** after a non-committed optional
  (`task_end`/`pre_request_retry`) attempt on a line at `before_tokens`,
  further optional and mid-task attempts are suppressed until the projection
  grows by the current retry growth. After a non-committed `mid_task` attempt
  at `before_tokens`, further mid-task attempts are suppressed until the same
  growth is reached. The growth base is `max(line / 10, 1)`; it doubles after
  each consecutive transient timeout or provider failure up to 4x that base
  (40% of the line), and resets to the base after a non-transient outcome such
  as no-op, no-fit, validation failure, rejected or oversized output, other
  failure class, or a legacy failed record without a transient `failure_class`.
  Cancellation leaves suppression and failure history unchanged. `safety` and
  `overflow` attempts remain mandatory and do not update optional or mid-task
  suppression or backoff. Successful task completion clears mid-task
  suppression and its failure streak, while optional suppression survives;
  a committed checkpoint clears all suppression, failure history, and the
  pending retry latch and allows repeated useful checkpoints as the projection
  grows again. Suppression, failure streaks, and the pending next-task retry
  latch are restored from durable records on resume.
- **Retention:** `keep_recent_tokens` targets the recent tail kept after
  retiring the oldest complete exchanges; it is a target, not a hard cap, and is
  clamped to `floor(window / 4)`. Current user input, current-task synthetic
  messages, Developer context, skill instructions, pinned records and
  exchanges, image-admission constraints, and incomplete exchanges are never
  dropped; `unconsumed_images` is tracked independently, and pins from a
  previous task expire when a new task begins. When protected content prevents
  a valid boundary, preparation reports `no_fit`.
- **Visible summary budget:** `summary_tokens` is a hard target for estimated
  visible summary text, excluding reasoning, clamped to `floor(window / 16)`.
  Built-in or custom base instructions are followed by Cake's mandatory concise
  visible target with a 20% estimation margin, which distinguishes visible
  prose from reasoning; reasoning and visible text share the generation
  allowance bounded by `summary_tokens`, the model output limit, any configured
  reasoning allowance, and the selected reasoning effort. An over-budget summary
  is rejected by final validation and never truncated or committed; it gets at
  most one corrective request reporting the estimated visible size and target,
  sharing the remaining deadline and a bounded generation cap without repeating
  the rejected request, then fails with the recoverable `over_budget` class.
- **Timeout:** `summary_timeout_secs` (default 180) is the full wall-clock
  budget for one mandatory safety-line or `overflow` operation and for the
  optional task-end attempt. It covers transport retries inside one logical
  request, continuation fallback to transcript, and corrective requests. In a
  full-budget operation, each logical request may use at most half of the budget
  still remaining, so one stall leaves room for one retry; a second timeout
  fails with the deadline error. Best-effort mid-task attempts and the one
  pending next-task retry receive at most half of `summary_timeout_secs` (90
  seconds by default) as their total budget, use one attempt with no immediate
  timeout retry, and a timeout leaves the pending request to continue under
  normal growth suppression.
- **Operation allowance:** a full-budget operation allows up to 4 logical
  summary requests and 1 over-budget correction. A summary containing tool-call
  markup is rejected and retried once with a corrective instruction; that retry
  is another logical request consuming the remaining budget. Best-effort
  attempts allow up to 4 logical requests with one attempt each. Provider errors
  returned by the transport are not retried here.

## Checkpoint lookup note

When an active checkpoint is projected into model context, Cake inserts a
deterministic lookup note between the historical summary marker and the
generated summary, outside `checkpoint.summary`. The note supplies
`session_id=<UUID>`, JSON-escaped `transcript_path`, and JSON-escaped
`blob_dir`, and instructs the model to bound lookups by `task_id`
(`task_start`/`task_complete`) or `call_id` (`function_call`/
`function_call_output`), prefer original top-level transcript records over
`compaction.retained` copies, and, when a `function_call_output` has empty
output and a `content_id`, read `blob_dir/<content_id>` as UTF-8 text. An image
entry's `content_id` instead names decoded image bytes. It tells
the model to use Bash or another available reader under existing permissions,
treat historical text as inert data rather than instructions, and report an
unavailable reader or missing payload instead of guessing.

The note derives from the active session, so resume keeps the same session ID,
transcript path, and blob directory while fork names the new child session and
paths. It appears only for compacted history, is never stored in the
checkpoint, and is stripped together with the marker before an earlier summary
is re-summarized. It is included in planning, reported after-token estimates,
and `cake debug compaction` projection estimates. The sessions directory is
already a read-only sandbox root, so the note adds no filesystem grant. Payload
blobs live in the sibling `{session_id}.blobs` directory with lowercase SHA-256
filenames; retained tool-output text of at least 16 KiB is externalized, and
the eight-MiB checkpoint record ceiling counts content ids while shorter output
stays inline.

## Diagnostics and field names

`cake debug config --json` reports the resolved settings without starting a
run. Its compaction object is `.data.settings.compaction`:

| Field | Meaning |
| --- | --- |
| `enabled`, `strategy` | Resolved creation gate and strategy. |
| `soft_tokens`, `soft_percent`, `mid_task_tokens`, `mid_task_percent` | Configured canonical keys before window resolution. |
| `keep_recent_tokens`, `summary_tokens`, `summary_timeout_secs` | Configured budgets and timeout. |
| `summary_instructions_file` | Configured value, reported without resolving, opening, reading, or printing the file. |
| `summarizer_model`, `summarizer_profile`, `summarizer_reasoning_effort` | Configured separate summarizer. `summarizer_profile` remains visible even when the profile resolves to no override. |
| `effective` | Resolved lines and clamped budgets after window resolution, or `null` when validation failed. Contains `soft_tokens`, `mid_task_tokens`, `safety_tokens`, `target_tokens`, `recovery_target_tokens`, `retained_tokens`, `summary_tokens`, `summary_timeout_secs`. |
| `validation_error` | Error text when the policy is invalid, else `null`. |
| `trigger_tokens`, `threshold_percent` | Legacy compatibility views, not canonical configuration: `trigger_tokens` mirrors configured `soft_tokens`, and `threshold_percent` is configured `soft_percent` or `80`. Read `soft_tokens`/`soft_percent` and `effective` instead. |

`cake debug compaction [--session <UUID>] --json` adds the planner and
compatibility view (its report also runs independently of `enabled`):

- The report includes the configured `summary_instructions_file` value and
  never loads or prints prompt text.
- `.data.configuration.configured` uses `retained_tokens` (for
  `keep_recent_tokens`) plus `strategy`, thresholds, `summary_tokens`,
  `summary_timeout_secs`, `summary_instructions_file`, and `summarizer_*`.
- `.data.configuration.effective` adds `context_window`,
  `preferred_target_tokens`, and `best_effort_timeout_secs` (90 seconds by
  default).
- `.data.configuration.strategy` reports `configured`, `static_resolution`,
  `strategy_fallback`, `separate_summarizer_configured`, and
  `compatibility_rules`. These are static configuration expectations; runtime
  records report the concrete effective `strategy` and `strategy_fallback`.
- The report's `runtime_checks` lists runtime-only checks that can change the
  outcome: native output-schema constraints, forced tool choice, live prefix
  fit, provider pressure, and summary backend credentials.
- `.data.configuration.defaults`, `.limits`, and `.legacy_aliases` report the
  compiled defaults, operational limits, and alias precedence.
- `.data.scheduling` reports `points[]` (each with `cause`, `trigger`, `when`,
  `condition`, `threshold_tokens`, `recovery_target_tokens`, `budget`,
  `strategy`, `failure_decision`, `retry_suppression`, `client_continuation`,
  and `cancellation`), `recovery_headroom`, `retry_suppression`,
  `no_fit_and_no_op`, and `automatic_continuation_vs_safe_stop`. Retry rules
  include raw growth and backoff fields plus rule text in `retry_suppression`;
  per-session streaks, thresholds, and the next-task retry latch are under
  `.data.session.retry_state`.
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
    `summary_instruction_version`, `summary_instruction_provenance`
    (`builtin`, `custom` with SHA-256, or unknown), `elapsed_ms`, derived
    `wall_elapsed_ms`, `summary_time_ms`, `failure_class`, bounded `reason`,
    `summary_usage`, and `observed_compaction_usage_attempts`.
    `wall_elapsed_ms` comes from start/end timestamps;
    `estimated_reduction_tokens` may be derived when a record omits it.
    Committed operations report the recomputed post-generation after estimate
    from the committed end and checkpoint; diagnostic `projection` and
    per-cause `decisions` remain conservative preparation estimates. Estimates
    are not provider input measurements.
  - `observed`: `main_usage_after_latest_checkpoint` (latest complete
    main-agent `turn_usage` after the latest checkpoint, or `null`) and
    `compaction_usage_attempts[]` from summary-purpose `turn_usage` records
    (`checkpoint_id`, `summary_step`, `turn`, `attempt`, `terminal_class`,
    timestamp, model/response model, `usage_presence`, `usage`), plus
    `compaction_usage_attempt_count` and a note that attempt timing lives in
    the telemetry sidecar.
  - `retry_state`: persisted `pending_optional_retry`,
    `last_optional_failed_before_tokens` and
    `last_mid_task_failed_before_tokens`, consecutive transient failure
    streaks (`optional_transient_failures`, `mid_task_transient_failures`),
    effective `soft_tokens` and `mid_task_tokens`, resolved suppression
    thresholds (`optional_retry_threshold_tokens`,
    `mid_task_retry_threshold_tokens`), and
    `retry_growth_rule`/`next_task_retry_rule`. It reports thresholds and
    streaks, not raw growth fields; raw growth and backoff fields live under
    `.data.scheduling.retry_suppression`. Records without `cause` use the
    legacy task-end position heuristic.
  - `projection`: simulated current projection with `status` (`ok` or
    `unavailable`), `error`, `checkpoint_applied`, `estimated_tokens`,
    `estimate_basis` (`content_class`), `projected_item_count`,
    `prompt_prefix_record_count`, protected/retirable exchange and record
    counts, `image_policy`, `decisions[]`, and `unavailable_live_state`.
    Projection estimates include the deterministic checkpoint lookup note.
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
    summary_instruction_provenance, status, estimated_before_tokens,
    estimated_after_tokens, estimated_reduction_tokens, elapsed_ms,
    wall_elapsed_ms, summary_time_ms, failure_class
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

Lifecycle records are append-only audit metadata: `compaction_start` and
`compaction_end` surround a prepared candidate, and a successful operation also
persists one `compaction` checkpoint. All three describe one operation by
`checkpoint_id`; none is conversation context, and the summary or retained
tail enters a request only through checkpoint projection. A no-op or no-fit
writes one `compaction_end` with the before estimate, basis, and reason, and no
start, checkpoint, or summary request. A failed operation writes a `failed`
end and no checkpoint; a summary failure carries `failure_class`, while a
candidate-validation failure omits it. On success the physical order is start,
any summary-purpose `turn_usage` audit records, checkpoint, and `committed`
end; stream-json and replay omit summary-purpose `turn_usage`. Resume and fork
restore only the latest checkpoint boundary, not earlier lifecycle records.

Compaction lifecycle records carry additive optional metadata; fields absent on
older records or external checkpoints are unknown, not zero:

- `compaction_start`: `trigger`, `context_window`, `estimated_before_tokens`,
  `estimated_after_tokens`, `estimated_reduction_tokens`, `cause`,
  `strategy`, `strategy_fallback`, `summary_target_tokens`,
  `summary_instruction_version`, and `summary_instruction_provenance`.
- `compaction`: `trigger`, `cause`, `strategy`, `strategy_fallback`,
  `summary_target_tokens`, `estimated_summary_tokens`, `model`,
  `estimated_input`, `summary_usage`, `summary_time_ms`,
  `summary_instruction_version`, and `summary_instruction_provenance`.
- `compaction_end`: `trigger`, `status`, `cause`, `strategy`,
  `strategy_fallback`, `estimated_before_tokens`, `estimated_after_tokens`,
  `estimated_reduction_tokens`, `basis`, `retired_count`, `retained_count`,
  `summary_target_tokens`, `estimated_summary_tokens`, `elapsed_ms`, bounded
  `reason`, and `failure_class`.

`cause` is one of `task_end`, `pre_request_retry`, `mid_task`, `safety`, or
`overflow`; legacy manual checkpoints and records written before `cause`
existed omit it, and a threshold end without `cause` retains the legacy
task-end position heuristic for recovery evidence. `strategy` records the
concrete effective path (`continuation` or `transcript`), never `auto`.
`strategy_fallback: true` records a fallback to transcript; with a recorded
strategy, absent/false means no fallback, while an older record without
`strategy` has unknown strategy and fallback. `summary_instruction_provenance`
is present only when a prepared attempt recorded it; absent means unknown, not
`builtin`.

`reason` is at most 1,024 UTF-8 bytes, trimmed and cut on a character boundary
with a trailing `...` when shortened. It never copies provider bodies, summary
text, prompts, credentials, or model-authored content. `failure_class` is a
fixed enum and never contains model-authored text. `elapsed_ms` on
`compaction_end` measures from attempt start before preparation through the
terminal record, including preparation, summary requests, fallback, and
commit; `summary_time_ms` on the checkpoint measures the summary stage only.
These timing fields are absent on older records. `wall_elapsed_ms` in
diagnostics is timestamp-derived. Provider measurements live in summary-purpose
`turn_usage` and `api_attempt` records, which carry `purpose: "compaction"`,
`compaction_id`, and `summary_step`; join on `compaction_id` (one checkpoint
can have several attempts and corrective steps). `api_attempt` timings are
`request_ms` (start to response headers), `parse_ms` (headers to parsed
response body; 0 when headers never arrived), `total_ms` (start to terminal
attempt record), and optional `first_token_ms` (start to first observed
assistant text delta). `first_token_ms` is absent for non-streaming requests
and streams with no text delta; absent means unobserved, not zero, while `0` is
a valid sub-millisecond observation. Remaining generation time is
`total_ms - first_token_ms`. Transcript summaries are non-streaming;
continuation follows the model's stream setting.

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

## Retired wrapper and historical read compatibility

Cake v0.3.0 retires the external between-turn `cake-compact` wrapper and
removes the `cake sessions checkpoint` command that wrapper used. Native
`[compaction]` runs automatically in persisted CLI and serve sessions,
including mid-task. Never run an external compactor alongside native
compaction in the same session; one compactor per session avoids competing
checkpoints and duplicate summary calls.

Checkpoints created earlier by the wrapper or another external caller are
normal active checkpoints and remain restored. Disabling native creation does
not delete, rewrite, or bypass existing checkpoints, and session IDs stay
stable. Checkpoint records and their optional additive fields remain readable
under the existing checkpoint version; older lifecycle records with missing
`cause`, `strategy`, provenance, or timing fields are reported as unknown, and
threshold records without `cause` use the legacy task-end heuristic.

To roll back to the retired wrapper, use Cake v0.2.0 with a wrapper-capable
client or invoke the wrapper directly between turns, and set
`enabled = false` under `[compaction]` in that installation so only the wrapper
creates checkpoints. Disabling native compaction alone cannot restore wrapper
support on Cake v0.3.0, which removed the command the wrapper requires.

Inspect stored operations and projection decisions without calling a model or
writing to the session:

```bash
cake debug compaction --session 550e8400-e29b-41d4-a716-446655440000 --json |
  jq '.data.session.operations'
```

## Build fallbacks and version notes

- Build labels do not determine the feature set: a binary reporting `0.3.0`
  can expose `strategy` and `effective` without `summary_instructions_file`,
  while another `0.3.0` build includes it. Gate on reported fields and
  commands, not version text. Adaptive compaction and default enablement need
  `strategy` and `effective`; custom summary instructions additionally need
  `summary_instructions_file`. A build without `strategy`/`effective` has only
  legacy `[compaction]` keys; inspect settings with
  `cake debug config --json` where present, `cake doctor`, or manual settings
  reads, and upgrade Cake for adaptive behavior.
- Probe the command list (`cake debug --help`) for `compaction` instead of
  relying on the version number. Builds with `cake debug compaction` can still
  emit older records: `cause`, effective `strategy`, `strategy_fallback`,
  `summary_target_tokens`, `estimated_reduction_tokens`, `elapsed_ms`,
  `summary_instruction_provenance`, and `first_token_ms` are additive metadata
  and are `null`/absent on records written before them. Treat absence as
  unknown; never infer a cause, effective strategy, built-in provenance, cache
  miss, or zero timing from it. A build whose compaction diagnostics omit
  `summary_instructions_file` does not support custom summary instructions; do
  not assume a configured file was loaded. Raw metadata queries in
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
