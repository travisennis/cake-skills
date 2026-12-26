---
name: debugging-cake
description: 'Triage a recent cake CLI failure fast: `None`/empty/truncated output, a bare "Tool error:", a crash, hang, or mid-stream interrupt, or the user says their last run broke. Names what broke; not a full session review. Use `debugging-cake-sandbox` for sandbox denials, `analyzing-cake-sessions` for review.'
---

# Debugging Failed Cake Runs

Fast, reactive triage of the user's most recent failed run. Cake reads two
contracts when it reports a result: exit codes and the persisted-session layout.
This skill restates only what triage needs.

Start with Step 0 to separate a broken run from a configuration mismatch. When
the run itself broke, use `cake debug session` if the build supports it: it
inspects the transcript, telemetry sidecar, and related log paths read-only and
reports state, liveness, tasks, invocations, retries, and slow operations. Use
the raw-record fallback only for older builds or for evidence the report
deliberately omits.

## Step 0: Rule out current configuration

A failed-looking run is not always a broken session. If the symptom is a
settings error, a missing tool or skill, a permission denial, or a run that used
the wrong model or trust state, inspect the resolved configuration first. Keep
`cake debug session` primary when the run itself broke: a crash, hang, truncated
or empty result, mid-stream interrupt, or a bare `Tool error:` from the selected
session.

- Settings load failure (exit `3`), unknown key, or invalid profile or model ->
  `cake doctor`.
- A built-in, toolbox, or MCP tool is missing, filtered, or unknown ->
  `cake debug tools`.
- A skill did not fire, was omitted, or the catalog is over budget ->
  `cake debug skills`.
- A permission or sandbox denial (`Operation not permitted`, os error 1) ->
  `debugging-cake-sandbox`; start with `cake debug grants`.
- Wrong model, credential presence, project trust, or resolved limits ->
  `cake debug config`; route configuration changes to `configuring-cake`.

`cake debug grants` is authoritative for the effective filesystem grant value and
every source behind it. `cake doctor` reports the merged configured grants, and
`cake debug config` carries a grant summary plus the broader resolved
configuration. The full command-to-question map is in `configuring-cake`.

Newer builds add `doctor`, `debug config`, `debug grants`, and `debug tools`;
older builds may lack them or print a smaller `debug skills` report.
`debug compaction`, adaptive compaction fields (`strategy`, `effective`), and
lifecycle metadata (`cause`, effective `strategy`, `strategy_fallback`,
estimates, `elapsed_ms`, `api_attempt.first_token_ms`,
`summary_instruction_provenance`) are newer still. Older records omit those
fields; treat absent fields as unknown, not zero or a guessed value. A missing
`strategy` can also be a current record whose strategy resolution failed before
summary generation.

Probe the command list, not `--help` on the command itself: an unknown top-level
token is parsed as a prompt, so `cake doctor --help` can print top-level help and
exit `0` on a build without `doctor`.

```bash
has_top() { cake --help 2>/dev/null | grep -Eq "^[[:space:]]+$1([[:space:]]|$)"; }
has_debug() { cake debug --help 2>/dev/null | grep -Eq "^[[:space:]]+$1([[:space:]]|$)"; }

has_top doctor && cake doctor
has_debug config && cake debug config
has_debug grants && cake debug grants
has_debug tools && cake debug tools
has_debug skills && cake debug skills
has_debug compaction && cake debug compaction
```

If a probe fails, fall back to `cake debug models` where available (settings
parse and unknown keys), `cake --help` (flags), and manual settings and sandbox
inspection. The manual grant table in `debugging-cake-sandbox` remains the
fallback for a denial.

## Step 1: Choose the target session

The newest session may be the session running this investigation (a diagnostic
launched from inside cake). Inspect `first_prompt` before choosing a target; do
not let the probe select itself.

Set the state roots first:

```bash
if [ -n "${CAKE_DATA_DIR:-}" ]; then
  SESSION_DIR="$CAKE_DATA_DIR/sessions"
  CACHE_DIR="$CAKE_DATA_DIR"
else
  SESSION_DIR="$HOME/.local/share/cake/sessions"
  CACHE_DIR="$HOME/.cache/cake"
fi
TELEMETRY_DIR="$CACHE_DIR/session-telemetry"
LOG_DIR="$CACHE_DIR"
```

`CAKE_DATA_DIR` relocates sessions, cache, logs, and telemetry together; without
it, sessions use `~/.local/share/cake/sessions` while cache, logs, and telemetry
use `~/.cache/cake`.

Prefer cake's listing, which reports sessions for the current working directory:

```bash
cake sessions list --json |
  jq -r '.data.sessions[] | [.session_id, .timestamp, .first_prompt] | @tsv' |
  head -3
```

`.timestamp` is the session creation timestamp from `session_meta`, not last
activity. The listing is newest creation first, with `session_id` breaking
ties; a long-lived resumed or `cake serve` session can therefore be much older
than its latest activity. `first_prompt` is the first line of the first user
message and is empty when none exists (JSON does not character-truncate it; the
text table shortens it to 72 characters). Unreadable or malformed files appear
as `sessions.discovery_failed` warnings without hiding valid sessions; the
listing is filtered by working directory, so run it in the failing run's
directory.

If `cake sessions list` reports no sessions (text: `No sessions found for this
directory.`; JSON `count: 0`), check that directory and `CAKE_DATA_DIR`, and
check whether the run used `--no-session`. `--no-session` persists no transcript,
so there is no session to diagnose or resume; use the captured output, stderr,
and logs instead. Never invent a session ID or diagnose a different session.

If `cake sessions list --json` is unavailable, fall back to the filesystem view
and inspect the first user message. This orders by mtime (last write), not
creation time:

```bash
ls -t "$SESSION_DIR"/*.jsonl 2>/dev/null | head -3 |
while IFS= read -r candidate; do
  printf '\n%s\n' "$candidate"
  prompt="$(jq -r 'select(.type == "message" and .role == "user") | .content' \
    "$candidate" 2>/dev/null | head -1)"
  printf '%s\n' "${prompt:-"(no user message)"}"
done
```

Set `SESSION_ID` to the chosen UUID and derive the transcript path:

```bash
SESSION_ID="550e8400-e29b-41d4-a716-446655440000"
LATEST="$SESSION_DIR/$SESSION_ID.jsonl"
```

If you were given a transcript path instead of a UUID, use the filename stem
when it is the UUID; otherwise derive the UUID from the first record. `cake debug
session` requires the UUID, not the path:

```bash
LATEST="/absolute/path/to/session.jsonl"
SESSION_ID="$(basename "$LATEST" .jsonl)"
# If the filename is not the UUID:
SESSION_ID="$(awk 'NF { print; exit }' "$LATEST" | jq -r '.session_id')"
```

The command resolves `SESSION_ID` under `SESSION_DIR`. A transcript outside that
root, such as a copied snapshot, must be placed under `SESSION_DIR` or under a
temporary `CAKE_DATA_DIR/sessions/` before it can be diagnosed; otherwise use the
raw fallback. Copy a session with its data, not just the JSONL:

- Copy `{uuid}.jsonl` **and** the adjacent `{uuid}.blobs/` directory when
  present; externalized images and tool outputs live there. A session copied
  without its blobs is incomplete: resume fails closed when a referenced payload
  is needed, replay reports a corrupt reference, and `cake debug blobs` reports
  it. `cake debug session` itself scans record fields without hydrating blobs;
  `cake debug compaction --session` may report unhydrated records with a
  warning.
- Copy the telemetry sidecar to `$TELEMETRY_DIR/{uuid}.ndjson` if needed for
  timing, retries, and gate evidence; a missing sidecar is only a warning.
- Keep owner-only storage: directories mode `0700`, session JSONL, blob files,
  sidecars, and exports mode `0600`, owned by the current user. Use a
  non-symlink regular session file and directories; Cake rejects symlinked or
  non-regular session artifacts. A temporary copy root made with `umask 077`
  avoids leaking prompts that raw records contain.
- The session directory is append-only for writers. Read-only diagnostics,
  replay, and `--resume --read-only` work on copies; an appending resume expects
  the original writable roots.

`cake debug session` on an invalid UUID or missing session reports
`session.invalid_input` and exits `3`. Legacy format 2 and 3 files are readable
here and by `--resume --read-only`, `--fork`, listing, usage, replay, and blob
diagnostics; an appending `--resume` rejects them with exit `3` before repairing
or modifying anything.

## Step 2: Run the session diagnostic

`cake debug session` requires a newer cake build. Feature-probe first by
checking the `debug` command list; an older build does not list `session`:

```bash
if cake debug --help 2>/dev/null | grep -Eq '^[[:space:]]+session([[:space:]]|$)'; then
  cake debug session "$SESSION_ID"
else
  echo "This cake build predates 'debug session'; use the raw fallback in Step 4." >&2
fi
```

The command is read-only. It never resumes or forks the session, takes a blocking
writer lock, repairs or truncates an artifact, runs hooks, gates, MCP servers,
toolbox tools, or providers, or uploads anything. It copies no prompt or
assistant text, tool arguments or output, hook command or output, gate evidence
payload, provider error text or URL, credential, or log body into the report.

The text report starts with the top-level state and liveness. JSON field names
use underscores; the text labels hyphenate or spell them out:

| Text state | JSON `summary.state` | Meaning |
| --- | --- | --- |
| `completed` | `completed` | The last task has a terminal `task_complete` whose subtype is not `interrupted`. The outcome may still be an error, `cut_off`, `limit_exceeded`, or an output-schema failure: inspect `termination`, `is_error`, and the raw completion. `completed` means the transcript reached terminal bookkeeping, not that the answer succeeded. |
| `interrupted` | `interrupted` | The last task either ended with `termination: "interrupted"` (a terminal record exists) or has no terminal record while the lock probe reports `not_live`. Distinguish them by the task's `termination` and the raw tail. A session with no tasks can also report `interrupted` when no writer holds it. |
| `live` | `live` | The append lock is held: an active task **or an idle `cake serve` owner** between tasks. The last task may already be `completed`; do not infer an active task, and never classify from a partial snapshot. Read-only diagnostics remain safe; wait only if a task is actually running. |
| `unknown-liveness` | `unknown_liveness` | The lock probe could not decide. Treat liveness as unknown (`session.liveness_unknown` warning); wait or use the fallback liveness check in Step 4, and do not treat a snapshot as final. |
| `corrupt` | `corrupt` | The transcript is malformed, unsupported, or unreadable. Read `checks` to distinguish `session.transcript_corrupt` from `session.transcript_unreadable`; this exits `1`. |

The top-level state describes the last task and lock, not every task in the
file. Earlier tasks can have different states and the summary carries separate
counts (`completed_task_count`, `interrupted_task_count`, `live_task_count`,
`unknown_liveness_task_count`).

Liveness is separate: text `not held` is JSON `not_live`, text `active writer` is
JSON `live`, and text `unknown` is JSON `unknown`. A `completed` or `interrupted`
state can coexist with `liveness: unknown`, so do not infer liveness from state.
`diagnosis complete: yes` (`diagnosis_complete: true`) means the report read
complete artifacts. `no`/`false` means a partial tail, an ignored unterminated
fragment, or a corrupt/unreadable transcript or telemetry artifact; never
present a partial-tail result as a completed diagnosis. A missing telemetry
sidecar is a warning, not an error and not an incomplete diagnosis.

A final record without a trailing newline is a partial tail. A complete JSON
final record is retained and an unparseable fragment is ignored, but either sets
`partial_tail` and `diagnosis_complete: false` and emits a
`session.partial_tail` warning; the report still exits `0`. A newline-terminated
line that is malformed or not valid UTF-8 is a corrupt/unreadable error, not
a partial tail.

Exit behavior:

- `0` for a clean report or warnings, including missing telemetry and a partial
  tail.
- `1` for a corrupt or unreadable transcript or telemetry, or an export
  create/write/flush failure.
- `3` for an invalid UUID, a missing session, or a refused export destination
  (existing target, symlink, source artifact, or missing parent).

Use `--slow-ms <MS>` to change the slow-operation threshold (default `2000`).
The report shows at most 20 slow rows while the summary keeps the full count.
The `Tasks` and `Invocations` sections carry task boundaries, terminal subtype
and error flag, durations, turns, tool counts, usage, retries, slow-operation
counts, and the observed task-to-invocation correlation (`task_id`, or nearest
start time within 120 seconds as `start_time`, or unmatched). Correlation is
explicit: do not assume an unmatched invocation belongs to a task; unmatched
invocations emit a warning. The `Artifacts` section lists the log directory and
related daily log paths (searched across the session's date range with a
one-day margin, at most 16 paths, with a truncation count); the command does not
read log bodies. The compact current-configuration section describes the
invocation running the diagnostic, not the selected session; a project-trust
warning does not block the read-only report, and an unavailable current config
omits `data.current_config` with a warning.

For a machine-readable view:

```bash
cake debug session "$SESSION_ID" --json |
  jq '{state:.summary.state, liveness:.summary.liveness,
       diagnosis_complete:.summary.diagnosis_complete,
       tasks:[.data.tasks[] |
         {task_id, state, termination, is_error, duration_ms,
          turn_count, tool_call_count, retries, slow_operations,
          invocation_match}],
       checks:[.checks[] | {id, status, message}]}'
```

The document has `command`, `schema_version`, `status`, `summary`, `data`, and
`checks`; `checks` contains findings only. Besides the summary fields above
(`task_count`, completed/interrupted/live/unknown-liveness counts,
invocation/matched-invocation counts, retry/slow-operation counts, transcript
and telemetry states, warning count), `data.tasks`, `data.invocations`,
`data.retries`, `data.slow_operations`, `data.artifacts`, `data.transcript`
(including source `format_version`, `created_at`, `partial_tail`,
`ignored_partial_tail`), `data.telemetry`, `data.last_activity`,
`data.current_config`, and `data.export` carry the detailed rows.

## Step 3: Share a redacted report

`--export` writes the same redacted document as `--json` to a new local file:

```bash
cake debug session "$SESSION_ID" --export ./session-diagnostic.json
```

The export is byte-identical to the `--json` stdout document. It is created only
when the target does not exist, is not a symlink, is not a source transcript or
telemetry path, and has an existing parent; the file mode is `0600` on Unix. A
relative path is accepted. The command refuses to overwrite an existing report;
choose a new path.

The target is reported in `data.export` (`requested`, `redacted: true`, `format:
"diagnostic-document-json"`, `path`); with `--export` alone, stdout remains the
text report, which also prints the export path. To confirm what was written:

```bash
jq '{summary, export:.data.export}' ./session-diagnostic.json
```

The export is redacted, not anonymous. It omits prompts, message content, tool
arguments and output, hook command/stdout/stderr, provider URLs and error text,
gate evidence, log bodies, session-summary errors, and credential values. It
still contains the session id, task and invocation ids, model identity, artifact
paths, the working directory, timing, and operational counts. Review paths and
the working directory before sharing, and never treat the export as uploadable
or anonymous.

Older cake builds have no equivalent redacted export. Update cake or summarize
the problem without sharing the raw session, telemetry, or log files. Never
paste raw records, tool output, hook text, gate evidence, provider errors, or
credentials into an issue.

## Step 4: Raw evidence pass

The diagnostic report summarizes rather than copying record bodies. Run this
pass only when the report is unavailable or when it does not carry the exact raw
payload you need. Raw records can contain prompts, assistant text, tool output,
hook text, gate evidence, and provider errors; keep them local and never paste
them into an issue.

### 4a. Fallback liveness and snapshot

Skip this only when `cake debug session` reports `liveness: not_live` (safe to
use) or `liveness: live` (do not snapshot; wait if a task is running). Do **not**
skip merely because the report says `completed` or `interrupted`: either state
can coexist with `liveness: unknown`. Also use this check when the command is
unavailable, when liveness is `unknown`, or when you need an older-cake workflow.

`debug session` uses a non-blocking advisory append-lock probe; `lsof`/`fuser`
only see open file handles, so they are an approximation (other readers can
produce a false positive, and a permission-limited tool can miss the holder).
An idle serve owner holds the session open and appears here too.

```bash
if [ -L "$LATEST" ] || [ ! -f "$LATEST" ]; then
  echo "Not a regular session file: $LATEST" >&2
  exit 1
fi

if command -v lsof >/dev/null 2>&1; then
  lsof_status=0
  PIDS="$(lsof -t "$LATEST" 2>/dev/null)" || lsof_status=$?
  [ "$lsof_status" -gt 1 ] && { echo 'lsof failed; liveness unknown.' >&2; exit 1; }
elif command -v fuser >/dev/null 2>&1; then
  fuser_status=0
  PIDS="$(fuser "$LATEST" 2>/dev/null)" || fuser_status=$?
  [ "$fuser_status" -gt 1 ] && { echo 'fuser failed; liveness unknown.' >&2; exit 1; }
else
  echo 'Cannot verify that cake stopped: install lsof or fuser, then retry.' >&2
  exit 1
fi

if [ -n "$PIDS" ]; then
  printf 'Cake is still using %s (processes: %s). Wait, then retry.\n' "$LATEST" "$PIDS" >&2
  exit 1
fi
```

If the check errors, or the mtime changes while you wait, do not classify it yet.
Once no writer remains, snapshot securely before further analysis:

```bash
umask 077
TARGET_SNAPSHOT="$(mktemp "${TMPDIR:-/tmp}/cake-session-target.XXXXXX")"
trap 'rm -f "$TARGET_SNAPSHOT"' EXIT
cp "$LATEST" "$TARGET_SNAPSHOT"
LATEST="$TARGET_SNAPSHOT"
echo "$LATEST"
```

Analyze the snapshot through the rest of this fallback. The snapshot is only the
JSONL; copy the sibling `*.blobs/` directory and telemetry sidecar too if you
need replay, resume, blob diagnostics, or timing evidence.

### 4b. Last records, outcomes, tails, legacy files, and stalls

A task's terminal record is its matching `task_complete`, not necessarily the
last line of the file: a `serve` owner can append process-scoped `SessionEnd` hook
records after the final `task_complete`, and a task-end compaction runs before
its `task_complete`. Inspect the last task's records and the raw tail. A complete
task ends with `task_complete`; its `subtype`, `is_error`, `error`, `limit`, and
`result` determine the outcome. `is_error` is true for every non-success subtype,
including `interrupted`, `cut_off`, and `limit_exceeded`, so never equate
`is_error` with an `.error` field being present.

```bash
tail -1 "$LATEST" | jq '{type, subtype, is_error, error, limit, result}'
tail -5 "$LATEST" | jq '.'
```

| Terminal evidence | Meaning |
| --- | --- |
| `task_complete`, subtype `success`, `is_error: false` | Task finished normally; the problem is in the result or its consumer. |
| `task_complete`, subtype `interrupted` | Graceful interrupt/cancel; `is_error: true`, normally no `.error`, and the task has an end time. A one-shot SIGINT/SIGTERM writes this and exits `130`. |
| `task_complete`, subtype `error_during_execution`, `error_output_schema`, or `cut_off` | Failed task; read `.error` (for `error_output_schema`, the schema failure; for `cut_off`, the incomplete-result detail). |
| `task_complete`, subtype `limit_exceeded` | A configured limit fired; read `.limit` (`max_turns` or `max_tool_calls`), `.error`, and optional partial `.result`. |
| No `task_complete` for an open task, no live writer | Interrupted mid-task (crash, signal, kill, or lost writer). Last record `message`, `reasoning`, `function_call`, `function_call_output`, `turn_usage`, or compaction lifecycle means work stopped mid-task; only `task_start` means no output was produced. A function call without its output can be repaired on resume/fork, and serve closes open calls before returning to idle, so that alone is not a hang diagnosis. |
| Legacy format-3 `result` | A terminal legacy outcome, not a format-4 `task_complete`; a format-2 file has no task boundaries or usage records. See below. |

A graceful interrupt is different from a missing terminal: a `task_complete`
subtype `interrupted` has an end time and is terminal, while a crashed or killed
writer leaves no `task_complete`. In serve, SIGINT/SIGTERM interrupts the active
task and exits `130`; `shutdown`/EOF with active work writes an interrupted
`task_complete`, then `idle`, and exits `0`. `SIGKILL` or a crash can bypass
all terminal records. A state of `interrupted` with no termination is the
missing-terminal case.

Stalls: provider requests have a ten-minute **no-data** deadline, not a total
wall-clock limit. Any received body chunk, including an SSE comment or
keep-alive line, resets the window. Ten minutes without a received byte fails
the attempt with a request-timeout error naming the model, stall phase
(`connect`, `first byte`, or `mid-body`), window, and bytes received. The connect
timeout is ten seconds. A stall before response headers is retried under the
transport policy; a stall after a `2xx` response is terminal and not retried
automatically. A complete `2xx` body that cannot be decoded into a provider
response, a stream that ends without a terminal event (or ends with a second
one), and a semantic parse failure are terminal `body_parse` failures, not
transport retries.

Tail and legacy exceptions:

- The session reader tolerates an unterminated final fragment, including one cut
  inside a multibyte UTF-8 character; a newline-terminated invalid UTF-8 or
  malformed line is a corrupt/unreadable load error. `debug session` reports
  `partial_tail`/`ignored_partial_tail` and `diagnosis_complete: false`, and
  exits `0` for a partial tail. Replay and usage skip a trailing partial record;
  resume runs tail repair only under the writer lock. Do not edit or truncate
  session files yourself.
- Supported legacy header pairs are exact: `session_start` with format 2,
  `init` with format 3, `session_meta` with format 4. A recognized header with
  the wrong version or an unknown header is corrupt. Legacy files are read-only:
  an appending `--resume` rejects them with exit `3`; `--resume --read-only`,
  `--fork`, listing, usage, replay, blob diagnostics, and `debug session` remain
  available.
- `debug session` scans the raw file and reports the source `format_version`.
  On legacy files it does not synthesize format-4 task boundaries: format 2 has
  no task records, and a format-3 `result` or duplicate `init` is metadata, not
  a `task_start`/`task_complete` pair. A legacy file can therefore show no tasks
  and a top-level `interrupted`/`unknown_liveness` even when its `result` records
  completion. Read the raw `result`/messages or use `cake --output-format
  stream-json replay <uuid>`, which normalizes legacy fragments (format-2
  conversation with no task boundaries; format-3 duplicate `init` skipped and
  `result` emitted as a synthetic task `legacy-result`, preserving outcome,
  duration, turns, optional permission denials, and usage, ignoring `num_turns`,
  with no `tool_call_count`). A format-3 `result` whose `session_id` does not
  match the header is corrupt. Legacy files predate blob stores, so
  `cake debug blobs` checks only their header.

### 4c. Telemetry, tool, hook, gate, and MCP failure evidence

The diagnostic report already covers invocation grouping, retries, failed
attempts, tool-call error counts, gate counts, and slow operations. Use the
sidecar `jq` only for the exact metadata the report omits:

```bash
TELEMETRY="$TELEMETRY_DIR/$SESSION_ID.ndjson"

if [ -f "$TELEMETRY" ]; then
  jq 'select(.type == "retry_scheduled")
      | {timestamp, invocation_id, attempt, max_retries, reason, delay_ms,
         changed_request_overrides}' "$TELEMETRY"
  jq 'select(.type == "tool_call" and .was_error == true)
      | {timestamp, invocation_id, name, duration_ms, was_error, call_id}' "$TELEMETRY"
  jq 'select(.type == "api_attempt" and .terminal_class != "completed")
      | {invocation_id, task_id, purpose, terminal_class, phase, status_code,
         request_ms, parse_ms, total_ms, first_token_ms, usage_presence,
         error_present: (.error != null)}' "$TELEMETRY"
  jq 'select(.type == "gate_startup" or .type == "gate_decision"
             or .type == "gate_evidence")' "$TELEMETRY"
  jq 'select(.type == "session_summary")
      | {timestamp, invocation_id, success, duration_ms, turn_count, usage}' "$TELEMETRY"
else
  echo "Telemetry sidecar not found: $TELEMETRY" >&2
fi
```

Sidecar metadata rules:

- `api_attempt` carries `terminal_class` (`completed`, `timeout`, `cancelled`,
  `transport`, `http`, `body_parse`, or `response_failed`), optional `phase`
  (`awaiting_headers` or `reading_body`), status, usage presence, and timing:
  `request_ms` (start to headers), `parse_ms` (headers to parsed body; `0` when
  headers never arrived), `total_ms` (start to terminal record), and optional
  `first_token_ms` (start to first assistant text delta). `first_token_ms` is
  absent for non-streaming requests (including transcript summaries), streams
  with no text delta, attempts that fail before text, and older records; absent
  means unobserved, not zero, while `0` is valid. `api_attempt_in_flight` records
  the same attempt before headers/while reading; correlate by session,
  invocation, task, turn, and attempt. `retry_wait` records a measured backoff.
- `retry_scheduled.detail`, `api_attempt.error`, `responses_failed` messages, and
  `session_summary.error` can contain bounded provider text; they are deliberately
  omitted from the diagnostic report and export. Do not paste them. Provider tool
  call IDs, request IDs, and `call_id` in telemetry are persisted only as SHA-256
  digests; an absent identifier is `null`/absent, never a digest of empty text.
- `usage_presence` (`complete`, `partial`, `unreported`) distinguishes a measured
  value from an unknown one; missing detail counters or markers are unreported,
  and older records may carry zero placeholders. `first_token_ms` and
  `total_ms` are one monotonic baseline, so `total_ms - first_token_ms` is the
  remaining generation time.
- Telemetry is a performance sidecar, not resumable conversation history. A
  missing sidecar is a warning; a corrupt or unreadable sidecar is an error and
  exits `1`.

Tool, hook, gate, and MCP evidence:

- **Tools:** session `function_call_output` records are the durable result.
  Output of at least 16 KiB is externalized to the session blob store
  (`output: ""` plus `content_id`); a result over the shared 2,088,960-byte
  producer cap or the 64 MiB canonical session budget is stored only as a
  `not retained` preview with no retrieval handle, except for the bounded
  `ReadToolOutput` retrieval result; Bash and BashSession also write overflow to
  a secure temp file. When the request offers
  `ReadToolOutput`, an eligible output of at least 16 KiB is projected in the
  provider request as a bounded summary with its tool name, call id, byte/line
  counts, a 4 KiB head/tail preview, and a retrieval handle; the canonical
  record, stream-json, replay, and telemetry keep the retained text, and hook
  context after a preview is preserved verbatim. `Read`, `ReadImage`, `Edit`,
  `Write`, compaction summaries, and `ToolSearch` results, and any result
  already carrying a truncation or `not retained` marker, are never projected;
  without `ReadToolOutput` (or when no phase-one tool is exposed) results stay
  inline. `ReadToolOutput` retrieves externalized output by handle under the
  run's tool selection.
  Telemetry `tool_call` has `was_error`, duration, and a hashed `call_id`;
  `compensation` records `json_repair`, `output_truncation`,
  `context_overflow_retry`, `edit_invalid_arguments`, `same_path_serialization`,
  and compatibility `judge_*` events. A tool timeout (toolbox or hook) is a tool
  error, exit class `1`; the Bash tool's own wait is a yield window, not a
  timeout failure (see Step 5).
- **Hooks:** session `hook_event` records carry event, exit code, duration,
  decision, resolved decision, `fail_closed`, and bounded stdout/stderr; the
  diagnostic report exposes hook counts on the transcript and tasks, and the
  export omits command/output. `SessionEnd` is always best-effort and cannot change the
  task result; pre-request hooks can abort an invocation. `Stop` follow-up is
  capped at one turn per task. Inspect raw `hook_event` locally when needed; do
  not paste its text.
- **Gates:** telemetry `gate_startup` records startup outcome and failure class;
  `gate_decision` records each participating gate's decision, code, latency,
  override/bypass/disabled flags, `failed_open`, and failure class;
  `gate_evidence` is the only gate-controlled text path and is bounded (excess
  becomes a `truncated` evidence record). `debug session` only counts gates and
  evidence; query the sidecar for decisions. A gate startup failure or no-gate
  rule removes `Bash` and `BashSession` for the run; `cake gates list`, `cake
  gates doctor`, and `cake bash check` inspect the pipeline without running the
  command. Historical `judge_attempt`/`type_safe_shadow` records are readable
  only in old sidecars.
- **MCP:** `debug session` does not connect to or diagnose MCP servers. Use
  `cake debug mcp --json` for connected inventory and `status`, `stage`,
  `reason`, `error`, `hint`, and tool counts (`mcp.config_invalid` and
  `mcp.server_failed` findings); `cake debug tools` reports configured MCP
  servers as unprobed with `connected: false`. One-shot runs warn on stderr with
  the stable reason and configured hint; serve publishes `mcp_server_status`,
  `mcp_reconnect_result`, and `serve_error` frames, with the same safe reason
  codes and optional display-only hint. `ToolSearch` reports the stable reason
  for an unavailable deferred server. A deferred failure is settled for that run
  and reused; only an explicit `serve` `mcp_reconnect` or a fresh invocation
  retries it. Server stderr, server-supplied text, and auth inference are never
  stored or shown. Under `--sandbox read-only` no server starts; project MCP
  config requires trust.

### 4d. Logs and session-id correlation

The diagnostic report lists related daily log paths. Use them when it is
available:

```bash
cake debug session "$SESSION_ID" --json |
  jq -r '.data.artifacts.logs[].path' |
  while IFS= read -r log; do
    grep -Hn -iE 'error|timeout|stall|panic|truncat|gate_|mcp' "$log"
  done
```

For older builds, or when the report has no related logs, search the daily logs
directly:

```bash
grep -Hn -iE 'error|timeout|stall|panic|truncat|gate_|mcp' "$LOG_DIR"/cake.*.log | tail -50
```

Common patterns: `output truncated` (a tool output hit its cap), API errors,
stalls/timeouts, a dropped stream, gate startup failures, MCP startup failures,
or a panic (cake itself crashed). To isolate the session:

```bash
grep -Hn "$SESSION_ID" "$LOG_DIR"/cake.*.log
```

The diagnostic report never reads log bodies; the export never contains them.
Log paths in the report cover the session's date range with a one-day margin and
are capped at 16 paths, with a truncation count. Set `RUST_LOG=cake=debug` on a
reproducing run when more detail is required.

### 4e. Native compaction failures

Use this path for a context-pressure or safety-limit stop, a missing checkpoint,
or a summary that did not commit. `cake debug session` remains authoritative
for liveness, artifact completeness, and task outcome; it does not list the
compaction lifecycle records. Confirm task outcome separately from compaction
status:

```bash
cake debug session "$SESSION_ID" --json |
  jq '{state:.summary.state, diagnosis_complete:.summary.diagnosis_complete,
       tasks:[.data.tasks[] | {task_id, state, termination, is_error}],
       checks:[.checks[] | select(.status != "ok") | {id, status, message}]}'
```

A successful task can contain failed, skipped, or cancelled compaction attempts:
the optional task-end attempt runs after the answer and before `task_complete`.
A safety-limit or overflow failure can instead stop the task before its next
provider request. Do not infer either result from the other. A missing telemetry
sidecar is a warning; corrupt or unreadable artifacts are errors.

When the build supports it, `cake debug compaction --session <UUID> --json`
reads the stored session without locking or mutating it and returns recorded
operations, observed summary attempts, persisted retry state, and simulated
projection decisions (metadata only; never prompts, summaries, payloads, or
credentials):

```bash
if cake debug --help 2>/dev/null | grep -Eq '^[[:space:]]+compaction([[:space:]]|$)'; then
  cake debug compaction --session "$SESSION_ID" --json |
    jq '{summary,
         checks:[.checks[] | select(.status != "ok") | {id, status, message}],
         operations:[.data.session.operations[] |
           {checkpoint_id, task_id, trigger, cause, strategy, strategy_fallback,
            status, incomplete, estimated_before_tokens, estimated_after_tokens,
            estimated_reduction_tokens, basis, retired_count, retained_count,
            summary_target_tokens, summary_instruction_version,
            summary_instruction_provenance, elapsed_ms, wall_elapsed_ms,
            summary_time_ms, failure_class, reason}],
         observed_compaction_attempts:.data.session.observed.compaction_usage_attempt_count,
         retry_state:.data.session.retry_state,
         projection:{status:.data.session.projection.status,
           estimate_basis:.data.session.projection.estimate_basis,
           decisions:[.data.session.projection.decisions[] |
             {cause, status, trigger_reached, applicable, reason}],
           unavailable_live_state:.data.session.projection.unavailable_live_state}}'
else
  echo "cake debug compaction unavailable in this build; use raw records below" >&2
fi
```

`cake debug compaction` without `--session` reports the configured and effective
policy, static strategy prediction, compatibility rules, runtime-only checks,
scheduling points, suppression rules, and defaults. With `--session`,
`data.session.operations` are merged by `checkpoint_id`; `data.session.observed`
separates provider-reported `turn_usage` measurements (`main_usage_after_latest_checkpoint`
and `compaction_usage_attempts`) from estimates; `retry_state` mirrors persisted
evidence; and `unavailable_live_state` lists facts a stored-session diagnostic
cannot establish. `projection.decisions` are simulated preparation results from
stored content (`content_class` estimate) with per-cause `status` `prepared`,
`no_op`, `no_fit`, or `error`; live prompt prefix, tool-schema tokens, cached
tool-output projections, pins, and image state are listed in
`unavailable_live_state`. `retry_state` uses persisted evidence (legacy records
without `cause` fall back to a task-end position heuristic).

Operation `cause` is `task_end`, `pre_request_retry`, `mid_task`, `safety`, or
`overflow`; effective `strategy` is `continuation` or `transcript`, with
`strategy_fallback: true` when `auto` fell back. A record whose `strategy` is
absent does not reveal whether fallback occurred; legacy records show `null`
for fields added later, and a current explicit `continuation` run can fail
before summary generation (for example `unsupported` from a static
incompatibility) and omit `strategy` on its start/end. Do not guess it. Raw
records omit `strategy_fallback` when false, so absent/false means no fallback
only when `strategy` is recorded.

`summary_instruction_provenance` distinguishes the built-in base instructions
(`{"source":"builtin"}`, no fingerprint) from a configured
`summary_instructions_file` (`{"source":"custom","sha256":"<hex>"}` of the
trimmed effective custom bytes). It appears on a prepared `compaction_start` and
on a committed `compaction`; both record the same value for the same effective
base, across strategies and auto fallback. `summary_instruction_version` stays
the built-in version (`7`) even for custom instructions. No prompt text or file
path is stored in provenance. Records written before the field, external
checkpoints, and no-op/no-fit records without a prepared start omit it; that is
unknown, **not** builtin.

Read only compaction metadata from the session JSONL and telemetry sidecar.
Never select `compaction.summary`, `compaction.retained`, raw provider error
text, or other record bodies:

```bash
SESSION="$LATEST"
jq -c 'select(.type == "compaction_start" or .type == "compaction"
              or .type == "compaction_end")
  | if .type == "compaction" then
      {type, checkpoint_id, task_id, trigger, cause, strategy,
       strategy_fallback, timestamp,
       before_tokens: .estimated_input.before_tokens,
       after_tokens: .estimated_input.after_tokens,
       basis: .estimated_input.basis,
       summary_target_tokens, estimated_summary_tokens,
       summary_instruction_version, summary_instruction_provenance,
       summary_usage, summary_time_ms, retained_count: (.retained | length)}
    elif .type == "compaction_end" then
      {type, checkpoint_id, task_id, trigger, cause, strategy,
       strategy_fallback, timestamp, status, failure_class,
       estimated_before_tokens, estimated_after_tokens,
       estimated_reduction_tokens, basis, retired_count, retained_count,
       summary_target_tokens, estimated_summary_tokens, elapsed_ms, reason}
    else
      {type, checkpoint_id, task_id, trigger, cause, strategy,
       strategy_fallback, timestamp, estimated_before_tokens,
       estimated_after_tokens, estimated_reduction_tokens, context_window,
       summary_target_tokens, summary_instruction_version,
       summary_instruction_provenance}
    end' "$SESSION"

jq -c 'select(.type == "turn_usage" and .purpose == "compaction")
  | {task_id, compaction_id, summary_step, attempt, terminal_class,
     usage_presence, usage, timestamp}' "$SESSION"

if [ -f "$TELEMETRY" ]; then
  jq -c 'select(.type == "api_attempt" and .purpose == "compaction")
    | {timestamp, turn_index, attempt, compaction_id, summary_step,
       request_ms, parse_ms, total_ms, first_token_ms, status_code,
       terminal_class, usage_presence, model, error_present: (.error != null)}' "$TELEMETRY"
else
  echo "Telemetry sidecar not found: $TELEMETRY" >&2
fi
```

Join records by `checkpoint_id`; summary-purpose `turn_usage` and telemetry
`api_attempt` records join it through `compaction_id`. Multiple summary attempts
can belong to one checkpoint, and one task can contain multiple attempts.
`elapsed_ms` on `compaction_end` is recorded operation time from attempt start
through the terminal record, including preparation, summary calls, fallback, and
commit; `summary_time_ms` on the checkpoint is summary-stage wall time;
`wall_elapsed_ms` in the diagnostic is derived from start/end timestamps.
Telemetry timing is `request_ms` (attempt start to response headers), `parse_ms`
(headers to parsed body; 0 when headers never arrived), `total_ms` (start to
terminal attempt record), and optional `first_token_ms` (start to first observed
assistant text delta; remaining generation is `total_ms - first_token_ms`).
`first_token_ms` is absent for non-streaming requests (including transcript
summaries) and streams with no text delta; absence means unobserved, not zero,
while `0` is valid. `task_complete.usage` already includes compaction attempts,
so never add `summary_usage` or summary-purpose `turn_usage` on top. Missing
`summary_usage`, timing fields, cache/reasoning details, or `cached_tokens_reported`/
`reasoning_tokens_reported` markers mean not recorded or unreported, never zero
or a proven cache miss. Older records may store numeric zero placeholders for
omitted usage details, so a zero in an older aggregate is unknown unless the
original provider shape is known. `summary_usage` is absent when the summarizer
made no model call; `summary_time_ms` is absent when the summary stage was not
measured.

Read `compaction_end` by recorded `cause` and effective `strategy`/
`strategy_fallback` first (unknown on older records, or when strategy resolution
failed before generation), then `status`, then `failure_class`:

| Evidence | Meaning |
| --- | --- |
| `status: "committed"` | Checkpoint persisted and active; its `compaction_end` follows the `compaction` record. A checkpoint is active as soon as appended, even if a killed writer leaves no end. |
| `status: "failed"`, `failure_class: "timeout"` | Summary exhausted its share of `summary_timeout_secs` (the budget covers transport retries, continuation fallback, and corrective requests). Mandatory safety/overflow and optional task-end attempts get the full budget and may retry within it; best-effort mid-task and pending next-task retry attempts get at most half and do not immediately repeat a timed-out request. A telemetry attempt cancelled at the deadline can carry `terminal_class: "cancelled"`; the lifecycle record classifies the operation. |
| `status: "failed"`, `failure_class: "over_budget"` | Visible summary text exceeded `summary_tokens`; rejected, never truncated, with at most one corrective request per operation. The bounded `reason` may report estimated size and target, never summary text. |
| `status: "failed"`, other `failure_class` | `provider_error`, `tool_call_markup`, `incomplete`, `unsupported`, `limit_exceeded`, or `other`. Candidate validation failure omits `failure_class` and carries a bounded validation reason. Explicit `continuation` static incompatibility fails `unsupported` before summary generation and omits `strategy`; under `auto` the same incompatibility records `transcript` with `strategy_fallback: true`. Runtime `limit_exceeded` under `auto` falls back to transcript with `strategy_fallback: true`; under explicit `continuation` it stays failed with `strategy: "continuation"`. Other failures keep the strategy that ran. |
| `status: "no_fit"` | End-only record: no start, checkpoint, or summary call. Pinned or incomplete content, or the minimum reduction, prevented a fit. |
| `status: "no_op"` | End-only record: no start, checkpoint, or summary call. Nothing useful was available to retire; a healthy threshold skip. A below-trigger check writes nothing. |
| Cancellation | Not a `compaction_end` status. An interrupt or disconnect during optional task-end compaction drops the summary before commit and can leave a start without an end and no checkpoint while the answer and successful task outcome survive. Once the checkpoint append begins, activation and the committed end complete synchronously, so a committed checkpoint is never reported aborted. Safety, overflow, and mid-task cancellation are not swallowed: those stop the task or pending request and surface an error. In serve, an interrupt/shutdown/EOF/signal during optional task-end compaction cancels that compaction before commit; the task may still close successfully. |
| Incomplete operation | A start without an end, or a durable checkpoint without a committed end, is valid for cancellation, a killed writer, or an external manual checkpoint; the checkpoint is active as soon as appended, and a new task or checkpoint abandons an unfinished operation. `incomplete` is true for `started_without_end` and `checkpoint_without_end`; `checkpoint_only` is a valid external checkpoint. A committed end without its start/checkpoint, a second checkpoint for one id, or a non-committed end after a checkpoint is corrupt. `compaction.incomplete_operation` is a warning and exits `0`. |
| Persistence failure | A checkpoint append failure leaves no checkpoint, no activation, and no end, and is fatal; a fault after the `compaction` record exists cannot undo it. If streaming the committed end fails while the writer remains healthy, the checkpoint is active and the committed end is persisted before the stream error is reported. Check `cake debug session` artifact health and logs; never edit or truncate the session. |

**Continue or stop.** Below the derived safety limit, the mid-task line is
best-effort: timeout, over-budget output, provider failure, no-fit, no-op, or
validation failure keeps full active history and continues the same task and
pending request automatically. Further mid-task attempts are suppressed until
the projection grows by the current retry growth: the base is
`max(mid_task / 10, 1)`, doubling after each consecutive transient `timeout` or
`provider_error` up to 4x base (40% of the line), and resetting to the base
after a non-transient outcome (no-op, no-fit, validation failure, rejected or
oversized output, a failed record without a transient class, or a legacy failed
record). Cancellation leaves suppression and failure history unchanged. A
successful task completion clears mid-task suppression and its failure streak,
and a committed checkpoint clears all suppression and failure history and
allows repeated useful checkpoints as the projection grows again. Safety
and overflow attempts remain mandatory and do not update optional or mid-task
suppression/backoff. Suppression and transient failure history are restored
from the session on resume, so resuming does not immediately repeat a long
failed summary call.

Any non-committed optional task-end or pre-request-retry attempt also suppresses
both optional and mid-task attempts; optional suppression grows from
`max(soft / 10, 1)` and mid-task suppression from `max(mid_task / 10, 1)` using
the same streak rule, and optional suppression survives a successful task
completion. Only a **failed** task-end attempt arms the pending optional retry
for the next task's first logical request (including after resume) when the
projection is at or above the soft line below safety; no-op and no-fit do not
arm it. That pending retry runs once with at most half of `summary_timeout_secs`,
preserves the prior answer and pending input, and has no immediate timeout
retry; a failed retry does not trigger a second compaction attempt on the same
unchanged request. The latch is consumed when the next task's first logical
request is scheduled, even if a safety stop or disabled scheduler prevents the
retry, and any later checkpoint record clears it. Optional suppression survives
a successful task completion; a failed optional task-end attempt keeps its
answer and successful outcome and its bounded next-task retry.

At or above safety, Cake must commit a checkpoint before sending a logical
provider request (including the first after resume and after tool results,
schema corrections, or semantic recovery), and repeats the check when a commit
leaves the projection at or above the limit. Failure, no-fit/no-op skip, or
cancellation stops safely before any provider request, preserves raw history,
explains the estimate/limits, and rechecks on resume. Provider pressure
(`trigger: "overflow"`, `cause: "overflow"`) allows at most one bounded overflow
checkpoint and retry per invocation; repeated pressure, a no-fit/failed summary,
disabled policy, or unknown window stops with the cut-off outcome and never
resends the unchanged input. Optional task-end failure preserves the answer and
successful outcome and retries before the next task's first request, including
after resume.

Older hard-stop builds treated legacy `hard_tokens`, `hard_percent`, and
`hard_limit_*` settings as a pre-request hard stop; current builds map them to
the best-effort mid-task line, and only the derived safety line is mandatory.
Check `cake debug compaction --session <UUID> --json` when available for
recorded operation `cause`, effective `strategy`/`strategy_fallback`, estimates,
`elapsed_ms`/`wall_elapsed_ms`/`summary_time_ms`, observed attempts,
`retry_state`, instruction provenance, and simulated `projection.decisions`. A
build without `cake debug compaction` predates that metadata; do not guess it.
An operation whose `cause` or `strategy` is `null` may be a manual/external
checkpoint, an older record, or a current operation that failed before
resolution; treat it as unknown and do not assume it predates the field. Check
`cake debug config --json | jq '.data.settings.compaction'` for the configured
`strategy`, the resolved `effective` soft/mid-task/safety lines, and
`validation_error`, and `cake debug compaction --json` for configured/effective
policy, defaults, limits, legacy aliases, static strategy prediction, and
scheduling/suppression rules. A
build without `strategy`/`effective` compaction fields predates adaptive
scheduling; a stop at its configured hard line is old hard-stop behavior, not an
automatic-continuation failure.

`cake debug config` and `cake debug compaction` report
`summary_instructions_file` by path only and never read or print prompt text.
No-op/no-fit records and old/external checkpoints omit instruction provenance;
treat absent provenance as unknown, not builtin. Route threshold, strategy,
provenance, or model changes to `configuring-cake`; route full lifecycle,
projection, usage, or cache analysis to `analyzing-cake-sessions`.

## Step 5: Why `None` or empty output happens

`None` or empty output usually means **no completed assistant result reached the
output** before the run ended. Causes include: an incomplete/cut-off response;
an unsatisfied output schema; an execution error; a tool/stream stall or tool
timeout; a configured turn/tool limit (the partial result may be preserved in
`limit_exceeded.result`); context pressure; an interrupted or crashed task; a
setup failure before `task_start` (so there is no task pair at all); or a tool
call that never returned a visible result. A `task_complete` record means the
task reached terminal bookkeeping, not that it succeeded: inspect `subtype`,
`is_error`, `error`, `limit`, and `result` before diagnosing.

**Semantic continuation.** When a successful provider response has partial
output but no final assistant message, Cake makes one zero-delay semantic
continuation turn in the same session and task, unless the provider identifies a
non-retryable termination (content filtering, failure, or refusal) or the
response is context pressure. The continuation preserves usage and counters,
asks only for the missing final answer, and offers no tools. Text mode reports
the `semantic_incomplete` retry on stderr; JSON and stream-JSON suppress it. If
the continuation is also incomplete, Cake emits the `cut_off` outcome once and
includes an explicit `cake --resume <UUID> "try again"` command. A response
discarded as context pressure is never persisted or executed, its reported
usage still counts once, and it never receives semantic continuation.

**Context pressure vs output limits.** A response is context pressure only with
independent evidence: a typed provider input-overflow rejection whose input
cannot fit, a Responses `response.failed` with code `context_length_exceeded`
or `input_too_long`, or complete reported input usage above the configured
`context_window`, whatever ended the turn. Missing, partial, or unreported
usage, a plain length stop, and provider-side truncation never establish
pressure. A length stop at or above the model's intended output cap
(`max_output_tokens`) is an output-limit stop instead. A refusal, content
filter, or provider-reported failure is never pressure. With automatic
compaction enabled and a known window, one pressure verdict may commit one
`overflow` checkpoint and retry the intended request once; any other outcome
(a second verdict, no fit, failed summary, disabled
policy, or unknown window) ends the invocation with the cut-off outcome naming
the session, without another request. A typed rejection has no assistant
response to cut off but receives the same neutral outcome once recovery is
unavailable.

**Turn, tool, and output limits and schema.** `max_turns` stops before starting a
turn that would exceed the cap and `max_tool_calls` stops before a batch that
would exceed it; whichever fires first yields a `limit_exceeded` task outcome
naming the fired `limit` and preserving the last assistant message as partial
`result` where available. Completed tool work and streamed conversation are
never discarded. In `stream-json`, a hit limit is an in-stream outcome and exits
`0`; text and JSON modes exit `1`. An unsatisfied `--output-schema` outcome
(`error_output_schema`) exits nonzero (`1`) with or without `--fail-on-error`;
the native schema fallback requires a complete provider body, and the HTTP
status still determines the exit class and retry policy. A native output-schema
constraint or forced tool choice with tools makes compaction continuation
incompatible: under `auto` it falls back to transcript with
`strategy_fallback: true`; explicit `continuation` fails `unsupported` (or omits
`strategy` when it fails before summary generation). `--output-schema` is a root
agent-run flag: combining a prompt or run-only flag with a subcommand is invalid
usage and exits `3`. A `Stop` hook follow-up is skipped when `--output-schema` is
set, when its context is empty, after an error/cut-off/limit/interrupt, or after
the one-follow-up budget.

**Image planning.** `[images]` budgets (`max_images`, `max_bytes`, `max_pixels`)
apply while a provider request is built, after source acceptance and before
serialization. Images are admitted in source order; one that would exceed a
count, byte, or pixel budget is omitted and replaced by an explicit
`[image omitted: <reason>; ...]` marker in its message or tool output, while
every earlier image stays untouched. Each request remains a prefix extension of
the previous one for prompt caching. A request never fails because of an image
budget. Planning is a request projection only: session records, checkpoints,
and blob references keep the source images and are never rewritten; stream-json
and replay report stored items; a resumed or later request plans again.
Compaction candidates use the same source-order admission rule and can report
`no_fit` when pinned content cannot fit. `[limits].read_image_max_bytes` (default
32 MiB) is the separate source-read cap; supported codecs may be downscaled in
memory when their longest edge exceeds 2048 pixels or they exceed request
budgets; a source whose header claims over 100,000,000 decoded pixels is
rejected before decode. A text-only model rejects a serve image prompt with
`invalid_image` before acceptance; `ready.features` advertises
`image_attachments` only for a vision-capable model. Serve admission rejects a
prompt when any of its own images would be omitted by retained history
(including an active task's images) or earlier queued prompts; a queued prompt
whose accepted images become undeliverable is recorded once as an audit-only
`message` with `undelivered: true`, never enters conversation history
or checkpoints, and closes with an error `task_complete` (identified by
`task_start.prompt_id`). Replay shows that audit record; resume and fork skip
it.

**`BashSession` yield.** The Bash tool's `timeout` argument is a foreground
yield window (default 60, clamped 1–60), not a timeout failure. A command that
finishes inside it returns ordinary output and an exit footer; a command still
running when the window ends, or started with `background: true`, returns output
so far and a `bash_` session ID and continues in the same sandbox. Poll with
`BashSession` rather than waiting in the foreground. `BashSession.read.wait`
defaults to 10 seconds, is capped at 120, and accepts `0` for a nonblocking poll;
reads return only new output. `BashSession` can kill the process group and list
live or recently exited sessions; completed sessions remain readable for a
bounded time, and sessions do not survive a Cake restart. A running command or
yield is not a `None` failure by itself; inspect the `function_call_output` and
session ID.

**Interpreting states.** `cake debug session` distinguishes `completed`
(terminal bookkeeping reached; inspect outcome), `interrupted` (terminal
`interrupted` or missing terminal with no writer), `live` (lock held, including
idle serve; do not use a partial snapshot), `unknown-liveness`, and `corrupt`.
`diagnosis_complete: false` means the evidence is partial/corrupt; never present
it as a finished diagnosis. A missing telemetry sidecar is a warning, not the
cause.

## Step 6: Exit classes, stream-json, and serve

Exit codes are a separate contract from the session's task state:

- `0`: successful task (and for `stream-json`, an in-stream failure unless
  `--fail-on-error` is used; broken stdout pipe is normal cancellation and exits
  `0` in every mode).
- `1`: agent or tool execution failure; cut-off or limit outcomes; output-schema
  failure; provider responses outside class 2 such as `409`, `5xx`, `529`
  (even when retried); and tool or hook timeouts. A `409`/`5xx`/`529` still
  exits `1` because the provider answered; an exhausted HTTP `408` request
  timeout exits `2`.
- `2`: authentication, rate-limit, network, or request-timeout failure
  (`401`, `403`, `429`, `408`, transport/connect/client timeouts). Retryability
  is separate from the class.
- `3`: invalid input, flags, configuration, settings/project trust, missing
  credentials, or invalid session/export identity or destination.

Settings and project-trust failures exit `3` (including invalid `settings.toml`,
project `[[models]]`, unmatched trust, and post-trust prompt failures).
`danger-full-access` is a sandbox policy, not an exit class. A tool-level
timeout is an error; a Bash yield is not.

Provider retries are bounded. Cake retries connect/stale-connection failures,
stalls before response headers, resets/broken pipes/truncated reads of an
accepted `2xx` body, HTTP `408`, `409`, `429`, `5xx`, and overload signals such
as `529` or `overloaded_error`. A stall after accepted headers, an undecodable
complete `2xx` body, a missing or second terminal stream event, a semantic parse
failure, and ordinary `400`/`401`/`403`/`404` responses are terminal. An
`x-should-retry: false` header prevents a retry (including context-overflow
retries and streamed provider errors); `x-should-retry: true` permits otherwise
borderline `5xx`. `Retry-After` wins over backoff but is capped by the active
maximum. A parseable context-window overflow may be retried once with reduced
output and reasoning-token budgets when enough output space remains.

For `--output-format stream-json`, the final `task_complete` is the outcome
channel: ordinary agent, provider, and tool failures are represented in-stream
and the process exits `0`; an unsatisfied output schema remains nonzero; an
interrupt exits `130`; a hit `max_turns`/`max_tool_calls` is an in-stream outcome
(stream-json `0`, text/JSON `1`); and an early stdout closure is normal
consumer cancellation (`0`, no broken-pipe diagnostic). `--fail-on-error` opts a
stream-json run into strict process status: a failed `task_complete` exits with
its class (`1` for agent/tool, cut-off, limit, and non-class-2 provider
failures; `2` for auth, rate-limit, and network; schema failures remain `1`);
broken pipe and interruption retain `0`/`130`; the stream shape is unchanged. It
is accepted but inert with text and JSON output, which already exit nonzero on
a failed run.
Input/configuration failures are rejected before the stream starts (`3`), so
there is no in-stream `3`. Machine stdout contains only the declared JSON format
(or the diagnostic document); human diagnostics go to stderr. `message_delta` and
`message_aborted` are transient stream events, never resumable history; the
completed `message` is authoritative. Malformed model tool arguments remain
visible on the `function_call` record and produce a corresponding error output
instead of making the stream invalid. `turn_usage` is per provider attempt, not
the task aggregate. Redirected stream-json output is an event feed, not a
session file.

`cake --output-format stream-json replay <uuid>` re-emits a stored session
read-only (no lock, no append, no network) and normalizes legacy files. It
requires `--output-format stream-json`; on failure it emits one `replay_error`
with `kind` and `exit_code` (`output_format`, `invalid_uuid`, `session_not_found`
exit `3`; `corrupt`, `unsupported_format`, `permission` exit `1`). A missing or
corrupt referenced blob, invalid UTF-8 output text, a mismatched session id, or
a sequence violation is `corrupt`; a trailing partial record is skipped like
the loader.

`cake serve --session <UUID|new> --stdio` is one long-lived owner for one
session:

- The owner holds the session's exclusive append lock for its lifetime,
  including idle time between tasks, so an ordinary `cake --resume <UUID>` fails
  with the lock error until it exits. `cake replay`, `cake debug session`,
  `cake debug compaction`, and `cake sessions list` remain read-only and
  available. An idle owner is not a hung task; `debug session` reports `live`
  with the last task `completed`.
- Startup inputs are fixed for the owner's lifetime (working directory,
  environment, model, profile, output schema, grants, tool/skill selection, MCP
  configuration, hooks). Restart the owner to change them; explicit
  `mcp_reconnect` is the narrow exception. stdout carries serve control frames
  and task-scoped stream-json records; control frames are wire-only and never
  enter the session file. Dispatch every line by `type`.
- `ready` advertises features (`prompt_queue`, `keep_queue`, `prompt_cancelled`,
  `mcp_reconnect`, and `image_attachments` only for a vision model). Prompts are
  admitted with `prompt_accepted`/`queued`; queue limits are 32 prompts and
  64 MiB. Rejections use nonfatal `serve_error` codes; invalid prompts/images
  are rejected before acceptance. A `task_start` from serve carries
  `prompt_id`; `task_complete` is the outcome channel and recoverable task
  failures return to idle rather than exiting. An accepted prompt gets one
  `task_start`/`task_complete` outcome or one `prompt_cancelled`; `idle` closes
  the task boundary with `success`, `error`, or `interrupted`. `interrupt`
  cancels the active task (and queues unless `keep_queue`; reserved admissions
  are always cancelled), `shutdown`/EOF exits `0`, and SIGINT/SIGTERM exits
  `130`; a fatal startup/writer failure exits nonzero.
  `SessionStart`/`SessionEnd` are process-scoped, `UserPromptSubmit`/`Stop` are
  task-scoped, and task ids/counters/telemetry invocation ids reset per task.
- Before returning to idle, serve appends a synthetic failed
  `function_call_output` for each open tool call so history stays valid; no tool
  is rerun. A broken transport leaves an accepted prompt's outcome unknown;
  never silently replay it. A deferred MCP server is started by `ToolSearch`;
  only an explicit `mcp_reconnect` retries a known failed visible enabled server
  and emits one `mcp_reconnect_result`. Status frames never include server
  stderr or server-supplied text.

## Step 7: Resuming a session

```bash
cake sessions list
cake --resume {uuid} "Try again"
```

`--resume` takes a UUID, not a file path. `--fork [uuid]` creates a new session
identity seeded with conversation records and prior `skill_activated` and
`mcp_tools_activated` metadata, uses the invocation directory, and does not
copy parent task, prompt-context, prompt-prefix, hook, completion, or run-choice
metadata. `cake debug session` never resumes, forks, or writes. A `--no-session`
run has no transcript to resume; start a new invocation.

`--resume <UUID> --read-only` is not the sandbox policy `--sandbox read-only`.
The former loads the session for one invocation without appending records,
writing telemetry, taking the writer lock, or running hooks; in-memory history
repair still shapes the request, prompt-prefix reuse is computed in memory, and
nothing is written back. `--sandbox read-only` demotes writable grants to
read-only and removes `Edit`, `Write`, `Bash`, and `BashSession` (and skips
toolbox/MCP discovery); it does not make a session store writable. Session
files are readable by default but Cake's state roots are **read-only** under the
outer sandbox. If you run this from inside a cake run, the inner cake cannot
write its logs, telemetry, or an appended session. Either run the resume outside
cake, add the missing writes to the outer settings, or use a fresh writable
`CAKE_DATA_DIR` containing a copy of the session and its blobs/telemetry:

```toml
[sandbox]
writable = ["~/.cache/cake", "~/.local/share/cake"]
```

A fresh `CAKE_DATA_DIR` makes the inner run writable, but it will not contain
the session you want to resume unless you copy `{uuid}.jsonl` and its sibling
`{uuid}.blobs/` there (owner-only permissions; see Step 1). See
`debugging-cake-sandbox` §6 for nested-cake behavior.

Resume and reuse checks:

- **Stored run choices.** A resume reapplies the session's `run_config` when the
  corresponding flag is absent: profile, sandbox policy, resolved
  `--add-dir`/`--toolbox`/`--mcp-config` paths, `--tools`/`--no-tools`,
  `--skills`/`--no-skills`, an explicit `--system-prompt` path, and
  `--no-runtime-context`. An explicit flag replaces the stored value (the whole
  list for repeatable directory flags); an empty explicit value is still an
  override. Project trust is never inherited: a stored project `.cake/` tool or
  MCP path requires the owning project's trust record, and an untrusted path is
  skipped with a warning. A stored profile that no longer exists fails settings
  load; changed request-affecting profile values fail the drift check.
- **Working directory.** A resume is bound to the session's stored
  `working_directory`; a different invocation directory exits `3` before
  loading project resources unless `--allow-session-cwd-change` accepts it for
  the run (`--resume --worktree` also needs it). The stored directory is not
  rewritten; an accepted rebind records `context_rebind` in telemetry.
- **Provider identity.** A resume/fork compares the stored `provider_identity`
  with the current model resolution before reading a credential or sending a
  provider request. A changed endpoint/query, API type, provider strategy, model
  identity, credential source, or request-shape control exits `3` with a
  non-secret diff unless `--allow-session-model-change` accepts it for the run
  (warns, records the override, leaves the transcript unchanged). Environment
  credential value rotation does not invalidate a session; per-invocation
  overrides (`--max-tokens`, `--reasoning-effort`, `--reasoning-budget`) do not
  trigger a mismatch. An absent identity warns and skips the check.
- **Context drift.** Before toolbox/MCP startup, a preflight checks working
  directory and canonical project root, system-prompt source/path and file
  digest, `AGENTS.md`, selected skills and digests, MCP configuration paths,
  sandbox policy, and the profile request-settings digest; hard mismatches exit
  `3` with a field-level diff, and `--strict-context-drift` turns warnings into
  `3`. Compaction policy changes that do not shape stored request context
  (`enabled`, `strategy`, soft/mid-task thresholds including legacy hard
  aliases) are excluded; compaction budgets, summary timeout, summarizer
  selection, and other request-shaping changes keep drift rules. Legacy context
  digests are accepted on matching legacy shapes. After resources load, the
  full comparison adds the non-MCP tool catalog digest, built-in prompt digest,
  and tool names of MCP servers started before the first request; deferred
  servers are excluded. An absent `context_identity` warns and skips (strict
  mode fails). The snapshot stores paths and SHA-256 digests only. Per-invocation
  controls such as `--output-schema`, `--tool-choice`, token/reasoning overrides,
  `--read-only`, and trust flags remain live and are not stored.
- **Prompt-prefix reuse.** Stored `task_start.prompt_prefix` candidates are
  checked newest first. Reuse requires the context fingerprint to match, a known
  and unchanged provider identity, byte-equal stable System/Developer content,
  and matching runtime-context presence; the runtime-context Developer message
  is always rebuilt from the current environment and policy. A mismatch rebuilds
  the whole prefix; an absent prefix warns and rebuilds. `--refresh-context`
  forces a rebuild for one resume/fork.
- **`--reuse-last-request`.** A successful persisted task writes a request
  capture at `<cache>/session-requests/<uuid>.json`; it is cache state, not a
  session record, and normal resume never reads it. Reuse verifies session file
  length, provider identity, and profile, appends the prompt as the next user
  message, preserves the captured tool choice, and sends the body. It implies
  `--read-only`, bypasses the working-directory guard and current project
  context (reading no current AGENTS.md, skills, MCP catalog, or system prompt),
  and writes no session, telemetry, or hook trace. A missing, stale, or
  incompatible capture exits `3`; a failed task writes no capture, and starting a
  persisted task removes the previous capture first. A response containing a
  tool call is rejected before dispatch. A successful response with no final
  assistant message gets one semantic-continuation prompt and one more send;
  terminal completion, refusal, and content filtering still fail. Reuse does not support
  `--output-format stream-json`, `--worktree`, `--tool-choice`, or
  request-shaping overrides.
- **Legacy and repair.** Supported legacy files are read-only; an appending
  resume rejects them with exit `3`. Read-only resume, fork, listing, usage,
  replay, blob diagnostics, and `debug session` remain available. Resume/fork
  repair closes a missing tool output by appending an ordinary not-executed
  result; ambiguous call pairing fails with a diagnostic instead of being
  guessed, and prior bytes are never rewritten. Read-only commands never delete or
  repair; resume-time recovery under the writer lock is the only path that
  removes unreferenced blobs or stale `.tmp-*` files. Never edit or truncate a
  session by hand.

## Worked example: diagnosing a `None` output

User reports: "I ran cake and it just printed `None`."

```bash
$ cake sessions list --json | jq -r '.data.sessions[] | [.session_id, .timestamp, .first_prompt] | @tsv' | head -1
550e8400-e29b-41d4-a716-446655440000  2026-05-21T14:31:58Z  Fix the failing test

$ cake debug session 550e8400-e29b-41d4-a716-446655440000
Session diagnostics
Session: 550e8400-e29b-41d4-a716-446655440000
State: interrupted (diagnosis complete: yes)
Liveness: not held
Last activity: 2026-05-21T14:32:01+00:00 (transcript)

Transcript
  /.../550e8400-e29b-41d4-a716-446655440000.jsonl (ok, 471 B)
    Records: 2  Tasks: 1  Partial tail: no

Telemetry
  /.../550e8400-e29b-41d4-a716-446655440000.ndjson (missing)

Tasks
  550e8400-e29b-41d4-a716-446655440001  interrupted (unknown)
    Start: 2026-05-21T14:32:01+00:00  End: -
    Records: 1  Hook events: 0  Retries: 0  Slow operations: 0
    Invocation: none

Diagnostics
  warning: no telemetry sidecar exists at .../550e8400-e29b-41d4-a716-446655440000.ndjson
  warning: task 550e8400-e29b-41d4-a716-446655440001 has no terminal completion record (state interrupted)
```

**Diagnosis**: the task started and produced no terminal record, and no writer
holds the transcript. The session was interrupted mid-task; the missing
telemetry sidecar is a warning, not the cause. The `(unknown)` termination is
the missing-terminal case; a graceful interrupt would show `(interrupted)`
with an end time. Inspect the last raw record:

```bash
$ tail -1 "$LATEST" | jq '{type, subtype, is_error, error, limit, result}'
{ "type": "task_start", "subtype": null, "is_error": null, "error": null, "limit": null, "result": null }
```

**Next step**: `cake sessions list`, then `cake --resume {uuid} "Continue where
you left off"`. If the build reports `completed`, inspect the task's
`termination` and the raw `task_complete` outcome before assuming success. If
you need to share the evidence, use `--export` instead of the raw transcript:

```bash
$ cake debug session 550e8400-e29b-41d4-a716-446655440000 --export ./session-diagnostic.json
$ cake debug session 550e8400-e29b-41d4-a716-446655440000 --json |
    jq '.summary | {state, liveness, diagnosis_complete}'
{ "state": "interrupted", "liveness": "not_live", "diagnosis_complete": true }
```

## File locations

| File | Purpose |
| --- | --- |
| `$SESSION_DIR/{uuid}.jsonl` | Session files (format version 4, append-only JSONL; header-only 1/2/3 legacy read-only) |
| `$SESSION_DIR/{uuid}.blobs/{sha256}` | Content-addressed image and tool-output payload blobs (owner-only) |
| `$TELEMETRY_DIR/{uuid}.ndjson` | Per-session telemetry (timings, retries, attempts, gates, tool durations) |
| `$CACHE_DIR/session-requests/{uuid}.json` | Next-request capture for `--reuse-last-request` (cache state, owner-only) |
| `$LOG_DIR/cake.YYYY-MM-DD.log` | Daily logs |

Cake grants read-only access to these roots by default, so the Bash tool can read
them without extra grants. Session storage is owner-only on Unix: missing data
and sessions directories and session blob directories are created `0700`, and
session files and blobs are created `0600`, independent of umask; exports are
`0600`, and request captures are owner-only. Appending tightens a broader
session-file mode, while read-only commands do not change modes. Keep a copied
session, its blobs, and any copied sidecar owner-only as well. The global config
directory (`<config>/cake`) and the user skill root (`~/.agents/skills`) are
readable too; `<config>/AGENTS.md` and
`~/.cake/AGENTS.md` are not granted to tools. Copying a session requires its
blob directory as well as the JSONL; without it the copy is incomplete.

## When to switch procedures

- Full session review, quality scoring, or setup/cake improvement
  recommendations -> `analyzing-cake-sessions`.
- Deep compaction lifecycle, projection, usage, or cache analysis ->
  `analyzing-cake-sessions`.
- Compaction thresholds, strategy, or summarizer settings ->
  `configuring-cake`.
- `Operation not permitted (os error 1)` or other sandbox denials ->
  `debugging-cake-sandbox`.
